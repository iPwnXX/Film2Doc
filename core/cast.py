"""本地人物册：各窗交来的人物怎样登记、核查、对齐成全片统一的编号。

模型只写称呼（“父亲”“Mia”），并交代“这是册子里的谁”或“为什么是新人”；怎样换成编号、称呼怎样随认识更新，见 understanding.py。
全片编号由程序给，形如 w0001-p1，意思是“在第 1 窗首次登记的第 1 个人”。编号只给程序认人用，一直不变；给人看的是称呼。

人物册不逐步累加，每次都从全部回执重算。因此前一窗认错不会固化：补一条证据或裁决，后面跟着错的会一起改过来。
合并听五种证据：人工裁决、模型认领、重叠区里两窗记到同一句台词、声音比对、各窗看完后的看脸比对（faces.py）。证据打架时不合并，列为存疑。

编号按年龄段分：同一个人的童年和老年是两个编号，不自动并，也不算没对上。片子没有明显年龄跨度就不写 age_group，一切照旧。
"""
import re
import subprocess
import json
import tempfile
from itertools import combinations
from pathlib import Path

from . import understanding as un
from .common import HarnessError, atomic_write, dump_json, ffmpeg, jsonl, load_json, read_jsonl, tool_python
from .schema import NOBODY, role
from .timeline import FILL, has_sound

LOCAL_ID = re.compile(r"p[1-9]\d{0,2}")
VOICE_PY = tool_python("OAA_VOICE_PY", "pyannote", Path.home() / ".venvs/pyannote/bin/python")
VOICE_MODEL = "models--pyannote--speaker-diarization-community-1"
# 声音相似度（余弦）的界线、领先幅度与最少说话时长。出处与适用范围见 core/README.md
VOICE = dict(same=0.65, maybe=0.50, differ=0.25, min_ms=5_000, margin=0.10)
CLIP_MS, CLIP_MAX_MS, PERSON_MAX_MS = 700, 15_000, 60_000  # 单句至少、单句至多、每人至多取多长


def age(p):
    """登记里写的年龄段；没写或看不出返回 None，与哪一段都不冲突。"""
    a = re.sub(r"\s+", "", str(p.get("age_group") or ""))
    return a if a and a != "unknown" else None


def speakers(e) -> list[str]:
    """一条事件里引用的全部人物编号。"""
    return [x for x in (e.get("speaker_id"), *(e.get("candidates") or ()), *(e.get("participants") or ()), *(e.get("on_screen") or ())) if x and x not in NOBODY]


def rename(e: dict, f) -> dict:
    """把事件里的人物编号逐个换成 f(编号)，描述里的 {编号} 一并换；unknown 与 multi 不动，换完去重。"""
    e, g = dict(e), lambda x: x if not x or x in NOBODY else f(x)
    if "speaker_id" in e:
        e["speaker_id"] = g(e["speaker_id"])
    for k in ("candidates", "participants", "on_screen"):
        if k in e:
            e[k] = list(dict.fromkeys(g(x) for x in e[k]))
    for k in un.TEXTS:
        if k in e:
            e[k] = un.rekey(e[k], g)
    return e


def show(e: dict, book: dict, line: dict) -> dict:
    """给人看的一版：描述就是模型写的原文，一字不改。names 是本条开始那一刻各人叫什么；现在叫法不同的列在 names_now；用了后来被撤掉的称呼的，记在 wrong_name，等模型重写。line 见 understanding.steps。"""
    used, wrong = speakers(e), {}
    for m in un.NODE.finditer("\n".join(str(e[k]) for k in un.TEXTS if k in e)):
        used.append(m[1])
        if m[2] and un.bare(m[2]) in book["wrong"].get(m[1], ()):
            wrong[m[1]] = m[2]
    label = book["labels"]
    e = e | {k: un.then(e[k], lambda x: label.get(x, x)) for k in un.TEXTS if k in e}
    ids, base = [x for x in dict.fromkeys(used) if x in label], {p["id"]: p.get("name") for p in book["people"]}
    old = {x: label[x] if (n := un.at(line[x], e["start_ms"])) == base.get(x) else n for x in ids}
    new = {x: label[x] for x in ids if label[x] != old[x]}
    return e | {k: v for k, v in (("names", old), ("names_now", new), ("wrong_name", wrong)) if v}


# ---------------------------------------------------------------- 交卷时的核查

def check_people(people, events, dur_ms, roster=()) -> list[tuple[str, str]]:
    """本窗人物登记是否齐全、是否先查过册子。roster 是调用卡上印过的全片编号，可写成 {编号: 年龄段}。字段类型由 schema 另查。"""
    out, ids, claimed = [], [], {}
    roster = roster if isinstance(roster, dict) else dict.fromkeys(roster)
    here, used = {p.get("id"): age(p) for p in people}, sorted({a for a in roster.values() if a})
    bad = lambda code, detail: out.append((code, detail))
    for p in people:
        pid = p.get("id")
        if not isinstance(pid, str) or not LOCAL_ID.fullmatch(pid):
            bad("PERSON_ID", f"人物编号 {pid!r} 不合法；编号由程序给")
            continue
        if pid in ids:
            bad("PERSON_DUPLICATE", f"{pid} 登记了两次")
        ids.append(pid)
        if p.get("type") == "person" and not p.get("seen") and p.get("present") is not False:
            if p.get("same_as") is None:  # 册子里的人只拍到身子、背影时，不用给脸，why 写凭什么认出来
                bad("PERSON_NO_PICTURE", f"{pid} 登记为新人，须在 seen 里给出至少一处能看清他的脸的画面；只听到声音的写 type: voice；只拍到手或背影、认不出是谁的，不用登记，写进画面描述")
        for s in p.get("seen") or ():
            ms = s.get("ms")
            if isinstance(ms, bool) or not isinstance(ms, (int, float)) or not 0 <= ms < dur_ms:
                bad("PERSON_SEEN", f"{pid} 的 seen 时间 {ms!r} 不是局部毫秒 0..{dur_ms}")
            if s.get("pos") not in ("only", "left", "center", "right"):
                bad("PERSON_SEEN", f"{pid} 的 seen.pos 应为 only | left | center | right，收到 {s.get('pos')!r}")
        same, near, mine, older = p.get("same_as"), p.get("closest"), age(p), p.get("other_age_of")
        peers = [x for x, a in roster.items() if not (a and mine) or a == mine]  # 只需要和同一年龄段的人比
        why = re.sub(r"[\W_]+", "", str(p.get("why") or ""))
        if same is not None:
            if same not in roster:
                bad("PERSON_BAD_REF", f"{pid} 认作 {same}，但调用卡的人物册里没有这个编号")
            if same in claimed:
                bad("PERSON_DOUBLE_CLAIM", f"{pid} 与 {claimed[same]} 都认作 {same}；同一窗里一个人只登记一次")
            claimed[same] = pid
            if roster.get(same) and mine and roster[same] != mine:
                bad("PERSON_AGE_MIXED", f"{pid} 写的是“{mine}”，册子里 {same} 是“{roster[same]}”。同一年龄段就照抄册子的叫法；不同年龄段请登记为新人，片中明说是同一人时可写 other_age_of")
        elif peers and near not in roster and near not in here and near != "none" and p.get("type") != "group":
            bad("PERSON_UNCHECKED", f"{pid} 要登记为新人，须先查人物册：" + (f"closest 写的 {near!r} 册子里和本窗都没有；" if near is not None else "") + "在 closest 写出册子里最像的一位，一个像的都没有就写 none；在 why 写出不是同一人的依据")
        fresh = bool(used and mine and mine not in used)
        if (same is not None or peers or fresh) and p.get("type") != "group" and not why:
            bad("PERSON_NO_REASON", f"{pid} 没写依据；" + (f"册子里已有年龄段 {used}，另起“{mine}”要写明为什么都不合适" if fresh and not peers else "请写具体看到或听到了什么"))
        if len(used) > 1 and not str(p.get("age_group") or "").strip() and p.get("type") == "person":
            bad("PERSON_NO_AGE", f"这部片子已按年龄段 {used} 区分人物，{pid} 没写 age_group，先当看不出；看得出下一窗再出场时补上")
        if older is not None:
            if older == pid or older not in roster and older not in here:
                bad("PERSON_BAD_REF", f"{pid} 的 other_age_of 写了 {older}，本窗登记和调用卡的人物册里都没有这个编号")
            elif not mine or mine == (here[older] if older in here else roster[older]):
                bad("PERSON_AGE_MIXED", f"{pid} 与 {older} 是同一个人的不同年龄段，{pid} 要写 age_group，且与对方不同；同一年龄段请用 same_as")
            if not un.bare(p.get("other_age_why")):
                bad("PERSON_NO_REASON", f"{pid} 写了 other_age_of，须在 other_age_why 写出是哪句旁白、字幕或台词说的；没有就去掉这两项")
    told = [e for e in events if isinstance(e, dict)]
    lost = {x for e in told for x in speakers(e | dict(candidates=[]))} - set(ids)
    if lost:
        bad("PERSON_UNLISTED", f"事件里用了 {sorted(lost)}，但 people 里没有登记。册子里的人没露脸也能登记：写 same_as 和 why，不用给 seen")
    maybe = {x for e in told for x in e.get("candidates") or ()} - set(ids) - set(roster) - lost - set(NOBODY)  # 只当候选的，册子里有就行
    if maybe:
        bad("PERSON_UNLISTED", f"candidates 里的 {sorted(maybe)} 不在册子里，也没登记。值得认的就登记；不值得，就从 candidates 拿掉，把猜测写进 speaker_note")
    return out


# ---------------------------------------------------------------- 对齐

def _key(node):
    w, p = node.rsplit("-p", 1)
    return w, int(p)


def _win(node):
    return node.split("-")[0]


class _Voices:
    """声音相似度表。几段录音并成一人后，用两两分数和时长推出合起来的相似度，不必重算声纹。"""

    def __init__(self, pairs, known):
        self.s, self.ms = {}, {}
        for x in pairs:
            if x["a"] in known and x["b"] in known:
                self.s[x["a"], x["b"]] = self.s[x["b"], x["a"]] = x["score"]
                self.ms[x["a"]], self.ms[x["b"]] = x["ms"]

    def length(self, group):
        return sum(self.ms.get(n, 0) for n in group)

    def _dot(self, x, y):
        return sum(self.ms[a] * self.ms[b] * (1 if a == b else self.s[a, b]) for a in x for b in y if a in self.ms and b in self.ms)

    def score(self, x, y):
        k = self._dot(x, x) * self._dot(y, y)
        return self._dot(x, y) / k ** 0.5 if k > 0 else None


TWIN = "同一张脸，另一个身份"  # relations 里这样写，两个人就分开登记、互相连上


def resolve(people: dict[str, list[dict]], heard=(), voice=(), decisions=(), faces=None, again=None) -> dict:
    """people：窗口 → 人物登记。heard：重叠区里两窗记到同一句对白的 [(编号, 编号)]。faces：看脸比对的结论。返回人物、别名、存疑。

    先并有直接依据的（裁决、重叠台词、认领、看脸），再让声音补漏。任何一处证据说“不是同一人”就不并，列入存疑。
    同一窗里登记成两个编号的，视为模型亲眼区分过的两个人，除非人工裁决，不会被并到一起。
    again：靠后来停用的脸认出来的人，重新核对的结论（编号 → same | different | unsure）；不是 same 的，原来的认领不再算数。
    年龄段不同的也不并；光是声音像不列存疑，只有认领或同一句台词与年龄段打架时才列。"""
    info = {f"{w}-{p['id']}": un.place(p, w) for w, ps in people.items() for p in ps}
    pair = lambda a, b: tuple(sorted((a, b), key=_key))
    vo = _Voices(voice, {n for n, p in info.items() if p["type"] != "group"})
    rule = {pair(d["a"], d["b"]): d["verdict"] for d in decisions if d.get("a") in info and d.get("b") in info}  # 后写的覆盖先写的
    pro, con, split = {}, {}, set()
    add = lambda d, a, b, what: d.setdefault(pair(a, b), []).append(what)

    for n, p in info.items():
        if p.get("same_as") in info:
            v = (again or {}).get(n)
            if v == "different":
                add(con, n, p["same_as"], "recheck")
            elif v == "unsure":
                split.add(pair(n, p["same_as"]))
            else:
                add(pro, n, p["same_as"], "claim")
        elif p.get("closest") in info:
            add(con, n, p["closest"], "denied")
    stage = {n: age(p) for n, p in info.items()}
    lives = {}  # 片中明说是同一人的不同年龄段：只记关联，编号仍分开
    for n, p in info.items():
        o = p.get("other_age_of")
        o = o if o in info else f"{_win(n)}-{o}"
        if o in info and o != n:
            lives.setdefault(pair(n, o), p.get("other_age_why", ""))

    def crossed(x, y):
        """两组人是不是属于不同年龄段；是就给出一对代表。没写年龄段的与谁都不冲突。"""
        for q in lives:
            if rule.get(q) != "same" and (q[0] in x and q[1] in y or q[0] in y and q[1] in x):
                return q
        ax, ay = ({stage[n] for n in g} - {None} for g in (x, y))
        if ax and ay and not ax & ay:
            return pair(*(min((n for n in g if stage[n]), key=_key) for g in (x, y)))
        return None

    faces = faces or {}
    looked = {}  # 看脸时分到哪一组；落单的自成一组，拿不准的不算数
    for i, g in enumerate([*(g["ids"] for g in faces.get("groups", ())), *([x["id"]] for x in faces.get("singles", ()))]):
        looked.update({n: i for n in g if n in info})
    for a, b in combinations(sorted(looked, key=_key), 2):
        if looked[a] == looked[b]:
            add(pro, a, b, "face")
        elif _win(a) != _win(b) and not crossed({a}, {b}):
            add(con, a, b, "face")

    votes = {}
    for a, b in heard:
        if a in info and b in info:
            for x, y in ((a, b), (b, a)):
                votes.setdefault(x, {}).setdefault(y, 0)
                votes[x][y] += 1
    for a, b in dict.fromkeys(pair(a, b) for a in votes for b in votes[a]):  # 两窗对同一句话归属不一时，只认双方都占多数的配对
        if all(votes[x][y] > max((v for z, v in votes[x].items() if z != y and _win(z) == _win(y)), default=0) for x, y in ((a, b), (b, a))):
            add(pro, a, b, "heard")
        else:
            split.add((a, b))
    long = [n for n in vo.ms if vo.ms[n] >= VOICE["min_ms"]]
    apart = []  # 同窗里已知是两个人的，声音有多像：这部片子里声音分不分得开人，由它说了算
    for a, b in combinations(sorted(long, key=_key), 2):
        if vo.s[a, b] <= VOICE["differ"]:
            add(con, a, b, "voice")
        if _win(a) == _win(b) and rule.get((a, b)) != "same" and not crossed({a}, {b}):  # 不同年龄段可能本就是同一人，不能拿来自检
            apart.append(vo.s[a, b])
    trust = bool(apart) and max(apart) + VOICE["margin"] <= VOICE["same"]
    if trust:
        for q in pro:
            if q[0] in long and q[1] in long and vo.s[q] >= VOICE["same"]:
                pro[q].append("voice")

    home = {n: {n} for n in info}
    varied = set()  # 声音不像、但已裁决仍是同一人的那几段（捏着嗓子、隔着电话）。别段和它不像，不再当作“不是同一人”的证据，免得同一件事一段段再问
    links, doubts = [], []

    def clash(x, y):
        """两组人之间有没有任何一处说“不是同一人”。"""
        for a in sorted(x, key=_key):
            for b in sorted(y, key=_key):
                q = pair(a, b)
                if rule.get(q) == "different":
                    return q, ["decision"]
                if con.get(q) == ["voice"] and _win(a) != _win(b) and (a in varied or b in varied):
                    continue
                if rule.get(q) != "same" and (_win(a) == _win(b) or q in con):
                    return q, con.get(q, ["same_window"])
        q = crossed(x, y)
        return (q, ["age"]) if q else None

    def join(a, b, by):
        if home[a] is not home[b]:
            home[a] |= home[b]
            for n in list(home[b]):
                home[n] = home[a]
        links.append(dict(a=a, b=b, by=by))

    def doubt(a, b, support, hit, score):
        if not hit or rule.get(hit[0]) != "different":
            doubts.append(dict(a=a, b=b, support=support, against=hit[1] if hit else [], at=list(hit[0]) if hit else None, score=score and round(score, 3)))

    for q, v in rule.items():
        if v == "same":
            join(*q, ["decision"])
    varied |= {n for q, v in rule.items() if v == "same" for n in q if any(con.get(pair(n, m)) == ["voice"] for m in home[n])}
    # 只因两窗写到同一句台词才连上、而且有一边已写明自己是别的谁，放到最后，和写明的不矛盾才并：可能是其中一窗听错了人，先并它会把两个主角连成一个
    late = lambda q: pro[q] == ["heard"] and any(info[n].get("same_as") in info for n in q)
    for q in sorted(pro, key=lambda q: (late(q), -len(pro[q]), "heard" not in pro[q], _key(q[0]), _key(q[1]))):
        if q not in rule:
            hit = home[q[0]] is not home[q[1]] and clash(home[q[0]], home[q[1]])
            doubt(*q, pro[q], hit, vo.s.get(q)) if hit else join(*q, pro[q])

    groups = lambda: [g for g in {id(g): g for g in home.values()}.values() if vo.length(g)]
    head = lambda g: min(g, key=_key)

    def rank():
        """两两打分；rival 是“已知另有其人”的一方与他们有多像，领先不够就不能算认准。"""
        gs = groups()
        wins = {id(g): {_win(n) for n in g} for g in gs}
        s = {(id(x), id(y)): None if crossed(x, y) else vo.score(x, y) for x in gs for y in gs if x is not y}
        for x, y in combinations(gs, 2):
            if s[id(x), id(y)] is None or s[id(x), id(y)] < VOICE["maybe"]:
                continue
            rival = max((max(s[id(x), id(z)], s[id(y), id(z)]) for z in gs if z is not x and z is not y and None not in (s[id(x), id(z)], s[id(y), id(z)]) and wins[id(z)] & (wins[id(x)] | wins[id(y)])), default=-1)
            yield s[id(x), id(y)], s[id(x), id(y)] - rival, x, y

    while trust:
        ok = [r for r in rank() if r[0] >= VOICE["same"] and r[1] >= VOICE["margin"] and min(vo.length(r[2]), vo.length(r[3])) >= VOICE["min_ms"] and not clash(r[2], r[3])]
        if not ok:
            break
        best = max(ok, key=lambda r: (r[0], head(r[2]), head(r[3])))
        join(*pair(head(best[2]), head(best[3])), ["voice"])
    seen = set()
    for q in sorted(split, key=lambda q: (_key(q[0]), _key(q[1]))):  # 集合顺序每次运行不同，排好才可复现
        if q not in rule and home[q[0]] is not home[q[1]]:
            doubt(*q, ["claim" if "unsure" in ((again or {}).get(q[0]), (again or {}).get(q[1])) else "heard"], clash(home[q[0]], home[q[1]]), vo.s.get(q))
    for x in faces.get("unsure", ()):
        a, b = x["id"], x.get("maybe")
        if a in info and b in info and pair(a, b) not in rule and home[a] is not home[b]:
            doubt(*pair(a, b), ["face"], clash(home[a], home[b]), vo.s.get(pair(a, b)))
    for score, _, x, y in sorted(rank(), key=lambda r: -r[0]):  # 每人只列最像的一位，免得刷屏
        if id(x) in seen or id(y) in seen:
            continue
        hit = clash(x, y)
        if hit and (hit[1] in (["same_window"], ["decision"]) or hit[1] == ["face"] and not (trust and score >= VOICE["same"])):
            continue  # 声音只是有点像，而看脸已经分开的，不必再问
        seen |= {id(x), id(y)}
        doubt(*pair(head(x), head(y)), ["voice"], hit, score)

    alias, persons = {}, []
    for n in sorted(info, key=_key):
        if n in alias:
            continue
        mem = sorted(home[n], key=_key)
        alias.update({m: n for m in mem})
        mine = [x for x in links if x["a"] in home[n]]
        # 只凭模型一句“就是他”，或只凭声音像并进来的，把握记为 medium
        weak = [m for m in mem if not any(m in (x["a"], x["b"]) and (len(set(x["by"])) > 1 or set(x["by"]) & {"decision", "heard"}) for x in mine)] if len(mem) > 1 else []
        rows = [info[m] for m in mem]
        ages = list(dict.fromkeys(age(r) for r in rows if age(r)))
        text = lambda k: "\n".join(f"{_win(m)}：{info[m][k]}" for m in mem if info[m].get(k))
        types = [r["type"] for r in rows]
        p = dict(id=n, type="person" if "person" in types else types[0], names_heard=list(dict.fromkeys(x for r in rows for x in r.get("names_heard") or ())),
                 confidence="medium" if weak else "high", ext=dict(members=mem, linked_by=sorted({k for x in mine for k in x["by"]}), weak=weak))
        p.update({k: text(k) for k in ("appearance", "voice", "note") if text(k)})
        if ages:
            p["age_group"] = ages[0]
            if len(ages) > 1:  # 只会来自人工裁决：两种叫法其实是同一段
                p["ext"]["age_labels"] = ages
        persons.append(p)
    for p in persons:  # 称呼、关系按时间先后累计；关系指向的人也换成全片编号
        rows = [(n, info[n] | dict(relations=[r | dict(to=alias[r["to"]]) for r in info[n].get("relations") or () if alias.get(r["to"], p["id"]) != p["id"]])) for n in p["ext"]["members"]]
        who = un.identity(rows, [d for d in decisions if d.get("who") in p["ext"]["members"]])
        p.update({k: v for k, v in who.items() if v})
    # 同一张脸、不同身份：只连不并。看的时候写在 relations 里，或收尾时裁决成这样的，两边都记上
    last = {pair(d["a"], d["b"]): d for d in decisions if d.get("a") in info and d.get("b") in info}
    by, seen = {p["id"]: p for p in persons}, lambda i: {r["to"] for r in by[i].get("relations") or () if un.bare(r["is"]) == un.bare(TWIN)}
    twins = [(alias[a], alias[b], d["reason"]) for (a, b), d in last.items() if d.get("face") == "same"] + [(p["id"], r["to"], r.get("what")) for p in persons for r in p.get("relations") or () if un.bare(r["is"]) == un.bare(TWIN)]
    for a, b, why in twins:
        for x, y in ((a, b), (b, a)):
            if x != y and y in by and y not in seen(x):
                by[x]["relations"] = [*(by[x].get("relations") or ()), {"to": y, "is": TWIN, "from": "seen", "what": why}]
    wrong = {p["id"]: w for p in persons if (w := p.pop("wrong", None))}
    label = un.labels(persons)
    named = [p for p in persons if p.get("level") == "name"]
    for x, y in combinations(named, 2):  # 两处都叫这个名字，却没有别的证据能对上：提醒人看一眼
        if un.bare(x["name"]) == un.bare(y["name"]) and pair(x["id"], y["id"]) not in rule:
            hit = clash(home[x["id"]], home[y["id"]])
            if not hit or hit[1] not in (["age"], ["decision"]):
                doubt(x["id"], y["id"], ["name"], hit, None)
    links_age = [dict(a=alias[a], b=alias[b], why=w) for (a, b), w in lives.items() if alias[a] != alias[b]]
    for p in persons:
        other = sorted({x["b"] if x["a"] == p["id"] else x["a"] for x in links_age if p["id"] in (x["a"], x["b"])}, key=_key)
        if other:
            p["other_ages"] = other
    for p in persons:
        p.update({k: un.then(p[k], lambda x: label.get(alias.get(x, x), x)) for k in ("appearance", "voice", "note", "maybe", "notes") if k in p})
    pairs = {}
    for d in doubts:
        d["people"] = sorted((alias[d["a"]], alias[d["b"]]), key=_key)
        pairs.setdefault(tuple(d["people"]), d)
        for p in persons:
            if p["id"] in d["people"]:
                p["confidence"] = "low"
    # 跨窗却没有任何证据能说明“是不是别窗见过的人”
    asked = {n for q in (*pro, *rule, *split) for n in q} | set(looked) | {n for n, p in info.items() if p.get("closest")} | (set(long) if trust else set())
    many = sum(bool(ps) for ps in people.values()) > 1
    asked |= {n for d in doubts for n in (d["a"], d["b"])}
    # 别的窗里没有同年龄段的人，就没有可对的对象，不算没核对
    peer = lambda n: any(_win(m) != _win(n) and info[m]["type"] != "group" and not crossed({n}, {m}) for m in info)
    alone = [p["id"] for p in persons if many and p["type"] != "group" and len(p["ext"]["members"]) == 1 and p["id"] not in asked and peer(p["id"])]
    return dict(schema="oaa-cast/1.0", people=persons, labels=label, alias=alias, wrong=wrong, links=links, doubts=list(pairs.values()), unverified=alone, other_ages=links_age,
                voice_can_merge=trust, voice_ceiling=max(apart, default=None))


# ---------------------------------------------------------------- 声音比对

MADE = re.compile("(合成|机器|电子)(的)?(人?声|音|嗓音|语音)|(?<!分)不是(他|她|它|TA)?本人(的)?(原声|声音|嗓音)|变声器|变过声")


def made_voice(e) -> bool:
    """看片的 AI 注明了这句是机器合成、变过声的。算在谁名下照旧，只是不拿去比嗓音。"""
    return bool(MADE.search(" ".join(map(str, (e.get("speaker_note") or "", e.get("tone") or "", e.get("uncertain_note") or "", *((e.get("ext") or {}).values() if isinstance(e.get("ext"), dict) else ()))))))


def voice_clips(rows) -> dict[str, list[list[int]]]:
    """每人挑出单独说话的句子：不要歌声、太短的、与别人重叠的，也不要注明是机器合成的。长句优先。"""
    rows = [r for r in rows if r["track"] == "speech"]
    out = {}
    for r in rows:
        who = r["speaker_id"]
        if who in NOBODY or r["kind"] == "song" or r["end_ms"] - r["start_ms"] < CLIP_MS or made_voice(r):
            continue
        if any(o is not r and o["speaker_id"] != who and o["win_id"] == r["win_id"] and o["start_ms"] < r["end_ms"] and o["end_ms"] > r["start_ms"] for o in rows):
            continue
        out.setdefault(who, []).append([r["start_ms"], min(r["end_ms"], r["start_ms"] + CLIP_MAX_MS)])
    for who, cs in out.items():
        cs.sort(key=lambda c: (c[0] - c[1], c[0]))
        total, keep = 0, []
        for c in cs:
            if total < PERSON_MAX_MS:
                keep.append(c)
                total += c[1] - c[0]
        out[who] = sorted(keep)
    return out


# 在 pyannote 环境里运行：每句算一个声纹，按时长加权平均成每人一个，再两两比较。断网，只读本机权重
_VOICE = """
import json, sys, wave
def hook(event, args):
    if event == "socket.getaddrinfo" or (event == "socket.connect" and isinstance(args[1], tuple)):
        raise RuntimeError("OFFLINE_GUARD")
sys.addaudithook(hook)
import numpy as np, torch
from pyannote.audio import Model
job = json.load(open(sys.argv[1]))
model = Model.from_pretrained(job["weights"]); model.eval(); torch.set_num_threads(4)
with wave.open(job["wav"]) as w:
    x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype("float32") / 32768
out = {}
for who, clips in job["clips"].items():
    total, ms = 0, 0
    for a, b in clips:
        y = x[a * 16:b * 16]
        if len(y) < 8000 or not np.any(y):
            continue
        with torch.inference_mode():
            e = model(torch.from_numpy(y.copy())[None, None])[0].numpy()
        if np.isfinite(e).all():
            total, ms = total + e / np.linalg.norm(e) * len(y), ms + len(y) // 16
    if ms:
        out[who] = (total / np.linalg.norm(total), ms)
ks = sorted(out)
print(json.dumps([dict(a=a, b=b, score=round(float(out[a][0] @ out[b][0]), 4), ms=[out[a][1], out[b][1]])
                  for i, a in enumerate(ks) for b in ks[i + 1:]]))
"""


def voice_ready(python=VOICE_PY) -> bool:
    """比嗓音要用的软件和权重都在。只看文件在不在，不载入。"""
    return Path(python).exists() and any((Path.home() / ".cache/huggingface/hub" / VOICE_MODEL).glob("snapshots/*/embedding"))


def _run_voice(src, tl: dict, code, python, pick):
    """在 pyannote 环境里跑一段程序，全部在本机算，不联网。pick 把片子时间换成这条音轨的时间后，返回要算的内容；没有可算的返回 None。"""
    if not Path(python).exists():
        raise HarnessError("找不到 pyannote 环境。运行 python3 -m core.doctor 看装在哪里，用 --python 指定；自检也说缺，才用 cast 的 --skip 写明没做", "VOICE_ENV_MISSING")
    weights = next((Path.home() / ".cache/huggingface/hub" / VOICE_MODEL).glob("snapshots/*/embedding"), None)
    if weights is None:
        raise HarnessError("缺少声纹权重；本工具不会自动下载", "WEIGHTS_MISSING")
    if not has_sound(tl):
        raise HarnessError("片源没有声音", "NO_AUDIO")
    if Path(src).stat().st_size != tl["size_bytes"]:
        raise HarnessError("片源文件与时间表登记的大小不符", "SOURCE_MISMATCH")
    zero = tl["container_start_ms"]
    job = pick(lambda a, b: [max(0, round(a - zero)), round(b - zero)])
    if job is None:
        return None
    with tempfile.TemporaryDirectory(prefix="cast-") as d:
        wav, f = Path(d) / "a.wav", Path(d) / "job.json"
        ffmpeg("-loglevel", "error", "-i", src, "-map", "0:a:0", "-vn", "-af", FILL, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav)
        dump_json(f, dict(wav=str(wav), weights=str(weights)) | job)
        r = subprocess.run([str(python), "-I", "-c", code, str(f)], stdin=subprocess.DEVNULL, capture_output=True)
        if r.returncode:
            raise HarnessError("声音比对失败：" + r.stderr.decode("utf-8", "replace")[-400:].replace(str(Path.home()), "~"), "VOICE_FAILED")
    return json.loads(r.stdout.decode().splitlines()[-1])


def compare_voices(src, tl: dict, rows, python=VOICE_PY) -> list[dict]:
    """rows 是带窗口编号的事件（人物写作 w0001-p1）。返回两两相似度。"""
    def pick(at):
        clips = {w: [at(a, b) for a, b in cs] for w, cs in voice_clips(rows).items()}
        return dict(clips=clips) if len({w.split("-")[0] for w in clips}) >= 2 else None
    return _run_voice(src, tl, _VOICE, python, pick) or []


# 一句话去比已知的人。这几个数在比嗓音小实验开跑前定死，不要顺手改
WHOSE = dict(low=0.50, gap=0.20, sample_ms=1_500, short_ms=900, least=1, most=60)
# least 原来是 2。2026-12-26 改成 1：纪录片里很多受访者够长的话只有一句。用这段程序重跑过旧底稿，认错没有变多
NEAR_GAP = 0.10  # 比第二名高这么多、又不到 gap 的，只够当候选。拿五部片里已定的画外台词试：43 句对 41 句
UNLIKE = 0.10  # 写了名字、和本人嗓音不到这个分，又满 sample_ms 的，提醒回看。拿十一份旧底稿定的：0.15 又不限长短，会多出一百来条喊叫和短句
OVERLAP_MS = 200  # 和别人的话叠了这么久，就算叠着说

_WHOSE = _VOICE.split("out = {}")[0] + """
def voice(a, b):
    y = x[a * 16:b * 16]
    if len(y) < 8000 or not np.any(y):
        return None
    with torch.inference_mode():
        e = model(torch.from_numpy(y.copy())[None, None])[0].numpy()
    return e / np.linalg.norm(e) if np.isfinite(e).all() else None
who = {}
for k, clips in job["samples"].items():
    vs = {(a, b): v * (b - a) for a, b in clips if (v := voice(a, b)) is not None}
    if len(vs) >= job["least"]:
        who[k] = vs
total = {k: sum(vs.values()) for k, vs in who.items()}
out = {}
for i, (a, b) in job["lines"].items():
    v, got = voice(a, b), []
    for k, vs in who.items() if v is not None else ():
        mine = vs.get((a, b))  # 这一句自己就是样本时先拿掉，不拿自己比自己
        if mine is None or len(vs) > job["least"]:
            c = total[k] if mine is None else total[k] - mine
            got.append([k, round(float(v @ c / np.linalg.norm(c)), 2)])
    out[i] = sorted(got, key=lambda z: -z[1])
print(json.dumps(dict(known=sorted(who), scores=out)))
"""


def _sure(z) -> bool:
    return bool(z) and z[0][1] >= WHOSE["low"] and (len(z) < 2 or z[0][1] - z[1][1] >= WHOSE["gap"] - 1e-9)


def unlike(e, z) -> dict | None:
    """这一句写的说话人和嗓音对不对得上。z 是和各人比的分数，高的在前。对得上、比不了都返回 None。"""
    own = next((s for k, s in z if k == e["speaker_id"]), None)
    other = _sure(z) if own is None else z[0][1] >= WHOSE["low"] and z[0][1] - own >= WHOSE["gap"] - 1e-9
    if not other and (own is None or own >= UNLIKE or e["end_ms"] - e["start_ms"] < WHOSE["sample_ms"]):
        return None
    return dict(why="like_other" if other else "unlike_self", id=e["id"], ms=[e["start_ms"], e["end_ms"]], text=e.get("text"), speaker_id=e["speaker_id"], own=own, like=[dict(who=k, score=s) for k, s in z[:3] if k != e["speaker_id"]])


def revised(run_dir, book) -> dict:
    """收尾时用修订改过说话人的句子：{台词编号: 改成的样子}。说话人写称呼或编号都认，换成全片编号。"""
    f, ids = Path(run_dir) / "revisions.jsonl", {n: i for i, n in book.get("labels", {}).items()}
    out = {}
    for r in read_jsonl(f) if f.exists() else ():
        new = r.get("after") or {}
        if r.get("op") == "edit" and r.get("adopt") is not False and "speaker_id" in new:
            who = str(new["speaker_id"]).strip("{}")
            who = ids.get(who, who)
            out[r["target_id"]] = {k: new[k] for k in ("visibility", "candidates") if k in new} | dict(speaker_id=book.get("alias", {}).get(who, who))
    return out


def whose(src, tl: dict, rows, open_ids, people=None, python=VOICE_PY) -> dict:
    """拿不准的单人句子，和各人露脸说的句子比嗓音，列出最像的人；已经写了名字、嗓音却像别人或不像本人的，另列在 doubt；只写了身份、嗓音却像某人的，另列在 roles。只给线索，不改底稿。

    rows 是合并后的台词，人物用全片编号：同一个人有过几个称呼，按称呼分会被拆成几个人。people 是可以当样本的编号。"""
    talk = [e for e in rows if e.get("kind") != "song" and (e["id"] in open_ids or not made_voice(e))]
    long = lambda e: e["end_ms"] - e["start_ms"]
    over = lambda e: any(o["id"] != e["id"] and min(o["end_ms"], e["end_ms"]) - max(o["start_ms"], e["start_ms"]) > OVERLAP_MS for o in rows)
    known, todo, named, roles, skip = {}, [], [], [], dict(short=[], together=[])
    for e in sorted(talk, key=lambda e: (e["start_ms"], e["id"])):
        if e["id"] in open_ids:
            (skip["together"] if e["speaker_id"] == "multi" or over(e) else skip["short"] if long(e) < WHOSE["short_ms"] else todo).append(e)
        elif e["speaker_id"] not in NOBODY and not e.get("candidates") and e.get("visibility") == "on" and long(e) >= WHOSE["sample_ms"] and (people is None or e["speaker_id"] in people):
            known.setdefault(e["speaker_id"], []).append(e)
    known = {k: v[:WHOSE["most"]] for k, v in known.items() if len(v) >= WHOSE["least"]}
    if len(known) > 1:
        rest = [e for e in talk if e["id"] not in open_ids and long(e) >= WHOSE["short_ms"] and not over(e)]
        named = [e for e in rest if e["speaker_id"] not in NOBODY and (people is None or e["speaker_id"] in people)]  # 本人没有样本的也比，看像不像别人
        roles = [e for e in rest if e["speaker_id"] in NOBODY and role(e) and long(e) >= WHOSE["sample_ms"]]
    at = lambda f, es: [f(e["start_ms"], e["end_ms"]) for e in es]
    r = _run_voice(src, tl, _WHOSE, python, lambda f: dict(least=WHOSE["least"], samples={k: at(f, v) for k, v in known.items()}, lines={e["id"]: f(e["start_ms"], e["end_ms"]) for e in todo + named + roles}) if known and todo + named + roles else None) or dict(known=[], scores={})
    lines = []
    for e in todo:
        z = r["scores"].get(e["id"]) or []
        clear = _sure(z)
        near = not clear and len(z) > 1 and z[0][1] >= WHOSE["low"] and z[0][1] - z[1][1] >= NEAR_GAP - 1e-9
        lines.append(dict(id=e["id"], ms=[e["start_ms"], e["end_ms"]], text=e.get("text"), like=[dict(who=k, score=s) for k, s in z[:3]], clear=clear, near=near, candidates=e.get("candidates") or []))
    doubt = [x for e in named if (x := unlike(e, r["scores"].get(e["id"]) or []))]  # 已经写了名字，嗓音却明显更像别人，或者根本不像本人
    said = [dict(id=e["id"], ms=[e["start_ms"], e["end_ms"]], text=e.get("text"), role=role(e), like=[dict(who=k, score=s) for k, s in z[:3]]) for e in roles if _sure(z := r["scores"].get(e["id"]) or [])]
    return dict(known=r["known"], scores=r["scores"], lines=lines, doubt=doubt, roles=said, short=[e["id"] for e in skip["short"]], together=[e["id"] for e in skip["together"]])


# ---------------------------------------------------------------- 运行目录里的两个输入文件

def evidence(run_dir) -> dict:
    f = Path(run_dir) / "cast_evidence.json"
    return load_json(f) if f.exists() else dict(parts={}, voice=[])


def decisions(run_dir) -> list[dict]:
    f = Path(run_dir) / "cast_decisions.jsonl"
    return read_jsonl(f) if f.exists() else []


def decide(run_dir, ids, verdict, reason, by, face=False) -> None:
    """追加一条裁决。只追加不改旧的；同一对人以最后一条为准。face：长得一样但身份不同，分开登记、互相连上。"""
    book = load_json(Path(run_dir) / "cast.json")
    ids = [un.require_name(book, x) for x in ids]
    if len(ids) < 2 or len(set(ids)) < len(ids) or verdict not in ("same", "different") or not un.bare(reason):
        raise HarnessError("裁决须给两个以上不同的编号、same 或 different，以及理由", "BAD_DECISION")
    atomic_write(Path(run_dir) / "cast_decisions.jsonl", jsonl([*decisions(run_dir), *(dict(a=a, b=b, verdict=verdict, reason=reason, by=by, **(dict(face="same") if face and verdict == "different" else {})) for a, b in combinations(ids, 2))]))


def rule_name(run_dir, who, name, verdict, reason, by) -> None:
    """人工定名（name）或撤掉一个认错的称呼（not_name）。只追加。"""
    who = un.require_name(load_json(Path(run_dir) / "cast.json"), who)
    if verdict not in ("name", "not_name") or not str(name).strip() or not un.bare(reason):
        raise HarnessError("请给称呼和理由", "BAD_DECISION")
    atomic_write(Path(run_dir) / "cast_decisions.jsonl", jsonl([*decisions(run_dir), dict(who=who, name=name.strip(), verdict=verdict, reason=reason, by=by)]))

"""边看边懂：每看完一窗，模型交代它此刻对人物和情节的理解；下一窗先读这份理解再看。

分两样东西，互不覆盖：
- 当前理解：人物称呼、关系、到目前为止的情节、没解开的猜测和疑问。每次从全部回执重算。
- 正文是模型写的原文，程序一个字也不改。当时写“女儿”就一直是“女儿”，靠背后的编号知道她就是 Mia。查明叫错了，程序只列出受影响的旧句，由模型逐条回看，当时就写错的才自己重写（fixes）。
- 当时的记录：每窗收下时冻结一份，写明那一刻怎么想、改了什么、依据哪个画面或哪句话。只增不改，前后串着指纹。

模型在答卷里只用称呼（“船长”“Hank”），描述里提到人物写成 {Hank}。程序在背后换成不变的编号，并留着他写的那个词（{w0002-p1|船长}），所以改名、重名都不会指错人，当时怎么叫也查得到。
看过后面再补写前面的理解没有机会：收下的窗不能重交，下一窗要等这一窗收下才发（见 gates.Ledger.issue）。
"""
import difflib
import re
from collections import Counter

from . import gallery
from .common import HarnessError, canonical, sha
from .schema import EVIDENCE, GUESSED, LEVELS, NOBODY, STORY

RANK = {k: i for i, k in enumerate(LEVELS)}  # 外貌 < 身份 < 名字
CAPS = dict(open=8)  # 没解开的每多满这么多条提醒一次，不是每窗都提醒。模型写多长、写几条都不限，调用卡也不截短
HEARD_NEAR_MS = 2_000
EARLY_MS = 500  # 比依据早这么多以上的事件，不能用升级后的称呼
TOKEN = re.compile(r"\{([^{}\n]+)\}")
NODE = re.compile(r"\{(p\d+|w\d+-p\d+)(?:\|([^{}\n]*))?\}")  # {编号|当时写的称呼}；旧底稿没有后半
RAW_ID = re.compile(r"(?<![A-Za-z0-9])(?:w\d{4}-)?p\d{1,3}(?![A-Za-z0-9])")
TEXTS = ("observation", "scene", "camera", "tone", "uncertain_note", "speaker_note", "style", "mood")  # 描述类；台词、歌词、画面文字是原话，不动
QUOTED = re.compile(r"“[^”]*”|‘[^’]*’|\"[^\"]*\"|「[^」]*」|《[^》]*》")

_num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
bare = lambda x: re.sub(r"[\W_]+", "", str(x or "")).lower()


def _walk(o, f):
    if isinstance(o, str):
        return f(o)
    if isinstance(o, list):
        return [_walk(x, f) for x in o]
    return {k: _walk(v, f) for k, v in o.items()} if isinstance(o, dict) else o


def rekey(o, f):
    """只换编号，当时写的称呼原样带着。"""
    return _walk(o, lambda s: NODE.sub(lambda m: "{" + f(m[1]) + (f"|{m[2]}" if m[2] else "") + "}", s))


def then(o, name=lambda i: i):
    """还原成模型写的原文：花括号里当时写什么词就显示什么词。程序不替换任何称呼。"""
    return _walk(o, lambda s: NODE.sub(lambda m: m[2] or name(m[1]), s))


def steps(plan, people, book) -> dict:
    """每人从原片哪一毫秒起叫什么：{编号: [(起点, 称呼), …]}。从哪一刻换由模型写的 since 定；认错的称呼不算。"""
    start = {w["win_id"]: w["assign_start_ms"] for w in plan["windows"]}
    rows, out = {(w, p["id"]): p for w, ps in people.items() for p in ps}, {}
    for q in book["people"]:
        i, bad, line = q["id"], book["wrong"].get(q["id"], ()), []
        for m in q["ext"]["members"]:
            w, pid = m.split("-", 1)
            p = rows.get((w, pid)) or {}
            for t, n in ((start.get(w, 0), p.get("before")), (p.get("since", start.get(w, 0)), p.get("name"))):
                if n and bare(n) not in bad and (not line or line[-1][1] != n):
                    line.append((t, n))
        out[i] = line or [(0, q.get("name") or i)]
    return out


def at(line, ms) -> str:
    """这一刻叫什么。"""
    return next((n for t, n in reversed(line) if ms >= t - EARLY_MS), line[0][1])


def place(o, wid):
    """本窗编号换成全片编号：{p1} → {w0003-p1}，关系与猜测里指到的人也换。"""
    far = lambda x: f"{wid}-{x}" if re.fullmatch(r"p\d+", str(x)) else x
    o = rekey(o, far)
    if o.get("relations"):
        o["relations"] = [r | dict(to=far(r["to"])) for r in o["relations"]]
    if o.get("open"):
        o["open"] = [x | (dict(who=[far(n) for n in x["who"]]) if x.get("who") else {}) for x in o["open"]]
    return o


def dated(o, conv):
    """依据里的局部毫秒换成原片毫秒。conv(ms, 声音还是画面, 窗口或 None)。"""
    if isinstance(o, list):
        return [dated(x, conv) for x in o]
    if not isinstance(o, dict):
        return o
    out = {k: dated(v, conv) for k, v in o.items()}
    if isinstance(o.get("ms"), (int, float)):
        out["ms"] = conv(o["ms"], "audio" if o.get("from") == "heard" else "video", o.get("win"))
    if _num(o.get("since")):
        out["since"] = conv(o["since"], "video", None)
    return out


# ---------------------------------------------------------------- 称呼 → 编号

def translate(sub: dict, card: dict) -> tuple[dict, list[tuple[str, str]]]:
    """答卷里的称呼换成编号。card 是发给这窗的调用卡快照（names：称呼 → 全片编号）。返回（换好的答卷, 问题）。原答卷不改。"""
    out, issues, known = dict(sub), [], card.get("names", {})
    bad = lambda code, detail: issues.append((code, detail))
    local, people = {}, []
    for i, p in enumerate(sub.get("people", []), 1):
        p, pid, name = dict(p), f"p{i}", str(p.get("name") or "").strip()
        if "id" in p:
            bad("PERSON_ID", f"{name or pid} 不用写 id，编号由程序给")
        p["id"] = pid
        if not name:
            bad("PERSON_NO_NAME", f"people 第 {i} 项没有 name；还不知道是谁就用外貌称呼，例如“戴草帽的老人”")
        elif re.search(r"[{}|\n]", name) or name in NOBODY or RAW_ID.search(name):
            bad("PERSON_NAME", f"称呼 {name!r} 不合用：不带花括号和竖线，不写 p1 这类编号")
        elif name in local:
            bad("NAME_DUPLICATE", f"本窗有两个人都叫“{name}”；请写得能区分，例如“Hank 的船长”“Joe 的船长”")
        else:
            stage = (p.get("age_group"), card.get("ages", {}).get(known.get(name)))
            if name in known and not (all(stage) and stage[0] != stage[1]) and known[name] != known.get(p.get("same_as"), p.get("same_as")):
                bad("NAME_TAKEN", f"“{name}”是册子里已有的人。是同一人就写 same_as；不是就换个能区分的称呼")
            local[name] = pid
            if p.get("before") is not None:
                b = p["before"] = str(p["before"]).strip()
                if p.get("same_as") is not None:
                    bad("NAME_BEFORE", f"“{name}”是册子里的人，之前的称呼就用册子上的，不用写 before")
                elif not b or re.search(r"[{}|\n]", b) or b in NOBODY or RAW_ID.search(b) or b in local or b in known:
                    bad("NAME_BEFORE", f"before {b!r} 不合用：写有依据之前能看出的外貌称呼，不和别人重")
                else:
                    local[b] = pid
            old = card.get("info", {}).get(known.get(name), {})
            p["name"] = old.get("name") or name  # 卡上为区分重名加的后缀，不算进称呼本身
        people.append(p)

    look = lambda x: local.get(x) or known.get(x) or (x if x in known.values() else None)
    lost = set()

    def text(s):
        def one(m):
            n = look(m[1].strip())
            if not n:
                lost.add(m[1])
            return "{" + (f"{n}|{m[1].strip()}" if n else m[1]) + "}"
        return TOKEN.sub(one, s)

    def deep(o):
        return text(o) if isinstance(o, str) else [deep(x) for x in o] if isinstance(o, list) else {k: deep(v) for k, v in o.items()} if isinstance(o, dict) else o

    for p in people:
        me = p.get("name")
        if p.get("closest") in local and p["closest"] not in known:  # 最像的是这一窗里另一位
            p["closest"] = local[p["closest"]] if local[p["closest"]] != p["id"] else p["closest"]
        for k in ("same_as", "closest"):
            if p.get(k) is not None and not (k == "closest" and str(p[k]).strip().lower() == "none"):
                p[k] = known.get(p[k], p[k])
            elif p.get(k) is not None:
                p[k] = "none"
        if p.get("other_age_of") is not None:
            p["other_age_of"] = look(p["other_age_of"]) or p["other_age_of"]
        rel = []
        for r in p.get("relations") or ():
            to = look(r.get("to"))
            if not to or to == p["id"]:
                bad("PERSON_BAD_REF", f"“{me}”的关系指向 {r.get('to')!r}，本窗登记和人物册里都没有这个人")
            rel.append(dict(r, to=to or r.get("to")))
        if rel:
            p["relations"] = rel
        p.update({k: deep(p[k]) for k in ("basis", "maybe", "wrong_names", "relations", "notes") if p.get(k)})
    # 册子里的人这一窗改了称呼，改之前的事件仍写旧称呼：认得出是同一个人
    renamed = {known[p["same_as"]] if p.get("same_as") in known else p.get("same_as"): p["id"] for p in people if p.get("same_as") is not None}
    who = lambda x: x if x in NOBODY or not isinstance(x, str) else local.get(x) or renamed.get(known.get(x)) or x
    out["people"] = [p | {k: text(p[k]) for k in ("appearance", "note", "voice", "why") if isinstance(p.get(k), str)} for p in people]
    ev = []
    for e in sub.get("events", []):
        if isinstance(e, dict):
            e = e | {k: text(e[k]) for k in TEXTS if isinstance(e.get(k), str)}
            if "speaker_id" in e:
                e["speaker_id"] = who(e["speaker_id"])
            for k in ("candidates", "participants", "on_screen"):
                if isinstance(e.get(k), list):
                    e[k] = [who(x) for x in e[k]]
            if isinstance(e.get("candidates"), list):  # 只当候选的不用在这一窗登记，册子里有就认得
                e["candidates"] = [known.get(x, x) if isinstance(x, str) else x for x in e["candidates"]]
        ev.append(e)
    out["events"] = ev
    if isinstance(sub.get("story"), dict):
        s = deep(sub["story"])
        for x in s.get("open") or ():
            if x.get("who"):
                x["who"] = [look(n) or lost.add(n) or n for n in x["who"]]
        out["story"] = s
    if isinstance(sub.get("fixes"), list):
        fx = []
        for f in sub["fixes"]:
            a = dict(f.get("after") or {})
            a |= {k: text(a[k]) for k in TEXTS if isinstance(a.get(k), str)}
            pick = lambda x: x if x in NOBODY else look(x) or lost.add(x) or x
            if a.get("speaker_id"):
                a["speaker_id"] = pick(a["speaker_id"])
            a |= {k: [pick(x) for x in a[k]] for k in ("candidates", "participants", "on_screen") if a.get(k)}
            fx.append(f | dict(after=a))
        out["fixes"] = fx
    if lost:
        bad("NAME_REF", f"这些称呼没有登记，也不在人物册里：{sorted(map(str, lost))}")
    return out, issues


def plain(text: str, names: dict) -> str:
    """报错里的编号换回称呼，模型才看得懂。"""
    return re.sub(r"(?<![A-Za-z0-9])(?:w\d{4}-)?p\d{1,3}(?![A-Za-z0-9])", lambda m: f"“{names[m[0]]}”" if m[0] in names else m[0], text)


# ---------------------------------------------------------------- 交卷时的核查

def check(sub: dict, raw: dict, card: dict, dur_ms: float) -> list[tuple[str, str]]:
    """sub 是换好编号的答卷，raw 是原答卷。查称呼凭什么这样叫、情节理解有没有写、有没有把编号或没标记的称呼写进描述。"""
    out, events = [], [e for e in sub.get("events", []) if isinstance(e, dict)]
    bad = lambda code, detail: out.append((code, detail))
    title = {p["id"]: p.get("name") for p in sub["people"]}
    sounds = [(e["start_ms"], e["end_ms"]) for e in events if e.get("track") in ("speech", "sound")]
    spoken = [bare(e.get(k)) for e in events for k in ("text", "lyrics") if e.get(k)]
    known, info = card.get("names", {}), card.get("info", {})
    mine = str(sub.get("win_id"))

    def proof(d, where, firm=False) -> bool:
        """一条依据是否完整：什么时候、看到还是听到、具体是什么。firm 是改称呼用的，不能只靠推断。"""
        ok = True
        if not isinstance(d, dict) or d.get("from") not in (EVIDENCE if firm else GUESSED)["from"] or not bare(d.get("what")):  # 理由只查有没有写，不管长短
            bad("PROOF_MISSING", f"{where}要写依据：ms（局部毫秒）、from（seen 看到 | heard 听到 | text 画面文字{"" if firm else " | inferred 推断"}）、what（具体哪个画面或哪句原话）")
            return False
        ms, win = d.get("ms"), d.get("win", mine)
        if win != mine:  # 往回看得来的依据
            if win not in card.get("seen_windows", ()):
                bad("PROOF_TIME", f"{where}的依据写在 {win}，那一窗还没看过")
                ok = False
            return ok
        if isinstance(ms, bool) or not isinstance(ms, (int, float)) or not 0 <= ms < dur_ms:
            bad("PROOF_TIME", f"{where}的依据时间 {ms!r} 不是局部毫秒 0..{dur_ms}；依据在前面的窗里就加 win")
            ok = False
        elif d["from"] == "heard" and not any(a - HEARD_NEAR_MS <= ms <= b + HEARD_NEAR_MS for a, b in sounds):
            bad("HEARD_FAR", f"{where}说是 {ms} 毫秒处听到的，但那附近没有台词或声音记录；看看时间写对没有，或是不是漏记了")
        return ok

    absent = {p["id"] for p in sub["people"] if p.get("present") is False}
    used = {x for e in events for x in (e.get("speaker_id"), *(e.get("participants") or ()), *(e.get("on_screen") or ()))} & absent
    if used:
        bad("PERSON_ABSENT", f"{sorted(used)} 写了 present: false，事件里却说他在场")
    for p in sub["people"]:
        me, name, lv = p["id"], p.get("name"), p.get("level")
        if p.get("present") is False and p.get("same_as") is None:
            bad("PERSON_ABSENT", f"{me} 不在本窗，又不是册子里的人；没见过的人先别登记，可以写进 story.open")
        old = info.get(p.get("same_as"), {})
        moved = name != old.get("name") or lv != old.get("level")
        if lv not in RANK:
            continue  # 字段检查会退回
        wrong = {bare(x.get("name")) for x in p.get("wrong_names") or ()}
        if old and RANK[lv] < RANK.get(old.get("level"), 0) and bare(old.get("name")) not in wrong:
            bad("NAME_DOWNGRADE", f"册子里已认出是“{old['name']}”，级别是 {old.get("level")}；这里写成“{name}”，级别 {lv}，变得更不明确了。沿用册子的称呼；若发现以前认错了，在 wrong_names 写明")
        for k in ("basis", "wrong_names", "relations"):
            for x in p.get(k) or ():
                proof(x, f"{me} 的 {k} ", k == "basis")
        for x in p.get("maybe") or ():
            proof(x, f"{me} 的 maybe ")
            if not str(x.get("name") or "").strip():
                bad("PROOF_MISSING", f"{me} 的 maybe 要写 name：疑似是谁")
        for x in p.get("relations") or ():
            if not str(x.get("is") or "").strip():
                bad("PROOF_MISSING", f"{me} 的 relations 要写 is：他是对方的什么人")
        if lv != "look" and moved and not p.get("basis"):
            bad("NAME_NO_BASIS", f"{me} 用了{'名字' if lv == 'name' else '身份'}称呼，要在 basis 写依据；拿不准就继续用外貌称呼，把猜测写进 maybe")
        if lv == "name" and moved and str(name or "").strip():
            core = bare(re.sub(r"[（(].*?[）)]", "", name))
            if not any(core and core in t for t in spoken) and not any(core and core in bare(b.get("what")) and b.get("win", mine) != mine for b in p.get("basis") or () if isinstance(b, dict)):
                bad("NAME_NOT_HEARD", f"名字“{name}”在本窗的台词和画面文字里都没有出现。名字只能取自片中听到或看到的原词，写法与原话一致；不许靠认出影片或演员")

        for x in p.get("notes") or ():
            proof(x, f"{me} 的备注")
            if not str(x.get("text") or "").strip():
                bad("NOTE_TEXT", f"{me} 的备注没有写 text；没有新认识就不写备注")
        first = lambda ms: min([e["start_ms"] for e in events if e.get("track") == "speech" and _num(e.get("start_ms")) and _num(e.get("end_ms")) and e["start_ms"] <= ms <= e["end_ms"]], default=ms)  # 名字在一句话中间说出来，从这句开头叫起也算
        proofs = [0 if x.get("win", mine) != mine else first(x["ms"]) for x in p.get("basis") or () if isinstance(x, dict) and _num(x.get("ms"))]
        if lv != "look" and moved and proofs:  # 称呼从有依据的那一刻才换；换不换、从哪刻换由模型写，这里只核对前后说得通
            since, old_name = p.get("since"), old.get("name") or p.get("before")
            if not _num(since) or not min(proofs) - EARLY_MS <= since < dur_ms:
                bad("NAME_SINCE", f"“{name}”是新称呼，since 写从本窗哪一毫秒起这样叫，不能早于最早的依据 {min(proofs)} 毫秒")
                since = min(proofs)
            told = lambda e: any(m[1] == me and m[2] == name for k in TEXTS for m in NODE.finditer(str(e.get(k) or "")))
            about = lambda e: me in (e.get("speaker_id"), *(e.get("participants") or ()), *(e.get("on_screen") or ())) or any(m[1] == me for k in TEXTS for m in NODE.finditer(str(e.get(k) or "")))
            t = since - EARLY_MS
            ahead = [e for e in events if _num(e.get("start_ms")) and e["start_ms"] < t and not (e.get("track") in ("speech", "sound") and _num(e.get("end_ms")) and e["end_ms"] >= t)]
            if not old_name and any(map(about, ahead)):
                bad("NAME_BEFORE", f"“{name}”从 {since} 毫秒才开始叫，但他更早就出现了。加 before 写那之前的外貌称呼，例如“戴草帽的老人”")
            if early := [e["start_ms"] for e in ahead if told(e)]:
                bad("NAME_TOO_EARLY", f"“{name}”从 {since} 毫秒才开始叫，这之前开始的事件（{early[:6]} 毫秒）写早了；请重写这几句，用{f'“{old_name}”' if old_name else ' before 里的称呼'}，读通顺再交")

    # 描述里的人物要写成 {称呼}；编号一律不许出现
    marks = [(n, lv) for n, lv in [*((p.get("name"), p.get("level")) for p in raw.get("people", [])), *((n, info.get(i, {}).get("level")) for n, i in known.items())] if n and lv in ("role", "name")]
    ids, loose = [], []
    story = raw.get("story") if isinstance(raw.get("story"), dict) else {}
    told = [story.get("so_far"), *(x.get("fact") for x in story.get("new") or ()), *(x.get("what") for x in story.get("open") or ()),
            *(x.get(k) for x in story.get("changed") or () for k in ("was", "now")), *(x.get("now") for x in story.get("close") or ())]
    acts = [e.get(k) for e in raw.get("events", []) if isinstance(e, dict) for k in TEXTS]
    for i, s in enumerate([*acts, *told]):
        if not isinstance(s, str):
            continue
        s = TOKEN.sub(" ", s)
        if RAW_ID.search(s):
            ids.append(s[:40])
        s = QUOTED.sub(" ", s)
        # 名字一定要标；身份词（父亲）也是普通词，只查事件描述里直接拿它指人的，“她的父亲”不算
        hit = next((n for n, lv in marks if (lv == "name" or i < len(acts)) and re.search(rf"(?<![A-Za-z]){re.escape(n)}(?![A-Za-z])" if n.isascii() else rf"(?<!的){re.escape(n)}(?!们)", s)), None)
        if hit:
            loose.append((hit, s[:40]))
    if ids:
        bad("NAME_IS_ID", f"描述里写了 p1 这类编号（{len(ids)} 处，例如 {ids[0]!r}）；请改写成 {{称呼}}")
    if loose:
        bad("NAME_UNMARKED", f"描述里提到人物要加花括号，写成 {{{loose[0][0]}}}（{len(loose)} 处，例如 {loose[0][1]!r}）；引用原话放在引号里就不用加")
    return out + _check_story(sub, card, proof)


def related(sub: dict, story: dict, alias: dict) -> list[dict]:
    """这一窗改了判断之后，还挂着的疑问里，和改判牵涉同样几个人的。只供提醒：程序看人不看意思，有没有关系由模型定。"""
    s, who = sub.get("story") or {}, []
    mine = {p["id"]: p.get("same_as") for p in sub.get("people", [])}
    go = lambda x: alias.get(mine.get(x) or x, mine.get(x) or x)
    for x in s.get("changed") or ():
        who.append({go(m[1]) for k in ("was", "now") for m in NODE.finditer(str(x.get(k) or ""))})
    done = {x.get("id") for x in s.get("close") or ()}
    return [t for t in story["open"] if t["id"] not in done and any(w and w <= {go(i) for i in t.get("who") or ()} for w in who)]


def _check_story(sub, card, proof) -> list[tuple[str, str]]:
    out, s = [], sub.get("story")
    bad = lambda code, detail: out.append((code, detail))
    if not isinstance(s, dict):
        return [("STORY_MISSING", "没有写 story：看完这一窗，交代你此刻对情节和人物关系的理解")]
    so = str(s.get("so_far") or "")
    if not bare(so):
        bad("STORY_MISSING", "story.so_far 没有写：到目前为止你看懂了什么")
    for k, f in (("new", "fact"), ("open", "what"), ("close", "now"), ("changed", "now")):
        for x in s.get(k) or ():
            if not bare(x.get(f)):
                bad("STORY_MISSING", f"story.{k} 的每一条都要写 {f}")
    for k in ("new", "changed"):
        for x in s.get(k) or ():
            proof(x, f"story.{k} ")
    left = dict(card.get("threads", {}))
    for x in s.get("close") or ():
        if x.get("id") not in left:
            bad("THREAD_UNKNOWN", f"story.close 里的 {x.get('id')} 不在调用卡的未解清单里")
        left.pop(x.get("id"), None)
        if x.get("result") != "dropped":
            proof(x, f"story.close {x.get('id')} ")
    for x in s.get("open") or ():
        if not bare(x.get("why")):
            bad("STORY_MISSING", "story.open 每条都要写 why：看到或听到什么才这样猜、这样问")
    now, was = len(left) + len(s.get("open") or ()), len(card.get("threads", {}))
    if (now - 1) // CAPS["open"] > max(was - 1, 0) // CAPS["open"]:  # 只在又多满一档时说一次
        bad("THREADS_MANY", f"没解开的猜测和疑问已有 {now} 条。里面若有已经有结论的，可以写进 close；都还没解开就照留")
    todo, said = card.get("looks", {}), {x.get("id") for x in s.get("looks") or ()}
    if set(todo) - said:
        bad("LOOK_UNREPORTED", f"回看过 {sorted(set(todo) - said)}，要在 story.looks 写明看到了什么、有没有改变判断")
    if said - set(todo):
        bad("LOOK_UNKNOWN", f"story.looks 里的 {sorted(map(str, said - set(todo)))} 没有对应的回看记录")
    for x in s.get("looks") or ():
        if not bare(x.get("found")):
            bad("LOOK_UNREPORTED", f"回看 {x.get('id')} 要在 found 写明看到了什么")
    return out


# ---------------------------------------------------------------- 当前理解：由全部回执算出

def identity(rows, orders=()) -> dict:
    """一个人在各窗的登记（按时间排好）→ 现在该怎么称呼他。越明确越优先，同样明确听把握高的、再听后来的；认错的退回上一个。"""
    cand, former, now, maybe, rel, wrong = {}, [], None, [], {}, set()
    pick = lambda: max(cand, key=lambda n: (RANK[cand[n][0]], cand[n][1] != "medium", cand[n][2]), default=None)
    for i, (node, p) in enumerate(rows):
        former += p.get("former") or ()  # 只有前面的片子带来的登记才有
        for x in p.get("wrong_names") or ():
            cand.pop(next((n for n in cand if bare(n) == bare(x.get("name"))), None), None)
            wrong.add(bare(x.get("name")))
            maybe = [m for m in maybe if bare(m["name"]) != bare(x.get("name"))]
        if p.get("name") and p.get("level") in RANK:
            if p.get("before") and not now:
                former.append(p["before"])
            wrong.discard(bare(p["name"]))
            old = cand.get(p["name"])
            cand[p["name"]] = max(old or (p["level"], p.get("sure", "high"), i), (p["level"], p.get("sure", "high"), i), key=lambda c: (RANK[c[0]], c[2]))
        maybe += [m for m in p.get("maybe") or ()]
        for r in p.get("relations") or ():
            rel.pop((r["to"], r["is"]), None)
            if not r.get("wrong"):
                rel[r["to"], r["is"]] = r
        n = pick()
        if n != now:
            former.append(now)
            now = n
    for d in orders:  # 人工定名最大，后写的为准
        if d["verdict"] == "name":
            cand[d["name"]] = ("name", "high", len(rows) + 1)
            wrong.discard(bare(d["name"]))
        else:
            cand.pop(d["name"], None)
            wrong.add(bare(d["name"]))
        if pick() != now:
            former.append(now)
            now = pick()
    by_hand = next((d["name"] for d in reversed(orders) if d["verdict"] == "name" and d["name"] in cand), None)
    now = by_hand or now
    lv, sure, _ = cand.get(now, (None, None, 0))
    return dict(name=now, level=lv, sure=sure, former=[x for x in dict.fromkeys(former) if x and x != now],
                maybe=[m for m in maybe if bare(m["name"]) != bare(now)] if lv != "name" or sure == "medium" else [], relations=list(rel.values()), wrong=sorted(wrong), notes=[dict(x, win_id=node.split("-")[0]) for node, p in rows for x in p.get("notes") or ()])


def labels(people: list[dict]) -> dict[str, str]:
    """编号 → 显示用的称呼，保证全片不重名。重名时依次用年龄段、关系、首次出现的窗口来区分。"""
    base = {p["id"]: p.get("name") or p["id"] for p in people}
    info, out, used = {p["id"]: p for p in people}, {}, set()

    def kin(i):
        r = next((r for r in info[i].get("relations") or () if r["to"] in base and r["to"] != i and bare(r["is"]) == bare(base[i])), None)
        return f"{base[r['to']]} 的{base[i]}" if r else None
    ways = (lambda i: base[i], lambda i: f"{base[i]}（{info[i]['age_group']}）" if info[i].get("age_group") else None, kin,
            lambda i: f"{base[i]}（第 {int(i.split('-')[0][1:])} 段起）", lambda i: f"{base[i]}（{i}）")
    groups = {}
    for i, n in base.items():
        groups.setdefault(bare(n) or n, []).append(i)
    single = {bare(base[g[0]]) for g in groups.values() if len(g) == 1}
    for g in groups.values():
        for f in ways:
            got = [f(i) for i in g]
            if all(got) and len({bare(x) for x in got}) == len(g) and not (len(g) > 1 and {bare(x) for x in got} & (single | used)):
                out.update(zip(g, got))
                used |= {bare(x) for x in got}
                break
    return out


FIXED = re.compile(r"更正：(.*)（原先记的是：(.*)）", re.S)


def ep_mark(eps):
    """要紧事开头标的“（哪一部）”。只认前情里登记过的编号，不管写成什么样；长的先认。"""
    return re.compile("（(" + "|".join(re.escape(e) for e in sorted(map(str, eps), key=len, reverse=True)) + ")）") if eps else re.compile("(?!)")


def aimed(was, keys, eps=()) -> int | None:
    """这条更正改的是第几条要紧事。模型照抄那一句，或只少抄了几个字，才算；对不准、有两条一样像，就返回 None，当作不是在改要紧事。

    只比文字，不猜意思：人名先去掉再比，免得同样几个人的另一件事也显得很像；提到的人，那一条里都要有。"""
    raw, mark = lambda s: then(str(s or "")), ep_mark(eps)
    names = {n.strip() for n in (m[2] or m[1] for m in NODE.finditer(str(was or "")))} | {m[1].strip() for m in TOKEN.finditer(raw(was))}

    def core(s):
        s = re.sub(r"^w\d{4} ", "", raw(s))
        for n in sorted(names, key=len, reverse=True):
            s = s.replace(n, " ")
        return bare(mark.sub("", s, count=1))
    mine, got = core(was), []
    for i, k in enumerate(keys):
        if mine and all(n in raw(k["fact"]) for n in names):
            same = float(mine == core(k["fact"])) if len(mine) < 6 else sum(b.size for b in difflib.SequenceMatcher(None, mine, core(k["fact"]), False).get_matching_blocks() if b.size > 1) / len(mine)
            if same >= 0.9:
                got.append((same, i))
    got.sort(reverse=True)
    return got[0][1] if got and (len(got) == 1 or got[0][0] > got[1][0]) else None


def marks(changed, rows) -> tuple[list[dict], list[str]]:
    """更正里点名的旧记录：照抄原文或写编号都行。返回（要标的，没对上时的提醒）。只标记，不改原文；对不上也不退回。

    证据就在上一窗末尾附近、却没点名的，也提醒一句：多半是交界处刚记错的那条。"""
    out, tell = [], []
    text = lambda e: str(e.get("observation") or e.get("text") or "")
    show = lambda es: "；".join(f"{e['id']} {text(e)[:40]}" for e in es[:4])
    for x in changed or ():
        near = [e for e in rows.values() if e["track"] in ("shot", "visual") and x.get("ms") is not None and e["start_ms"] - 1000 <= x["ms"] <= e["end_ms"] + 1000]
        for r in x.get("rows") or ():
            pool = [e for e in rows.values() if e["id"] == r] or [e for e in rows.values() for v in (e.get("observation"), e.get("text"), *(p.get("observation") for p in (e.get("ext") or {}).get("parts") or () if isinstance(p, dict))) if v and aimed(r, [dict(fact=v)]) == 0]
            pool = list({e["id"]: e for e in pool}.values())
            if len(pool) == 1:
                out.append(dict(target_id=pool[0]["id"], after={}, was={}, reason=x.get("now") or "", mark=True))
            else:
                tell.append(f"“{then(r)[:40]}”" + (f"有 {len(pool)} 条一样的：{show(pool)}" if pool else "在前面收下的记录里没找到" + (f"。时间挨着的有：{show(near)}" if near else "")))
        if near and x.get("from") == "seen" and not x.get("rows"):
            tell.append(f"“{then(str(x.get('now') or ''))[:30]}”挨着前面这几条：{show(near)}")
    return out, tell


def corrected(key, x, eps=()) -> dict:
    """改过的要紧事：新说法在前，旧说法标明是原先记的。两句都是模型的原话，新说法常以“他”“那是”开头，单独带走会看不懂。"""
    ep = m[0] if (m := ep_mark(eps).match(key["fact"])) else ""
    old = key["fact"][len(ep):]
    old = m[2] if (m := FIXED.fullmatch(old)) else old  # 又改一次，只留最早那句和最新的
    return key | {k: x[k] for k in ("ms", "from", "what") if k in x} | dict(fact=f"{ep}更正：{x['now']}（原先记的是：{old}）")


def state(stories: list[tuple[str, dict]], eps=()) -> dict:
    """按窗口先后累计情节：最新概述、要紧事、没解开的和已解开的。eps 是前情里登记过的片子编号。"""
    out, n = dict(so_far=None, keys=[], open=[], closed=[], changed=[]), 0
    for wid, s in stories:
        out["so_far"] = s.get("so_far")
        for x in s.get("changed") or ():
            if x.get("now") and (i := aimed(x.get("was"), out["keys"], eps)) is not None:
                out["keys"][i] = corrected(out["keys"][i], x, eps)
        out["keys"] += [dict(win_id=wid, **{k: x[k] for k in ("fact", "ms", "from", "what") if k in x}) for x in s.get("new") or () if x.get("key")]
        done = {x["id"]: x for x in s.get("close") or ()}
        out["closed"] += [t | dict(closed=dict(win_id=wid, **{k: v for k, v in done[t["id"]].items() if k != "id"})) for t in out["open"] if t["id"] in done]
        out["open"] = [t for t in out["open"] if t["id"] not in done]
        for x in s.get("open") or ():
            n += 1
            out["open"].append(dict(id=f"t{n}", win_id=wid, **x))
        out["changed"] += [dict(win_id=wid, **x) for x in s.get("changed") or ()]
    return out


def check_asks(data, ids, wins, far) -> tuple[list[str], list[dict]]:
    """全部看完后单独过旧疑问交来的结论：{"close": [{id, result, now, win, ms, from, what}]}，写法和每窗的 story.close 一样；只答了一半的，没答的那半写进 left。错的一次列全。"""
    rows = data.get("close") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not all(isinstance(x, dict) for x in rows):
        return ['写成 {"close": [{"id": "t3", "result": "answered", "now": "结论", "win": "w0012", "ms": 1200, "from": "seen", "what": "哪个画面或哪句原话"}]}'], []
    bad, out, want = [], [], STORY["close"][0]
    for x in rows:
        x = {k: re.sub(r"\{([^{}|]+)\}", r"\1", v) if k in ("now", "what") and isinstance(v, str) else v for k, v in x.items()}
        i, win, half = x.get("id"), str(x.get("win") or ""), x.pop("left", None)
        if half is not None and not (isinstance(half, str) and bare(half)):
            bad.append(f"{i} 的 left 要写成一句话：没答的那半还想知道什么；都答完了就不写")
        ep, _, w = win.rpartition("/")
        if i not in ids:
            bad.append(f"{i} 不在过之前还挂着的疑问里")
        if x.get("result") not in want["result"]:
            bad.append(f"{i} 的 result 只能写 {' | '.join(want['result'])}")
        if not bare(x.get("now")):
            bad.append(f"{i} 没写 now：结论是什么")
        if set(x) - set(want):
            bad.append(f"{i} 多了认不出的字段 {sorted(set(x) - set(want))}")
        if x.get("result") != "dropped" or {"win", "ms", "from", "what"} & set(x):
            if x.get("from") not in GUESSED["from"] or not bare(x.get("what")):
                bad.append(f"{i} 要写依据：win（哪一窗）、ms（局部毫秒）、from（seen | heard | text | inferred）、what（具体哪个画面或哪句原话）")
            if win not in wins and w not in far.get(ep, {}):
                bad.append(f"{i} 的依据要写明在哪一窗，如 w0012；前面片子的写 S01E02/w0003")
            if isinstance(x.get("ms"), bool) or not isinstance(x.get("ms"), (int, float)) or x["ms"] < 0:
                bad.append(f"{i} 的 ms 要写那一窗的局部毫秒")
        out.append(x | (dict(left=half) if half else {}))
    return bad, out


ECHO = ("same", "likely", "ordinary", "none")  # 确实是同一个、多半是、只是又出现、接不上


def check_echoes(data, wins, far) -> tuple[list[str], list[dict]]:
    """最后几场和前情对过的结果：{"echoes": [{now, before, result, link, from}]}，没有可对的写 {"echoes": [], "none": "为什么"}。错的一次列全。"""
    rows = data.get("echoes") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not all(isinstance(x, dict) for x in rows) or not rows and not bare(data.get("none")):
        return ['写成 {"echoes": [{"now": {"win": "w0030", "ms": 1200, "what": "现在是什么"}, "before": {"win": "w0004", "ms": 800, "what": "前面是什么"}, "result": "likely", "link": "放在一起说明什么", "from": "seen"}]}；没有可对的写 {"echoes": [], "none": "为什么"}'], []
    bad, out = [], []
    for n, x in enumerate(rows, 1):
        x = {k: re.sub(r"\{([^{}|]+)\}", r"\1", v) if isinstance(v, str) else v for k, v in x.items()}
        if x.get("result") not in ECHO:
            bad.append(f"第 {n} 条的 result 只能写 {' | '.join(ECHO)}")
        if set(x) - {"now", "before", "result", "link", "from", "note"}:
            bad.append(f"第 {n} 条多了认不出的字段 {sorted(set(x) - {'now', 'before', 'result', 'link', 'from', 'note'})}，想补充的写进 note")
        if x.get("result") in ("same", "likely") and (not bare(x.get("link")) or x.get("from") not in GUESSED["from"]):
            bad.append(f"第 {n} 条要写 link（放在一起说明什么）和 from（seen | heard | text | inferred）")
        for k in ("now", "before"):
            p = x.get(k)
            if k == "before" and x.get("result") == "none" and p is None:
                continue
            ep, _, w = str(p.get("win") or "").rpartition("/") if isinstance(p, dict) else ("", "", "")
            if not isinstance(p, dict) or not bare(p.get("what")) or isinstance(p.get("ms"), bool) or not isinstance(p.get("ms"), (int, float)) or p["ms"] < 0 or not (w in wins if not ep else k == "before" and w in far.get(ep, {})):
                bad.append(f"第 {n} 条的 {k} 要写 win（如 w0012" + ("，前面片子的写 S01E02/w0003" if k == "before" else "") + "）、ms（那一窗的局部毫秒）、what")
        out.append(x)
    return bad, out


def halves(rows, done) -> list[dict]:
    """旧疑问只答了一半的，没答的那半（left）另成一条，接着挂；记下的时候和牵涉的人照旧。"""
    return [t | dict(id=f"{t['id']}-2", what=h, why=f"从 {t['id']} 拆出来的，另一半已有结论") for t in rows if (h := done.get(t["id"], {}).get("left"))]


def close_after(story, rows) -> None:
    """把收尾时过出来的结论并进情节：有结论的从挂着的挪到收掉的，win_id 写 after。"""
    done = {x["id"]: x for x in rows}
    more = halves(story["open"], done)
    story["closed"] += [t | dict(closed=dict(win_id="after", **{k: v for k, v in done[t["id"]].items() if k not in ("id", "left")})) for t in story["open"] if t["id"] in done]
    story["open"] = [t for t in story["open"] if t["id"] not in done] + more  # 没答的那半照旧挂着


def retain_history(story, done):
    """历史分歧引用当时的称呼，另外保留当前归属供检索。"""
    for item in story["open"] + story["closed"]:
        memo = done.get(item["win_id"], {}).get("understanding") or {}
        old = next((q.get("who") for q in memo.get("opened", ()) if q["id"] == item["id"]), None)
        if old and old != item.get("who"):
            item["who_then"] = old
    counts = {}
    for item in story["changed"]:
        wid = item["win_id"]
        index = counts.get(wid, 0)
        counts[wid] = index + 1
        memo = done.get(wid, {}).get("understanding") or {}
        old = memo.get("changed") or []
        if index < len(old) and old[index].get("was"):
            item["was"] = old[index]["was"]


def reassigned(old, new, before, after):
    """按原始人物节点找出归属变化，保留被拆走的发言与画面编号。"""
    def roles(event, book):
        # 候选有先后顺序。画面里的人物顺序不代表优先级。
        label = lambda node: book["labels"].get(node, node)
        return dict(speaker_id=label(event.get("speaker_id")),
                    candidates=list(map(label, event.get("candidates") or ())),
                    participants=sorted(map(label, event.get("participants") or ())),
                    on_screen=sorted(map(label, event.get("on_screen") or ())),
                    names=sorted(map(label, event.get("names") or {})))

    def refs(event, book):
        nodes = [*(event.get("names") or {}), *(event.get("on_screen") or ()),
                 *(event.get("participants") or ()), *(event.get("candidates") or ()), event.get("speaker_id")]
        return {n: book["labels"][n] for n in nodes if n in book["labels"]}

    changes = []
    for ident, row in before.items():
        if ident not in after:
            continue
        a, b = refs(row, old), refs(after[ident], new)
        x, y = roles(row, old), roles(after[ident], new)
        changed = {k: [x[k], y[k]] for k in x if x[k] != y[k]}
        if a != b or changed:
            changes.append(dict(event=ident, window=row["win_id"], was=a, now=b, roles=changed))
    return changes


def book_diff(old: dict, new: dict) -> list[dict]:
    """两版人物册之间变了什么：新认识谁、改叫什么、并成同一人、关系增减。"""
    a, b, out = {p["id"]: p for p in old["people"]}, {p["id"]: p for p in new["people"]}, []
    la, lb = old.get("labels", {}), new.get("labels", {})
    tie = lambda p: {(new["alias"].get(r["to"], r["to"]), r["is"]) for r in p.get("relations") or ()}
    for i, p in b.items():
        gone = sorted(x for x in a if x != i and new["alias"].get(x) == i)
        if i not in a and not gone:
            out.append(dict(kind="new_person", id=i, to=lb.get(i, i), level=p.get("level")))
        out += [dict(kind="same_person", id=i, was=la.get(x, x), to=lb.get(i, i)) for x in gone]
        if i in a and la.get(i) != lb.get(i):
            out.append({"kind": "renamed", "id": i, "from": la.get(i), "to": lb.get(i), "level": p.get("level")})
        before = set().union(*(tie(a[x]) for x in (i, *gone) if x in a))
        for kind, rows in (("relation", tie(p) - before), ("relation_dropped", before - tie(p))):
            out += [dict(kind=kind, id=i, who=lb.get(i, i), to=lb.get(t, t), **{"is": r}) for t, r in sorted(rows)]
    return out + [dict(kind="split_person", id=i, to=lb.get(i, i)) for i in b if i not in a and old["alias"].get(i) not in (None, i)]


def record(win, sub, before, after, story_before, prev, looks, faces=()) -> dict:
    """冻结这一窗收下时的理解。文字里的称呼照当时写的词，以后不改。"""
    name = lambda x: after["labels"].get(after["alias"].get(x, x), x)
    wid = win["win_id"]
    s = place(sub["story"], wid)
    say = lambda o: then(o, name)
    was, n = {t["id"]: t for t in story_before["open"]}, len(story_before["open"]) + len(story_before["closed"])
    people = []
    for q in sub["people"]:
        p = place(q, wid)
        got = {k: say(p[k]) for k in ("basis", "wrong_names", "maybe", "notes") if p.get(k)}
        if p.get("relations"):
            got["relations"] = [say(r) | dict(to=name(r["to"])) for r in p["relations"]]
        got |= {k: p[k] for k in ("before", "since") if p.get(k) is not None}
        if got:
            i = after["alias"].get(f"{wid}-{p['id']}")
            people.append(dict(id=i, name=name(i), said=p.get("name"), level=p.get("level"), sure=p.get("sure", "high"), **got))
    r = dict(schema="oaa-understanding/1.0", win_id=wid, span_ms=[win["assign_start_ms"], win["assign_end_ms"]], prev=prev,
             so_far=say(s.get("so_far")), new=say(s.get("new") or []), opened=[dict(id=f"t{n + k}", **say(x), ) | (dict(who=[name(w) for w in x["who"]]) if x.get("who") else {}) for k, x in enumerate(s.get("open") or (), 1)],
             closed=[say(x) | dict(was=say(was[x["id"]]["what"])) for x in s.get("close") or ()], changed=say(s.get("changed") or []),
             looks=[looks[x["id"]] | say(x) for x in s.get("looks") or ()], people=people, moves=book_diff(before, after),
             cast=[dict(id=p["id"], name=after["labels"][p["id"]], level=p.get("level"), sure=p.get("sure"), relations=[dict(to=after["labels"].get(r["to"], r["to"]), **{"is": r["is"]}) for r in p.get("relations") or ()]) for p in after["people"]])
    for p in sub["people"]:  # 同一窗里先见到人、后来才知道是谁：分两步记
        i = after["alias"].get(f"{wid}-{p['id']}")
        k = next((k for k, m in enumerate(r["moves"]) if m["kind"] == "new_person" and m["id"] == i), None)
        if p.get("before") and k is not None:
            m = r["moves"][k]
            r["moves"][k:k + 1] = [m | dict(to=p["before"], level="look"), {"kind": "renamed", "id": i, "from": p["before"], "to": m["to"], "level": m["level"], "ms": p.get("since")}]
    if s.get("no_change"):
        r["no_change"] = s["no_change"]
    if sub.get("fixes"):
        r["fixes"] = [
            dict(target_id=x["target_id"], was=x["was"], now={k: _named(v, wid, name) for k, v in x["after"].items()}, reason=say(x["reason"]), look=x.get("look")) for x in sub["fixes"] if not x.get("mark")]
        r["marked"] = [x["target_id"] for x in sub["fixes"] if x.get("mark")]
        r = {k: v for k, v in r.items() if v or k not in ("fixes", "marked")}
    if faces:
        r["faces"] = [f | dict(name=name(f["node"])) for f in faces]
    r["sha"] = sha(canonical(r))
    return r


def _named(v, wid, name):
    """修正后的字段值换成当时的称呼。"""
    if isinstance(v, list):
        return [_named(x, wid, name) for x in v]
    if not isinstance(v, str):
        return v
    v = place({"v": v}, wid)["v"]
    return name(f"{wid}-{v}" if re.fullmatch(r"p\d+", v) else v) if re.fullmatch(r"p\d+|w\d+-p\d+", v) else then(v, name)


def broken(rec: dict, prev) -> bool:
    """记录被改过，或前一窗后来换了内容。"""
    return rec.get("prev") != prev or rec.get("sha") != sha(canonical({k: v for k, v in rec.items() if k != "sha"}))


# ---------------------------------------------------------------- 印在调用卡上

# 例子一律用编出来的人物，不许取自任何一段要考的素材，否则等于漏题。
HOW = dict(
    people=[
        "先读 roster 和 story，再看这一窗，带着它们理解画面和台词。例如知道他叫 Hank，听到有人喊“Hank”，就能推断是在叫他。",
        "事件里一律用称呼：speaker_id、participants、on_screen、candidates 直接写称呼；描述里提到人物加花括号，如 {Hank} 收起渔网。不写 p1 这类编号。台词、画面文字照抄原话，不加花括号；歌词只写大意。",
        "谁要单独登记，由你判断：说了话、有独立的动作、镜头特意拍他、本来就在册子里，或你觉得以后值得认出来的，每人一条。其余的群众不用逐个登记，合成一句写进画面描述，带上以后搜得到的特征，如“码头上几个人在收网，其中一人光头、穿黄雨衣”；整群人一起参与了事情，就登记一条 type: group。其中谁后来开口或有了自己的戏，再单独登记。没露面、但算得上一个角色的声音（如电话那头的人）也可以登记，type 写 voice；只是解说、播报、提问的不登记。只在开头重叠的那一小段露面、没有新戏份的群众，不用再登记。",
        "登记时先查 roster 和 others：是册子里的人，same_as 写册子上的称呼，why 写依据；不是，closest 写最像的一位，一个像的都没有就写 none，why 写为什么不是。册子里的人只要写 same_as、level 和这一窗的新情况，称呼、类型、年龄段没变就不用再抄。群体（type: group）不用写 closest 和 why。",
        "册子里的人在场、但没拍到脸（只有身子、背影、手），照样登记：写 same_as，why 写凭什么认出是他，不用给 seen。",
        "name 写你现在对他的认识，越明确越好：look 外貌（戴草帽的老人）→ role 身份（船长）→ name 名字（Hank）。升一级要在 basis 写依据：哪一毫秒、看到还是听到、原话或画面是什么。外貌称呼优先用脸、发型、体型这类不常变的；后来穿的和称呼对不上，不用改名，描述里补一句当时穿什么。",
        "称呼要不要改、从哪一刻起改，由你决定：改了就写 since（本窗局部毫秒，不早于依据）。since 之前开始的事件，描述里仍用当时的称呼：第一次见到时写 {戴草帽的老人}，听到有人喊“船长”以后才写 {船长}。新人在同一窗里先见到、后来才知道是谁，before 写之前的外貌称呼；册子里的人就用册子上的旧称呼。so_far 等情节是看完这一窗写的，可以用新称呼。",
        "程序不会替你改写任何文字，以前写过的句子一直保留当时的称呼；roster 的 former 列着他以前叫什么。",
        "notes 是给人物记的备注，要不要写由你决定：新知道了他的关系、身份、特点、经历等，就记一句并写依据，如 text: 年轻时和 Joe 同船出海。自己推断的，from 如实写 inferred。这一窗发生的情节写进 story，不用再抄一份到备注。没有新认识就不写。",
        "卡上多半是用不上的人时，可以用 lives 命令写小传，之后只详细写用得上的人，做法见通用规则“人物小传”。不写就一直全印。",
        "拿不准就不升级：仍用原来的称呼，把猜测写进 maybe。有把握但不是十足，sure 写 medium。发现以前认错了，在 wrong_names 写明并改回来；卡上的 to_fix 列着用过这个称呼的旧句，用 look 逐条回看，当时就写错的才在 fixes 里自己重写。",
        "名字只能取自片中听到或看到的原词，写法照原话。不许靠认出影片、演员或自己的记忆。",
        "relations 写他是谁的什么人，如 to: 船长、is: 徒弟，也要依据；关系变了就写新的，旧的若是认错，同一条加 wrong: true。",
        "本窗没出现、但听到了他的新消息，也可以登记：present 写 false，写 same_as 和新知道的事。",
        "两个人称呼相同要写得能区分，如“Hank 的船长”。tag 只用来对照人物图，不要写进答卷。",
        "换衣服、换发型不等于换人，优先看脸、声音和对白里的称呼；拿不准就登记为新人，不要硬认。",
        "当人物来演的，不论是不是人，都按人登记：动物、机器人、玩偶、动画角色，只要有身份、像人一样参与情节，type 就写 person，脸和嘴照样看。只是背景里的动物和物件，写进描述就行。",
        "type 写 person 的新人，seen 至少给一处能看清脸的画面：ms 是局部毫秒，要正好落在他露脸、脸最清楚的一帧，看脸比对照这里取图；pos 写他在画面里的位置（only 表示只有他一人）。",
        "roster 里的 faces 是这个人存过的典型脸（F1、F2…），用 castsheet 能看到图。认作册子里的人时，先看 castsheet 出的图，face_ref 写对照了哪几张；不是靠脸认的（声音、台词、衣着、前后动作）写 []。标了存疑的不能用来认人。",
        "比脸先少后多：先看几张典型的，有把握就停；拿不准，再用 facespots 列出他其他露脸的地方，挑几处用 castsheet --spot 取来比，也可以用 --who 点名几个人放在一起比，只在前面片子里出现过的也行。先看几张、扩展多少，都由你定。",
        "典型脸裁得看不清、没裁到脸，不要拿它当依据，回看那一刻的整幅画面。取坏了不等于认错了人。",
        "主要人物的典型脸裁歪了、太糊，或他有了新样子，途中就可以换或补，做法见通用规则“换典型脸”。裁歪不要写 wrong。",
        f"第一次露脸自动存一张：seen 的第一处要挑脸最清楚的，并写 at: [脸中心 X, 脸中心 Y, 取景宽度]，都是占画面的比例，取景宽度约为脸宽的一倍半到两倍；look 写这时的外貌。以后外貌明显变了（长发剪短、化了妆、留了胡子）再存：给那一处加 keep: true，look 写变成什么样。存几张由你定。",
        "再存之前，先用 facecheck 把他存过的脸和新脸拼成一张图来看，新脸旧脸都要判断，写进 face_checks（脸多时会分几张图，每张图各写一条，new 的判断要一致）：new 写新脸（ok | wrong | unsure，图取坏了写 unusable），old 给每张旧脸各写一个，basis 写脸部特征。",
        "新旧不像，先别急着说旧脸错：也可能新脸错了，或只是换了发型。没有另外两张互相对得上的脸或片中明确的依据，就都写 unsure，存疑的暂不用来认人。判为 wrong 的只是停用，以后再比判为 ok 就恢复。",
        "卡上有 recheck 时，那些人是靠后来停用的脸认出来的，这一窗要重新核对：facecheck 加 --also 编号，结论写进 rechecks（same | different | unsure）。",
        "片中人物年龄跨度明显时，每人写 age_group，如 儿童、青年、老年，册子里已有的叫法直接沿用；没有明显跨度就都不写。卡上的 age_groups 有两种以上时，新人也写一下，看不出就不写。同一个人的不同年龄段分开登记，不要求跨年龄认人；片中明说是同一人时，可选填 other_age_of 和 other_age_why。",
        "册子可能有错，与你看到的不符就如实写。"],
    story=[
        "so_far：按你现在的理解，重写“到目前为止发生了什么、人物关系怎样”。写多长由你定。下一窗开头会先读到它，后面还用得上的伏笔和关系不要丢。同一个地点沿用前面的叫法，记不清就用 recall 查。",
        "new：这一窗新知道的要紧事，写几条由你定，每条写依据；全片都要记住的加 key: true。它会一直带到后面的窗和后面的片子，所以把握要写准：只是看样子、可能、推断的，句子里照实这样写，不要写成肯定，和同一窗的 open、close 说法一致。",
        "open：新的猜测（guess）或疑问（question），why 写凭什么。没解开的可以一直留着。一条只问一件事，问两件就写两条。close：清单里有了结论的，写编号、结论和依据；从别处已经看明白的也算，不要一直挂着。旧的一条里并着两件、只答了一半的，收掉它，没答的那半在 open 另写一条。不想追了写 dropped，不写 answered。confirmed 只用于片中看到或听清了的；没拍到、只是看样子或照先后推出来的，写 likely（很可能），now 也写成“多半是”。看到最后一窗时，把还开着的过一遍，其实早有答案的一起收掉。",
        "changed：以前的理解被推翻或修正，was 写原来怎么想，now 写现在怎么想，写依据。改的是 keys 里的要紧事，was 就照抄那一句，以后带着走的就是更正后的说法。前面哪条画面、声音或台词记录当时就写错了（后来理解才变的不算），rows 里照抄那条的原文，或写它的编号，程序给它标上“已更正”，原文不动。改完看一眼 open 里还挂着的相关疑问，这次已经有结论的，一起写进 close。",
        "只写此刻真实的判断，看到哪写到哪；猜测就写成猜测，不要替后面的剧情下结论。收下后不能再改，以后想法变了，写进后面窗的 changed。",
        "no_change：这一窗什么都没变时，想说明就写，可以不写。"],
    look=[
        "第一遍从前往后看，不能看后面的窗；前面的窗可以随时回看，看多长、看几次由你定，不为凑数。",
        "这些时候建议回看：身份或关系变了；前后矛盾；标过不确定，现在有了线索；动作或物体当时没看清。",
        "用 look 命令取前面某一窗的一小段，写明为什么看。看完在 story.looks 写 id、found（看到什么）、changed（有没有改变判断）。",
        "依据来自前面的窗，就在依据里加 win。要改前面某条记录，写进 fixes：target_id、after、reason、look；原记录保留。改之前先问：只看到那一刻的观众，能不能知道？能，就是当时看错、听错、写错或漏写了，照改；不能（后来才揭开的身份、谜底），原文不动，写进这一窗的 new 或 changed。认人看当时有没有证据，不看露没露脸：能认就改，有线索就列候选，只是被人提到过不够；全靠后面才认出的，连候选也不补。结束时间写晚了，after 里写 end_ms，用回看那一窗的局部毫秒，只能往前收；开头和镜头的起止不能改。"])


SERIES = [
    "这部片子之前已经看过相关的片子（同一部剧的前几集、上下部的上部、同一批录像都算），previously 是每部看完时写的小结，roster 里 last_seen 为 w0000 的是前面片子里的人。先读它们，再看这一窗。",
    "前面片子的人再次出现，和这部片子的人一样写 same_as、why、face_ref，不要当新人登记；新知道的事写进 notes、relations 或 changed。",
    "想不起前面某件事，先用 recall 查是哪一部哪一窗（人物档案、这部片子前面的窗也一起查），再用 look --ep 回看画面。依据来自前面的片子，win 写成“片子编号/窗号”，如 S01E01/w0012，ms 写那一窗的局部毫秒。",
    "前面的片子已经封存，不能用 fixes 改；发现当时理解错了，写进 story.changed 或 wrong_names。",
    "so_far 写到现在为止的整体理解，重点写和当前剧情有关的；不用复述 previously。"]


LESS = ["roster 只详细写眼下用得上的人，life 是你或前面收尾时写的小传。others 是其余见过的人，只有称呼，和出现过的片子编号或最近一次出现的窗。觉得眼熟，照通用规则“先看卡，要用才往下查”找；是他，照常写 same_as。用不上就不用查。"]


def active(book, story, lives, since, recheck=(), extra=()) -> set[str]:
    """任务卡上要印详细的人：上次写小传之后出过场的、有小传的、当前疑问牵涉到的、等着核对的。since 是上次写到哪一窗；途中没写过，这部片子出过场的都算。"""
    from . import series  # 避免循环引用
    go = lambda x: book["alias"].get(x, x)
    out = {p["id"] for p in book["people"] if any(m.split("-")[0] > since for m in p["ext"]["members"])} | set(lives)
    out |= {go(r["node"]) for r in recheck} | {go(r["same_as"]) for r in recheck} | set(map(go, extra))
    for t in story["open"]:
        text = f"{t.get('what')} {t.get('why')}"
        out |= {go(x) for x in t.get("who") or ()} | {go(m[1]) for m in NODE.finditer(text)}
        if t["win_id"] == series.WIN:  # 前面的片子带来的疑问是写好的原文，人物没有编号，按称呼找
            out |= {i for i, n in book["labels"].items() if n in text}
    return out


IDLE, HEAVY = 10, 6000  # 几窗没出场算久没露面；这些人合计印了多少字才提醒


def idle(shown, wid, book, story, recheck=(), extra=()) -> str | None:
    """久没出场、疑问也没牵涉、又没有小传的人，在卡上占得多了，提醒可以写小传。对话压缩后要整张重读，长片尤其吃亏。只提醒，不拦也不代写。"""
    asked = active(book, story, (), "~", recheck, extra)
    old = [r for r in shown["roster"] if not r.get("life") and r["tag"] not in asked and int(wid[1:]) - int(r["last_seen"][1:]) >= IDLE]
    size = sum(len(canonical(r).decode()) for r in old)
    if size < HEAVY:
        return None
    return (f"卡上有 {len(old)} 人 {IDLE} 窗以上没出场，也没有疑问牵涉到，合计印了约 {size} 字，对话压缩后每次都要重读。可以用 lives 给后面还用得上的人写几句小传，"
            "其余的以后只印称呼，档案都在、随时能查。只是提醒，写不写由你定")


def _held(keys, carry) -> str:
    """没印在卡上的旧要紧事：哪一部几条、提到哪些人、用什么命令查。只看称呼有没有出现在原文里。"""
    mark = ep_mark((carry or {}).get("wins", ()))
    eps, who = Counter((mark.match(k["fact"]) or [0, "更早"])[1] for k in keys), Counter()
    names = sorted({p["name"] for p in (carry or {}).get("people", ()) if p.get("name")}, key=len, reverse=True)
    for k in keys:
        text = k["fact"]
        for n in names:  # 长的先找，免得“老 Hank”又算成“Hank”
            if n in text:
                who[n] += 1
                text = text.replace(n, "\n")
    return (f"前面的片子还有 {len(keys)} 条要紧事没印在这里：" + "、".join(f"{e} {n} 条" for e, n in eps.items()) + ("。提到的人：" + "、".join(f"{x} {n}" for x, n in who.most_common()) if who else "")
            + '。眼前的事像是和以前有关，或很久没出场的人又出现时，查一下：python3 -m core.cli recall --run "$RUN" --keys 称呼或字词；不写词就全列，加 --ep 只看一部')


SAME, APART = re.compile("同一个?人"), re.compile("(不|并非|未必)(是|像|算)?同一个?人")


def other_side(book, lives=None) -> dict[str, list[str]]:
    """有人的备注或小传里写了“和谁多半是同一人”“多半就是谁”，对方那边没写的：{对方编号: [原话]}。只搬原话，不下判断。"""
    lab, out, hits = book["labels"], {}, []
    names = sorted(((n, p["id"]) for p in book["people"] for n in {lab[p["id"]], *(p.get("former") or ())} if n), key=lambda x: -len(x[0]))
    for p in book["people"]:
        said = [str(x.get("text") or "") for x in p.get("notes") or ()] + re.split(r"[。；;\n]", str(((lives or {}).get(p["id"]) or {}).get("text") or ""))
        for t in dict.fromkeys(said):
            if APART.search(t):
                continue
            who, left = {book["alias"].get(m[1], m[1]) for m in NODE.finditer(t)}, then(t, lambda x: lab.get(book["alias"].get(x, x), x))
            text, same = left, bool(SAME.search(t))
            who = who if same else set()
            for n, i in names:  # 长的先找，免得“老 Hank”又算成“Hank”
                if n in left:
                    if same or re.search(r"多半就?是\s?" + re.escape(n), text):
                        who.add(i)
                    left = left.replace(n, "\n")
            hits += [(p["id"], i, text) for i in who if i != p["id"] and i in lab]
    wrote = {(a, b) for a, b, _ in hits}
    for a, b, text in hits:
        if (b, a) not in wrote:
            out.setdefault(b, []).append(f"{lab[a]} 那边写着：{text}")
    return out


def brief(book: dict, story: dict, faces=None, recheck=(), carry=None, full=False, first=True, extra=(), own=()) -> dict:
    """调用卡上的人物册和情节。眼下用得上的人印详细，其余只印称呼和在哪出现过，档案都在，用 who 查；最近出现的人排在前面。印出来的都是原文，不截短。
    一份小传都没有，或 full 打开时，全部印详细。own 是看片途中写的小传。前面片子的要紧事只在第一窗印全，之后只留入口。"""
    from . import series
    lab = book["labels"]
    say = lambda o: then(o, lambda x: lab.get(book["alias"].get(x, x), x))
    last = lambda p: max(p["ext"]["members"], key=lambda m: (int(m.split("-")[0][1:])))
    rows = sorted(book["people"], key=lambda p: (-int(last(p).split("-")[0][1:]), -len(p["ext"]["members"]), p["id"].split("-")[0], int(p["id"].rsplit("-p", 1)[1])))
    recent = lambda s: str(s or "").split("\n")[-1].split("：", 1)[-1]
    past = series.members(carry, book)
    lives = series.lives_now(carry, book, own)
    short, since = not full and bool(lives or own), own[-1]["after"] if own else series.WIN
    on = active(book, story, lives, since, recheck, extra) if short else {p["id"] for p in book["people"]}
    out, others, back = [], [], other_side(book, lives)
    for p in rows:
        old = past.get(p["id"], [])
        if p["id"] not in on:
            here = [last(p).split("-")[0]] if not last(p).startswith(series.WIN) else []
            others.append(f"{say(lab[p['id']])}（{'、'.join([*series.episodes(old), *here])}）")
            continue
        (life, at), notes, ties, more = lives.get(p["id"], dict(text=None, at=None)).values(), p.get("notes") or (), p.get("relations") or (), {}
        if short and life:  # 有小传的，写小传之前的备注、前面片子的关系留在档案里
            had = {(book["alias"].get(f"{series.WIN}-{r['to']}", r["to"]), r["is"]) for x in old for r in x.get("relations") or ()}
            now = [x for x in notes if x["win_id"] > at], [r for r in ties if (book["alias"].get(r["to"], r["to"]), r["is"]) not in had]
            if n := len(notes) - len(now[0]) + len(ties) - len(now[1]):
                more = dict(more=f"写小传之前还有 {n} 条备注和关系，用 who 查")
            notes, ties = now
        q = dict(name=lab[p["id"]], level=p.get("level"), type=p["type"], tag=p["id"], age_group=p.get("age_group"), life=life,
                 relations=[f"{lab.get(r['to'], r['to'])}的{r['is']}" for r in ties], last_seen=last(p).split("-")[0],
                 faces=gallery.shown((faces or {}).get(p["id"], ())), sure=p.get("sure"), appearance=recent(p.get("appearance")), voice=recent(p.get("voice")), former=p.get("former"), notes=[x["text"] for x in notes], maybe_same=back.get(p["id"]), names_heard=p.get("names_heard"),
                 maybe=[f"{m['name']}：{m['what']}" for m in p.get("maybe") or ()], other_ages=[lab.get(x, x) for x in p.get("other_ages") or ()],
                 confidence=p["confidence"] if p["confidence"] != "high" else None, **more)
        out.append({k: say(v) for k, v in q.items() if v})
    ages = list(dict.fromkeys(p["age_group"] for p in book["people"] if p.get("age_group")))
    keys, held = story["keys"], []
    if short:  # 第一窗印这部片子之前最近的一部，更早的只留条数；之后都只留条数。内容都在，用 recall 查
        near = f"（{(carry or {}).get('after')}）"
        old = lambda k: k["win_id"] == series.WIN and not (first and k["fact"].startswith(near))
        keys, held = [k for k in keys if not old(k)], [k for k in keys if old(k)]
    return dict(roster=out, **(dict(others=others) if others else {}), **(dict(age_groups=ages) if ages else {}),
                **(dict(recheck=[dict(who=r["node"], was=lab.get(book["alias"].get(r["node"], r["node"])), win_id=r["win_id"], removed=r["removed"]) for r in recheck]) if recheck else {}),
                story=dict(so_far=say(story["so_far"]) or "还没有看过任何一段", keys=[f"{k['win_id']} {say(k['fact'])}" for k in keys], **(dict(keys_before=_held(held, carry)) if held else {}),
                           open=[dict(id=t["id"], kind=t["kind"], what=say(t["what"]), why=say(t["why"]), since=t["win_id"]) for t in story["open"]]),
                **(dict(previously=carry["previously"]) if carry else {}), how=HOW | (dict(series=SERIES) if carry else {}) | (dict(less=LESS) if short else {}))


def snapshot(wid, book, shown, story, seen_windows, looks, faces=None, recheck=()) -> dict:
    """发卡时留底：交卷按这一版核对。人物册里的人都能认领，不论卡上印得详不详细。stamp 是这版内容的指纹：发卡后人物册或情节又变了，程序靠它认出旧卡，不印给模型。"""
    tags = [r["tag"] for r in shown["roster"]]
    by = {p["id"]: p for p in book["people"]}
    tags += [i for i in by if i not in tags]
    h = sha(canonical([wid, shown["roster"], shown["story"], shown.get("recheck", []), *([shown["others"]] if "others" in shown else [])]))
    return dict(win_id=wid, stamp=h[:16], roster=tags, names={book["labels"][i]: i for i in tags},
                ages={i: by[i]["age_group"] for i in tags if by[i].get("age_group")}, info={i: dict(name=by[i].get("name"), level=by[i].get("level"), type=by[i].get("type")) for i in tags},
                threads={t["id"]: t["kind"] for t in story["open"]}, seen_windows=seen_windows, looks=looks,
                faces={i: [{k: f[k] for k in ("id", "status", "look", "ms", "win_id")} for f in faces[i]] for i in tags if i in (faces or {})}, recheck=list(recheck))


def require_name(book, x) -> str:
    """命令行里可以写称呼，也可以写编号。"""
    got = {v: k for k, v in book.get("labels", {}).items()}.get(x, x)
    if got not in book["alias"]:
        raise HarnessError(f"人物册里没有 {x}", "UNKNOWN_PERSON")
    return got


assert set(STORY) >= {"so_far", "new", "open", "close", "changed", "looks", "no_change"}

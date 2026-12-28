"""顺着入口查：任务卡 → 人物档案（who）→ 露脸清单（facespots）→ 底稿和原片（recall、look）。

任务卡只给眼下用得上的；这里按需取。每一层只告诉下一层怎么找，不把下一层的内容搬上来。
只读已收下的窗口和前面的片子，所以查不到还没看的内容。只查文字，不下判断。
"""
import re
from pathlib import Path

from . import final, gallery, schema, series, understanding as un
from .common import HarnessError, load_json, read_jsonl

AHEAD = re.compile("会|能不能|能否|接下来")  # 问的是后面会怎样，往回翻没有用
TRACKS = ("shot", "speech", "visual", "sound")
FIELDS = dict(name="称呼", former="旧称呼", life="小传", appearance="外貌", voice="声音", relations="关系", notes="备注", maybe="猜测", names_heard="听到的名字")


class Files:
    """一个人的档案要用到的几份文件。只读，不开账本，不改任何东西。"""

    def __init__(self, run):
        self.run, self.carry = Path(run), series.load(run) or {}
        if not (self.run / "cast.json").exists():
            raise HarnessError("还没有人物册；先出第一窗的调用卡", "CARD_MISSING")
        self.book, g = load_json(self.run / "cast.json"), load_json(self.run / "face_book.json")
        self.faces = g["people"]
        fixed = final.Final(run) if final.sealed(run) else None
        if fixed:  # 封存以后又改过人物的，查到的是改正后的
            old, self.book = self.book, fixed.book_now()
            self.faces = {self.book["labels"].get(i, n): g["people"][n] for i, n in old["labels"].items() if n in g["people"]}
        self.past = series.members(self.carry, self.book)
        self.lives = series.lives_now(self.carry, self.book, series.own_lives(run))
        if fixed:
            self.lives |= {i.split("#")[0]: dict(self.lives.get(i.split("#")[0], {}), text=x["life"]) for i, x in fixed.items.items() if i.endswith("#小传") and i in fixed.past}

    def row(self, p) -> dict:
        """一个人的全部文字，备注和关系都带出处。"""
        name, old = self.book["labels"][p["id"]], self.past.get(p["id"], [])
        last = lambda k: str(p.get(k) or "").split("\n")[-1].split("：", 1)[-1]
        here = any(not m.startswith(series.WIN) for m in p["ext"]["members"])
        return dict(name=name, id=p["id"], level=p.get("level"), type=p["type"], age_group=p.get("age_group"), eps=series.episodes(old), here=here,
                    life=self.lives.get(p["id"], {}).get("text"), former=p.get("former") or [], appearance=last("appearance"), voice=last("voice"),
                    relations=[f"{self.book['labels'].get(self.book['alias'].get(r['to'], r['to']), r['to'])}的{r['is']}" for r in p.get("relations") or ()],
                    notes=[dict(at=x.get("win") or x.get("win_id"), text=x["text"]) for x in p.get("notes") or ()], names_heard=p.get("names_heard"),
                    maybe=[f"{m['name']}：{m['what']}" for m in p.get("maybe") or ()], other_ages=[self.book["labels"].get(x, x) for x in p.get("other_ages") or ()],
                    faces=gallery.shown(self.faces.get(name, ())))

    def rows(self) -> list[dict]:
        return [self.row(p) for p in self.book["people"]]


def key(word) -> str:
    k = un.bare(word)
    if not k or len(k) < 2 and k.isascii():
        raise HarnessError("至少给一个汉字或两个字母", "BAD_ARGUMENT")
    return k


def _hits(r, ks) -> list[str]:
    """这几个词里有没有哪个在档案里，在哪几栏。"""
    text = lambda v: " ".join(x["text"] if isinstance(x, dict) else str(x) for x in v) if isinstance(v, list) else str(v or "")
    return [n for f, n in FIELDS.items() if any(k in un.bare(text(r[f])) for k in ks)]


def _line(r, where) -> str:
    return f"{r['name']}（{'、'.join([*r['eps'], *(['这部'] if r['here'] else [])])}）{r['appearance']}" + (f"｜在{'、'.join(where)}里" if where else "")


def who(run, word, ep=None) -> dict:
    """打开一个人的档案。称呼写不准时，列出像的几位。ep 只取那一部的备注。"""
    f, k = Files(run), key(word)
    rows = f.rows()
    got = [r for r in rows if word in (r["name"], r["id"])] or [r for r in rows if k in map(un.bare, (r["name"], *r["former"]))]
    if len(got) != 1:
        near = got or [r for r in rows if _hits(r, [k])]
        if len(near) != 1:
            people = [f"{r['id']}｜{_line(r, _hits(r, [k]))}" for r in near]
            return dict(people=people, then="用行首编号再查 who，就能打开对应档案；答卷里仍用卡上的称呼" if near else "档案里没有。可能当时只写在画面描述里：换个场景、动作或外貌的词，用 recall 找")
        got = near
    r = got[0]
    r["maybe_same"] = un.other_side(f.book, f.lives).get(r["id"])
    # w0000 是接续时的临时编号。旧档的稳定编号才指向原集和登记窗。
    r["source_ids"] = [p["sid"] for p in f.past.get(r["id"], ()) if p.get("sid")]
    if ep:
        r["notes"] = [x for x in r["notes"] if str(x["at"]).startswith(ep)]
    then = [f"看典型脸：castsheet --who {r['name']}", f"还不够比，列他每一处露脸：facespots --who {r['name']}（只看某一部加 --ep）", "看当时的台词和画面：recall 词，或 look 回看"]
    return {a: b for a, b in r.items() if b not in (None, [], "", False)} | dict(then=then)


def _last(d, names, before=None):
    """names 这几个称呼最近一次出现在哪条记录里。before 只看这一窗之前的。"""
    got = None
    for t in TRACKS:
        f = d / "tracks" / f"{t}.jsonl"
        for x in read_jsonl(f) if f.exists() else ():
            now = {*(x.get("names") or {}).values(), *(x.get("names_now") or {}).values()}
            if now & names and (before is None or x["win_id"] < before) and (got is None or x["end_ms"] > got["end_ms"]):
                got = x
    return got


def behind(run, wid, asked) -> list[dict]:
    """新列的疑问提到的人，要是前面有几段没记到他，就说出上次记到哪、中间隔着哪几段：可能是当时漏记了。只列位置，对不对得上由模型看。"""
    asked = [q for q in asked if not AHEAD.search(q.get("what") or "")]
    if not asked:
        return []
    f, out = Files(run), []
    ids = {n: i for i, n in f.book["labels"].items()}
    for q in asked:
        for i in dict.fromkeys(f.book["alias"].get(w, ids.get(w, w)) for w in q.get("who") or ()):
            p = next((p for p in f.book["people"] if p["id"] == i), None)
            if not p:
                continue
            names, gap = {f.book["labels"][i], *(p.get("former") or ()), *(n for x in f.past.get(i, ()) for n in (x.get("name"), *(x.get("former") or ())) if n)}, []
            here = sorted(x.stem for x in (f.run / "receipts").glob("w*.json") if x.stem < wid)
            for e in [None, *reversed(f.carry.get("wins", {}))]:
                try:
                    d = series.prev(e)["run"] if e else f.run
                except HarnessError:
                    break  # 那一部的底稿不在，再往前说不准
                org = f.carry["wins"][e] if e else {w: [(r := load_json(f.run / "receipts" / f"{w}.json"))["origin_ms"], r["local_dur_ms"]] for w in here}
                x = _last(d, names, None if e else wid)
                rest = [w for w in sorted(org) if not x or w > x["win_id"]]
                if rest:
                    gap.insert(0, (f"{e} " if e else "") + (rest[0] if len(rest) == 1 else f"{rest[0]}–{rest[-1]}"))
                if not x:
                    continue
                if gap:
                    at, dur = org[x["win_id"]]
                    a, b = (round(min(max(x[c] - at, 0), dur)) for c in ("start_ms", "end_ms"))
                    out.append(dict(question=q["what"], who=f.book["labels"][i], last=f"{e or '这部'} {x['win_id']} {a}–{b}：{(x.get('text') or x.get('observation') or '')[:60]}", not_recorded=gap,
                                    look="look " + (f"--ep {e} " if e else "") + f"--win {x['win_id']} --range {a} {round(dur)}"))
                break
    return out


def recall(run, words, ep=None) -> dict:
    """查字词。一对引号里用空格隔开的几个词，先当一整句找（英文短句、带空格的称呼）；一处都没有，再拆开，有一个对上就算。"""
    ks, cut = [], []
    for w in [words] if isinstance(words, str) else words:
        if len(w.split()) > 1 and not ((r := _recall(run, [w], ep))["people"] or r["total"]):
            cut.append(w)
            ks += w.split()
        else:
            ks.append(w)
    return _recall(run, ks, ep) | (dict(split="“" + "”“".join(cut) + "”连在一起没有，拆成几个词分别找的") if cut else {})


def _told(f, has) -> list[str]:
    """总述、疑问和它的答案、更正、各段的事实里提到的；撤掉的条目按旧说法也查得到。各段“当时的理解”排在最后，可能已经过时。"""
    rows = [f"{sec}：{x}" for sec, x in f.told()] + [x for _, x in f.cast_lines() if "#" in x.split("｜")[0]] + [x for v in f.then().values() for x in v]
    late = [x for x in rows if "#当时的理解｜" in x]
    cut = lambda x: x if len(x) < 400 or "【" in x else x[:x.index("｜") + 1] + "".join(y for y in final.sentences(x[x.index("｜") + 1:]) if has(y))
    hit = [x for x in rows if x not in late and has(x.split("｜", 1)[-1])]
    old, now = [x for x in late if has(x.split("｜", 1)[-1])], "\n".join(str(v) for k in final.TEXTS if k != "recap" for v in (f.get(k) or {}).values())
    if old:  # 当时写的话后来可能改掉了：逐句说明还算不算数
        old = [cut(x) + ("" if all(s in now for s in final.sentences(x.split("｜", 1)[-1].split("｜沿用：")[0]) if has(s)) else "（这是当时写的，现在的总述里没有这句话，以现在的总述为准）") for x in old]
    return [cut(x) for x in hit] + old + [f"{i}｜已撤掉，不要当作片中内容｜{f._gone(n)}" for i, n in f.gone.items() if n["op"] == "retract" and "track" in n["removed"] and has(f.words(n["removed"]))]


def _recall(run, words, ep=None) -> dict:
    """在人物档案、这部片子已收下的窗和前面的片子里找词；给几个词，有一个对上就算。先列人，再列记录的出处；命中的人改过称呼，当时的旧称呼也一起找。"""
    f, ks = Files(run), [key(w) for w in ([words] if isinstance(words, str) else words)]
    has = lambda x: any(k in un.bare(x) for k in ks)
    people = [(r, h) for r in f.rows() if (h := _hits(r, ks))]
    also = {un.bare(n) for r, _ in people if set(ks) & set(map(un.bare, r["former"])) or has(r["name"]) for n in (r["name"], *r["former"])}
    out, missing, told, current = [], [], [], []
    done = final.sealed(f.run)  # 封存后查的是改正后的说法；正在看的片子照旧，不受后来的核查影响
    for e in [*f.carry.get("wins", {}), None]:
        if ep and e != ep:
            continue
        try:
            d = series.prev(e)["run"] if e else f.run
        except HarnessError:
            missing.append(e)
            continue
        org = f.carry["wins"][e] if e else {x.stem: [(r := load_json(x))["origin_ms"], r["local_dur_ms"]] for x in (d / "receipts").glob("w*.json")}
        now = final.Final(d) if done else None
        if now:
            got = _told(now, has)
            told += [(f"{e} " if e else "") + x for x in got]
            if any("【改过" in x or "以现在的总述为准" in x or "已撤掉" in x for x in got if "总述" in x[:40] or "#当时的理解｜" in x):  # 找到的是旧说法，把现在的总述一起给出来
                k = "summary" if now.summary.get("summary") else "so_far"
                current.append((f"{e} " if e else "") + f"现在的总述，以这份为准：{final.flat((now.get(k) or {}).get(k))}")
        for t in TRACKS:
            for x in now.track(t) if now else read_jsonl(d / "tracks" / f"{t}.jsonl") if (d / "tracks" / f"{t}.jsonl").exists() else ():
                text = " ".join(str(x[c]) for c in ("text", "observation", "scene", "lyrics") if x.get(c))
                names = {**(x.get("names") or {}), **{f"now {i}": n for i, n in (x.get("names_now") or {}).items()}} | ({f"at last {i}": now.name(i) for i in (x.get("names") or {})} if now else {})
                part = schema.role(x)
                if has(now.words(x) if now else text) or part and has(part) or any(has(n) or un.bare(n) in also for n in names.values()):
                    at, dur = org[x["win_id"]]
                    a, b = (round(min(max(x[c] - at, 0), dur)) for c in ("start_ms", "end_ms"))  # 接缝处的记录会伸出这一窗，截到窗内才能直接拿去 look
                    if now:
                        out.append((e or "这部", f"{e or '这部'} {x['win_id']} {a}–{b} {now.line(x)}"))
                        continue
                    say = (x.get("names") or {}).get(x.get("speaker_id")) or part and f"[{part}]"
                    out.append((e or "这部", f"{e or '这部'} {x['win_id']} {a}–{b} {t} " + (f"{say}：" if say else "") + text[:80] + ("…" if len(text) > 80 else "") + "".join(f"（{c['win']} 已更正：{c['now']}）" for c in (x.get("ext") or {}).get("corrected", ()))))
    n = {}
    for e, _ in out:
        n[e] = n.get(e, 0) + 1
    many, out = len(out) > 40, [x for _, x in out]
    return dict(**(dict(checked=final.checked(f.run)) if done else {}), people=[_line(r, h) for r, h in people], **(dict(summary_now=current) if current else {}), **(dict(story=told[:20]) if told else {}), **(dict(story_more=f"总述和疑问这类还有 {len(told) - 20} 处没列，换更具体的词，或直接搜最终稿全文") if len(told) > 20 else {}), total=len(out), by_ep=n, rows=out if not many else [*out[:15], *out[-25:]],
                **(dict(note="多于 40 条时只列最早 15 条和最近 25 条；加 --ep 只看一部") if many else {}), **(dict(tip="一处都没有，多半是当时换了说法。一次多给几个词再找：做了什么、长什么样、拿着什么、在哪；人就用 who 按外貌查") if not people and not out and not told else {}),
                **(dict(missing=f"{missing} 的材料不在，没查到那里") if missing else {}),
                then="rows 依次是片子、窗、那一窗的局部毫秒、轨道、内容。打开某人的档案：who 称呼。看当时的画面：look --ep 片子编号 --win 窗号，这部片子的不写 --ep")

"""核对最终稿有没有丢东西：直接打开底稿里的每个文件，一栏一栏往下列，再到最终稿的文字里找。

不用写稿那一边（final.Final）读出来的内容。两边共用一套读取，写稿时忘了读的，核对时也想不起来：
前几部带来的人物小传、写了 false 的“不要紧”、“没有新情况”，都是这样漏过去的。这里和写稿那边只共用栏目的中文名。
没见过的栏目按缺了算：以后底稿多出一栏，要么写进最终稿，要么在 LEAVE 里写明为什么不写。
"""
import json
import re
from collections import Counter
from pathlib import Path

from .common import HarnessError
from .output import layout
from .final import CODED, KIND, LABEL, LATE, LOG, OWN, SAY, TEXTS, TIMES, WHO, clock, flat, sentences

TRACK_FILES = tuple(f"tracks/{t}.jsonl" for t in KIND)
MAIN = {"text", "observation", "fact", "so_far", "life", "what_asked"}  # 正文不写栏目名
# 有意不写进最终稿的栏目和理由
LEAVE = {
    "track": "写成中文的类别", "schema": "程序的版本号", "names": "称呼写在各栏里，另外核", "names_now": "写在后来揭晓里，另外核",
    "score": "比脸的打分", "at": "什么时候写的", "people": "和 a、b 重复", "prev": "接着哪一次理解，程序对账用", "sha": "同上", "span_ms": "写在段的标题里", "cast": "那一刻的全部称呼，各行已经按那一刻写",
    "looks": "回看记录，留在底稿里", "faces": "比脸记录，留在底稿里", "fixes": "从回执里核", "marked": "从回执里核", "said": "换称呼时当时的叫法，写在称呼那一行", "type": "写成中文的类别",
}
NOT_IN = {"attempts", "cards", "parts", "receipts", "sheets.jsonl", "cast_faces.json", "coverage.jsonl", "face_book.json", "entities.json", "workplan.json", "timeline_map.json", "merge_log.jsonl", "face_looks.jsonl", "meta.json",
          "cast_evidence.json", "config.yaml", "rejections.jsonl", "looks.jsonl", "asks_before.json", "asks_after.json", "voice_guess.json", "cast_decisions.jsonl", "understanding_later.jsonl", "cut_anchors.json", "timeline.json",
          "received.jsonl", "actual-cloud.json"}  # 过程记录，留在底稿里。actual-cloud 是早期云端底稿记的实际配置：用了什么模型、哪一版程序，没有片子内容。received 是送了哪几张图、看到哪几张：没看到的交卷时就退回，没听到的写在回执的 no_audio 和 gaps 里，最终稿有
READ = {*("tracks", "story.json", "summary.json", "cast.json", "understanding.jsonl", "echoes.json", "lives.jsonl", "carry.json", "revisions.jsonl")}
NODE = re.compile(r"\{(p\d+|w\d+-p\d+)(?:\|([^{}\n]*))?\}")


def _load(f):
    if not f.exists():
        return [] if f.suffix == ".jsonl" else {}
    t = f.read_text(encoding="utf-8")
    return [json.loads(x) for x in t.split("\n") if x.strip()] if f.suffix == ".jsonl" else json.loads(t)


def _blank(v):
    return v is None or v == "" or v == [] or v == {}


class Check:
    def __init__(self, run, text, rows=None):
        self.run, self.text, self.out = Path(run), text, []
        self.lines = {}
        for x in text.split("\n"):
            if x.startswith("- "):
                self.lines.setdefault(x[2:].split("｜", 1)[0], []).append(x[2:])
        self.cast = _load(self.run / "cast.json")
        self.alias, self.label = self.cast.get("alias") or {}, dict(self.cast.get("labels") or {})
        rows = [*_load(self.run / "revisions.jsonl"), *_load(self.run.parent / layout(self.run).corrections)] if rows is None else rows
        off = {x["id"] for x in rows if x.get("adopt") is False}
        for x in reversed(rows):  # 撤回也能再被撤回，从后往前看
            if x["id"] not in off and x.get("op") == "retract" and OWN.fullmatch(str(x.get("target_id"))):
                off |= {x["target_id"], x["id"]}
        self.skipped = {k for k, v in self.lines.items() if OWN.fullmatch(k)}  # 没套上的，单独列在开头
        self.log = [x for x in rows if x["id"] not in off and x["id"] not in self.skipped]
        self.logged = [x for x in rows if x["id"] in self.skipped and x["id"] not in off]

    def renamed(self, i, n):
        """中途的叫法改过的，换成改后的。"""
        for x in self.log:
            if x["op"] == "edit" and x.get("target_id") == i and "called" in (x.get("after") or {}) and x["before"]["called"] == n:
                n = x["after"]["called"]
        return n

    def ever(self) -> dict:
        """每人登记过的全部叫法，认错又撤掉的不算。"""
        out = {i: {n} for i, n in self.label.items()}
        rows = [(f.stem, p) for f in sorted((self.run / "receipts").glob("w*.json")) for p in (_load(f).get("people") or ()) if isinstance(p, dict)]
        rows += [("w0000", p) for p in _load(self.run / "carry.json").get("people") or ()]
        for w, p in rows:
            i = self.alias.get(f"{w}-{p['id']}")
            out.setdefault(i, set()).update(n for n in (p.get("before"), p.get("name")) if n and n not in (self.cast.get("wrong") or {}).get(i, ()))
        return {i: {self.renamed(i, n) for n in v} for i, v in out.items()}

    def bad(self, what):
        self.out.append(what)

    # ---- 一个值该写成什么样

    def plain(self, v):
        return NODE.sub(lambda m: m[2] or self.label.get(self.alias.get(m[1], m[1]), m[1]), v)

    def leaf(self, k, v) -> str:
        if isinstance(v, bool):
            return "是" if v else "否"
        if k in TIMES and isinstance(v, (int, float)):
            return clock(v)
        if isinstance(v, str):
            return SAY.get(v, v) if k in CODED else flat(self.plain(v))
        return str(v)

    def people(self, v, names) -> list[str]:
        """这一栏里的人，按这条记录自己写的称呼。称呼前后可能带编号。"""
        return [SAY.get(x) if x in ("unknown", "multi", "none") else names.get(x) or self.label.get(self.alias.get(x, x), x) for x in (v if isinstance(v, list) else [v])]

    def leaves(self, x, k=None, names=()):
        names = dict(names)
        if isinstance(x, dict):
            names |= x.get("names") or {}
            for a, b in x.items():
                if a not in ("names", "names_now", "schema") and not _blank(b):
                    yield a, None
                    yield from self.leaves(b, a, names)
        elif isinstance(x, list):
            for b in x:
                yield from self.leaves(b, k, names)
        elif not _blank(x):
            yield k, self.people(x, names)[0] if k in (*WHO, "to", "other_ages") else self.leaf(k, x)

    # ---- 一条里的每一栏，在这几行里各有一格

    def item(self, what, x, lines, skip=(), bare=(), names=(), changed=()):
        """x 的每一栏在 lines 的正文里都要有一格“名称：内容”；bare 是不写名称的几栏。changed 是后来改过的栏，原来的值写在改动说明里。"""
        if not lines:
            return self.bad(f"{what} 整条不见了")
        body = [y.split("｜【", 1)[0] + "｜" for y in lines]
        note = "\n".join("｜【" + y.split("｜【", 1)[1] for y in lines if "｜【" in y)
        for k, v in x.items():
            if k in skip or k in LEAVE or _blank(v) or k == "win_id" and all(y.startswith(f"{v}#") for y in lines):
                continue
            tag = LABEL.get(k, k)
            if k in changed:
                want = [b for a, b in self.leaves(v, k, names) if b]
                if not all(w in note for w in want):
                    self.bad(f"{what} 改之前的{tag}：{'、'.join(want)[:80]}")
                continue
            if k in bare:
                ok = any(f"｜{self.leaf(k, v)}｜" in y for y in body)
            elif isinstance(v, (dict, list)):
                want = Counter(b if b else LABEL.get(a, a) + "：" for a, b in self.leaves(v, k, names))
                ok = any((c := y.split(f"｜{tag}：", 1)[-1] if f"｜{tag}：" in y else "") and all(c.count(w) >= n for w, n in want.items()) for y in body) and self.near(tag, want, body)
            else:
                got = self.people(v, dict(names))[0] if k in (*WHO, "to") else self.leaf(k, v)
                ok = any(f"｜{tag}：{got}｜" in y or k in (*WHO, "to") and f"｜{tag}：{got}[" in y for y in body)
            if not ok:
                self.bad(f"{what} 的{tag}：{str(v)[:80]}")

    def near(self, tag, want, body) -> bool:
        """这一栏自己的那一格里就要写全，不能拿后面几格里同样的字顶数。原文里自己带“｜”的，格子分不准，只看整行。"""
        if any("｜" in w for w in want):
            return True
        return any(c.startswith(tag + "：") and all(c.count(w) >= n for w, n in want.items()) for y in body for c in y.split("｜"))

    def some(self, what, x, lines, **kw):
        """没有编号的内容：总要有一行把各栏写全。"""
        was, best = self.out, None
        for y in lines:
            self.out = []
            self.item(what, x, [y], **kw)
            if best is None or len(self.out) < len(best):
                best = self.out
            if not best:
                break
        self.out = was
        if best is None or best:
            self.bad(f"{what} 没写全：{str(x)[:80]}")

    # ---- 各个文件

    def tracks(self):
        raw = [e for f in TRACK_FILES for e in _load(self.run / f)]
        home = {m: e["id"] for e in raw for m in e.get("merged_ids") or ()}
        gone, touched, after, named = {}, {}, {}, {}
        for x in self.log:
            i = home.get(x.get("target_id"), x.get("target_id"))
            if x["op"] in ("merge", "retract"):
                gone[i] = x
            to = home.get(x.get("into"), x.get("into")) if x["op"] == "merge" else i
            if x["op"] == "merge":
                home |= {m: to for m in (i, *(k for k, v in home.items() if v == i))}
            if x["op"] in ("edit", "merge") or x.get("after") and x["op"] == "later":  # later 带着 after 的，是把提前写进正文的退回去
                touched.setdefault(to, set()).update(x.get("after") or {})
                after.setdefault(to, {}).update(x.get("after") or {})
            if x["op"] == "edit" and i in self.label and "name" in (x.get("after") or {}):
                named.setdefault(i, []).append((x["before"].get("name"), x["after"]["name"]))
        self.gone, self.touched, self.after, self.home = gone, touched, after, home
        for e in raw:  # 中途的叫法改过的，并进来的各段也跟着换
            for x in (e, *((e.get("ext") or {}).get("parts") or ())):
                if x.get("names"):
                    x["names"] = {p: self.renamed(p, n) for p, n in x["names"].items()}
        usual = next((x for x in self.text.split("\n") if x.startswith("- 没写时间来源和误差的记录：")), "")
        ever = self.ever()
        old = "wrong" not in self.cast  # 早期的底稿把前面的称呼也换掉了，最终稿按登记的先后还原，和记录里写的不同
        for e in raw:
            i, t = e["id"], e["track"]
            names = dict(e.get("names") or {})
            for p, turns in named.items():
                for was, now in turns:
                    names |= {p: now} if names.get(p) == was else {}
            g = gone.get(i)
            lines = self.lines.get((g and g["op"] == "merge" and home.get(i)) or i, [])
            if g and g["op"] == "merge":  # 并走的：在并进去的那一行里抄了一份，只在那一段里找
                lines = [y[p + 3:].split("｜【改过 ", 1)[0].split("。凭什么：", 1)[0] for y in lines if (p := y.find(f"原条 {i}｜")) >= 0]
            elif g:
                lines = [y.replace("｜已撤掉，不要当作片中内容", "").split("｜【撤掉 ", 1)[0] for y in lines]
            if not lines:
                self.bad(f"{i} 整条不见了")
                continue
            line, cells, edit = "\n".join(lines), [c for y in lines for c in y.split("｜【", 1)[0].split("｜")], {k for k in touched.get(i, ()) if k == "ext" or e.get(k) != after[i].get(k)} if not g else set()  # 改了又和原来一样的，当没改
            main = next((k for k in ("text", "observation") if e.get(k)), None)
            skip = {"id", "win_id", "start_ms", "end_ms", "kind", "ext", "speaker_id", *([main] if t == "speech" else [])}
            head = f"{KIND[t]} " + "，".join(f"{LABEL[k]} {self.leaf(k, e[k])}" if k == "time_source" else f"误差 {e[k]} 毫秒" for k in ("time_source", "tol_ms") if k in e)
            for k in ("time_source", "tol_ms"):  # 和开头写的那一类的通常情形相同的，不逐条写
                part = next((p for p in usual.split("：", 1)[-1].rstrip("。").split("；") if p.startswith(KIND[t] + " ")), "")
                say = f"时间来源 {self.leaf(k, e.get(k))}，" if k == "time_source" else f"误差 {e.get(k)} 毫秒"
                skip |= {k} if say in part + "，" else set()
            if old:
                skip |= set(WHO)
            if not g and i in after or edit:
                self.item(i, {k: v for k, v in e.items() if k in edit and k not in ("ext", "start_ms", "end_ms", "kind", "speaker_id") and v != after[i].get(k)}, lines, changed=edit, names=names)
            self.item(i, {k: after[i][k] for k in edit if k not in ("ext", *WHO)}, lines, skip=skip, bare=("text", "observation"), names=names)  # 改后的写在正文里
            self.item(i, {k: v for k, v in e.items() if k not in edit}, lines, skip=skip, bare=("text", "observation"), names=names)
            self.item(i, {k: v for k, v in (e.get("ext") or {}).items() if k not in ((after.get(i) or {}).get("ext") or {} if not g else {})}, lines, skip=("corrected", *(["role"] if t == "speech" and e.get("speaker_id") == "unknown" else [])), names=names)
            for c in (e.get("ext") or {}).get("corrected") or ():
                if flat(c["now"])[:60] not in line and flat(self.plain(c["now"]))[:60] not in line:
                    self.bad(f"{i} 后来的更正")
            now = e | (after.get(i) or {} if not g else {})
            span = f"{clock(now['start_ms'])}–{clock(now['end_ms'])}"
            if span not in cells:
                self.bad(f"{i} 的起止时间")
            for k in edit & {"start_ms", "end_ms"}:
                if clock(e[k]) not in line:
                    self.bad(f"{i} 改之前的{LABEL[k]}")
            kind = lambda x: KIND[t] + (f" {SAY.get(x['kind'], x['kind'])}" if x.get("kind") else "")
            if kind(now) not in cells:
                self.bad(f"{i} 的类别")
            local = next((x["after"]["ext"]["speaker_as"] for x in reversed(self.log)
                          if x.get("target_id") == i and (x.get("after", {}).get("ext") or {}).get("speaker_as")), None) if t == "speech" and "ext" in edit else None
            if local and not any(y.split("｜", 3)[-1].startswith(flat(local) + "：") for y in lines):
                self.bad(f"{i} 的本句称呼")
            if t == "speech":
                role = (e.get("ext") or {}).get("role")
                who = f"[{role}]" if role and e.get("speaker_id") == "unknown" else self.people(e.get("speaker_id") or "unknown", names)[0]
                words = flat(self.plain(str(e.get(main) or "")))
                if not {"speaker_id", "text", "ext"} & edit:
                    said = [y.split("｜", 3)[3] for y in lines if y.count("｜") >= 3]
                    if not any(re.match((".*?" if old else re.escape(who) + r"(\[[\w-]+\])?") + "：" + re.escape(words) + "(｜|$)", y) for y in said):
                        self.bad(f"{i} 的说话人和原文")
                else:
                    for k, v in (("speaker_id", who.strip("[]")), ("text", words)):
                        if v not in line:
                            self.bad(f"{i} 改之前的{LABEL[k]}")
            for k in WHO if old else ():  # 早期的底稿：那一刻的叫法是还原出来的，登记过的哪个都算；现在的称呼也要找得到
                for p in e.get(k) if isinstance(e.get(k), list) else [e.get(k)] if e.get(k) else ():
                    if p in ("unknown", "multi", "none") or k in edit or (local and k == "speaker_id"):
                        continue
                    p = self.alias.get(p, p)
                    cell = [c for c in cells if c.startswith(LABEL[k] + "：")] if k != "speaker_id" else [y.split("｜", 3)[-1] for y in lines]
                    if not any(n in c for c in cell for n in ever.get(p, ())) or self.label.get(p, "") not in line:
                        self.bad(f"{i} 的{LABEL[k]}：{self.label.get(p, p)}")
            for p, n in names.items():
                if not old and n not in line:
                    self.bad(f"{i} 提到的 {n}")
            for n in [n for x in (e, *((e.get("ext") or {}).get("parts") or ())) for p, n in (x.get("names_now") or {}).items() if (x.get("names") or {}).get(p) != n]:
                if n not in line.partition("【")[2] and not any(n == a for v in named.values() for a, _ in v):
                    self.bad(f"{i} 后来的称呼 {n}")

    def revisions(self):
        for x in [*self.log, *self.logged]:
            i = x["id"]
            mine = [y for v in self.lines.values() for y in v if re.search(rf"【[^【]*?\b{i}\b|^{i}｜|^w\d+#揭晓 {i}｜", y)]
            if not mine:
                self.bad(f"修订 {i} 没写出来")
                continue
            line = "\n".join(mine)
            want = [flat(x.get("reason")).rstrip("。"), flat(x.get("producer") or "收尾时改的")] + ([flat(x["now"]).rstrip("。")] if x.get("now") else [])
            if x in self.logged:
                want = want[:1]
            else:
                want += [f"原来写“{x['before']['called']}”", *([clock(x["ext"]["known"]), flat(x["ext"]["by"])] if x["ext"].get("by") else [])] if "called" in (x.get("after") or {}) else []
                last = self.after.get(self.home.get(x.get("into") or x.get("target_id"), x.get("into") or x.get("target_id")), {})
                for part in (x.get("after") or {}, *((x.get("ext") or {}).get("split") or ())):
                    want += [flat(self.plain(v)) for k, v in part.items() if isinstance(v, str) and k not in CODED and k not in TEXTS and (part is not x.get("after") or x["op"] == "add" or last.get(k) == v)]
                for k in TEXTS:
                    want += [] if k not in (x.get("after") or {}) or last.get(k) != x["after"][k] else [flat(s) for s in sentences(x["after"][k]) if flat(s) not in "\n".join(self.lines.get(k, ()))]
                if x["op"] == "later":
                    want.append(clock(x["ext"]["known"]))
                    if x["ext"].get("uncertain") and any("推断" not in y for y in mine):
                        self.bad(f"修订 {i} 是推断，有一处没写明")
            for w in want:
                if w and w not in line:
                    self.bad(f"修订 {i} 的内容：{w[:60]}")

    def long(self, k, v, lines):
        """总述这类长文：每一句都要在。改过的，原来的句子写在改动说明里。"""
        for s in sentences(v):
            if flat(s) not in "\n".join(lines):
                self.bad(f"{LABEL.get(k, k)}里的一句：{flat(s)[:60]}")

    def story(self):
        s, m = _load(self.run / "story.json"), _load(self.run / "summary.json")
        steps = _load(self.run / "understanding.jsonl")
        self.known(s, {"schema", "so_far", "keys", "open", "closed", "changed"}, "story.json")
        self.known(m, {"schema", "at", "was", "summary", "sound_picture", "basis", "added", "dropped"}, "summary.json")
        then = [y for k, v in self.lines.items() if k.endswith("#当时的理解") for y in v]
        self.long("so_far", s.get("so_far"), then if m.get("summary") else self.lines.get("so_far", ()))  # 重写过总述的，看片时那份在各段的理解里
        self.long("so_far", m.get("was"), [*self.lines.get("so_far", ()), *then])
        for k in ("summary", "sound_picture"):
            self.long(k, m.get(k), self.lines.get(k, ()))
        for x in m.get("basis") or ():
            self.some("总述的依据", x, self.lines.get("依据", ()))
        for k in ("added", "dropped"):
            for x in m.get(k) or ():
                if flat(x) not in "\n".join(self.lines.get(LABEL[k], ())):
                    self.bad(f"{LABEL[k]}：{x[:60]}")
        facts = {x["fact"] for u in steps for x in u.get("new") or ()}
        nth = Counter()
        for x in s.get("keys") or ():
            if x["fact"] not in facts:
                w = x["win_id"]
                nth[w] += 1
                self.numbered(f"{w}#要紧事{nth[w]}", x, ("fact",))
        for x in s.get("changed") or ():
            self.some("更正", x, self.lines.get(f"{x['win_id']}#更正", ()))
        for x in (*(s.get("open") or ()), *(s.get("closed") or ())):
            i, c, edit = x["id"], x.get("closed") or {}, self.touched.get(x["id"], set())
            lines = self.lines.get(i, [])
            self.item(i, {k: v for k, v in x.items() if k not in edit}, lines, skip=("id", "kind", "closed"), bare=("what",))
            self.item(i, {k: v for k, v in x.items() if k in edit}, lines, skip=("id", "kind"), changed=edit)
            cells = [y for z in lines for y in z.split("｜")]
            if SAY.get(x.get("kind"), "疑问") not in cells or "closed" not in edit and (SAY.get(c.get("result"), c.get("result")) if c else "没解开") not in cells:
                self.bad(f"{i} 的类别或状态")
            if c and "closed" not in edit:
                if f"答案：{flat(self.plain(c.get('now') or ''))}" not in cells:
                    self.bad(f"{i} 的答案")
                for k, v in c.items():
                    if k not in ("result", "now") and not _blank(v) and not any(y.startswith("答案的依据（") and f"{LABEL.get(k, k)}：{self.leaf(k, v)}" in y for y in cells):
                        self.bad(f"{i} 的答案的{LABEL.get(k, k)}")
        for x in _load(self.run / "echoes.json").get("echoes") or ():
            self.some("呼应", x, self.lines.get("呼应", ()))
        self.known(_load(self.run / "echoes.json"), {"at", "since", "minutes", "counts", "echoes"}, "echoes.json")
        origin = {}
        for u in steps:
            w = u["win_id"]
            self.known(u, {"schema", "win_id", "span_ms", "prev", "so_far", "new", "opened", "closed", "changed", "looks", "people", "moves", "cast", "faces", "sha", "at", "no_change", "fixes", "marked"}, "understanding.jsonl")
            line, kept = "\n".join(self.lines.get(f"{w}#当时的理解", ())), Counter()
            for x in dict.fromkeys(sentences(u.get("so_far"))):
                if x in origin:
                    kept[origin[x]] += 1
                elif flat(x) in line:
                    origin[x] = w
                else:
                    self.bad(f"{w} 当时的理解：{flat(x)[:60]}")
            for a in kept:
                if f"{a} 的 " not in line.rsplit("沿用：", 1)[-1] or "沿用：" not in line:
                    self.bad(f"{w} 沿用了 {a} 的句子，没写明")
            if u.get("no_change") and f"{w}#没有新情况｜{flat(u['no_change'])}" not in self.lines.get(f"{w}#没有新情况", ()):
                self.bad(f"{w} 没有新情况：{u['no_change']}")
            for n, x in enumerate(u.get("new") or (), 1):
                self.numbered(f"{w}#事实{n}", x, ("fact",))
            asks = "\n".join(self.lines.get(f"{w}#疑问", ()))
            for x in (*(u.get("opened") or ()), *(u.get("closed") or ())):
                if x.get("id") and x["id"] not in re.split("[｜：、]", asks):
                    self.bad(f"{w} 提到的疑问 {x['id']}")
            rows = [y for k, v in self.lines.items() if k.startswith(f"{w}#称呼") for y in v]
            moved = {x["id"]: x["from"] for x in u.get("moves") or () if x.get("kind") == "renamed"}
            for x in u.get("people") or ():
                if x.get("basis") or x["id"] in moved:
                    self.some(f"{w} 的称呼 {x['name']}", {k: x[k] for k in ("level", "sure", "since", "basis") if k in x}, [y for y in rows if x["name"] in y and str(x.get("before") or moved.get(x["id"]) or "") in y])

    def numbered(self, i, x, bare):
        """逐条编了号的：人物的备注这些，和各段的事实。"""
        g, edit = self.gone.get(i), self.touched.get(i, set())
        lines = [y.replace("｜已撤掉，不要当作片中内容", "").split("｜【撤掉 ", 1)[0] for y in self.lines.get(i, ())] if g else self.lines.get(i, [])
        if g:
            for k, v in x.items():
                if not _blank(v) and k not in LEAVE and not all(b is None or b in "\n".join(lines) for _, b in self.leaves(v, k)):
                    self.bad(f"{i} 撤掉之前的{LABEL.get(k, k)}")
            return
        self.item(i, {k: v for k, v in x.items() if k not in edit}, lines, bare=bare)
        self.item(i, {k: v for k, v in x.items() if k in edit and v != self.after[i].get(k)}, lines, changed=edit)

    def people_(self):
        c = self.cast
        for i, lines in self.lines.items():  # 按人名找得到他的每一条
            p = i.split("#")[0]
            if "#" in i and not i.endswith("#另一人") and p in self.label and not any(f"｜{self.label[p]}" in y for y in lines) and "name" not in self.touched.get(p, ()):
                self.bad(f"{i} 没写是谁的")
        self.known(c, {"schema", "people", "labels", "alias", "wrong", "links", "doubts", "unverified", "other_ages", "voice_can_merge", "voice_ceiling"}, "cast.json")
        for i, got in self.ever().items():  # 他先后用过的叫法，人物那一行要排得出来
            got = {n for n in got if n != self.label.get(i) or not any(n.startswith(x + "（") for x in got)}  # 重名的，册子里另加了括号
            turns = "\n".join(self.lines.get(i, ())).partition("｜先后叫过：")[2].split("｜")[0]
            if len(got) > 1 and not self.touched.get(i, set()) - {"called"} and not all(n in turns for n in got):
                self.bad(f"{i} 先后叫过什么：{'、'.join(sorted(n for n in got if n not in turns))}")
        many = dict(notes=("备注", "text"), relations=("关系", None), maybe=("猜测", None), appearance=("外貌", "appearance"), voice=("声音", "voice"))
        for p in c.get("people") or ():
            i, edit = p["id"], self.touched.get(p["id"], set())
            flat_ = {k: v for k, v in p.items() if k not in many} | (p.get("ext") or {}) | dict(name=p.get("name") if "name" in edit else self.label.get(i, p.get("name")))  # 重名的，册子里的称呼带着编号
            if "called" in edit and flat_.get("former"):
                flat_["former"] = [n for n in dict.fromkeys(self.renamed(i, n) for n in flat_["former"]) if n != self.label.get(i)]
            self.item(i, {k: v for k, v in flat_.items() if k not in edit}, self.lines.get(i, []), skip=("id", "ext", "type"), bare=("name",))
            self.item(i, {k: v for k, v in flat_.items() if k in edit}, self.lines.get(i, []), changed=edit)
            if p.get("type") and f"类型：{SAY.get(p['type'], p['type'])}" not in "\n".join(self.lines.get(i, ())).split("｜"):
                self.bad(f"{i} 的类型")
            for k, (tag, main) in many.items():
                rows = [{k: x} for x in str(p.get(k) or "").split("\n") if x] if k in ("appearance", "voice") else p.get(k) or ()
                for n, x in enumerate(rows, 1):
                    self.numbered(f"{i}#{tag}{n}", x if k in ("appearance", "voice") else dict(x), (main,) if main else ())
        for k in ("doubts", "other_ages"):
            for x in c.get(k) or ():
                self.some(f"{x['a']} 和 {x['b']} 是不是同一人", {a: b for a, b in x.items() if a not in ("a", "b")}, [y for y in self.lines.get(x["a"] + "#另一人", ()) if f"[{x['b']}]" in y])
        # 小传：途中写的一人一份，后写的顶替先写的；没有再写过的，前几部带来的仍然有效
        own = {}
        for x in _load(self.run / "lives.jsonl"):
            own = {k: v for k, v in own.items() if not set(k) & set(x["members"])} | ({tuple(x["members"]): x["text"]} if x.get("text") else {tuple(x["members"]): None})
        eps = {p["life"]["text"]: str(p["life"].get("ep") or "") for p in _load(self.run / "carry.json").get("people") or () if p.get("life")}
        carried = [((f"w0000-{p['id']}",), p["life"]["text"]) for p in _load(self.run / "carry.json").get("people") or () if p.get("life")]
        for who, text in [*own.items(), *((k, t) for k, t in carried if not any(set(k) & set(o) for o in own))]:
            i = next((self.alias[m] for m in who if m in self.alias), None)
            if text and i and text in eps and who not in own and "life" not in self.touched.get(f"{i}#小传", set()) and eps[text] not in "\n".join(self.lines.get(f"{i}#小传", ())).partition("｜哪来的：")[2]:
                self.bad(f"{self.label.get(i, i)} 的小传从哪一部带来的")
            if text and i and not any(part in "\n".join(self.lines.get(f"{i}#小传", ())) for part in [flat(text)]):
                if "life" not in self.touched.get(f"{i}#小传", set()):
                    self.bad(f"{self.label.get(i, i)} 的小传")

    def afterwards(self):
        """看完整部才写的人物小传和小结，存在底稿旁边的 02_观测 里：文件在，就要一字不少，还要放在会提前透露的那部分；不在，就要写明。"""
        paths = layout(self.run)
        d, head = self.run.parent / paths.observations, self.text.split("\n## ", 1)[0]
        early = self.text.partition(f"\n# {LATE}\n")[0]
        led = lambda i, *v: f"\n- {i}｜" in early or any(len(x) > 20 and x in early for x in map(flat, v))  # 各段里多抄了一份的
        for name, what in ((paths.profiles, "人物小传"), (paths.recap, "小结")):
            f = d / name
            if not f.exists():
                if f"看完整部后写的{what}" not in head:
                    self.bad(f"没写明{what}不在")
                continue
            try:
                got = f.read_text(encoding="utf-8")
                if name.endswith(".json"):
                    whole, got = json.loads(got), json.loads(got)["people"]
                    self.known(whole, {"people", "faces"}, name)  # faces 是给下一部存的典型脸，比脸记录，留在原处
                    for x in got:
                        self.known(x, {"who", "text", "drop"}, name)
                got = [(x["who"], x.get("text"), x.get("drop")) for x in got] if isinstance(got, list) else got
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                if f"看完整部后写的{what}读不出来" not in head:
                    self.bad(f"没写明{what}读不出来")
                continue
            if isinstance(got, str):
                self.long("recap", got.strip(), self.lines.get("recap", ()))
                if led("recap", got, *(y.split("｜", 2)[-1].split("｜【", 1)[0] for y in self.lines.get("recap", ()))):
                    self.bad("小结写到各段里去了")
                continue
            for who, life, drop in got:
                i = next((k for k, v in self.label.items() if v == who), None)
                if i is None:
                    if not any(f"｜{who}｜" in y + "｜" and flat(life) in y for y in self.lines.get("人物册里没有的人", ())):
                        self.bad(f"{who} 看完整部后的小传")
                    continue
                self.numbered(f"{i}#收尾小传", dict(life=life, drop=drop), ("life",))
                if led(f"{i}#收尾小传", life):
                    self.bad(f"{who} 看完整部后的小传写到各段里去了")

    def receipts(self):
        for f in sorted((self.run / "receipts").glob("w*.json")):
            r, w = _load(f), f.stem
            head = next((x for x in self.text.split("\n") if x.startswith(f"## {w}")), "")
            if not head or r.get("origin_ms") is not None and f"｜{clock(r['origin_ms'])}–{clock(r['origin_ms'] + r['local_dur_ms'])}｜" not in head:
                self.bad(f"{w} 的标题")
            if r.get("no_audio") and flat(str(r["no_audio"])) not in self.text:
                self.bad(f"{w} 没听到声音")
            for k, v in (r.get("gaps") or {}).items():
                if v and f"局部毫秒：{v}" not in self.text:
                    self.bad(f"{w} 没看到或没听到的地方")
            for n, x in enumerate(r.get("fixes") or (), 1):
                i = self.home.get(x["target_id"], x["target_id"])
                if i in self.gone or i not in self.lines:
                    continue
                line = "\n".join(self.lines[i])
                mine = line.split(f"{w}-改{n}", 1)[-1] if f"{w}-改{n}" in line else ""
                own = lambda v: NODE.sub(lambda m: m[2] or self.label.get(self.alias.get(q := m[1] if m[1].startswith("w") else f"{w}-{m[1]}", q), m[1]), v)
                want = [own(str(x.get("reason") or ""))] + ([] if x.get("mark") else [own(v) for k, v in (x.get("was") or {}).items() if isinstance(v, str) and k not in (*CODED, "ext") and own(v) != own(str((x.get("after") or {}).get(k)))])
                for v in want:
                    if flat(v) not in mine:
                        self.bad(f"{w}-改{n} 的说明：{flat(v)[:60]}")

    def known(self, x, keys, name):
        for k in set(x) - keys:
            self.bad(f"{name} 里有没见过的栏目 {k}")

    def files(self):
        for f in self.run.iterdir():
            if f.name not in NOT_IN | READ and not f.name.startswith("."):
                self.bad(f"没见过的文件 {f.name}：要么写进最终稿，要么在 final_check.NOT_IN 里写明不写")

    def all(self) -> list[str]:
        self.files()
        self.tracks()
        self.revisions()
        self.story()
        self.people_()
        self.afterwards()
        self.receipts()
        return list(dict.fromkeys(self.out))


def _column(body, n) -> str:
    """这几个字在哪一栏：有栏目名的写栏目名，台词分说话人和原文，其余是描述。"""
    cell = body[:n].rsplit("｜", 1)[-1]
    tag = cell.split("：", 1)[0]
    if "：" in cell and tag in LABEL.values():
        return tag
    return ("原文" if "：" in cell else "说话人") if "｜台词" in body[:n] else "正文"


def early(run, text) -> list[dict]:
    """逐行看各段正文，出现了那一刻还没登记的称呼就列出来，不管从哪一栏来。只列不判断：台词里先喊出名字、镜头跨过登记那一刻，都是正常的。

    每行：时刻、登记时刻、称呼、行首编号、是不是这一行结束前就登记了、所在的那几个字。【…】里写的不看。"""
    run, first = Path(run), {}
    cast = _load(run / "cast.json")
    alias, wrong = cast.get("alias") or {}, cast.get("wrong") or {}
    rows = [("w0000", -1, p) for p in _load(run / "carry.json").get("people") or ()] if (run / "carry.json").exists() else []
    spans = {}
    for f in sorted((run / "receipts").glob("w*.json")):
        r = _load(f)
        a = r.get("origin_ms") or 0
        spans[f.stem] = (a, a + (r.get("local_dur_ms") or 0))
        rows += [(f.stem, a, p) for p in r.get("people") or () if isinstance(p, dict)]
    for w, a, p in rows:
        i = alias.get(f"{w}-{p['id']}")
        for t, n in ((a, p.get("before")), (p.get("since", a), p.get("name"))):
            if n and i and n not in wrong.get(i, ()):
                first[n] = min(t, first.get(n, t))
    look = {n: re.compile((r"(?<![A-Za-z])" if n[0].isascii() else "") + re.escape(n) + (r"(?![A-Za-z])" if n[-1].isascii() else "")) for n in first if len(n) > 1}
    out, win = [], None
    for x in text.split(f"\n# {LATE}\n")[0].split("\n"):
        if x.startswith("## w"):
            win = x[3:8]
        if not x.startswith("- ") or win not in spans:
            continue
        i, body = x[2:].split("｜", 1)[0], x.split("｜【", 1)[0]
        m = re.match(r"- [^｜]+｜(\d+):(\d\d):(\d\d)\.(\d{3})–(\d+):(\d\d):(\d\d)\.(\d{3})｜", x)
        at, end = [((int(a) * 60 + int(b)) * 60 + int(c)) * 1000 + int(d) for a, b, c, d in (m.groups()[:4], m.groups()[4:])] if m else (spans[win][1],) * 2  # 各段的理解和事实是看完那一段写的
        for n, t in first.items():
            if t > at and n in look and (h := look[n].search(body)):
                out.append(dict(at=clock(at), named=clock(t), name=n, id=i, within=t <= end, column=_column(body, h.start()), text=body[max(0, h.start() - 25):h.end() + 25]))
    return out


def missing(run, text, rows=None) -> list[str]:
    """最终稿缺了哪些，空的就是齐。rows 是还没存进去、先试一遍的修订；不给就读存好的。"""
    run = Path(run)
    if not (run / "cast.json").exists() and not (run / "tracks").exists():
        raise HarnessError(f"{run} 里没有底稿", "FILE_MISSING")
    return Check(run, text, rows).all()

"""最终稿：把底稿和修订记录合成一份文本，供 AI 查找和核查，人打开也看得懂。格式见《最终稿格式》。

每行【…】以前的内容，都是片子放到那一刻就能知道的；后来才揭晓的写在【后来揭晓 …】里，带着知道的时刻。
总述、人物全貌、疑问的答案放在各段之后。

- 底稿路径由计划决定。看片时边写边改，封存以后不动。
- 修订记录：收尾时的在底稿目录的 revisions.jsonl，封存后的在底稿旁边单独保存，写法相同，按这个先后套；只增不改。
- 最终稿随时可以重做。只套用修订里写好的文字，不改写，也不判断该不该改。

一条记录一行，行首是编号，字段写成“名称：内容”。写出来以前逐项核对过，底稿和修订里有的都要在（final_check，自己另读一遍底稿）。
查找（lookup.recall）用同一套行，每次现算，不读生成的文件，所以修订一写进去就搜得到。
"""
import datetime
import difflib
import itertools
import json
import re
from collections import Counter
from pathlib import Path

from . import fill, schema, series, understanding as un
from .output import LEGACY_ZH, MANIFESTS, item_id, layout
from .common import HarnessError, alone, atomic_write, jsonl, load_json, read_jsonl, sealed

# Compatibility aliases for old callers. Resolve actual run paths with layout(run).
LOG, CHECKED, OUT, NAME = LEGACY_ZH.corrections, LEGACY_ZH.verification, LEGACY_ZH.folder, LEGACY_ZH.document
OBS, LIVES, RECAP = LEGACY_ZH.observations, LEGACY_ZH.profiles, LEGACY_ZH.recap
LEVELS = ("抽查过", "逐处核过")
MANY = dict(appearance="外貌", voice="声音", notes="备注", relations="关系", maybe="猜测")  # 一个人的这几栏各有好几条，逐条编号
TEXTS = ("so_far", "summary", "sound_picture", "recap")  # 总述这几段和本集小结没有编号，直接用名字当 target_id
TAIL, TAIL_RECAP = "看完整部后写的小传（会透露后面的情节）", "看完整部后写的小结（会透露后面的情节）"
ASK = ("what", "why", "who", "closed")          # 疑问（t1、t2…）能改的几栏；写了 closed 就算有了答案
CHANGE = re.compile(r"w\d{4}-改\d+|[rx]\d+")          # 看片途中的更正、收尾修订、封存后的修订：把其中一次改成“后来揭晓”时用
OWN = re.compile(r"[rx]\d+")                    # 修订自己的编号：撤回一条修订时用
WHO = ("speaker_id", "candidates", "on_screen", "participants")
KIND = dict(shot="镜头", visual="画面", speech="台词", sound="声音")
THEN = re.compile(r"w\d{4}(#当时的理解)?")
TIMES = ("start_ms", "end_ms", "ms", "film_ms", "since")

# 字段叫什么。没列的照原名写，不会漏
LABEL = dict(start_ms="开始", end_ms="结束", observation="描述", text="原文", lyrics="歌词", scene="场景", on_screen="画面里的人", participants="参与的人", speaker_id="说话人", candidates="可能是",
             speaker_note="说话人备注", kind="类别", uncertain="拿不准", uncertain_note="拿不准的说明", evidence="依据", visibility="说话人在不在画面里", lips="嘴形", tone="语气", loudness="响度", diegetic="来源",
             language="语言", song_sure="是不是在唱", lyrics_heard="歌词听清没有", vocals="人声", mood="情绪", style="风格", shot_size="景别", camera="运镜", transition_in="转场", cut_note="切镜备注",
             quick_cuts="快切次数", anchor_ids="切点", time_source="时间来源", tol_ms="时间误差毫秒", merged_ids="并入的编号", overlap_unconfirmed="两段重叠处没对上", wrong_name="用了撤掉的称呼",
             speaker_as="本句称呼", role="身份", note="备注", tool_fix="工具听错的", ear_note="听音备注", lyrics_note="歌词备注", continues="接着", parts="各段原文", corrected="后来更正", left_out="没带进修订的句子", fixed_in="改它的段",
             so_far="总述", summary="总述", sound_picture="声音和画面", what="具体", why="缘由", who="和谁有关", who_then="当时写的是", closed="答案", result="结论", now="现在的说法", was="原来的说法", rows="牵涉的记录",
             ms="哪一刻知道的", film_ms="全片时间", win="在哪一段", win_id="哪一段", fact="事实", key="要紧", **{"from": "凭什么"}, name="称呼", former="旧称呼", appearance="外貌", voice="声音", age_group="年龄段", names_heard="听到的名字",
             notes="备注", relations="关系", maybe="猜测", other_ages="别的年龄段", level="称呼凭什么", sure="称呼有多准", confidence="认人有多准", type="类型", members="各段编号", linked_by="凭什么连起来", weak="连得不牢的",
             about="关于", to="对谁", is_="是", wrong="作废", link="联系", life="小传", after="写到哪一段", before="前面", source="哪来的", basis="依据", added="重写时补的", dropped="重写时去掉的", recap="看完整部后写的小结", drop="不用再带到下一部", called="中途的叫法")
LABEL |= dict(since="从哪一刻起")
LABEL |= {"is": LABEL.pop("is_"), "id": "编号", "track": "哪一类"}
SAY = dict(seen="看到", heard="听到", asr="转写", acoustic="声学分析", separated="分离人声", subtitle="字幕", inferred="推断", dialogue="对白", narration="旁白", song="歌", action="动作", on_screen_text="画面文字",
           music="音乐", ambience="环境声", effect="音效", voice_nonverbal="人的声音（不是话）", diegetic="片中人也能听到", non_diegetic="只有观众能听到", moving="在动", closed="闭着", unclear="看不清", on="在", off="不在",
           partial="部分时间在", weak="较弱", barely="几乎听不见", unsure="不确定", clear="清楚", male="男声", female="女声", both="男女都有", unknown="不知道", multi="几个人一起", anchor="切点检测", model="模型写的",
           question="疑问", guess="猜测", answered="有答案", confirmed="证实了", likely="多半", overturned="原来想错了", dropped="片中没交代", person="人", group="一群人", look="外貌", name="名字", role="身份",
           high="高", medium="中", low="低", relation="关系", identity="身份", trait="特点", past="经历", other="别的", same="是同一件事", none="没有")
SAY |= dict(voice="只有声音") | KIND
CODED = {"track", "evidence", "kind", "visibility", "lips", "loudness", "diegetic", "song_sure", "lyrics_heard", "vocals", "time_source", "result", "from", "type", "level", "sure", "confidence", "about", "age_group", *WHO}  # 只有这几栏的值换成中文；别的照原文
SKIP = {"id", "track", "names", "names_now", "revised", "schema", "text_"}  # 写在行首，或已写成称呼


def _people(e) -> list[str]:
    return [x for k in WHO for x in (e.get(k) if isinstance(e.get(k), list) else [e.get(k)]) if isinstance(x, str) and x not in schema.NOBODY]


def revisions(run) -> list[dict]:
    d = Path(run)
    return [r for f in (d / "revisions.jsonl", d.parent / layout(d).corrections) if f.exists() for r in read_jsonl(f)]


def _live(rows) -> list[dict]:
    """去掉没采纳的、被撤回的，和撤回这个动作本身。从后往前看：撤回也可以再被撤回。"""
    gone, out = set(), []
    for r in reversed(rows):
        if r.get("adopt") is False or r.get("id") in gone:
            continue
        if r.get("op") == "retract" and OWN.fullmatch(str(r.get("target_id"))):
            gone.add(r["target_id"])
        else:
            out.append(r)
    return out[::-1]


class Final:
    """一份底稿套完修订的样子。tracks、story、summary 和首稿同一种写法；past 是每条改过几次、原来怎么写。"""

    def __init__(self, run, rows=None):
        d = self.run = Path(run)
        self.receipts = {x.stem: load_json(x) for x in sorted((d / "receipts").glob("w*.json"))}
        self.book = load_json(d / "cast.json") if (d / "cast.json").exists() else {}
        self.rows = {e["id"]: e for t in schema.TRACKS if (d / f"tracks/{t}.jsonl").exists() for e in read_jsonl(d / f"tracks/{t}.jsonl")}
        if not self.rows and not self.book:
            raise HarnessError(f"{d} 里没有底稿", "FILE_MISSING")
        self.carry = series.load(d) or {}
        self.end = max((x["origin_ms"] + x["local_dur_ms"] for x in self.receipts.values() if x.get("origin_ms") is not None), default=None)
        self.story, self.summary = (load_json(d / f) if (d / f).exists() else {} for f in ("story.json", "summary.json"))
        self._count()
        self.home = {m: e["id"] for e in self.rows.values() for m in e.get("merged_ids") or ()}
        self.past, self.gone, self.skipped, self.recalled = {}, {}, [], {}
        self._items()
        self._afterwards()
        self._seen_while_watching()
        for r in _live(revisions(d) if rows is None else rows):
            if why := self._apply(r):
                self.skipped.append(dict(id=r.get("id"), target_id=r.get("target_id"), why=why, after=r.get("after"), reason=r.get("reason")))

    def _count(self):
        """每人先后叫过什么，从哪一刻起：{编号: [(毫秒, 称呼), …]}。几个人用过同一个称呼的，写的时候带上编号。"""
        lab, at = self.book.get("labels", {}), 0
        plan = dict(windows=[dict(win_id=w, assign_start_ms=x.get("origin_ms") or 0) for w, x in self.receipts.items()])
        people = {w: x["people"] for w, x in self.receipts.items() if isinstance(x.get("people"), list)} | {series.WIN: self.carry.get("people") or []}
        self.called, self.recast = {}, {p["id"]: {p.get("name"): lab[p["id"]]} for p in self.book.get("people") or () if lab.get(p["id"], p.get("name")) != p.get("name")}
        for i, line in (un.steps(plan, people, dict(people=[dict(p, ext=p.get("ext") or dict(members=[p["id"]])) for p in self.book["people"]], wrong=self.book.get("wrong", {}))) if self.book else {}).items():
            base = next(p.get("name") for p in self.book["people"] if p["id"] == i)
            self.called[i] = [(t, lab.get(i, n) if n == base else n) for t, n in line]
        self._shared()

    def _shared(self):
        who = {}
        for i, line in self.called.items():
            for n in {*(n for _, n in line), self.name(i)}:
                who.setdefault(n, set()).add(i)
        for e in self.rows.values():
            for i, n in (e.get("names") or {}).items():
                who.setdefault(n, set()).add(self.book.get("alias", {}).get(i, i))
        self.alone = {n: len(x) for n, x in who.items()}

    def called_at(self, i, ms) -> str:
        """这个人在片子放到这一刻时叫什么。"""
        i = self.book.get("alias", {}).get(i, i)
        return un.at(self.called[i], ms) if self.called.get(i) else self.name(i)

    def since(self, i, after=-1) -> float | None:
        """这一刻以后，从什么时候起用现在这个称呼（称呼换来换去的，取往后最近的一次）。没有记的（收尾时定的），返回 None。"""
        i = self.book.get("alias", {}).get(i, i)
        return next((t for t, n in self.called.get(i, ()) if n == self.name(i) and t > after), None)

    def seen_as(self, i, then, e, name=None) -> float | None:
        """看到这一条时，认不认得出叫 then 的就是前面叫 name（不写就是现在的称呼）的那个人：认得出，返回第一次用那个称呼的时刻。

        看片时当新人登记、后面才对上是同一个人的，编号后来并到了一起，可当时认不出。所以只看到这一段为止各段自己写的 same_as 连不连得上。"""
        i = self.book.get("alias", {}).get(i, i)
        name, w, at, near = name or self.name(i), e.get("win_id") or self.win_at(e["start_ms"]), {}, {}
        for wid, ps in [(series.WIN, self.carry.get("people") or ()), *((x, r.get("people") or ()) for x, r in self.receipts.items())]:
            for p in ps if wid <= w else ():
                if isinstance(p, dict) and self.book.get("alias", {}).get(m := f"{wid}-{p['id']}") == i:
                    t = (self.receipts.get(wid) or {}).get("origin_ms") or 0
                    at[m] = [(x, self._recast(i, n)) for x, n in ((t, p.get("before")), (t if p.get("since") is None else p["since"], p.get("name"))) if n]
                    if p.get("same_as"):
                        near.setdefault(m, set()).add(p["same_as"])
                        near.setdefault(p["same_as"], set()).add(m)
        mine = [m for m, v in at.items() if any(n == then for _, n in v)]
        todo, got = [m for m in mine if m.startswith(w + "-")] or mine[-1:], set()
        while todo:
            if (m := todo.pop()) not in got:
                got.add(m)
                todo += near.get(m, ())
        return min((t for m in got for t, n in at.get(m, ()) if n == name and t <= e["start_ms"]), default=None)

    def _recast(self, i, n):
        """回执里写的称呼，后来在册子里或修订里改过的，换成改后的。"""
        for a, b in self.recast.get(i, {}).items():
            n = b if n == a else n
        return n

    def win_at(self, ms) -> str:
        return next((w for w, x in reversed(self.receipts.items()) if x.get("origin_ms") is not None and x["origin_ms"] <= ms), "")

    def _items(self):
        """人物的备注、关系这些，和各段的事实，本来没有编号。逐条编上，修订才指得到：w0001-p1#备注2、w0003#事实1。"""
        self.items, self.people = {}, {}
        lives = series.lives_now(self.carry, self.book, series.own_lives(self.run)) if self.book else {}  # 前几部带来的也在内
        eps = {f"{series.WIN}-{p['id']}": p["life"]["ep"] for p in self.carry.get("people") or () if p.get("life")}
        for p in self.book.get("people") or ():
            i = p["id"]
            self.people[i] = {k: v for k, v in p.items() if k not in MANY}
            if i in lives:
                self.items[f"{i}#小传"] = dict(life=lives[i]["text"], after=lives[i]["at"]) if lives[i]["at"] != series.WIN else dict(
                    life=lives[i]["text"], source="前几部带来的，写到 " + "、".join(dict.fromkeys(eps[m] for m, c in self.book["alias"].items() if c == i and m in eps)) + "，看这部以前就知道")
            for k, what in MANY.items():
                rows = [{k: x} for x in str(p.get(k) or "").split("\n") if x] if k in ("appearance", "voice") else p.get(k) or ()
                self.items |= {f"{i}#{what}{n}": x for n, x in enumerate(rows, 1)}
        for u in self.stages():
            self.items |= {f"{u['win_id']}#事实{n}": x for n, x in enumerate(u.get("new") or (), 1)}

        n, known = {}, {x["fact"] for u in self.stages() for x in u.get("new") or ()}
        for x in self.story.get("keys") or ():  # 别的要紧事，各段的事实里都有
            if x["fact"] not in known:
                w = x["win_id"]
                n[w] = n.get(w, 0) + 1
                self.items[f"{w}#要紧事{n[w]}"] = x

    def _afterwards(self):
        """看完整部才写的人物小传和小结。有下一部的会带进下一部的前情，没有下一部的，只有观测目录里这一份。取不到就写明，不略过。"""
        paths = layout(self.run)
        d, self.absent, self.unplaced = self.run.parent / paths.observations, [], []
        ids = {n: i for i, n in (self.book.get("labels") or {}).items()}
        for name, what in ((paths.profiles, "人物小传"), (paths.recap, "小结")):
            if not d.is_dir():
                self.absent.append(f"{what}取不到：底稿旁边没有 {paths.observations}，写没写过、写了什么都不知道")
                continue
            if not (d / name).exists():
                self.absent.append(f"{what}没有：{paths.observations} 里没有 {name}，当时没写，或者后来搬走了")
                continue
            try:
                if name == paths.recap:
                    self.summary["recap"] = (d / name).read_text(encoding="utf-8").strip()
                    continue
                rows = [(x["who"], {k: v for k, v in dict(life=x.get("text"), drop=x.get("drop")).items() if v}) for x in load_json(d / name)["people"]]
            except (OSError, ValueError, KeyError, TypeError, AttributeError, HarnessError) as e:
                self.absent.append(f"{what}读不出来：{paths.observations}/{name}（{type(e).__name__}）")
                continue
            for who, x in rows:
                if who in ids:
                    self.items[f"{ids[who]}#收尾小传"] = x
                else:
                    self.unplaced.append((who, x))

    def book_now(self) -> dict:
        """改正后的人物册，写法和 cast.json 相同，供查档案用。"""
        rows = []
        for i, p in self.people.items():
            got = {k: [x for j, x in self.items.items() if re.fullmatch(re.escape(i) + f"#{what}(x?\\d+)", j)] for k, what in MANY.items()}
            rows.append(p | {k: "\n".join(x[k] for x in v) if k in ("appearance", "voice") else v for k, v in got.items() if v})
        return self.book | dict(people=rows)

    def name(self, i) -> str:
        if isinstance(i, list):
            return "、".join(map(self.name, i))
        return self.book.get("labels", {}).get(self.book.get("alias", {}).get(i, i), i) if isinstance(i, str) else i

    def whose(self, v):
        """修订里的人可以写称呼，也可以写编号，换成编号；称呼有几个人在用、或没登记，照原样退回去让检查报错。"""
        if v in schema.NOBODY or v in self.book.get("alias", {}) or v in self.people:
            return v
        if v in (SAY[x] for x in schema.NOBODY):
            return next(x for x in schema.NOBODY if SAY[x] == v)
        got = [i for i in self.people if self.name(i) == v]
        return got[0] if len(got) == 1 else v

    def _seen_while_watching(self):
        """看片途中的改动早已写在四轨里，这里只把原来的写法和理由从回执里取出来。"""
        for wid, r in self.receipts.items():
            for n, x in enumerate(r.get("fixes") or (), 1):
                own = lambda v: [own(y) for y in v] if isinstance(v, list) else f"{wid}-{v}" if isinstance(v, str) and re.fullmatch(r"p\d+", v) else self.plain(v)
                i = self.home.get(x["target_id"], x["target_id"])
                if i in self.rows:
                    self.past.setdefault(i, []).append(dict(id=f"{wid}-改{n}", target_id=i, op="mark" if x.get("mark") else "edit", before=own_all(x.get("was"), own), after=own_all(x.get("after"), own),
                                                            reason=self.plain(x.get("reason")), producer=f"看片时，{wid} 改的"))

    def plain(self, v):
        """修订里写成 {编号|称呼} 的，还原成称呼。"""
        return un.then(v, self.name)

    def get(self, i):
        """编号指的那一条现在什么样：四轨的一条、一个疑问、一个人、他的一条备注、一条事实，或总述的一段。没有就是 None。"""
        if i in TEXTS:
            v = (self.story if i == "so_far" else self.summary).get(i)
            return None if v is None else {i: v}
        return self.rows.get(self.home.get(i, i)) or self.items.get(i) or self.people.get(i) or next((x for k in ("open", "closed") for x in self.story.get(k) or () if x.get("id") == i), None)

    def _apply(self, r) -> str | None:
        i, op, new = self.home.get(r.get("target_id"), r.get("target_id")), r.get("op"), {k: self.plain(v) for k, v in (r.get("after") or {}).items()}
        note = {k: r.get(k) for k in ("id", "op", "reason", "producer", "at") if r.get(k)} | dict(target_id=i, after=new, basis=(r.get("ext") or {}).get("from"))
        if (r.get("ext") or {}).get("uncertain"):
            note["uncertain"] = True
        if op == "add":
            return self._add(i, new, note, r["id"])
        old = self.get(i)
        if op == "edit" and (r.get("ext") or {}).get("by"):  # 改中途的叫法，那时凭什么认得出
            note |= {k: r["ext"][k] for k in ("known", "ep", "by") if r["ext"].get(k) is not None}
        if op == "later" and old is not None:
            note |= {k: r["ext"][k] for k in ("known", "ep", "undo") if r["ext"].get(k) is not None} | dict(now=r["now"], before={k: old.get(k) for k in new})
            if note.get("undo"):  # 那次改动把后来才知道的写进了正文：退回当时的写法
                next(n for n in self.past[i] if n["id"] == note["undo"])["undone"] = r["id"]
                self._set(i, old, new, r["id"])
            self.past.setdefault(i, []).append(note)
            return None
        if old is None:
            return "指的那一条已经撤掉或并走了" if i in self.gone else "没有这一条"
        to = self.home.get(r.get("into"), r.get("into")) if op == "merge" else i
        if op == "merge" and (i not in self.rows or to not in self.rows or to == i):
            return "只有四轨里的条目能并进另一条"
        if op == "merge" and self.rows[i]["track"] != self.rows[to]["track"]:
            return "只有同一类的才能并"
        if op == "retract" and i not in self.rows and i not in self.items:
            return "总述、疑问和人物不能撤掉，只能改"
        if op not in ("edit", "merge", "retract"):
            return f"不认识的 op {op}"
        base, more = self.rows[to] if op == "merge" else old, (r.get("ext") or {}).get("split") or ()
        note["before"] = {k: base.get(k) for k in new} | ({"called": r["before"]["called"]} if "called" in new else {})  # 中途的叫法有好几个，改的是哪一个写在 before 里
        note["names"] = base.get("names") or {}  # 那时谁叫什么，写改动说明时用
        if op != "edit":
            note["removed"] = old
            (self.rows if i in self.rows else self.items).pop(i)
            self.gone[i] = note
        if op == "merge":
            note["into"] = to
            self.home |= {m: to for m in (i, *(k for k, v in self.home.items() if v == i))}
        if more:
            note["split"] = more
        if op != "retract":
            if "called" in new:
                self._recall(i, note["before"]["called"], new["called"], r["id"])
                new, base = {k: v for k, v in new.items() if k != "called"}, self.get(i)
            self._set(to, base, new, r["id"])
        free = (n for n in itertools.count(2) if f"{to}.{n}" not in self.rows and f"{to}.{n}" not in self.gone)  # 同一条再拆一次，接着往下编
        for n, x in zip(free, more):
            e = {k: base[k] for k in ("win_id", "track", "tol_ms", "time_source") if k in base} | {k: self.plain(v) for k, v in x.items()}
            self.rows[f"{to}.{n}"] = self._names(base, e | dict(id=f"{to}.{n}", ext=dict(revised=[r["id"]])))
            self.past.setdefault(f"{to}.{n}", []).append(note)
        self.past.setdefault(to, []).append(note)

    def _add(self, i, new, note, rid) -> str | None:
        """新添一条。编号带着修订号，不会和原来的撞，一看就知道是后补的。"""
        note["before"] = {}
        if "track" in new:
            w = next((u["win_id"] for u in self.stages() if u["span_ms"][0] <= new["start_ms"] < u["span_ms"][1]), None)
            if not w:
                return f"开始时间 {clock(new['start_ms'])} 不在片子里"
            i = f"{w}-{new['track'][:2]}-{rid}"
            if self.get(i) is not None or i in self.gone:
                return f"编号 {i} 已经有了"
            self.rows[i] = self._names({}, dict(id=i, win_id=w) | new | dict(ext=(new.get("ext") or {}) | dict(revised=[rid])))
        elif i == "疑问":
            i = f"t{rid}"
            if self.get(i) is not None:
                return f"编号 {i} 已经有了"
            self.story["closed" if new.get("closed") else "open"] = [*(self.story.get("closed" if new.get("closed") else "open") or ()), dict(id=i) | new]
        elif isinstance(i, str) and "#" in i and i.split("#")[1] in (*MANY.values(), "事实", "小传") and (i.split("#")[0] in self.people or i.endswith("#事实") and i.split("#")[0] in self.receipts):
            i = i if i.endswith("#小传") else i + rid
            if i in self.items or i in self.gone:
                return "已经有小传了，用 edit 改" if i.endswith("#小传") and i in self.items else f"编号 {i} 已经有了"
            self.items[i] = new
        else:
            return "新添的，四轨记录要写 track；别的 target_id 写“疑问”、“人物编号#备注”（或 #外貌 #声音 #关系 #猜测 #小传）、“段号#事实”"
        self.past.setdefault(i, []).append(note)
        note["target_id"] = i

    def _set(self, i, old, new, rid):
        if i in TEXTS:
            (self.story if i == "so_far" else self.summary).update(new)
        elif i in self.items:
            self.items[i] = old | new
        elif i in self.people:
            self.people[i] = old | new
            if "name" in new and new["name"] != (was := self.name(i)):  # 称呼写错了的：用过这个称呼的地方都换成对的；更早的叫法不动
                self.book = self.book | dict(labels=self.book["labels"] | {i: new["name"]})
                self.recast.setdefault(i, {}).pop(was, None)
                self.recast[i][was] = new["name"]
                self.called[i] = [(t, new["name"] if n == was else n) for t, n in self.called.get(i, ())]
                for e in self.rows.values():
                    for k in ("names", "names_now"):
                        if (e.get(k) or {}).get(i) == was:
                            e[k] = e[k] | {i: new["name"]}
                self._shared()
        elif i in self.rows:
            ext = {**(old.get("ext") or {}), **(new.get("ext") or {})}
            self.rows[i] = self._names(old, old | new | dict(ext=ext | dict(revised=[*ext.get("revised", ()), rid])))
        else:
            x = old | new | dict(revised=[*old.get("revised", ()), rid])
            self.story["open"] = [y for y in self.story.get("open") or () if y.get("id") != i] if x.get("closed") else [x if y.get("id") == i else y for y in self.story.get("open") or ()]
            if x.get("closed"):
                rest = self.story.get("closed") or []
                self.story["closed"] = [x if y.get("id") == i else y for y in rest] if any(y.get("id") == i for y in rest) else [*rest, x]

    def used(self, i) -> set:
        """这个人中途用过的叫法，不含现在的称呼。"""
        return {n for _, n in self.called.get(i, ())} | {n for e in self.rows.values() for x in called_in(e) if (n := x.get(i))} - {self.name(i)} - {None}

    def _recall(self, i, was, new, rid):
        """中途的一个叫法写错了：记录里这样叫他的地方都换掉，现在的称呼和别的叫法不动。正文里的字不替人改。"""
        self.recalled.setdefault(i, {})[was] = rid
        self.recast.setdefault(i, {}).pop(was, None)
        self.recast[i][was] = new
        line = [(t, new if n == was else n) for t, n in self.called.get(i, ())]
        self.called[i] = [x for k, x in enumerate(line) if not k or line[k - 1][1] != x[1]]
        for e in (*self.rows.values(), *(n["removed"] for n in self.gone.values() if "track" in n["removed"]), *(n for v in self.past.values() for n in v)):
            for x in called_in(e):
                if x.get(i) == was:
                    x[i] = new
        if was in (self.people[i].get("former") or ()):
            self.people[i] = self.people[i] | dict(former=[n for n in dict.fromkeys(new if n == was else n for n in self.people[i]["former"]) if n != self.name(i)])
        self._shared()

    def _names(self, old, e):
        """换了人的，把称呼对照也换过来：换下来的人去掉，新写上的人补上，写片子放到那一刻时的叫法。没换的照原来。"""
        was, now = set(_people(old)), set(_people(e))
        names = {k: v for k, v in (old.get("names") or {}).items() if k not in was - now} | {x: self.called_at(x, e["start_ms"]) for x in now - was}
        return {k: v for k, v in e.items() if k not in ("names", "names_now")} | (dict(names=names) if names else {})

    def track(self, t) -> list[dict]:
        rows = [e for e in self.rows.values() if e["track"] == t]
        return sorted(rows, key=lambda e: e["start_ms"]) if self.past else rows

    def _gone(self, n) -> str:
        x = n["removed"]
        return "｜".join(self.record(x)[1:] if "track" in x else self.bits(x)) + f"｜【撤掉 {n['id']}。{self.why(n)}】"

    # ---------------------------------------------------------------- 写成一行行文字

    def person(self, i, e=()) -> str:
        """写片子放到那一刻时叫什么；光凭称呼分不清的带上编号。后来才知道的名字由 later 写在【后来揭晓】里。"""
        if i in schema.NOBODY:
            return SAY[i]
        e = dict(e)
        n = self.called_at(i, e["start_ms"]) if self.old and "start_ms" in e else (e.get("names") or {}).get(i) or (self.called_at(i, e["start_ms"]) if "start_ms" in e else self.name(i))
        return str(n) + ("" if self.alone.get(n, 1) == 1 else f"[{i}]")

    @property
    def old(self) -> bool:
        """早期的底稿：改过称呼以后，前面的记录也一起换成了新称呼。写的时候按登记的先后还原。"""
        return "wrong" not in self.book

    def turned(self, i, e) -> str:
        """当时的叫法和现在不同的，写明后来叫什么、从哪一刻起；一样就是空的。"""
        now, then = self.name(i), self.person(i, e)
        if then in (now, f"{now}[{i}]"):
            return ""
        if (t := self.seen_as(i, then.removesuffix(f"[{i}]"), e)) is not None:
            return f"“{then}”就是 {now}，这个称呼从 {clock(max(t, 0))}（{self.win_at(max(t, 0))}）起就有"
        t = self.since(i, e["start_ms"])
        return f"“{then}”后来叫 {now}（{f'{clock(t)}，{self.win_at(t)} 起' if t is not None else '收尾时定的'}）"

    def later(self, e) -> list[str]:
        """这一行里的人，后来换了叫法的：从哪一刻起知道。当时已经认得出他就是前面那位的，写【同一个人】。"""
        out, had = [], []
        parts = [x.get("names") or {} for x in (e.get("ext") or {}).get("parts") or ()]  # 合并过的镜头，各段提到的人也算
        for i in dict.fromkeys([*(e.get("names") or {}), *_people(e), *(i for x in parts for i in x)]):
            if i not in schema.NOBODY and (x := self.turned(i, e)):
                (had if "”就是 " in x else out).append(x)
        return ([f"【同一个人：{'；'.join(had)}】"] if had else []) + ([f"【后来揭晓：{'；'.join(out)}】"] if out else [])

    def leaf(self, k, v, e=()) -> str:
        if isinstance(v, bool):
            return "是" if v else "否"
        if k in WHO or k in ("to", "other_ages"):
            return self.person(v, e)
        if k in TIMES and isinstance(v, (int, float)):
            return clock(v)
        return SAY.get(v, v) if k in CODED and isinstance(v, str) else flat(self.plain(v)) if isinstance(v, str) else str(v)

    def say(self, k, v, e=()) -> str:
        if isinstance(v, list):
            return ("；" if any(isinstance(x, dict) for x in v) else "、").join(self.say(k, x, e) for x in v)
        if isinstance(v, dict):
            if v.get("names"):  # 合并进来的一段，用它自己那时的叫法
                e = dict(e) | {k: v[k] for k in ("names", "start_ms") if k in v}
            return "（" + "，".join(f"{LABEL.get(a, a)}：{self.say(a, b, e)}" for a, b in v.items() if a not in ("names", "names_now") and not empty(b)) + "）"
        return self.leaf(k, v, e)

    def bits(self, x, e=(), skip=()) -> list[str]:
        """一组字段写成“名称：内容”。空着的不写。"""
        return [f"{LABEL.get(k, k)}：{self.say(k, v, e)}" for k, v in x.items() if k not in SKIP and k not in skip and not empty(v)]

    def notes(self, i) -> list[str]:
        """这一条改过几次：原来怎么写、为什么改、谁改的。改后的说法就是这一行的正文。"""
        out = []
        for n in self.past.get(i, ()):
            if n["op"] == "mark":
                out.append(f"【{n['id']} 更正，原文没动：{flat(n.get('reason'))}。{n['producer']}】")
                continue
            if n["op"] == "later":
                out.append(f"【后来揭晓 {n['id']}，{self.when(n)}才知道{'（推断）' if n.get('uncertain') else ''}：{flat(n['now']).rstrip('。')}。{f'{n["undo"]} 提前写进了正文（{"；".join(self.was(i, n, now=True))}），已退回当时的写法。' if n.get('undo') else ''}{self.why(n)}】")
                continue
            if n["op"] == "add":
                out.append(f"【封存后补的 {n['id']}，看片时没有这一条。{self.why(n)}】")
                continue
            did = [x for k, v in n["before"].items() if k in TEXTS and v != n["after"].get(k) for x in reworded(v, n["after"].get(k))]
            did += self.was(i, n)
            if n.get("removed"):
                did.append(("并进来的原条 " if n["op"] == "merge" else "撤掉的原条 ") + "｜".join(self.record(n["removed"])))
            if n.get("split"):
                did.append(f"原来是一个镜头，拆成 {len(n['split']) + 1} 个")
            if n.get("by"):
                did.append(f"那时已经认得出：{self.when(n)}，{flat(n['by'])}")
            back = f"（已退回当时的写法，见 {n['undone']}）" if n.get("undone") else ""
            out.append(f"【改过 {n['id']}{back}：{'；'.join(did)}。{self.why(n)}】")
        return out

    def was(self, i, n, now=False) -> list[str]:
        """这一次改动之前，各栏写的是什么。写在后来揭晓里的，人名带上现在的叫法。"""
        e = dict(start_ms=self.rows[i]["start_ms"], win_id=self.rows[i]["win_id"], names=n.get("names") or {}) if i in self.rows else ()
        did = [f"{LABEL.get(k, k)}{('提前写成' if now else '原来写') if not empty(v) else '那时清空了' if now else '原来空着'}" + (f"“{self.say(k, v, e)}”" if not empty(v) else "") for k, v in n["before"].items() if k != "ext" and k not in TEXTS and v != n["after"].get(k)]
        was, new = n["before"].get("ext") or {}, n["after"].get("ext") or {}
        gone = set(_people(n["before"])) - set(_people(self.rows.get(i, {})))  # 删掉的人不在这一行别处了，后来叫什么也写在这里
        did += [y for x in dict.fromkeys(_people(n["before"])) if (now or x in gone) and x not in schema.NOBODY and (y := self.turned(x, e))]
        if new.get("speaker_as") and not was.get("speaker_as") and i in self.rows and "speaker_id" not in n["after"]:
            did.append(f"说话人原来写“{self.person(self.rows[i]['speaker_id'], e)}”")
        if "role" in new and not was.get("role") and i in self.rows and n["before"].get("speaker_id") == n["after"].get("speaker_id"):  # 补上身份的，行首就不写“不知道”了
            did.append(f"说话人原来写“{self.person(self.rows[i].get('speaker_id') or schema.UNKNOWN, e)}”")
        return did + [f"{LABEL.get(k, k)}{'提前写成' if now else '原来写'}“{self.say(k, was[k])}”" for k in new if not empty(was.get(k)) and was[k] != new[k]]

    def when(self, n) -> str:
        return (f"{n['ep']} " if n.get("ep") else "") + clock(n["known"]) + (f"（{w}）" if not n.get("ep") and (w := self.win_at(n["known"])) else "")

    def why(self, n) -> str:
        return (f"凭什么：{self.leaf_list(n['basis'])}{'，没有定论' if n.get('uncertain') else ''}。" if n.get("basis") else "") + f"理由：{flat(n.get('reason')).rstrip('。')}。{n.get('producer') or '收尾时改的'}{'，' + n['at'][:10] if n.get('at') else ''}"

    def leaf_list(self, v) -> str:
        return "、".join(self.leaf("from", x) for x in v)

    def record(self, e) -> list[str]:
        """一条记录：编号、起止、哪一类，正文，再是其余各栏。"""
        main = [flat(self.plain(e[k])) for k in ("text", "observation") if e.get(k)]
        if e["track"] == "speech":
            alias = (e.get("ext") or {}).get("speaker_as")
            who = f"[{part}]" if (part := schema.role(e)) else self.person(e.get("speaker_id") or schema.UNKNOWN, e)
            main[:1] = [(flat(alias) if alias else who) + "：" + (main[0] if main else "")]
        rest = {k: v for k, v in e.items() if k not in ("start_ms", "end_ms", "text", "observation", "speaker_id", "ext", "kind", "win_id")}
        rest = {k: v for k, v in rest.items() if not (k in self.usual and self.usual[k].get(e["track"]) == v)}
        line = [e["id"], f"{clock(e['start_ms'])}–{clock(e['end_ms'])}", KIND[e["track"]] + (f" {SAY.get(e['kind'], e['kind'])}" if e.get("kind") else ""), *main, *self.bits(rest, e), *self.bits(e.get("ext") or {}, e, skip=("corrected", *(["speaker_as"] if e["track"] == "speech" else []), *(["role"] if e["track"] == "speech" and schema.role(e) else [])))]
        far = [self.person(i, e) for i, n in (e.get("names") or {}).items() if i not in _people(e) and (self.alone.get(n, 1) != 1 or n not in "｜".join(line))]
        return line + ([f"提到的人：{'、'.join(far)}"] if far else []) + ([f"归在：{e['win_id']}"] if not e["id"].startswith(e["win_id"] + "-") else [])

    def line(self, e) -> str:
        return "｜".join([*self.record(e), *self.notes(e["id"]), *self.later(e)])

    @property
    def usual(self) -> dict:
        """时间来源和误差几乎条条相同：每一类最常见的写在开头，记录里只写不同的。"""
        if not hasattr(self, "_usual"):
            self._usual = {k: {t: Counter(e.get(k) for e in self.rows.values() if e["track"] == t).most_common(1)[0][0] for t in {e["track"] for e in self.rows.values()}} for k in ("time_source", "tol_ms")}
        return self._usual

    def ask(self, x) -> str:
        c = x.get("closed") or {}
        state = SAY.get(c.get("result"), c.get("result")) if c else "没解开"
        return "｜".join([x["id"], SAY.get(x.get("kind"), "疑问"), state, flat(x["what"]), *([f"答案：{flat(c.get('now'))}"] if c else []), *self.bits(x, skip=("kind", "what", "closed")),
                         *([f"答案的依据（{'，'.join(self.bits(c, skip=('result', 'now')))}）"] if c else []), *self.notes(x["id"])])

    def told(self) -> list[tuple[str, str]]:
        """不属于某一条记录的内容，按节排好：(节名, 一行)。都是看完全片才写得出来的。"""
        s, m, out = self.story, self.summary, []
        first = "summary" if m.get("summary") else "so_far"
        for k in dict.fromkeys((first, "sound_picture", "so_far", "recap")):
            v = (self.get(k) or {}).get(k)
            if k == "so_far" != first and k not in self.past:
                continue  # 重写过总述的，边看边写的那份在各段“当时的理解”里都有
            what = "边看边写的总述" if k == "so_far" != first else LABEL[k]
            out += [(TAIL_RECAP if k == "recap" else "总述", f"{k}｜{what}｜{x}") for x in (*rows_of(v), *self.notes(k))]
        out += [("总述的依据", "｜".join(["依据", *self.bits(x)])) for x in m.get("basis") or ()] + [("总述的依据", f"{LABEL[k]}｜{flat(x)}") for k in ("added", "dropped") for x in m.get(k) or ()]
        out += [("疑问", self.ask(x)) for x in (*(s.get("open") or ()), *(s.get("closed") or ()))]
        out += [("看片时更正过的判断", "｜".join([f"{x['win_id']}#更正", *self.bits(x, skip=("win_id",))])) for x in s.get("changed") or ()]
        out += [("前面几部带来的和更正过的要紧事", x) for x in self.numbered("要紧事")]
        f = self.run / "echoes.json"
        out += [("和前情对过的结尾", "｜".join(["呼应", *self.bits(x)])) for x in (load_json(f).get("echoes") if f.exists() else None) or ()]
        out += [(TAIL, x) for x in self.numbered("收尾小传")] + [(TAIL, "｜".join(["人物册里没有的人", who, *([flat(x["life"])] if x.get("life") else []), *self.bits(x, skip=("life",))])) for who, x in self.unplaced]
        return out

    def numbered(self, what) -> list[str]:
        """不写在各段、也不写在人物里的编号条目，连同撤掉的。"""
        mine = lambda j: re.fullmatch(rf"[^#]+#{what}\d*", j)
        return [self.item(j, x) for j, x in self.items.items() if mine(j)] + [f"{j}｜已撤掉，不要当作片中内容｜{self._gone(n)}" for j, n in self.gone.items() if mine(j)]

    def cast_lines(self) -> list[tuple[str, str]]:
        """每人几行：基本情况一行，小传、外貌、声音、备注、关系、猜测每条一行。"""
        out = []
        for i, p in self.people.items():
            line = self.called.get(i) or ()
            turns = " → ".join(f"{n}（{clock(max(t, 0))} 起）" for t, n in line) if len(line) > 1 else ""
            out.append((i, "｜".join([i, self.name(i), *([f"先后叫过：{turns}"] if turns else []), *self.bits(p, skip=("name", "ext")), *self.bits(p.get("ext") or {}), *self.notes(i)])))
            out += [(j, self.item(j, x)) for j, x in self.items.items() if j.startswith(i + "#") and not j.endswith("#收尾小传")]
            out += [(j, f"{j}｜已撤掉，不要当作片中内容｜{self._gone(n)}") for j, n in self.gone.items() if j.startswith(i + "#") and not j.endswith("#收尾小传")]
        for k, what in (("doubts", "是不是同一人，没定"), ("other_ages", "同一人的不同年龄")):
            for x in self.book.get(k) or ():
                out.append((x["a"], "｜".join([x["a"] + "#另一人", f"{what}：{self.name(x['a'])}[{x['a']}] 和 {self.name(x['b'])}[{x['b']}]", *self.bits(x, skip=("a", "b", "people", "at", "score"))])))
        return out

    def item(self, j, x) -> str:
        """人物的一条备注、关系，或一段的一条事实。"""
        own, what = j.split("#")
        head = [j] if what.startswith(("事实", "要紧事")) else [j, self.name(own)]
        main = next((k for k in ("fact", "text", *MANY, "life") if isinstance(x.get(k), str)), None)
        return "｜".join([*head, *([flat(self.plain(x[main]))] if main else []), *self.bits(x, skip=(main, *(["win_id"] if what.startswith("要紧事") else []))), *self.notes(j)])

    def stages(self) -> list[dict]:
        if not hasattr(self, "_stages"):
            f = self.run / "understanding.jsonl"
            self._stages = read_jsonl(f) if f.exists() else []
        return self._stages

    def then(self) -> dict[str, list[str]]:
        """各段看完时新写下的：概述、事实、谁换了称呼、哪些疑问提出或解开，和这一刻揭晓了前面的什么。

        概述一段段改写，大半相同，每句只在头一次出现的那段写，沿用的写明在哪一段。"""
        out, seen = {}, {}
        for u in self.stages():
            w, text = u["win_id"], sentences(u.get("so_far"))
            new = [x for x in text if x not in seen]
            kept = Counter(seen[x] for x in text if x in seen)
            seen |= {x: w for x in new}
            same = f"沿用：{'、'.join(f'{a} 的 {n} 句' for a, n in sorted(kept.items()))}" if kept else ""
            rows = [f"{w}#当时的理解｜" + "｜".join(x for x in (flat("".join(new)), same) if x)] if text else []
            rows += [f"{w}#没有新情况｜{flat(u['no_change'])}"] if u.get("no_change") else []
            rows += [self.item(j, x) for j, x in self.items.items() if j.startswith(w + "#事实")]
            rows += [f"{j}｜已撤掉，不要当作片中内容｜{self._gone(n)}" for j, n in self.gone.items() if j.startswith(w + "#事实")]
            moved = {m["id"]: m["from"] for m in u.get("moves") or () if m.get("kind") == "renamed"}
            for n, p in enumerate((p for p in u.get("people") or () if p.get("basis") or p["id"] in moved), 1):
                was = p.get("before") or moved.get(p["id"])
                rows.append("｜".join([f"{w}#称呼{n}", f"{was} → {p['name']}" if was and was != p["name"] else str(p["name"]), *self.bits({k: p[k] for k in ("level", "sure", "since", "basis") if k in p}), *([f"【这个叫法封存后改过，见 {x}】"] if (x := self.recalled.get(self.book.get("alias", {}).get(p["id"], p["id"]), {}).get(p["name"])) else [])]))
            asked = [f"{what}：{'、'.join(ids)}" for what, k in (("新提出", "opened"), ("解开", "closed")) if (ids := [x["id"] for x in u.get(k) or () if x.get("id")])]
            rows += ["｜".join([f"{w}#疑问", *asked])] * bool(asked)
            out[w] = rows
        for i, v in self.past.items():
            for n in v:
                if n["op"] == "later" and not n.get("ep"):
                    out.setdefault(self.win_at(n["known"]), []).append(f"{self.win_at(n['known'])}#揭晓 {n['id']}｜{clock(n['known'])}｜{'推断，没有定论｜' if n.get('uncertain') else ''}{flat(n['now'])}｜说的是前面的 {i}")
        return out

    def past_id(self, rid):
        """这次修订落在哪一条上。"""
        return next((i for i, v in self.past.items() if any(n["id"] == rid for n in v)), None)

    def words(self, e) -> str:
        """供搜索：这一条里写的字，连同改之前的，不含栏目名和分类。"""
        got = [v for k, v in leaves({k: v for k, v in e.items() if k not in (*WHO, "names", "names_now", "id", "win_id", "anchor_ids", "merged_ids")}) if isinstance(v, str) and k not in CODED]
        for n in self.past.get(e.get("id"), ()):
            got += [str(n.get("now") or "")] + [v for x in (n["before"], n.get("removed") or {}) for k, v in leaves(x) if isinstance(v, str) and k not in CODED] + [self.name(i) for i in _people(n["before"])]
        return " ".join(map(str, got))


def called_in(e) -> list[dict]:
    """这一条和并进来的各段里，记着谁当时叫什么的几张对照。"""
    return [x["names"] for x in (e, *((e.get("ext") or {}).get("parts") or ())) if x.get("names")]


def empty(v) -> bool:
    """没写。写了 false 的是明确说“不是”，不算空。"""
    return v is None or v == "" or v == [] or v == {}


def flat(v) -> str:
    """一条一行：原文里的换行写成 “ / ”。别的一字不动。"""
    return re.sub(r"\s*\n\s*", " / ", str(v or "").strip())


def clock(ms) -> str:
    s, x = divmod(round(ms), 1000)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}.{x:03d}"


def sentences(v) -> list[str]:
    return [x for x in re.split(r"(?<=[。！？\n])", v or "") if x.strip()]


def reworded(old, new) -> list[str]:
    """总述很长，改过哪几句就并排写哪几句，一眼看得出哪句有效。"""
    a, b = sentences(old), sentences(new)
    return [f"原来写“{flat(''.join(a[i:j]))}”，现在写“{flat(''.join(b[k:m]))}”，以现在的为准" if i < j and k < m else f"原来还有“{flat(''.join(a[i:j]))}”，现在去掉了" if i < j else f"现在加了“{flat(''.join(b[k:m]))}”"
            for how, i, j, k, m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if how != "equal"]


def rows_of(v, size=600) -> list[str]:
    """总述太长，读文件的工具会截断，按句子分成几行，次序不变。"""
    out = [""]
    for x in sentences(v):
        if out[-1] and (len(out[-1]) + len(x) > size or out[-1].endswith("\n")):
            out.append("")
        out[-1] += x
    return [x.strip() for x in out if x.strip()]


def leaves(x, k=None):
    """一层层拆到底，给出（字段名, 值）。"""
    if isinstance(x, dict):
        for a, b in x.items():
            yield from leaves(b, a)
    elif isinstance(x, list):
        for b in x:
            yield from leaves(b, k)
    elif not empty(x):
        yield k, x


def own_all(x, own) -> dict:
    return {k: own(v) for k, v in (x or {}).items()}


# ---------------------------------------------------------------- 核查到什么程度

def checked(run) -> str:
    f = Path(run).parent / layout(run).verification
    if not f.exists():
        return "没有登记，当作没核查过"
    x = load_json(f)
    return f"{x['level']}（{x['at'][:10]}，{x['by']}）。核查报告：{x['report']}" + (f"。{x['note']}" if x.get("note") else "")


def set_checked(run, level, report, by, note="", on=None) -> dict:
    """登记核查程度。report 从当前目录写起，要真有这个文件。"""
    if not sealed(run):
        raise HarnessError("这份底稿还没封存", "NOT_SEALED")
    root = next((p for p in Path(__file__).resolve().parents if (p / "AGENTS.md").exists()), Path.cwd())
    if level not in LEVELS or not str(by or "").strip():
        raise HarnessError(f"level 写 {'、'.join(LEVELS)} 之一，by 写谁核查的", "BAD_ARGUMENT")
    if not any((d / report).is_file() for d in (root, Path(run).parent)):
        raise HarnessError(f"找不到核查报告 {report}；从当前目录写起，或者从底稿旁边写起（和底稿目录同一层的文件，只写文件名）", "BAD_ARGUMENT")
    if Path(report).is_absolute():
        report = str(Path(report).relative_to(root)) if Path(report).is_relative_to(root) else report
    if on and not re.fullmatch(r"\d{4}-\d\d-\d\d", on):
        raise HarnessError("日期写成 2027-01-31 这样", "BAD_ARGUMENT")
    row = dict(level=level, report=str(report), by=by, at=on or now(), **(dict(note=note) if note else {}))
    atomic_write(Path(run).parent / layout(run).verification, json.dumps(row, ensure_ascii=False, indent=1) + "\n")
    return row


def now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------- 封存以后添修订

ALLOW = {"target_id", "op", "before", "after", "into", "from", "reason", "at", "shots", "uncertain", "known", "now", "by"}
OPS = ("edit", "later", "add", "retract", "merge", "split", "swap")


def ms(v):
    """时间可以写毫秒，也可以照抄最终稿里的 时:分:秒.毫秒。"""
    if isinstance(v, str) and (m := re.fullmatch(r"(\d+):([0-5]\d):([0-5]\d)(?:\.(\d{1,3}))?", v.strip())):
        return (int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])) * 1000 + int((m[4] or "0").ljust(3, "0"))
    return v


def _values(f, x, track=None) -> dict:
    """照抄最终稿写法的值换回底稿的写法：称呼换成编号，中文选项换回代码，时间换成毫秒。"""
    rules, out = schema.COMMON | schema.FIELDS.get(track, {}), {}
    for k, v in x.items():
        rule = rules.get(k)
        many, one = isinstance(rule, list), rule[0] if isinstance(rule, list) else rule
        back = {SAY.get(c, c): c for c in one} if isinstance(one, tuple) else {}
        fix = (lambda y: f.whose(y) if isinstance(y, str) else y) if k in WHO else (lambda y: back.get(y, y) if isinstance(y, str) else y)
        out[k] = ms(v) if k in TIMES else [fix(y) for y in v] if many and isinstance(v, list) else fix(v)
    return out


def _quote(old, new, said, label) -> tuple[str, str | None]:
    """原话要和现在写的一字不差。抄整栏，after 就是整栏的新写法；只抄其中一句，after 就只换这一句。"""
    if said in (old, flat(old)):
        return new, None
    if isinstance(said, str) and said and old.count(said) == 1:
        return old.replace(said, new), None
    many = isinstance(said, str) and said and old.count(said) > 1
    return new, f"{label} 的原话" + ("没写" if not said else "出现了不止一次，抄长一点" if many else "对不上") + ("" if many else f"。现在写的是“{old[:200]}{'…' if len(old) > 200 else ''}”")


RECALL = "这里写的是他那一刻的叫法，换名字不会变。那时观众已经认得出他的，改中途的叫法：target_id 写人物编号，before 和 after 只写 called；那时还认不出的，不用改"


def _recognised(f, r, i, was, new, ext) -> str | None:
    """改中途的叫法，要那一刻的观众已经认得出他。看片时就对上了的，直接收；没对上的，要写明凭哪一刻的什么。"""
    if "now" in r:
        return "now 只有 later 才写"
    rows = sorted((e for e in f.rows.values() if any(x.get(i) == was for x in called_in(e)) or f.old and i in {f.book["alias"].get(p, p) for p in _people(e)} and f.called_at(i, e["start_ms"]) == was), key=lambda e: e["start_ms"])
    blind = [e for e in rows if f.seen_as(i, was, e, new) is None]
    first = (blind or rows or [dict(start_ms=next((t for t, n in f.called.get(i, ()) if n == was), 0))])[0]["start_ms"]
    known, by = r.get("known"), str(r.get("by") or "").strip()
    if known is None and not by:
        if rows and not blind:
            return None
        t = next((t for t, n in f.called.get(i, ()) if n == new and t > first), None)
        when = f"要到 {clock(t)} 才认出他是 {new}" if t is not None else f"到最后收尾才认出他是 {new}" if new == f.name(i) else f"他没有登记过“{new}”这个叫法"
        return f"{clock(first)} 看片时还没认出来，{when}。观众那时也认不出的，不改叫法，用 later 写后来揭晓。观众那时已经认得出、只是看片时没认出的，加写 known（哪一刻，要早于 {clock(first)}）和 by（那一刻的什么，如人名条、有人喊他名字）"
    m = re.fullmatch(r"(?:(S\d+E\d+|V\d+) )?(\S+)", known.strip()) if isinstance(known, str) else None
    ep, at = (m[1], ms(m[2])) if m else (None, known)
    if not by or not isinstance(at, (int, float)) or isinstance(at, bool) or at < 0:
        return "known 和 by 要一起写：known 是哪一刻，如 0:04:05.000，前面某一集的写成 S01E02 0:12:03；by 是那一刻的什么，如人名条、有人喊他名字"
    if ep:
        own, order = Path(f.run).resolve().parent.name, lambda x: [int(n) for n in re.findall(r"\d+", x)]
        if re.sub(r"\d+", "", own) != re.sub(r"\d+", "", ep) or order(ep) >= order(own):
            return f"known 前面的集号要在这部（{own}）前面；就在这部里的，不写集号"
        ext["ep"] = ep
    elif at >= first:
        return f"known {clock(at)} 不早于最早要改的那条（{clock(first)}）。那时还认不出的，用 later"
    ext |= dict(known=at, by=by)
    return None


def _one(f, r, i, rid) -> tuple[dict | None, list[str]]:
    """把一条写好的修订查一遍，补成要存的样子。只查写法、编号和原话，不管改得对不对。"""
    op, reason, src = r.get("op"), str(r.get("reason") or "").strip(), r.get("from")
    if extra := set(r) - ALLOW:
        return None, [f"不认识 {sorted(extra)}；能写的是 {sorted(ALLOW)}"]
    if op not in OPS:
        return None, [f"op 写 {'、'.join(OPS)} 之一"]
    if not reason:
        return None, ["reason 要写依据"]
    row = dict(id=rid, target_id=i, op=op, reason=reason)
    if op == "retract" and OWN.fullmatch(str(i)):
        return (row, []) if any(x.get("id") == i for x in revisions(f.run)) else (None, [f"没有编号是 {i} 的修订"])
    back = {SAY[x]: x for x in schema.COMMON["evidence"][0]}
    src = [back.get(x, x) for x in ([src] if isinstance(src, str) else src or ())]
    if not src or set(src) - set(back.values()):
        return None, [f"from 写凭什么，一项或一列：{'、'.join(back)}"]
    row["ext"] = {"from": src}
    if r.get("uncertain") not in (None, True, False):
        return None, ["uncertain 写 true 或 false"]
    guess = r.get("uncertain") or isinstance(r.get("after"), dict) and (r["after"].get("uncertain") is True or isinstance(r["after"].get("closed"), dict) and r["after"]["closed"].get("result") == "likely")
    if "inferred" in src and not guess:
        return None, ['凭推断的，要写 "uncertain": true']
    if guess:
        row["ext"]["uncertain"] = True
    undo = None
    if op == "later" and CHANGE.fullmatch(str(i)):
        undo, i = i, f.past_id(i)
        if i not in f.rows:
            return None, [f"没有编号是 {undo} 的改动，或者它改的不是镜头、画面、台词、声音"]
        row["target_id"] = i
    if THEN.fullmatch(str(i)):
        return None, ["各段“当时的理解”暂时不能改，那一栏留着看完那一段时的原话。相关的镜头、台词、事实照常改，全片的总述用 target_id so_far"]
    old = f.get(i) if op != "add" else {}
    if op == "edit" and isinstance(r.get("after"), dict) and "track" in (old or {}) and (w := set(r["after"]) & (schema.PROGRAM | {"track"})):
        return None, [f"{sorted(w)} 由程序写"]
    if old is None:
        return None, [f"没有编号是 {i} 的内容" + ("，它已经撤掉或并走了" if i in f.gone else "")]
    said, new, bad = r.get("before") or {}, r.get("after") or {}, []
    if op == "edit" and i in f.people and isinstance(new, dict) and "called" in new:
        was = said.get("called") if isinstance(said, dict) else None
        if set(new) | set(said) != {"called"}:
            return None, ["改中途的叫法，单独写一条，before 和 after 都只写 called"]
        if was not in f.used(i):
            return None, [f"called 的原话写要改的那个叫法，一字不差。他中途用过的有：{'、'.join(sorted(f.used(i))) or '没有'}。现在的称呼用 name 改"]
        if not isinstance(new["called"], str) or not new["called"].strip() or new["called"].strip() == was:
            return None, ["after 的 called 写对的叫法"]
        row |= dict(after=dict(called=new["called"].strip()), before=dict(called=was))
        if why := _recognised(f, r, i, was, row["after"]["called"], row["ext"]):
            return None, [why]
        return (None, [why]) if (why := f._apply(row)) else (row, [])
    if op == "later":
        return _later(f, r, i, old, row, undo)
    if wrong := {"known", "now", "by"} & set(r):
        return None, [f"{sorted(wrong)} 只有 later 才写"]
    if op == "swap":
        a, b = (f.whose(x) if isinstance(x, str) else None for x in (r.get("before"), r.get("after")))
        if a not in f.book.get("alias", {}) or b not in f.book.get("alias", {}):
            return None, ["swap 的 before、after 各写一个人现在的称呼或编号；称呼有重名就写编号。人没认错、只是中途的叫法不对的，用 edit 改 called"]
        same = lambda x: f.book["alias"].get(x, x) == f.book["alias"][a]
        new = {k: [b if same(x) else x for x in v] if isinstance(v, list) else b for k in WHO if (v := old.get(k)) and any(map(same, v if isinstance(v, list) else [v]))}
        if not new:
            return None, [f"这一条里没有记 {f.name(a)}"]
        if same(b):
            return None, [f"before 和 after 是同一个人（{f.name(a)}）。{RECALL}"]
        new, said, row["op"] = {k: list(dict.fromkeys(v)) if isinstance(v, list) else v for k, v in new.items()}, {k: old[k] for k in new}, "edit"
    if not isinstance(said, dict) or not isinstance(new, dict):
        return None, ["before 和 after 都写成 {字段: 内容}"]
    track = old.get("track") or new.get("track")
    if op == "split":
        if track != "shot":
            return None, ["只有镜头能拆"]
        cuts, shots = [ms(x) for x in (r["at"] if isinstance(r.get("at"), list) else [r.get("at")])], r.get("shots")
        if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in cuts) or cuts != sorted(set(cuts)) or not all(old["start_ms"] < x < old["end_ms"] for x in cuts):
            return None, [f"at 写在哪一刻切开，全片时间，要在 {clock(old['start_ms'])}–{clock(old['end_ms'])} 里面，几刀就从早到晚写一列"]
        if not isinstance(shots, list) or len(shots) != len(cuts) + 1 or not all(isinstance(x, dict) and str(x.get("observation") or "").strip() for x in shots):
            return None, [f"shots 要正好 {len(cuts) + 1} 段，每段写 observation"]
        if any({"start_ms", "end_ms"} & set(x) for x in shots):
            return None, ["shots 里不写起止，程序按 at 算"]
        edge = [old["start_ms"], *cuts, old["end_ms"]]
        shots = [dict(start_ms=a, end_ms=b, **_values(f, x, "shot")) for a, b, x in zip(edge, edge[1:], shots)]
        new, row["op"] = shots[0], "edit"
        row["ext"]["split"] = shots[1:]
        _, wrong = _quote(old["observation"], "", said.get("observation"), "observation")
        bad += [wrong] if wrong else []
    else:
        new = _values(f, new, track)
        if op == "add" and "track" in new:
            new = dict(time_source="model", tol_ms=fill.TOL_MS["model"]) | new
            if not all(isinstance(new.get(k), (int, float)) for k in ("start_ms", "end_ms")):
                return None, ["新添的记录要写 start_ms 和 end_ms"]
        if op == "edit" and not new:
            return None, ["after 是空的"]
        if op in ("retract", "merge"):
            keys = [k for k in old if isinstance(old[k], str) and k in QUOTE]
            if not any(k in said for k in keys):
                bad.append(f"before 要抄原话，写 {' 或 '.join(keys)}")
        for k in {**new, **said} if op != "swap" else ():
            was = (f.get(r.get("into")) or {}).get(k) if op == "merge" and k in new else old.get(k)
            if op == "add":
                continue
            if k in WHO and k in said:
                if _values(f, {k: said[k]}, track)[k] != was:
                    bad.append(f"{k} 的原话对不上，现在写的是 {f.say(k, was, old) or '空着'}")
            elif isinstance(was, str) and was and (k not in CODED or k == "speaker_id") and (op != "merge" or k in said):
                got, wrong = _quote(was, new.get(k) if isinstance(new.get(k), str) else "", said.get(k), k)
                if wrong:
                    bad.append(wrong)
                elif k in new and isinstance(new[k], str):
                    new[k] = got
            elif k in said and not isinstance(was, str) and _values(f, {k: said[k]}, track)[k] != was and not (empty(was) and empty(said[k])):
                bad.append(f"{k} 的原话对不上，现在写的是 {f.say(k, was, old) if not empty(was) else '空着'}")
    if op == "merge":
        row["into"] = r.get("into")
    if op == "edit" and not bad:  # 写了等于没改的，收下只会留一条空的“改过”
        who = lambda v: [who(x) for x in v] if isinstance(v, list) else f.book.get("alias", {}).get(v, v) if isinstance(v, str) else v
        now = lambda k: old.get(k) if k != "ext" or not isinstance(new[k], dict) else {a: (old.get("ext") or {}).get(a) for a in new[k]}
        same = [k for k in new if (who(new[k]) == who(now(k)) if k in WHO else new[k] == now(k)) or empty(new[k]) and empty(now(k))]
        if alike := [k for k in same if k in WHO and not empty(new[k]) and flat(r["after"].get(k)) not in (flat(old.get(k)), flat(f.say(k, old.get(k), old)))]:
            return None, [f"{'、'.join(alike)} 换了写法，人还是同一个。{RECALL}"]
        if len(same) == len(new) and not (guess and track and not old.get("uncertain")):
            return None, ["after 和现在写的一样，没有改动"]
    if guess and track and row["op"] in ("edit", "add"):
        new = {"uncertain": True} | new
    row |= dict(after=new) if new or op == "add" else {}
    bad += _shape(f, row, i, old, new, track) if not bad else []
    if bad:
        return None, bad
    to = f.get(row.get("into")) if op == "merge" else old
    row["before"] = {k: to.get(k) for k in new}
    if why := f._apply(row):  # f 是临时算的一份，套上去，后面几条接着它查
        return None, [why]
    return row, []


def _later(f, r, i, old, row, undo=None) -> tuple[dict | None, list[str]]:
    """后来才揭晓的：正文不动，旁边写明哪一刻才知道、知道了什么。"""
    if extra := {"after", "into", "at", "shots", "by"} & set(r):
        return None, [f"later 不改正文，不写 {sorted(extra)}；揭晓了什么写在 now 里"]
    if i in TEXTS or i.endswith("#收尾小传") or "track" not in old and "#" not in i and i not in f.people:
        return None, ["总述、疑问的答案、看完整部后写的小传和小结本来就是看完才写的，用 edit 改；later 用在镜头、画面、台词、声音、人物和事实上"]
    if not isinstance(r.get("now"), str) or not r["now"].strip():
        return None, ["now 写后来知道了什么，一句话"]
    m = re.fullmatch(r"(?:(S\d+E\d+|V\d+) )?(\S+)", r["known"].strip()) if isinstance(r.get("known"), str) else None
    ep, known = (m[1], ms(m[2])) if m else (None, r.get("known"))
    if not isinstance(known, (int, float)) or isinstance(known, bool):
        return None, ["known 写哪一刻才知道：全片时间，如 0:04:05.000；在后面某一集才知道的，前面写集号，如 S01E06 0:12:03"]
    if ep:
        own, order = Path(f.run).resolve().parent.name, lambda x: [int(n) for n in re.findall(r"\d+", x)]
        kind = lambda x: re.sub(r"\d+", "", x)
        like = own if re.fullmatch(r"S\d+E\d+|V\d+", own) and kind(own) == kind(ep) else "S01E01"
        ep = "".join(f"{a}{int(n):0{len(w)}d}" for (a, n), w in zip(re.findall(r"(\D)(\d+)", ep), re.findall(r"\d+", like)))  # S1E8 写成 S01E08，和目录一致
        if re.fullmatch(r"S\d+E\d+|V\d+", own):
            if kind(own) != kind(ep):
                return None, [f"集号和这部的写法不同，这部是 {own}"]
            if order(ep) < order(own):
                return None, [f"{ep} 在这部（{own}）前面；看这部之前就知道的，用 edit"]
            ep = None if order(ep) == order(own) else ep  # 写的就是这部，照全片时间查
        far = _end(Path(f.run).resolve().parents[1] / ep / Path(f.run).name) if ep else None
        if far is not None and known > far:
            return None, [f"known {clock(known)} 超出 {ep}（{clock(far)}）"]
    if known < 0:
        return None, ["known 不能是负数"]
    if not ep:
        start = old.get("start_ms", old.get("ms", 0)) if "track" in old or "ms" in old and "win" not in old else 0
        if known <= start:
            return None, [f"known {clock(known)} 不晚于这一条（{clock(start)}）；当时就能知道的，用 edit"]
        if f.end is not None and known > f.end:
            return None, [f"known {clock(known)} 超出全片（{clock(f.end)}）"]
    if any(x["op"] == "later" and (x["known"], x.get("ep"), flat(x["now"])) == (known, ep, flat(r["now"].strip())) for x in f.past.get(i, ())):
        return None, ["这一条后来揭晓已经写过了，一字不差"]
    if undo:
        n = next(x for x in f.past[i] if x["id"] == undo)
        part = lambda k: {a: (old.get("ext") or {}).get(a) for a in n["after"][k]} if k == "ext" else old.get(k)
        if n["op"] != "edit" or n.get("split") or n.get("undone"):
            return None, [f"{undo} 没有改正文，或者已经退回过"]
        one = lambda v: [one(x) for x in v] if isinstance(v, list) else f.book.get("alias", {}).get(v, v) if isinstance(v, str) else v  # 同一个人在各段编号不同
        if any(one(part(k)) != one(v) for k, v in n["after"].items()):
            return None, [f"{undo} 改过的地方后来又改了。先处理后面那次，或者用 edit 改回当时的写法，再另加一条 later"]
        row["after"] = {k: {a: (v or {}).get(a) for a in n["after"]["ext"]} if k == "ext" else v for k, v in ({k: n["before"].get(k) for k in n["after"]}).items()}
        row |= dict(now=r["now"].strip(), before={k: old.get(k) for k in row["after"]})
        row["ext"] |= dict(known=known, undo=undo, **(dict(ep=ep) if ep else {}))
        return (None, [why]) if (why := f._apply(row)) else (row, [])
    said = r.get("before")
    keys = [k for k in old if isinstance(old[k], str) and k in QUOTE]
    if not isinstance(said, dict) or not set(said) & set(keys) or set(said) - set(old):
        return None, [f"before 要抄原话，免得指错条，写 {' 或 '.join(keys)}"]
    if bad := [w for k, v in said.items() if isinstance(old[k], str) and (w := _quote(old[k], "", v, k)[1])]:
        return None, bad
    row |= dict(now=r["now"].strip(), before=said)
    row["ext"] |= dict(known=known, **(dict(ep=ep) if ep else {}))
    return (None, [why]) if (why := f._apply(row)) else (row, [])


def _end(run) -> float | None:
    """这份底稿的片子到哪一刻结束；没有回执的返回 None。"""
    got = [load_json(x) for x in Path(run).glob("receipts/w*.json")]
    return max((x["origin_ms"] + x["local_dur_ms"] for x in got if x.get("origin_ms") is not None), default=None)


def _after(f, row, old) -> str | None:
    """依据的时间晚于这条记录，却直接改了正文：提醒一句，不拦。"""
    if "called" in (row.get("after") or {}):
        was = row["before"]["called"]
        if left := [e["id"] for e in f.rows.values() if was in str(e.get("text")) + str(e.get("observation"))]:
            return f"正文里还写着“{was}”的有 {len(left)} 条，要另写 edit：{'、'.join(left)}"
        return None
    if "track" not in old or row["op"] != "edit" or not set(row.get("after") or {}) - {*TIMES, "tol_ms", "time_source"}:
        return None
    say, late = row["reason"], []
    late += [ms(x) for x in re.findall(r"\d+:\d\d:\d\d(?:\.\d+)?", say)]
    late += [float(x) * 1000 for run in re.findall(r"((?:\d+(?:\.\d+)?\s*[、和，,到至-]?\s*)+)秒", say) for x in re.findall(r"\d+(?:\.\d+)?", run)]
    wins = [w for w in re.findall(r"w\d{4}", say) if w > max(old["win_id"], f.win_at(old["end_ms"]))]
    late = [x for x in late if x > old["end_ms"] + 1000 and (f.end is None or x <= f.end)]
    new = {f.book["alias"].get(x, x) for x in _people(row["after"]) if x not in _people(row["before"]) and x not in schema.NOBODY}
    if early := sorted(x for x in new if f.called.get(x) and f.called[x][0][0] > old["end_ms"]):
        return f"{'、'.join(map(f.name, early))} 要到 {clock(min(f.called[x][0][0] for x in early))} 才登记。看到这一刻的观众还不知道是谁的，要改用 later"
    if late or wins:
        return f"理由里提到 {'、'.join([*map(clock, late), *wins])}，比这条（到 {clock(old['end_ms'])}）晚。看到这一刻的观众还不知道的，要改用 later；当时就写错了的，不用管"


QUOTE = ("text", "observation", "fact", "life", "is", "name", "appearance", "voice")
TEXT = dict(what=str, why=str, who=list, kind=str, win_id=str)
ITEMS = dict(备注=dict(text=str, about=str), 关系={"to": str, "is": str, "wrong": bool}, 猜测=dict(name=str), 外貌=dict(appearance=str), 声音=dict(voice=str), 小传=dict(life=str), 收尾小传=dict(life=str), 事实=dict(fact=str, key=bool), 要紧事=dict(fact=str, key=bool))
SEEN = {"ms": float, "from": str, "what": str, "win": str, "win_id": str}
PERSON = dict(name=str, called=str, age_group=str, former=list, names_heard=list, note=str, level=str, sure=str)


def _shape(f, row, i, old, new, track) -> list[str]:
    """改完以后字段还合不合规。"""
    op, bad = row["op"], []
    if track:
        if op in ("add", "edit") and (w := set(new) & (schema.PROGRAM | ({"track"} if op == "edit" else set()))):
            bad.append(f"{sorted(w)} 由程序写")
        base = f.rows.get(f.home.get(row.get("into"), row.get("into"))) if op == "merge" else old
        if base is None:
            return ["into 指的那一条不存在"]
        if op == "merge" and base["track"] != track:
            return [f"只有同一类的才能并：这一条是{KIND[track]}，into 是{KIND[base['track']]}"]
        # 只在封存后的修订指定本句称呼。保留人物编号、出镜和嘴形证据。
        ext = new.get("ext") if isinstance(new.get("ext"), dict) else {}
        if "speaker_as" in ext:
            if track != "speech" or op != "edit" or base.get("speaker_id") in schema.NOBODY or "speaker_id" in new:
                bad.append("本句称呼只用于已登记说话人的台词，换人请另改 speaker_id")
            if not isinstance(ext["speaker_as"], str) or not ext["speaker_as"].strip():
                bad.append("speaker_as 要写本句的称呼")
        if "speaker_id" in new and (base.get("ext") or {}).get("speaker_as"):
            bad.append("这句另写过称呼，换人前先撤回那条称呼修订")
        had = {(k, why) for _, k, why in schema.check_event(base, stored=True)} if base else set()
        for x in (new, *(row["ext"].get("split") or ())):
            e = base | {k: f.plain(v) for k, v in x.items()}
            bad += [f"{k}：{why}" for _, k, why in schema.check_event(e, stored=op != "add") if (k, why) not in had]
            if isinstance(e.get("start_ms"), (int, float)) and isinstance(e.get("end_ms"), (int, float)) and e["start_ms"] >= e["end_ms"]:
                bad.append(f"开始 {clock(e['start_ms'])} 不早于结束 {clock(e['end_ms'])}")
            if f.end is not None and {"start_ms", "end_ms"} & set(x) and isinstance(e.get("end_ms"), (int, float)) and (e["end_ms"] > max(f.end, base.get("end_ms", 0)) + 100 or e["start_ms"] < 0):
                bad.append(f"起止 {clock(max(e['start_ms'], 0))}–{clock(e['end_ms'])} 超出全片（{clock(f.end)}）")
            bad += [f"{p} 没有登记在人物册里，或者有重名；写编号{'。只知道身份的，speaker_id 写 unknown，身份写在 ext 的 role 里' if p[:1] == '[' else ''}" for p in _people(x) if f.book.get("alias", {}).get(p, p) not in f.book.get("labels", {})]
        return bad
    what = "" if i in TEXTS or i in f.people else "疑问" if i == "疑问" or "#" not in str(i) else re.sub(r"x?\d+$", "", i.split("#")[1])
    allow = {i: str} if i in TEXTS else PERSON if i in f.people else TEXT | dict(closed=dict) if what == "疑问" else ITEMS.get(what, {}) | (SEEN if what not in ("外貌", "声音", "小传", "收尾小传") else {})
    if w := set(new) - set(allow):
        return [f"{i} 不能写 {sorted(w)}，能写的是 {sorted(allow)}"]
    bad += [f"{k} 的写法不对，或者是空的" for k, v in new.items() if not isinstance(v, (int, float) if allow[k] is float else allow[k]) or allow[k] is str and not v.strip()]
    must = dict(疑问=("what", "why"), 备注=("text",), 关系=("to", "is"), 猜测=("name",), 外貌=("appearance",), 声音=("voice",), 小传=("life",), 事实=("fact",)).get(what, ()) if op == "add" else ()
    bad += [f"新添的要写 {k}" for k in must if k not in new]
    c = new.get("closed")
    if c is not None and (not isinstance(c, dict) or c.get("result") not in ("confirmed", "likely", "overturned", "answered", "dropped") or not str(c.get("now") or "").strip() or set(c) - {"result", "now", *SEEN}):
        bad.append('closed 写 {"result": "likely 等", "now": "答案"}；result 是 answered 有答案、likely 多半、confirmed 证实了、overturned 原来想错了、dropped 片中没交代；还能写 ' + "、".join(SEEN))
    return bad


def _would_lose(run, rows) -> list[str]:
    """照这些修订生成，最终稿会缺什么。"""
    from .final_check import missing
    return missing(run, markdown(Final(run, rows)), rows)


def revise(run, rows, who, hints=None) -> list[dict]:
    """往修订记录末尾添几条。编号、时间由程序填；有一条不合规就一条都不收。写法见《怎么写修订》。hints 传一个空列表，收提醒。"""
    if not sealed(run):
        raise HarnessError("这份底稿还没封存。看片途中的改动写在答卷的 fixes 里，收尾时写 $RUN/revisions.jsonl", "NOT_SEALED")
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        raise HarnessError("写成一列，每条一个 {…}，写法见《怎么写修订》", "REVISION_FORMAT")
    if not str(who or "").strip():
        raise HarnessError("写明是谁改的", "REVISION_FORMAT")
    paths = layout(run)
    with alone(Path(run).parent / paths.corrections):
        f, bad, out = Final(run), [], []
        n = max([0, *(int(r["id"][1:]) for r in revisions(run) if re.fullmatch(r"x\d+", str(r.get("id"))))])
        for k, r in enumerate(rows, 1):
            ids = r["target_id"] if isinstance(r.get("target_id"), list) else [r.get("target_id")]
            if paths.language == "en":
                ids = [item_id(i, internal=True) for i in ids]
            if not ids or r.get("op") != "add" and not all(isinstance(i, str) and i for i in ids) or len({*map(str, ids)}) < len(ids):
                bad.append(f"第 {k} 条：target_id 写一个编号，或一列不重复的编号，不能空着")
                continue
            for i in ids:
                n += 1
                was = f.get(i) if isinstance(i, str) else None
                row, why = _one(f, r, i, f"x{n}")
                if row and hints is not None and was and (tip := _after(f, row, was)):
                    hints.append(f"第 {k} 条（{i}）：{tip}")
                bad += [f"第 {k} 条（{i or r.get('op')}）：{x}" for x in why]
                if row:
                    out.append(row | dict(producer=who, at=now()))
        if bad:
            raise HarnessError("一条都没收：\n" + "\n".join(bad), "REVISION_FORMAT")
        g = Path(run).parent / paths.corrections
        before, after = revisions(run), [*revisions(run), *out]
        if lost := _would_lose(run, after):  # 写入时就查，不留到生成那一步才坏
            had = _would_lose(run, before)
            if lost := [x for x in lost if x not in had]:
                raise HarnessError(f"一条都没收：写进去以后，最终稿会缺 {len(lost)} 项。多半是这种改法程序还不支持，不要硬改，把这几条列出来交给人：\n" + "\n".join(lost[:10]), "REVISION_FORMAT")
        atomic_write(g, jsonl([*(read_jsonl(g) if g.exists() else ()), *out]))
    return out


def related(run, word) -> list[str]:
    """一处错牵连哪些条目：记了这个人的，和正文写到这几个字的。只列出来，改不改由写修订的 AI 定。"""
    f = Final(run)
    who, out = f.whose(word), []
    who = f.book.get("alias", {}).get(who, who)
    for e in sorted(f.rows.values(), key=lambda e: e["start_ms"]):
        at = [LABEL[k] for k in WHO if any(f.book.get("alias", {}).get(x, x) == who for x in _people({k: e.get(k)}))]
        at += ["正文"] if word in " ".join(str(v) for k, v in leaves({k: v for k, v in e.items() if k not in WHO and k not in ("names", "names_now")})) else []
        if at:
            out.append(f"{e['id']}｜在{'、'.join(at)}里｜" + "｜".join(f.record(e)[1:4]))
    more = [x for _, x in f.told()] + [x for _, x in f.cast_lines()] + [x for v in f.then().values() for x in v if "#当时的理解｜" not in x]
    return out + [x for x in more if word in x or x.split("#")[0] == who]


# ---------------------------------------------------------------- 写成文件

HOW = """# 最终稿

由程序把底稿和修订记录合成，不要直接改；发现错了添一条修订，再生成一次。格式见《最终稿格式》，写修订见《怎么写修订》。

- **先是各段，按片子的先后写。每行【…】以前的内容，都是片子放到那一刻就能知道的。** 后来才揭晓的身份、名字和谜底，写在同一行的【后来揭晓 …】里，带着从哪一刻起才知道。只想知道“看到这里时知道什么”，就不看【…】。
- 各段之后是总述、疑问的答案、看完整部后写的小传和小结、人物，看完全片才写得出来，**会提前透露后面的情节**。
- 每段先是一条条记录，再是“当时的理解”、新的事实、换过的称呼和揭晓了什么：都是看完这一段才有的。
- 一条一行，行首是编号；各栏用“｜”隔开，写成“名称：内容”。时间是 时:分:秒.毫秒，从片头算。
- 当时就写错了的，正文是改正后的说法，同一行末尾有【改过 …】，写着原话、理由和谁改的。
- “拿不准”“多半”“推断”照原样留着，就是没有定论。没写的栏目，就是底稿里空着。
- “当时的理解”留着看完那一段时的原话，暂时不能改，可能含后来已经查出的旧错；以各条记录、总述和疑问的答案为准。"""

LATE = "看完全片才知道的"


def markdown(f) -> str:
    usual = "；".join(f"{KIND[t]} 时间来源 {SAY.get(f.usual['time_source'][t], f.usual['time_source'][t])}，误差 {f.usual['tol_ms'][t]} 毫秒" for t in KIND if t in f.usual["tol_ms"])
    n = {x["id"] for v in (*f.past.values(), f.gone.values()) for x in v}
    top = [*HOW.split("\n"), f"- 没写时间来源和误差的记录：{usual or '（没有记录）'}。",
           f"- 共 {len(f.rows)} 条记录，{len(n)} 处修订。", f"- **核查程度：{checked(f.run)}**"]
    overlaps = sum(bool(e.get("overlap_unconfirmed")) for e in f.rows.values())
    unclear = sum(bool(e.get("uncertain") or e.get("uncertain_note")) for e in f.rows.values() if e["track"] == "speech")
    if overlaps or unclear:
        top.append(f"- **引用前请留意：两段重叠处没对上的记录 {overlaps} 条，标了拿不准的台词 {unclear} 条。** 两者可能重合，记录数不等于说话次数。")
    top.extend([*(f"- **看完整部后写的{x}。**" for x in f.absent), ""])
    if f.skipped:
        top += ["## 没套上的修订", "", *(f"- {x['id']}｜{x['target_id']}｜{x['why']}｜{flat(x.get('reason'))}｜{'，'.join(f.bits(x.get('after') or {}))}" for x in f.skipped), ""]
    body = []
    then, rows = f.then(), {}
    for e in f.rows.values():
        rows.setdefault(e["win_id"], []).append((e["start_ms"], list(KIND).index(e["track"]), f.line(e)))
    for i, x in f.gone.items():
        if x["op"] == "retract" and "track" in x["removed"]:
            e = x["removed"]
            rows.setdefault(e["win_id"], []).append((e["start_ms"], 9, f"{i}｜已撤掉，不要当作片中内容｜" + f._gone(x)))
    where = []
    for w in sorted({*rows, *then, *f.receipts}):
        r = f.receipts.get(w) or {}
        a = r.get("origin_ms")
        here = [y for x in rows.get(w, ()) for y in [x]]
        lost = [f"没有听到声音：{flat(str(r['no_audio']))}"] if r.get("no_audio") else []
        lost += [f"{dict(video='画面', audio='声音').get(k, k)}没看到或没听到的局部毫秒：{v}" for k, v in (r.get("gaps") or {}).items() if v]
        body += ["", f"## {w}" + (f"｜{clock(a)}–{clock(a + r['local_dur_ms'])}｜回看时局部毫秒 = 全片毫秒 − {round(a)}" if a is not None else ""), ""]
        where.append((w, len(body) - 1, f"{clock(a)}–{clock(a + r['local_dur_ms'])}" if a is not None else "", len(here)))
        body += [f"- {x}" for x in (*lost, *(x[2] for x in sorted(here)), *then.get(w, ()))]
    body += ["", f"# {LATE}", "", "从这里往下会提前透露后面的情节。"]
    parts = {}
    for sec, x in [*f.told(), *(("人物", x) for _, x in f.cast_lines())]:
        parts.setdefault(sec, []).append(f"- {x}")
    for sec, x in parts.items():
        body += ["", f"## {sec}", ""]
        where.append((sec, len(body) - 1, LATE, len(x)))
        body += x
    head = [*top, "## 目录", "", "各部分从第几行开始，可以按行分段读。", ""]
    at = len(head) + len(where)
    return "\n".join([*head, *(f"- 第 {at + n} 行｜{w}｜{t}｜{k} 条" for w, n, t, k in where), *body]) + "\n"


def write(run, out=None) -> dict:
    """生成最终稿。先核对没有丢东西，缺了就不写。底稿目录里一个字节都不动。"""
    paths = layout(run)
    run, out = Path(run).resolve(), Path(out or Path(run).parent / paths.folder).resolve()
    if out == run or run in out.parents or out in run.parents:
        raise HarnessError("最终稿要写到底稿以外的单独目录", "BAD_ARGUMENT")
    if (out / "receipts").exists() or any((out / name).exists() for name in MANIFESTS):
        raise HarnessError(f"{out.name} 里放着别的东西，换一个目录", "BAD_ARGUMENT")
    from .final_check import early, missing  # 核对自己读底稿，不用这边读出来的

    f = Final(run)
    text = markdown(f)
    if lost := missing(run, text):
        raise HarnessError(f"最终稿缺了 {len(lost)} 项，没有写出来：" + "；".join(lost[:10]), "FINAL_INCOMPLETE")
    early_count = len(early(run, text))
    revisions_count = len({x["id"] for v in (*f.past.values(), f.gone.values()) for x in v})
    absent = f.absent
    if paths.language == "en":
        from . import english
        absent = english.absent(f.absent)
        text = english.render(f, revisions_count)
    atomic_write(out / paths.document, text)
    lines = text.split("\n")
    return dict(out=str(out / paths.document), records=len(f.rows), revisions=revisions_count, skipped=f.skipped, missing=0, absent=absent, early_names=early_count,
                kb=round(len(text.encode()) / 1024), lines=len(lines), longest=max(map(len, lines)))

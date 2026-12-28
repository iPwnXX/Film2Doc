"""填答卷的帮手：给用脚本写答卷的模型用，省掉重复的括号和字段名。用法印在 HELP 里，`python3 -m core.answer` 看。"""
import inspect
import os
import re
import sys
from pathlib import Path

from . import cut_review, fill, gates, lips, loudness, schema, workplan
from .common import HarnessError, dump_json, load_json, read_jsonl

# 写成普通字符串：工作区里的底座会去掉说明文字，写在文件头的话，看片的模型读不到
HELP = """填答卷的帮手：给用脚本写答卷的模型用，省掉重复的括号和字段名。

只管排版。内容、依据、判断都要自己写，帮手不会替你填：没写 evidence 就是没写，没看嘴形就不要写 lips。
字段和规则仍以调用卡为准，交卷时照常检查。

    from core.answer import Answer
    a = Answer("w0002")                          # 底稿目录取自 $RUN
    a.heard_whole()                              # 整窗都送听过才写
    a.cut("c0003", "室内，{Hank} 在桌边", "街上，车开过")     # 确认；a.cut("c0004", …, action="reject", reason="只是人走过")
    a.person("Hank", "name", same_as="Hank", why="同一张脸", face_ref=["F2"], seen=[a.face(1200, "left", [0.3, 0.35, 0.2], "短发")])
    a.shot(0, "c0003", "{Hank} 坐在桌边", ["Hank"], shot_size="中景")   # 起止可以写切点编号；"end" 是这一窗的末尾
    a.shot("c0004", "c0031", "一连串快切：……", quick_cuts=27)       # 快到逐刀写没有意义时成组；头尾两刀仍用 a.cut 写，里面看清的重要画面各写一条 a.see
    a.say(900, 2100, "Hank", "Where's the boat?", ["heard", "seen"], visibility="on", lips="moving")
    a.say(2600, 3000, "Hank", "Hey!", ["heard"], visibility="on", lips="unclear", uncertain=True, uncertain_note="背着身，屋里只有他")   # 看不清嘴、仍算他说的，要写凭什么；没写 save() 会列出来，不存
    a.say(4000, 5200, "[港口广播员]", "All boats return.", ["heard", "inferred"], visibility="off")   # 不知道是谁、知道是干什么的
    a.see(900, 2500, "{Hank} 站起来", ["Hank"])
    a.words(3000, 4000, "CLOSED", "门上挂着牌子")
    a.sound(0, "end", "ambience", "海浪声", "weak", "diegetic", ["heard"])
    a.story(so_far="……", new=[dict(fact="{Hank} 在找船", **a.heard(900, "Where's the boat?"))])
    a.save()                                     # 选项填错的、必填没填的，会一次列出来并写明能填什么，不存；改好再存。写到 $OBS/w0002.answer.json，再用 submit 交
"""


def _list(value):
    """单独的称呼、依据或媒体类型是一项，不能按字拆。"""
    return [value] if isinstance(value, str) else list(value)


GUESSING = re.compile("像是|好像|可能|似乎|看样子|看来|多半|大概|估计|推测|推断|应该是")


def unsaid(events) -> list[str]:
    """看不清嘴、仍算某人说的，却没写凭什么。和交卷用同一条规则，一次全列出来。"""
    return [f"{e['start_ms']}–{e['end_ms']} “{str(e.get('text'))[:30]}”（写的是 {e['speaker_id']}）" for e in events
            if any(c == "LIPS_NOT_SURE" for c, _ in lips.check([e], {})) or e.get("track") == "speech" and e.get("speaker_id") not in schema.NOBODY and e.get("lips") == "unclear" and e.get("kind") != "narration" and not str(e.get("uncertain_note") or "").strip()]


def too_sure(d) -> list[str]:
    """疑问的结论写成 confirmed，自己的说法或依据却是不确定的。只提醒。"""
    shaky = [e for e in d["events"] if e.get("track") == "speech" and e.get("uncertain")]
    out = []
    for x in (d.get("story") or {}).get("close") or ():
        if x.get("result") != "confirmed":
            continue
        on = next((e for e in shaky if x.get("from") == "heard" and not x.get("win") and isinstance(x.get("ms"), (int, float)) and e["start_ms"] <= x["ms"] <= e["end_ms"]), None)
        why = "依据写的是推断" if x.get("from") == "inferred" else f"依据的那句“{str(on.get('text'))[:20]}”标了不确定" if on else f"句子里写着“{m[0]}”" if (m := GUESSING.search(str(x.get("now")))) else None
        if why:
            out.append(f"{x.get('id')}：{why}")
    return out


def misfilled(d, card=None, cuts=()) -> list[str]:
    """选项填错、字段写错、必填没填的，一次全列出来。先照收卷时的办法补格式，再用交卷那一套规则查，所以不会比交卷严。"""
    try:
        x, _ = fill.answer(d, card or {}, cuts)
        people = [p | dict(id=f"p{i}") for i, p in enumerate(x.get("people") or (), 1)]
        return list(dict.fromkeys(i["detail"] for i in [*schema.check_events(x.get("events") or ()), *schema.check_people(people), *schema.check_story(x.get("story"), x.get("fixes") or ()), *schema.check_faces(x)]))
    except (TypeError, KeyError, ValueError, AttributeError):
        return []  # 写法太乱，留给交卷去说


UNSEEN = re.compile("没拍清|没有拍清|没细拍|没有细拍|拍得不清")


def unseen(d) -> list[str]:
    """说画面没拍清的句子。只提醒先放大看。"""
    s = d.get("story") or {}
    told = [s.get("so_far"), *(x.get(k) for part, k in (("new", "fact"), ("open", "what"), ("open", "why"), ("close", "now"), ("changed", "now")) for x in s.get(part) or ()), *(e.get(k) for e in d["events"] for k in ("observation", "uncertain_note"))]
    return [p.strip() for t in told if t for p in re.split("[。；\n]", str(t)) if UNSEEN.search(p)]


class Answer:
    card, org, run = {}, 0, None

    def __init__(self, win, run=None, obs=None):
        self.run, self.obs = Path(run or os.environ["RUN"]), obs or os.environ.get("OBS")
        plan = workplan.load(self.run / "workplan.json")
        w = next((w for w in plan["windows"] if w["win_id"] == win), None)
        if w is None:
            raise HarnessError(f"计划里没有窗口 {win}", "UNKNOWN_WINDOW")
        m, card = self.run / "timeline_map.json", self.run / "cards" / f"{win}.json"
        if not card.exists():
            raise HarnessError("还没有给这一窗出调用卡，请先出卡并读完", "CARD_MISSING")
        w = workplan.bind(w, load_json(m)["slices"][win] if m.exists() else None)
        self.end, self.org, self.card = w["local_dur_ms"], w["media_start_ms"], load_json(card)
        self.cuts = {a["anchor_id"]: a["local_ms"] for a in [*filter(cut_review.is_cut, w["anchors"]), *gates.other_cuts(plan, w, self.card.get("rejected_cuts", ()))]}
        self.d = dict(win_id=win, status="completed", reads=[], people=[], anchors=[], events=[], story={})

    def _at(self, x):
        if x == "end":
            return self.end
        if isinstance(x, str):
            if x not in self.cuts:
                raise HarnessError(f"这一窗没有切点 {x}，有的是 {'、'.join(self.cuts) or '（无）'}", "UNKNOWN_ANCHOR")
            return round(self.cuts[x])
        return x

    def _event(self, track, start, end, k):
        ids = [x for x in (start, end) if x in self.cuts]
        e = dict(track=track, start_ms=self._at(start), end_ms=self._at(end)) | (dict(anchor_ids=ids, time_source="anchor") if ids else {}) | k
        self.d["events"].append(e)
        return e

    def read(self, start, end, purpose="main", modalities=("frames",), **k):
        self.d["reads"].append(dict(start_ms=start, end_ms=self._at(end), status="completed", purpose=purpose, modalities=_list(modalities), **k))

    def heard_whole(self):
        """声音由别的模型代听，而且整窗都送听过。"""
        self.read(0, "end", modalities=("audio",), audio=dict(start_ms=0, bytes=self.end * 32))

    def cut(self, cid, before, after, action="confirm", **k):
        self.d["anchors"].append(dict(anchor_id=cid, action=action, before=before, after=after, **k))

    def person(self, name, level, type="person", **k):
        self.d["people"].append(dict(name=name, level=level, type=type, **k))

    def shot(self, start, end, observation, on_screen=(), **k):
        return self._event("shot", start, end, dict(observation=observation, on_screen=_list(on_screen)) | k)

    def say(self, start, end, who, text, evidence, kind="dialogue", **k):
        e = self._event("speech", start, end, dict(speaker_id=who, text=text, evidence=_list(evidence), kind=kind) | k)
        schema.take_role(e, self.card.get("names", {}))
        return e

    def see(self, start, end, observation, who=(), kind="action", **k):
        return self._event("visual", start, end, dict(observation=observation, participants=_list(who), kind=kind) | k)

    def words(self, start, end, text, observation, who=(), **k):
        """画面上的字。看不清的部分不要猜，在 observation 里写明。"""
        return self.see(start, end, observation, who, "on_screen_text", text=text, **k)

    def sound(self, start, end, kind, observation, loudness, diegetic, evidence, **k):
        return self._event("sound", start, end, dict(kind=kind, observation=observation, loudness=loudness, diegetic=diegetic, evidence=_list(evidence)) | k)

    def story(self, **k):
        self.d["story"].update(k)

    def put(self, **k):
        """其余顶层内容：face_checks、rechecks、fixes、tool_rejects、gaps 等。"""
        self.d.update(k)

    @staticmethod
    def face(ms, pos, at, look, **k):
        return dict(ms=ms, pos=pos, at=list(at), look=look, **k)

    @staticmethod
    def proof(source, ms, what, **k):
        """一条依据。source 写 heard、seen、text 或 inferred。"""
        return {"ms": ms, "from": source, "what": what} | k

    def heard(self, ms, what, **k):
        return self.proof("heard", ms, what, **k)

    def seen(self, ms, what, **k):
        return self.proof("seen", ms, what, **k)

    def _twice(self) -> list[str]:
        f = Path(self.run or "-") / "tracks" / "visual.jsonl"
        return gates.twice(workplan.load(self.run / "workplan.json"), self.d["win_id"], self.d["events"], self.org, read_jsonl(f)) if f.exists() else []

    def save(self, file=None):
        if bad := unsaid(self.d["events"]):
            raise HarnessError("还没存。这几句看不清嘴，却算在某人头上，要写 uncertain=True 和 uncertain_note，说明凭什么算他；没有依据就把说话人写 unknown：\n" + "\n".join(bad), "LIPS_NOT_SURE")
        if bad := misfilled(self.d, self.card, [(ms, i) for i, ms in self.cuts.items()]):
            raise HarnessError("还没存。这几处填得不对，交上去也会退回：\n" + "\n".join(bad), "FIELD_VALUE")
        if dim := unseen(self.d):
            print("提醒，可以不改：下面写了没拍清。那几秒的相关位置从原片放大看过吗？没有就先放大看一次，或写“还没细看”：" + "；".join(x[:40] for x in dim[:5]), file=sys.stderr)
        if told := schema.clocked(self.d["events"]):
            print(f"提醒，可以不改：{schema.CLOCK_TIP}：" + "；".join(x[:40] for x in told[:5]), file=sys.stderr)
        if bare := schema.short_called(self.d["events"]):
            print(f"提醒，可以不改：{schema.CALL_TIP}（{len(bare)} 条）：" + "；".join(x[:30] for x in bare[:3]), file=sys.stderr)
        if past := schema.replayed(self.d["events"]):
            print(f"提醒，可以不改：{schema.REPLAY_TIP}：" + "；".join(past[:5]), file=sys.stderr)
        if again := self._twice():
            print("提醒，可以不改：两窗重叠的几秒里，下面这些和上一窗写过的挨在一起。说法或时间对不上的，趁现在核一下；写重了不用改，两条都会留下：\n" + "\n".join(again), file=sys.stderr)
        f = Path(os.environ.get("CUTS") or "-")  # 旧材料里没有这份数，就不提
        if fast := loudness.not_fading(self.d["events"], load_json(f).get("sound_drops") or () if f.is_file() else (), self.org):
            print(f"提醒，可以不改：{loudness.TIP}：" + "；".join(fast[:5]), file=sys.stderr)
        if soft := too_sure(self.d):
            print("提醒，可以不改：这几条疑问记成了 confirmed。没拍到、没听清，只是推出来的，改写 likely：" + "；".join(soft), file=sys.stderr)
        file = Path(file or Path(self.obs) / f"{self.d['win_id']}.answer.json")
        dump_json(file, self.d)
        return str(file)


MORE = dict(
    cut="action 写 confirm 或 reject；reject 要写 reason", person="老人物写 same_as 和 why", say="start、end 是本窗局部毫秒，也可以写切点编号或 end",
    words="画面上的字：text 照抄，observation 写在哪、什么样", story="直接写 so_far、new、open、close 等，写几项都行",
    face="一处清楚的脸，放进 person 的 seen；at 是 [中心x, 中心y, 宽]，占画面的比例", heard="一条听到的依据，用 ** 展开放进 new、open、close 里；依据在前面的窗，加 win=\"w0003\"",
    seen="一条看到的依据，写法同 heard", proof="依据来自别处时用，source 写 seen、heard 或 text", read="登记送看或送听过的一段", put="直接写答卷顶层的栏，如 no_audio、face_checks", save="查一遍再存；file 可以另存到别处")


def usage() -> str:
    """每个方法收什么，从代码和字段表现取，不会和实际对不上。"""
    track = dict(shot="shot", say="speech", see="visual", words="visual", sound="sound")
    out = [HELP.rstrip(), "", "每个方法收什么（… 表示这一条的其他字段也能直接写；能填的词见 window.py rules 的 fields）："]
    for name, f in inspect.getmembers(Answer, inspect.isfunction):
        if name.startswith("_"):
            continue
        sig = inspect.signature(f)
        args = [str(x).replace("**k", "…") for x in sig.parameters.values() if x.name != "self"]
        rules = schema.COMMON | schema.FIELDS[track[name]] if name in track else schema.PERSON if name == "person" else schema.EVIDENCE if name in ("heard", "seen", "proof") else schema.SEEN if name == "face" else {}
        same = {"who", "start", "end", "start_ms", "end_ms", "track", "speaker_id", "participants", "from", "id"} | ({"kind"} if name == "words" else set())
        rest = [k for k in rules if k not in same and k not in sig.parameters]
        out.append(f"    a.{name}({', '.join(args)})" + (f"  # {MORE[name]}" if name in MORE else "") + (f"\n        还能写：{'、'.join(rest)}" if rest else ""))
    return "\n".join(out)


if __name__ == "__main__":
    print(usage())

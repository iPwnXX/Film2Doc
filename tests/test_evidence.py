"""存脸、嘴形、相近切点、台词时间、封存：没有依据的要拦，有依据的要放行，停用的能恢复。"""
import contextlib
import io
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import cli, common, ear_check, gallery, gates, lips, music_anchors, schema, speech_times, timeline, understanding as un, workplan
from tests.helpers import MODEL, SPEECH, codes, good, make_plan, make_source, person, send

A = "w0001-p1"
face = lambda ms, **k: dict(ms=ms, pos="only", at=[0.5, 0.4, 0.3], look="长发") | k
sheet = lambda name, **k: dict(name=name) | k


class Faces(unittest.TestCase):
    """一窗一窗存脸。每窗同一个人，w0002 起 same_as。"""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.p = make_plan(duration_ms=1_100_000)  # 5 窗
        workplan.freeze(self.p, self.d / "workplan.json")

    def turn(self, i, seen, ref=None, check=None, again=(), sheets=(), ok=True, me="路人1", **k):
        w = self.p["windows"][i]
        who = person(1, seen=seen, **(dict(same_as=me, why="同一张脸，眉形一致", face_ref=ref if ref is not None else []) if i else {}), **k)
        s = good(self.p, w) | dict(people=[who], rechecks=list(again))
        with gates.Ledger(self.d) as g:
            g.issue(w["win_id"])
            for x in sheets:
                g.log_sheet(x)
            if check:
                c, new = check
                g.log_sheet(sheet("K%d" % i, kind="faces", who=A, faces=list(c["old"]), new=dict(local_ms=new, ms=round(w["media_start_ms"] + new), at=[0.5, 0.4, 0.3]), also=[]))
                s["face_checks"] = [dict(sheet="K%d" % i, basis="眉形和下巴都一致") | c]
            r = send(g, s)
            self.book = {f["id"]: f["status"] for f in g.gallery()["faces"]}
        if ok:
            self.assertEqual(r["status"], "done", r["issues"])
        return codes(r)

    def test_new_face_needs_side_by_side(self):
        self.turn(0, [face(1000)])
        short = face(2000, keep=True, look="剪成短发")
        self.assertIn("FACE_NOT_COMPARED", self.turn(1, [short], ok=False))
        self.assertEqual(self.turn(1, [face(2000, keep=True)], check=(dict(new="ok", old=dict(F1="ok")), 2000)), {"FACE_NO_CHANGE"})  # 同样外貌只提醒，照样存

    def test_many_faces_are_compared_on_several_sheets(self):
        """存几张不限；旧脸多到要分两张图比时，对得上的合起来算。"""
        self.turn(0, [face(1000 * i, keep=True, look=f"样子{i}") for i in range(1, 15)])
        self.assertEqual(len(self.book), 14)
        w, new = self.p["windows"][1], dict(local_ms=2000)
        two = [sheet(f"K{k}", kind="faces", who=A, faces=fs, new=new | dict(ms=round(w["media_start_ms"] + 2000), at=[0.5, 0.4, 0.3]), also=[])
               for k, fs in ((1, [f"F{i}" for i in range(1, 12)]), (2, ["F12", "F13", "F14"]))]
        s = good(self.p, w) | dict(people=[person(1, seen=[face(2000, keep=True, look="光头")], same_as="路人1", why="同一张脸", face_ref=["F1"])])
        say = lambda k, new, v: dict(sheet=f"K{k}", basis="眉形", new=new, old=dict.fromkeys(two[k - 1]["faces"], v))
        with gates.Ledger(self.d) as g:
            g.issue("w0002")
            for x in two:
                g.log_sheet(x)
            self.assertIn("FACE_SPLIT", codes(send(g, s | dict(face_checks=[say(1, "ok", "ok"), say(2, "unsure", "unsure")]))))
            r = send(g, s | dict(face_checks=[say(1, "ok", "ok"), say(2, "ok", "unsure")]))
            self.assertEqual(r["status"], "done", r["issues"])
            self.assertEqual(len(g.gallery()["faces"]), 15)

    def test_change_of_look_is_added_and_doubt_is_not_used(self):
        self.turn(0, [face(1000)])
        self.turn(1, [face(2000, keep=True, look="剪成短发")], ["F1"], (dict(new="ok", old=dict(F1="ok")), 2000))
        self.assertEqual(self.book, dict(F1="active", F2="active"))
        self.turn(2, [face(3000, keep=True, look="化浓妆")], ["F1"], (dict(new="unsure", old=dict(F1="unsure", F2="ok")), 3000))
        self.assertEqual(self.book, dict(F1="doubt", F2="active", F3="doubt"))
        self.assertIn("FACE_REF", self.turn(3, [face(1000)], ["F1"], ok=False))

    def test_old_face_is_not_dropped_on_one_mismatch(self):
        self.turn(0, [face(1000)])
        keep = [face(2000, keep=True, look="剪成短发")]
        self.assertIn("FACE_DROP_NO_BASIS", self.turn(1, keep, check=(dict(new="ok", old=dict(F1="wrong")), 2000), ok=False))
        self.assertEqual(self.book, dict(F1="active"))

    def test_badly_cropped_face_is_swapped_midway(self):
        """裁歪的换掉就行：不算认错人，靠它认出来的人不用重新核对；新脸没存成，旧的不动。"""
        self.turn(0, [face(1000)])
        self.turn(1, [face(1000)], ["F1"])
        swap = dict(new="ok", old=dict(F1="unsure"), replace="F1")
        self.assertIn("FACE_NEW_UNPROVEN", self.turn(2, [face(2000, keep=True)], check=(swap, 2000), ok=False))  # 光说是他不够，要和别处的脸比过
        same = dict(kind="faces", who=A, faces=["F1"], new=dict(local_ms=2000, ms=round(self.p["windows"][2]["media_start_ms"] + 2000), at=[0.5, 0.4, 0.3]), also=[], spots=["w0002-p1.1"], same=["w0002-p1.1"])
        w = self.p["windows"][2]
        s = good(self.p, w) | dict(face_checks=[dict(sheet="K7", basis="眉形和下巴都一致") | swap])
        who = lambda **k: dict(people=[person(1, seen=[face(2000, **k)], same_as="路人1", why="同一张脸", face_ref=[])])
        with gates.Ledger(self.d) as g:
            f = self.d / "sheets.jsonl"
            f.write_text("")  # 上面那次没通过的图不算
            g.log_sheet(sheet("K7", **same))
            r = send(g, s | who(keep=True))
            self.assertEqual((r["status"], codes(r)), ("done", set()), r["issues"])
            self.assertEqual({x["id"]: x["status"] for x in g.gallery()["faces"]}, dict(F1="retired", F2="active"))
            k = g.issue("w0004")
            self.assertNotIn("recheck", k)
            self.assertEqual([x.split()[0] for x in k["roster"][0]["faces"]], ["F2"])
        checks = [dict(sheet="K7", new="ok", old=dict(F1="unsure"), replace="F1", who="a", new_ms=9, basis="眉形")]
        people = lambda **k: [dict(id="p1", type="person", same_as="w0001-p1", seen=[dict(ms=9, pos="only", **k)])]
        first = ("w0001", [dict(id="p1", type="person", seen=[dict(ms=1, pos="only")])], None, None)
        checks[0]["who"] = "w0001-p1"
        got = gallery.fold([first, ("w0002", people(), checks, None)])["faces"]
        self.assertEqual([x["status"] for x in got], ["doubt"])  # 忘了写 keep，旧的还在

    def test_earlier_appearance_can_become_a_typical_face(self):
        """挑前面登记过的一处存成典型脸：这个人当前窗没露脸也行，前面收下的不改。"""
        self.turn(0, [face(1000)])
        self.turn(1, [face(3000), face(5000)], ["F1"])
        w, org = self.p["windows"][2], self.p["windows"][1]["media_start_ms"]
        before = {f.name: f.read_bytes() for f in (self.d / "receipts").iterdir()}
        pick = dict(spot="w0002-p1.2", node="w0002-p1", win_id="w0002", ep=None, ms=round(org + 5000), pos="only", look="长发", at=[0.5, 0.4, 0.2])
        with gates.Ledger(self.d) as g:
            g.issue("w0003")
            g.log_sheet(sheet("K8", kind="faces", who=A, faces=["F1"], new=pick, also=[], spots=["w0002-p1.1"], same=["w0002-p1.1"]))
            say = dict(sheet="K8", new="ok", old=dict(F1="unsure"), basis="眉形一致", replace="F1")
            r = send(g, good(self.p, w) | dict(people=[], face_checks=[say]))
            self.assertEqual((r["status"], codes(r)), ("done", set()), r["issues"])
            f1, f2 = g.gallery()["faces"]
            self.assertEqual((f1["status"], f2["status"], f2["ms"], f2["win_id"], f2["at"]), ("retired", "active", pick["ms"], "w0002", pick["at"]))
            self.assertNotIn("recheck", g.issue("w0004"))
        self.assertEqual(before, {n: (self.d / "receipts" / n).read_bytes() for n in before})
        self.turn(3, [face(1000)], ["F2"])  # 换上的能用来认人

    def test_drop_recheck_restore(self):
        self.turn(0, [face(1000)])
        self.turn(1, [face(2000, keep=True, look="剪成短发")], ["F1"], (dict(new="ok", old=dict(F1="ok")), 2000))
        # 第三张与 F2 对得上，F1 存错：停用 F1，靠 F1 认出来的 w0002-p1 要重新核对
        self.turn(2, [face(3000, keep=True, look="戴眼镜")], ["F2"], (dict(new="ok", old=dict(F1="wrong", F2="ok")), 3000))
        self.assertEqual(self.book["F1"], "removed")
        with gates.Ledger(self.d) as g:
            self.assertEqual([r["who"] for r in g.issue("w0004")["recheck"]], ["w0002-p1"])
            self.assertEqual(g.audit()["recheck"], ["w0002-p1"])
        self.assertIn("RECHECK_MISSING", self.turn(3, [face(1000)], ok=False))
        r = dict(who="w0002-p1", result="different", sheet="K9", why="鼻形和耳朵都不同")
        self.assertIn("FACE_NO_SHEET", self.turn(3, [face(1000)], again=[r], ok=False))
        self.turn(3, [face(1000)], again=[r], sheets=[sheet("K9", kind="faces", who=A, faces=["F2", "F3"], new=None, also=["w0002-p1"])])
        alias = common.load_json(self.d / "cast.json")["alias"]
        self.assertEqual((alias["w0002-p1"], alias["w0003-p1"], alias["w0004-p1"]), ("w0002-p1", A, A))
        kept = common.load_json(self.d / "face_book.json")
        self.assertEqual([f["log"][0]["now"] for fs in kept["people"].values() for f in fs if f["id"] == "F1"], ["removed"])
        # 停用能恢复
        self.turn(4, [face(1000)], check=(dict(new="ok", old=dict(F1="ok", F3="ok")), 1000), me=common.load_json(self.d / "cast.json")["labels"][A])
        self.assertEqual(self.book["F1"], "active")

    def test_nobody_alike_is_a_valid_answer(self):
        self.turn(0, [face(1000)])
        w = self.p["windows"][1]
        with gates.Ledger(self.d) as g:
            r = send(g, good(self.p, w) | dict(people=[person(2, seen=[face(500)], closest="none", why="脸型和年纪都差得远")]))
        self.assertEqual(r["status"], "done", r["issues"])


class Mouth(unittest.TestCase):
    E = dict(SPEECH, track="speech", start_ms=1000, end_ms=2500, text="hello there", speaker_id="p1", visibility="on", evidence=["heard", "seen"])
    S = dict(M1=sheet("M1", kind="lips", rows=[dict(ms=[1000, 2200])]))

    def run_(self, sheets=None, **k):
        return {c for c, _ in lips.check([self.E | k], self.S if sheets is None else sheets)}

    def test_rules(self):
        self.assertEqual(self.run_(lips="moving"), set())
        self.assertIn("LIPS_MISSING", self.run_())
        self.assertIn("LIPS_CLOSED", self.run_(lips="closed"))
        self.assertIn("LIPS_NOT_SEEN", self.run_(lips="unclear", uncertain=True))
        self.assertEqual(self.run_(lips="unclear", uncertain=True, evidence=["heard"]), set())
        self.assertIn("LIPS_NOT_LOOKED", self.run_({}, lips="moving"))
        self.assertEqual(self.run_({}, lips="unclear", uncertain=True, evidence=["heard"]), set())  # 一看就看不清的，不用取图
        self.assertIn("LIPS_NOT_SURE", self.run_({}, lips="unclear", evidence=["heard"]))
        self.assertIn("LIPS_NOT_LOOKED", self.run_(lips="moving", start_ms=5000, end_ms=6000))
        self.assertEqual(self.run_({}, visibility="off", evidence=["heard"]), set())
        e = dict(self.E, speaker_id="unknown", speaker_note="两人都背对镜头", lips="unclear", evidence=["heard"])
        self.assertEqual([c for c, _, _ in schema.check_event({k: v for k, v in e.items()})], [])

    def test_model_decides_what_to_look_at(self):
        """给多长看多长，不截短、不限段数；看过一小段就算看过这一句。"""
        r = lips.parse(["1000-9000@0.5,0.4,0.3", "20000-20300"], 30_000)
        self.assertEqual((r[0]["end_ms"], len(r[0]["times"]), len(r[1]["times"])), (9000, 54, 5))
        self.assertGreater(r[0]["times"][-1], 8800)
        self.assertEqual(len(lips.parse(["1000-2000"], 30_000, 40)[0]["times"]), 25)
        p = lips.pages(r)
        self.assertEqual([len(x) for x in p], [6, 2])
        self.assertEqual((p[0][0]["ms"][0], p[1][0]["ms"][1], p[1][1]["ms"]), (1000, 9000, [20_000, 20_300]))
        self.assertEqual(len(lips.parse(["1-200"] * 20, 30_000)), 20)
        for bad in (["5-2"], ["100-99999"], ["1-9@2,0,1"]):
            with self.assertRaises(common.HarnessError):
                lips.parse(bad, 30_000)
        S = dict(M1=sheet("M1", kind="lips", rows=[dict(ms=[2300, 2400])]))
        self.assertEqual(self.run_(S, lips="moving"), set())


class Cuts(unittest.TestCase):
    def setUp(self):
        edge = make_plan(duration_ms=478_000)["windows"][0]["assign_end_ms"]
        self.p = make_plan(duration_ms=478_000, anchors=[dict(anchor_id="c1", ms=100_000, kind="cut"), dict(anchor_id="c2", ms=edge + 500, kind="cut")])

    def shots(self, i, *starts, **note):
        w = self.p["windows"][i]
        s = good(self.p, w)
        t = [0, *starts, w["local_dur_ms"]]
        s["events"] = [dict(track="shot", start_ms=a, end_ms=b, observation=f"镜头{a}", **MODEL, **(note if a else {})) for a, b in zip(t, t[1:])]
        return codes(gates.check(self.p, w["win_id"], s))

    def test_near_known_cut_is_questioned(self):
        self.assertIn("CUT_NEAR_KNOWN", self.shots(0, 99_800))
        self.assertNotIn("CUT_NEAR_KNOWN", self.shots(0, 99_500))
        self.assertNotIn("CUT_NEAR_KNOWN", self.shots(0, 100_010))
        self.assertNotIn("CUT_NEAR_KNOWN", self.shots(0, 99_800, cut_note="先切到手的特写，再切回脸"))

    def test_cut_owned_by_the_other_window(self):
        a, b = self.p["windows"][:2]
        near = gates.other_cuts(self.p, a) + gates.other_cuts(self.p, b)
        self.assertEqual([x["anchor_id"] for x in near], ["c2"])
        w = b if gates.other_cuts(self.p, b) else a
        t = near[0]["local_ms"]
        self.assertIn("CUT_NEAR_KNOWN", self.shots(self.p["windows"].index(w), t + 250))

    def test_two_windows_one_cut(self):
        row = lambda i, w, a, b, **k: dict(id=i, win_id=w, track="shot", start_ms=a, end_ms=b, observation=i, time_source="model") | k
        rows = [row("a", "w1", 0, 1000), row("b", "w1", 1000, 1300), row("c", "w2", 1300, 5000, time_source="anchor", anchor_ids=["c1"])]
        log = []
        got = gates._one_cut([dict(r) for r in rows], log)
        self.assertEqual([(r["start_ms"], r["end_ms"]) for r in got], [(0, 1300), (1300, 5000)])
        self.assertEqual((got[1]["id"], got[1]["observation"], log[0]["reason"]), ("b", "c", "same_cut"))
        rows[2]["cut_note"] = "确实有两刀，中间闪过一张脸"
        self.assertEqual(len(gates._one_cut([dict(r) for r in rows], [])), 3)


class Times(unittest.TestCase):
    def seg(self, text, a, b, dtw):
        return dict(text=" " + text, offsets={"from": a, "to": b}, tokens=[dict(text="[_BEG_]", offsets={"from": a, "to": a}, t_dtw=-1), *(dict(text=" " + w, offsets={"from": a, "to": a}, t_dtw=d) for w, d in zip(text.split(), dtw))])

    def test_snap_and_loops(self):
        asr = dict(transcription=[self.seg("hello there", 0, 2000, [105, 140]), *(self.seg("thank you", 9000, 9500, [900, 910]) for _ in range(4)), self.seg("far away", 20_000, 21_000, [2000, 2050])])
        r = speech_times.correct(asr, [dict(start_ms=1200, end_ms=1900)])
        self.assertEqual([(x["offsets"]["from"], x["offsets"]["to"]) for x in r["transcription"]], [(1200, 1900), *[(9000, 9100)] * 4, (20_000, 20_500)])
        self.assertEqual((r["repeated"], r["transcription"][0]["raw_ms"]), (3, [0, 2000]))
        self.assertEqual([bool(ear_check.hint(x)) for x in r["transcription"]], [False, False, True, True, True, False])  # 一句不删，第二句起提醒

    def test_two_people_in_one_line(self):
        asr = dict(transcription=[self.seg("goodbye tomorrow then so", 0, 9000, [100, 200, 230, 700])])
        r = speech_times.correct(asr, [dict(start_ms=950, end_ms=1500, speaker="A"), dict(start_ms=1980, end_ms=2600, speaker="B")])
        self.assertEqual([x["text"].strip() for x in r["transcription"]], ["goodbye", "tomorrow then", "so"])


class Languages(unittest.TestCase):
    def test_main_language_is_not_taken_from_the_opening(self):
        row = lambda n, g, p: dict(ms=[n * 30_000, (n + 1) * 30_000], lang=g, p=p)
        rows = [*(row(0, "en", 0.4) for _ in range(9)), row(2, "zh", 0.99), row(3, "fr", 0.97), row(4, "fr", 0.95), row(5, "ru", 0.23), row(6, "zh", 0.98)]
        self.assertEqual(speech_times.choose(rows), ("zh", [dict(ms=[90_000, 150_000], lang="fr")]))

    def test_chinese_words_and_split_bytes(self):
        """一个汉字被拆成两截也要拼回来；两个人连成一句时能断开，不加空格。"""
        b = lambda x: x.decode("utf-8", "surrogateescape")
        z = "树".encode()
        toks = [("你", 100), ("好", 120), (b(z[:2]), 200), (b(z[2:]), 205), ("下", 215), ("，", 230), ("OK", 240)]
        seg = dict(text="你好树下，OK", offsets={"from": 0, "to": 3000}, tokens=[dict(text=t, t_dtw=d, offsets={"from": d * 10, "to": d * 10 + 100}) for t, d in toks])
        self.assertEqual([w["text"] for w in speech_times.words(seg)], ["你", "好", "树", "下OK"])
        r = speech_times.correct(dict(transcription=[seg]), [dict(start_ms=950, end_ms=1400, speaker="A"), dict(start_ms=1980, end_ms=2600, speaker="B")])
        self.assertEqual([x["text"].strip() for x in r["transcription"]], ["你好", "树下OK"])
        r["transcription"][0]["text"].encode()  # 不留坏字节

    def test_patch_moves_times(self):
        s = lambda a, b, t: dict(text=t, offsets={"from": a, "to": b}, tokens=[dict(text=t, t_dtw=a // 10, offsets={"from": a, "to": b})])
        raw = dict(transcription=[s(0, 2000, "前"), s(31_000, 33_000, "错"), s(61_000, 62_000, "后")])
        speech_times.patch(raw, dict(transcription=[s(500, 900, " oui")]), 30_000, 60_000)
        self.assertEqual([(x["text"], x["offsets"]["from"], x["tokens"][0]["t_dtw"]) for x in raw["transcription"]], [("前", 0, 0), (" oui", 30_500, 3050), ("后", 61_000, 6100)])


class NoAnswersInExamples(unittest.TestCase):
    def test_how_uses_made_up_people(self):
        import json
        from core import schema
        text = json.dumps([un.HOW, schema.brief(schema.TRACKS)], ensure_ascii=False)
        self.assertNotRegex(text, "Mia|Oscar|Papa|Otto|父亲|女儿|花盆|工装")

    def test_pointers_to_the_shared_rules_still_hold(self):
        """同一条只写一处，调用卡用“见通用规则某处”指过去；那边改了标题，这里要跟着改。"""
        from core import cut_review, schema
        rules = next(f for p in Path(__file__).resolve().parents for f in [p / "rules/viewing-rules.md"] if f.exists()).read_text(encoding="utf-8")
        said = "\n".join([*un.HOW["people"], *un.SERIES, *un.LESS, *schema.brief(schema.TRACKS)["notes"], *cut_review.BRIEF["rules"]])
        part = {m[0][3]: m[0] for m in re.finditer(r"(?ms)^## .*?(?=^## |\Z)", rules)}
        for title in re.findall("通用规则“([^”]+)”", said):
            self.assertRegex(rules, rf"(?m)^## {title}$|\*\*{title}\*\*")
        self.assertEqual(set(re.findall("通用规则第(.)节", said)), set("三四"))
        for n, words in dict(三=["quick_cuts"], 四=["`closed`", "`lyrics_heard`", "`candidates`", "`subtitle`"]).items():
            for w in words:
                self.assertIn(w, part[n])


class Tools(unittest.TestCase):
    """命令行走一遍：比脸、看嘴形、册子图、封存。"""

    def cli(self, *a):
        o = io.StringIO()
        with contextlib.redirect_stdout(o), contextlib.redirect_stderr(o):
            return cli.main([*map(str, a)]), o.getvalue()

    def test_sheets_and_seal(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            src = make_source(d, 12)
            tl = timeline.register_source(src, "T")
            common.dump_json(d / "t.json", tl)
            p = workplan.build(tl, "openai-responses", window_ms=7000, overlap_ms=1000)
            run = d / "run"
            workplan.freeze(p, run / "workplan.json")
            base = ("--source", src, "--timeline", d / "t.json", "--run", run, "--out", d / "img")
            self.assertEqual(self.cli("lips", *base, "--win", "w0001", "--at", "100-900")[0], 1)  # 没出卡
            with gates.Ledger(run) as g:
                self.assertEqual(send(g, good(p, p["windows"][0]) | dict(people=[person(1, seen=[face(1000)])]))["status"], "done")
                g.issue("w0002")
            code, out = self.cli("facecheck", *base, "--win", "w0002", "--who", "路人1", "--new", "500@0.5,0.5,0.4")
            self.assertEqual(code, 0, out)
            code, out = self.cli("lips", *base, "--win", "w0002", "--at", "100-900@0.5,0.5,0.4", "1000-1500")
            self.assertEqual(code, 0, out)
            code, more = self.cli("lips", *base, "--win", "w0002", "--at", "0-3000@0.5,0.5,0.4", "--step", "50")  # 60 格，自动分两页
            self.assertEqual((code, [x["sheet"] for x in json.loads(more)["sheets"]]), (0, ["M2", "M3"]), more)
            code, more = self.cli("look", *base, "--win", "w0002", "--range", 0, 5000, "--why", "看", "--fps", 20)  # 100 帧，自动分页
            self.assertEqual((code, len(json.loads(more)["files"]["sheet"])), (0, 2), more)
            self.assertEqual(self.cli("castsheet", *base)[0], 0)
            for f in ("K1", "M1", "M2", "M3", "cast"):
                self.assertTrue((d / f"img/{f}.png").read_bytes().startswith(b"\x89PNG"))
            self.assertIn("不能封存", self.cli("seal", "--run", run, "--out", d / "seal")[1])
            self.assertFalse((d / "seal").exists())
            with gates.Ledger(run) as g:
                s = good(p, p["windows"][1]) | dict(people=[person(1, seen=[face(500, keep=True, look="短发")], same_as="路人1", why="同一张脸", face_ref=["F1"])],
                                                    face_checks=[dict(sheet="K1", new="ok", old=dict(F1="ok"), basis="眉形和下巴一致")])
                r = send(g, s)
                self.assertEqual(r["status"], "done", r["issues"])
                g.match_faces(skip="合成素材没有真人的脸")
            seal = lambda: self.cli("seal", "--run", run, "--out", d / "seal", "--obs", d / "obs")
            (d / "obs").mkdir()
            for text in ("初稿", "改好了"):  # 第一次只核对；核对后又改了字，重新核对
                (d / "obs/本集小结.md").write_text(text)
                code, out = seal()
                self.assertEqual((code, "本集小结.md" in out, (d / "seal/校验清单.sha256").exists()), (3, True, False), out)
            code, out = seal()
            self.assertEqual(code, 0, out)
            self.assertFalse((d / "seal/待封存.json").exists())
            self.assertEqual(subprocess.run(["shasum", "-a", "256", "-c", str(d / "seal/校验清单.sha256")], cwd=run, capture_output=True).returncode, 0)
            self.tidy(d, src, run)

    def tidy(self, d, src, run):
        """封存后清拼图：只删有记录、对得上的，其他一个不动。"""
        go = lambda *x: self.cli("tidy", "--source", src, "--timeline", d / "t.json", "--run", run, "--media", d / "img", "--seal", d / "seal", "--obs", d / "obs", *x)
        have = lambda: {p.name for p in (d / "img").iterdir()}
        (d / "img/mine.png").write_bytes(b"x")
        (d / "img/M2.png").write_bytes(b"changed")
        before = have()
        code, out = go("--dry")
        self.assertEqual((code, have()), (0, before), out)
        seal = d / "seal/校验清单.sha256"
        text = seal.read_text()
        for bad, why in ((None, "NOT_SEALED"), (text.replace(text[:8], "00000000", 1), "SEAL_BROKEN")):
            seal.unlink() if bad is None else seal.write_text(bad)
            self.assertIn(why, go()[1])
            self.assertEqual(have(), before)
        seal.write_text(text)
        code, out = go()
        self.assertEqual(code, 0, out)
        gone = {"K1.png", "M1.png", "M3.png"} | {n for n in before if n.startswith("L") and n.endswith(".png")}
        self.assertEqual(before - have(), gone)
        self.assertEqual({x["file"] for x in json.loads(out)["kept"]}, {"M2.png", "cast.png", "mine.png"})
        self.assertEqual({x["file"] for x in common.read_jsonl(d / "obs/拼图清理.jsonl")}, gone)
        self.assertEqual(json.loads(go()[1])["cleared"], 0)


class Caption(unittest.TestCase):
    def test_names_fit_and_fall_back(self):
        from core import caption
        with mock.patch.object(caption, "_lib", lambda: None):
            self.assertIsNone(caption.strip("船长", 100))
        if caption._lib():
            for text in ("船长", "Hank", "", "戴着草帽坐在船头一直没说话的老人" * 5):
                self.assertEqual(len(caption.strip(text, 100)), 100 * caption.HEIGHT * 3)
            self.assertNotEqual(caption.strip("船长", 100), caption.strip("老人", 100))


class StillPlaying(unittest.TestCase):
    """工具说伴奏还在响、只印在调用卡上提示，要不要重听由模型定。"""

    def test_spans(self):
        q = [dict(start_ms=5000, end_ms=9000), dict(start_ms=9400, end_ms=12_000)]
        self.assertEqual(music_anchors.playing(q, 0, 20_000), [[0, 5000], [12_000, 20_000]])  # 两段安静之间的 0.4 秒不算
        self.assertEqual(music_anchors.playing(q, 6000, 11_000), [])
        self.assertEqual(music_anchors.playing([], 100, 4000), [[100, 4000]])

    def test_gate(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            p = make_plan(duration_ms=60_000, music="../music.json")
            workplan.freeze(p, d / "run/workplan.json")
            common.dump_json(d / "music.json", dict(source_sha256=p["source_sha256"], range_ms=[0, 60_000], quiet=[dict(start_ms=20_000, end_ms=60_000)]))
            song = lambda b: dict(track="sound", start_ms=0, end_ms=b, observation="轻快的歌", kind="song", diegetic="unknown", vocals="female", lyrics="unknown", loudness="weak", song_sure="sure", lyrics_heard="unclear", **MODEL)

            def turn(*more, **k):
                s = good(p, p["windows"][0])
                s["events"] = sorted([*s["events"], *more], key=lambda e: e["start_ms"])
                return codes(send(g, s | k))
            with gates.Ledger(d / "run") as g:
                g.issue("w0001")
                with self.assertRaises(common.LedgerError):  # 卡还没印完整就交
                    g.submit(good(p, p["windows"][0]))
                self.assertEqual(g.music_on("w0001"), [[0, 20_000]])
                keep, g.issue = g.issue, lambda w: (keep(w), g.music_on(w))[0]
                self.assertEqual(turn(song(8000)), set())  # 只在卡上提示，没写也收


if __name__ == "__main__":
    unittest.main()

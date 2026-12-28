"""边看边懂：称呼从有依据的那一刻才换，前文保留当时的称呼，叫错了才更正；严格按顺序看，只许回看、不许偷看后面。"""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import cli, common, gates, lookup, timeline, understanding as un, workplan
from tests.helpers import MODEL, SPEECH, codes, good, make_plan, make_source, person, send

A, KID = "w0001-p1", "w0001-p2"
seen = [dict(ms=1000, pos="only")]
at = lambda ms, src, what, **k: {"ms": ms, "from": src, "what": what} | k
MAN, GIRL = "穿工装的中年男子", "扎辫子的女孩"


class Watch(unittest.TestCase):
    def setUp(self):
        self.start(700_000)

    def start(self, ms):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.p = make_plan(duration_ms=ms)
        workplan.freeze(self.p, self.d / "workplan.json")

    def sub(self, i, people, lines=(), visual="", story=None, act=20_000, **k):
        """一窗答卷：几句台词（时刻, 谁, 原话）加一条动作。"""
        w = self.p["windows"][i]
        s = good(self.p, w)
        s["events"] = [e for e in s["events"] if e["track"] == "shot"]
        s["events"] += [dict(SPEECH, track="speech", start_ms=t, end_ms=t + 2000, text=x, speaker_id=n, visibility="off") for t, n, x in lines]
        for e in s["events"]:
            if e["track"] == "speech":
                e.pop("speaker_note")
        if visual:
            s["events"].append(dict(track="visual", start_ms=act, end_ms=act + 2000, observation=visual, kind="action", participants=[p["name"] for p in people if p.get("present") is not False], **MODEL))
        s["events"].sort(key=lambda e: e["start_ms"])
        return s | dict(people=people, story=story or dict(so_far="看到这里还没有明确的情节", no_change="这一窗只有日常动作")) | k

    def turn(self, *a, ok=True, **k):
        with gates.Ledger(self.d) as g:
            r = send(g, self.sub(*a, **k))
        if ok:
            self.assertEqual(r["status"], "done", r["issues"])
        return r if ok else codes(r)

    def rows(self, f):
        return common.read_jsonl(self.d / f)

    def first(self):
        self.turn(0, [person(1, name=MAN, seen=seen), person(2, name=GIRL, seen=seen)], [(5000, GIRL, "Can we go now")], f"{{{MAN}}} 牵着 {{{GIRL}}} 走进屋",
                  dict(so_far=f"{{{MAN}}} 带着 {{{GIRL}}} 来到一栋房子", open=[dict(kind="guess", what=f"{{{MAN}}} 可能是女孩的父亲", why="两人牵手进门", who=[MAN])]))

    def second(self):
        self.turn(1, [person(1, name="父亲", level="role", seen=seen, same_as=MAN, why="同一张脸同一身工装", since=5000, basis=[at(5000, "heard", "Papa, wait for me")]),
                      person(2, name="Mia", level="name", seen=seen, same_as=GIRL, why="同一条辫子同一张脸", since=9000, basis=[at(9000, "heard", "Mia, come here")], notes=[dict(text="父亲喊她 Mia", about="identity", **at(9000, "heard", "Mia, come here"))], relations=[at(5000, "heard", "Papa, wait for me", to="父亲") | {"is": "女儿"}])],
                  [(5000, "Mia", "Papa, wait for me"), (9000, "父亲", "Mia, come here")], "{Mia} 抱起花盆跑向 {父亲}",
                  dict(so_far="{父亲} 带女儿 {Mia} 参加集市", close=[dict(id="t1", result="confirmed", now="{父亲} 就是她的父亲", **at(5000, "heard", "Papa, wait for me"))]))

    def test_old_words_stay_and_ids_link_them(self):
        self.first()
        before = (self.d / "understanding.jsonl").read_text()
        with gates.Ledger(self.d) as g:
            card = g.issue("w0002")
        self.assertEqual({r["name"] for r in card["roster"]}, {MAN, GIRL})
        self.assertIn(MAN, card["story"]["so_far"])
        self.assertEqual([t["id"] for t in card["story"]["open"]], ["t1"])
        self.second()
        v = self.rows("tracks/visual.jsonl")
        self.assertEqual([e["observation"] for e in v], [f"{MAN} 牵着 {GIRL} 走进屋", "Mia 抱起花盆跑向 父亲"])
        self.assertEqual((v[0]["participants"], v[0]["names"], v[0]["names_now"]), ([A, KID], {A: MAN, KID: GIRL}, {A: "父亲", KID: "Mia"}))
        self.assertEqual((v[1]["names"], "names_now" in v[1]), ({A: "父亲", KID: "Mia"}, False))
        talk = self.rows("tracks/speech.jsonl")
        self.assertEqual([e["names"][KID] for e in talk if e["speaker_id"] == KID], [GIRL, GIRL])  # 5 秒那句早于 9 秒的依据
        self.assertIn(MAN, next((self.d / "attempts").glob("w0001*")).read_text())  # 原答卷不动
        log = (self.d / "understanding.jsonl").read_text()
        self.assertTrue(log.startswith(before))  # 当时的记录一字不改
        two = self.rows("understanding.jsonl")[1]
        self.assertEqual([(m["from"], m["to"]) for m in two["moves"] if m["kind"] == "renamed"], [(MAN, "父亲"), (GIRL, "Mia")])
        self.assertEqual([(m["who"], m["is"], m["to"]) for m in two["moves"] if m["kind"] == "relation"], [("Mia", "女儿", "父亲")])
        self.assertGreater(two["people"][0]["basis"][0]["ms"], 200_000)  # 依据已换成原片时间
        book = {p["name"]: p for p in common.load_json(self.d / "cast.json")["people"]}
        self.assertEqual([(n["text"], n["win_id"]) for n in book["Mia"]["notes"]], [("父亲喊她 Mia", "w0002")])
        self.assertEqual(two["people"][1]["notes"][0]["ms"], two["people"][1]["since"])  # 备注和换称呼的时刻都是原片时间
        self.assertEqual((book["父亲"]["former"], book["Mia"]["relations"][0]["to"]), ([MAN], A))
        st = common.load_json(self.d / "story.json")
        self.assertEqual((st["open"], st["closed"][0]["what"], st["closed"][0]["closed"]["result"]), ([], f"{MAN} 可能是女孩的父亲", "confirmed"))

    def test_wrong_name_goes_back(self):
        self.start(1_100_000)
        self.first()
        self.second()
        self.assertIn("NAME_DOWNGRADE", self.turn(2, [person(1, name=GIRL, seen=seen, same_as="Mia", why="同一条辫子同一张脸")], ok=False))
        r = self.turn(2, [person(1, name=GIRL, seen=seen, same_as="Mia", why="同一条辫子同一张脸", wrong_names=[at(9000, "heard", "I'm not Mia", name="Mia")])], [(9000, GIRL, "I'm not Mia")],
                  story=dict(so_far="女孩原来不叫 Mia".replace("Mia", "“Mia”"), changed=[dict(was="女孩叫“Mia”", now="她另有其名", **at(9000, "heard", "I'm not Mia"))]))
        self.assertEqual([i["code"] for i in r["issues"]], ["WRONG_NAME_LEFT"])  # 只提醒
        e = self.rows("tracks/visual.jsonl")[1]
        self.assertEqual((e["observation"], e["wrong_name"], e["names"][KID]), ("Mia 抱起花盆跑向 父亲", {KID: "Mia"}, GIRL))  # 程序不改原文
        with gates.Ledger(self.d) as g:
            self.assertEqual(g.issue("w0004")["to_fix"]["rows"][0]["id"], e["id"])
            self.assertEqual(g.audit()["wrong_names_left"], 1)
            g.look("w0002", 20_000, 22_000, "名字叫错了，重看这一句")
        me = [person(1, name=GIRL, seen=seen, same_as=GIRL, why="同一条辫子同一张脸")]
        self.turn(3, me, story=dict(so_far="女孩的名字还不知道", looks=[dict(id="L1", found="是女孩抱起花盆", changed=True)], no_change="没有新的信息"),
                  fixes=[dict(target_id=e["id"], after=dict(observation=f"{{{GIRL}}} 抱着花盆去找 {{父亲}}"), reason="她不叫这个名字", look="L1")])
        e = self.rows("tracks/visual.jsonl")[1]  # 模型自己重写后，提醒消失；旧句和原因留在记录里
        self.assertEqual((e["observation"], "wrong_name" in e), (f"{GIRL} 抱着花盆去找 父亲", False))
        x = self.rows("understanding.jsonl")[3]["fixes"][0]
        self.assertEqual((x["was"]["observation"], x["reason"]), ("Mia 抱起花盆跑向 父亲", "她不叫这个名字"))
        self.assertIn("Mia", {p["name"] for p in self.rows("understanding.jsonl")[1]["cast"]})  # 第 2 窗当时确实以为她叫 Mia

    def test_correction_marks_the_old_row(self):
        """更正以前的理解时点名旧记录：照抄原文或写编号，标上“已更正”，原文不动；对不上只提醒，并列出挨着的。"""
        self.first()
        old = self.rows("tracks/visual.jsonl")[0]
        me = [person(1, name=GIRL, seen=seen, same_as=GIRL, why="同一条辫子同一张脸")]
        fix = lambda rows, ms=20_500: dict(so_far="其实是女孩拉着他", changed=[dict(was="男子牵着女孩", now=f"{{{GIRL}}} 拉着男子", rows=rows, **at(ms, "seen", "女孩在前面"))])
        r = self.turn(1, me, story=fix([f"{{{MAN}}} 牵着 {{{GIRL}}} 走进屋", "没有写过的一句"]))
        self.assertEqual([i["code"] for i in r["issues"]], ["MARK_UNSURE"])
        self.assertIn("没有写过的一句", r["issues"][0]["detail"])
        r = self.turn(2, me, story=fix([old["id"]]))
        self.assertEqual(r["issues"], [])
        e = self.rows("tracks/visual.jsonl")[0]
        self.assertEqual((e["observation"], e["ext"]["corrected"]), (old["observation"], [dict(win=w, now=f"{GIRL} 拉着男子") for w in ("w0002", "w0003")]))
        self.assertEqual(self.rows("understanding.jsonl")[2]["marked"], [old["id"]])
        self.assertIn("已更正", str(lookup.recall(self.d, "牵着")["rows"]))
        with gates.Ledger(self.d) as g:
            self.assertEqual(g.audit()["format_issues"], [])

    def test_human_ruling_is_logged_apart(self):
        self.first()
        self.second()
        n = len(self.rows("understanding.jsonl"))
        with gates.Ledger(self.d) as g:
            g.rule_name("父亲", "Oscar", "name", "看片确认他叫这个", "owner")
            self.assertEqual(g.pending()[0]["status"], "todo")  # 不会让看过的窗作废
        v = self.rows("tracks/visual.jsonl")
        self.assertEqual((v[0]["observation"], v[0]["names_now"][A], v[1]["names_now"]), (f"{MAN} 牵着 {GIRL} 走进屋", "Oscar", {A: "Oscar"}))
        self.assertEqual((len(self.rows("understanding.jsonl")), self.rows("understanding_later.jsonl")[0]["moves"][0]["to"]), (n, "Oscar"))
        with gates.Ledger(self.d) as g:
            g.rule_name("Oscar", "Oscar", "not_name", "重新看片发现听错了", "owner")
        self.assertEqual(self.rows("tracks/visual.jsonl")[0]["names_now"][A], "父亲")

    def test_name_starts_when_it_is_heard(self):
        me = dict(name="船长", level="role", seen=seen, since=25_000, basis=[at(25_000, "heard", "Aye, captain")])
        turn = lambda visual, ok=True, **k: self.turn(0, [person(1, **me | k)], [(25_000, "船长", "Aye, captain")], visual, ok=ok)
        self.assertIn("NAME_SINCE", turn("{船长} 收起渔网", ok=False, since=10_000))  # 不能早于依据
        self.assertIn("NAME_BEFORE", turn("{船长} 收起渔网", ok=False))
        self.assertIn("NAME_TOO_EARLY", turn("{船长} 收起渔网", ok=False, before="戴草帽的老人"))
        self.assertIn("NAME_BEFORE", turn("{戴草帽的老人} 收起渔网", ok=False, before="p1"))
        self.assertEqual(turn("{戴草帽的老人} 收起渔网", before="戴草帽的老人")["status"], "done")
        e, t = self.rows("tracks/visual.jsonl")[0], self.rows("tracks/speech.jsonl")[0]
        self.assertEqual((e["observation"], e["names"], e["names_now"]), ("戴草帽的老人 收起渔网", {A: "戴草帽的老人"}, {A: "船长"}))
        self.assertEqual((t["names"], "names_now" in t), ({A: "船长"}, False))
        m = [x for x in self.rows("understanding.jsonl")[0]["moves"] if x["kind"] != "relation"]
        self.assertEqual([(x["kind"], x.get("from"), x["to"]) for x in m], [("new_person", None, "戴草帽的老人"), ("renamed", "戴草帽的老人", "船长")])
        self.assertEqual(common.load_json(self.d / "cast.json")["people"][0]["former"], ["戴草帽的老人"])
        # 册子里的人：旧称呼和新称呼都能用，时间由依据定
        up = dict(name="Hank", level="name", seen=seen, same_as="船长", why="同一顶草帽同一张脸", since=30_000, basis=[at(30_000, "heard", "Hank, over here")])
        self.assertIn("NAME_TOO_EARLY", self.turn(1, [person(1, **up)], [(30_000, "Hank", "Hank, over here")], "{Hank} 点灯", ok=False))
        self.turn(1, [person(1, **up)], [(30_000, "Hank", "Hank, over here")], "{船长} 点灯", dict(so_far="{船长} 名叫 {Hank}，守着一条渔船", no_change="只知道了他的名字"))
        self.assertEqual(self.rows("tracks/visual.jsonl")[1]["observation"], "船长 点灯")
        self.assertEqual(self.rows("understanding.jsonl")[1]["so_far"], "船长 名叫 Hank，守着一条渔船")
        with gates.Ledger(self.d) as g:
            self.assertEqual(g.issue("w0003")["story"]["so_far"], "船长 名叫 Hank，守着一条渔船")

    def test_name_needs_proof_from_the_film(self):
        n = lambda lines=(), visual="", **k: self.turn(0, [person(1, seen=seen, **k)], lines, visual, ok=False)
        self.assertIn("NAME_NO_BASIS", n(name="父亲", level="role"))
        self.assertIn("NAME_NOT_HEARD", n(name="Mia", level="name", basis=[at(1000, "seen", "一看就是那位演员")]))
        self.assertIn("HEARD_FAR", n(name="父亲", level="role", since=1, basis=[at(90_000, "heard", "Papa, wait for me")]))
        self.assertIn("HEARD_FAR", gates.NOTICE)  # 时间写偏只提醒
        self.assertIn("PROOF_MISSING", n(name="父亲", level="role", basis=[at(5000, "heard", "")]))
        say = dict(name="Mia", level="name", since=5000, basis=[at(5000, "heard", "Mia, come here")])
        self.assertIn("NAME_IS_ID", n([(5000, "Mia", "Mia, come here")], "p1 抱起花盆", **say))
        self.assertIn("NAME_REF", n([(5000, "Mia", "Mia, come here")], "{Bob} 抱起花盆", **say))
        self.assertEqual(n([(5000, "Mia", "Mia, come here")], "{Mia} 抱起写着“Mia”的花盆", **say), set())

    def test_story_must_say_something(self):
        me = [person(1, seen=seen)]
        n = lambda s: self.turn(0, me, story=s, ok=False)
        self.assertIn("STORY_MISSING", n(dict(so_far=" ")))
        self.assertIn("THREAD_UNKNOWN", n(dict(so_far="一个路人在街上慢慢走着", close=[dict(id="t9", result="dropped", now="不重要了")])))
        self.assertIn("LOOK_UNKNOWN", n(dict(so_far="一个路人在街上慢慢走着", no_change="没有新的信息", looks=[dict(id="L9", found="看清楚了动作", changed=False)])))

    def test_length_and_count_are_free(self):
        """写多长、写几条不管；没解开的多、名字漏了花括号，只提醒。"""
        new = [dict(fact="很长的新事" * 40, key=True, **at(5000, "heard", "Mia, come here")) for _ in range(9)]
        s = dict(so_far="长" * 2000, new=new, open=[dict(kind="question", what=f"第 {i} 个疑问" * 20, why="画面里没有交代") for i in range(12)])
        me = person(1, seen=seen, name="Mia", level="name", since=5000, basis=[at(5000, "heard", "Mia, come here")], notes=[dict(text="备注" * 100, **at(5000, "heard", "Mia, come here"))])
        r = self.turn(0, [me], [(5000, "Mia", "Mia, come here")], "Mia 抱起花盆", s)
        self.assertEqual((r["status"], {i["code"] for i in r["issues"]}, {i["level"] for i in r["issues"]}), ("done", {"THREADS_MANY", "NAME_UNMARKED"}, {"notice"}))
        with gates.Ledger(self.d) as g:
            card = g.issue("w0002")["story"]
        self.assertEqual((len(card["so_far"]), len(card["keys"]), len(card["open"])), (2000, 9, 12))
        self.turn(1, [], story=dict(so_far="无"))  # 只写一个字、没说明为什么没变化，也收

    def test_strict_order(self):
        with gates.Ledger(self.d) as g:
            with self.assertRaises(common.LedgerError) as e:
                g.issue("w0002")
            self.assertEqual(e.exception.code, "WINDOW_ORDER")
            with self.assertRaises(common.LedgerError) as e:
                g.submit(self.sub(0, []))
            self.assertEqual(e.exception.code, "CARD_MISSING")
            g.issue("w0001")
            self.assertNotIn("read_code", g.issue("w0001"))
        self.first()
        with gates.Ledger(self.d) as g:
            g.issue("w0002")
            g.rule_name(MAN, "屋主", "name", "看片确认他是屋主", "owner")
            with self.assertRaises(common.LedgerError) as e:
                g.submit(self.sub(1, []))
            self.assertEqual(e.exception.code, "CARD_STALE")

    def test_redone_window_makes_later_ones_wait(self):
        self.first()
        self.second()
        (self.d / "parts/w0001.jsonl").unlink()
        with gates.Ledger(self.d) as g:
            self.assertEqual([(x["win_id"], x["status"]) for x in g.pending()], [("w0001", "todo"), ("w0002", "stale"), ("w0003", "todo")])
        self.turn(0, [person(1, name=MAN, seen=seen), person(2, name=GIRL, seen=seen)], visual=f"{{{MAN}}} 独自进屋")
        with gates.Ledger(self.d) as g:
            self.assertEqual(g.next_win(), "w0002")
        self.turn(1, [person(1, name=MAN, seen=seen, same_as=MAN, why="同一张脸同一身工装")])
        self.assertEqual([x["kind"] for x in self.rows("understanding_later.jsonl")], ["superseded"])  # 旧的那份理解另存，没有丢

    def test_name_learned_halfway(self):
        """老人物在一窗中间报出名字：之前的台词仍写旧称呼，认得出是同一个人。"""
        self.first()
        name = "Pamela the Very Long Named Woman on the Phone"  # 称呼不限长短
        me = person(1, name=name, level="name", seen=seen, same_as=GIRL, why="同一张脸", since=9000, basis=[at(9000, "heard", f"This is {name}")])
        self.turn(1, [me], [(5000, GIRL, "Hello"), (9000, name, f"This is {name}")], f"{{{name}}} 挂了电话")
        self.assertEqual([(e["speaker_id"], e["names"][KID]) for e in self.rows("tracks/speech.jsonl")][1:], [(KID, GIRL), (KID, name)])

    def test_why_it_was_returned_is_kept(self):
        self.first()
        bad = [person(1, name="Mia", seen=seen, same_as="没这个人", why="同一张脸")]
        self.turn(1, bad, ok=False)
        self.turn(1, bad, ok=False)  # 同一份重交不重复记
        self.second()
        r = self.rows("rejections.jsonl")
        self.assertEqual([(x["win_id"], x["attempt"], x["status"]) for x in r], [("w0002", 1, "failed")])
        self.assertTrue(all(i["code"] and i["detail"] for i in r[0]["issues"]))

    def test_look_back_only(self):
        with gates.Ledger(self.d) as g:
            g.issue("w0001")
            with self.assertRaises(common.LedgerError) as e:
                g.look("w0002", 0, 5000, "想提前看看后面")
            self.assertEqual(e.exception.code, "LOOK_AHEAD")
            with self.assertRaises(common.LedgerError):
                g.allowed([400_000])
            g.allowed([100_000])
        self.first()
        with gates.Ledger(self.d) as g:
            g.issue("w0002")
            for a, b, why, c in ((0, 900_000, "核对谁牵着谁", "LOOK_RANGE"), (0, 5000, " ", "LOOK_NO_REASON")):
                with self.assertRaises(common.LedgerError) as e:
                    g.look("w0001", a, b, why)
                self.assertEqual(e.exception.code, c)
            self.assertEqual(g.look("w0001", 0, 200_000, "看", save=False)["local_ms"], [0, 200_000])  # 看多长由模型定
            self.assertEqual(g.look("w0001", 20_000, 22_000, "核对是谁牵着谁")["id"], "L1")
        eid = self.rows("tracks/visual.jsonl")[0]["id"]
        me = [person(1, name=GIRL, seen=seen, same_as=GIRL, why="同一条辫子同一张脸")]
        fix = dict(target_id=eid, after=dict(observation=f"{{{GIRL}}} 拉着 {{{MAN}}} 进屋"), reason="回看发现是女孩在前面拉", look="L1")
        base = dict(so_far="女孩主动拉着男子进屋")
        self.assertIn("LOOK_UNREPORTED", self.turn(1, me, story=base | dict(no_change="没有新的信息"), ok=False))
        told = base | dict(looks=[dict(id="L1", found="女孩走在前面拉着他", changed=True)], changed=[dict(was="男子牵着女孩", now="女孩拉着男子", **at(20_500, "seen", "女孩在前面拉", win="w0001"))])
        self.assertIn("FIX_TARGET", self.turn(1, me, story=told, fixes=[fix | dict(look="L7")], ok=False))
        self.assertIn("FIX_TARGET", self.turn(1, me, story=told, fixes=[fix | dict(target_id="w0009-vi-0001")], ok=False))
        for ms in (22_000, 20_000, 30_000, "x"):  # 只能往前收，也不能收到开头之前
            self.assertIn("FIX_TARGET", self.turn(1, me, story=told, fixes=[fix | dict(after=dict(end_ms=ms))], ok=False))
        self.assertIn("FIX_TARGET", self.turn(1, me, story=told, fixes=[fix | dict(after=dict(start_ms=20_500))], ok=False))
        shot = self.rows("tracks/shot.jsonl")[0]
        self.assertIn("FIX_TARGET", self.turn(1, me, story=told, fixes=[fix | dict(target_id=shot["id"], after=dict(end_ms=1000))], ok=False))
        self.turn(1, me, story=told, fixes=[fix | dict(after=fix["after"] | dict(end_ms=21_000))])
        e = self.rows("tracks/visual.jsonl")[0]
        self.assertEqual((e["start_ms"], e["end_ms"]), (20_000, 21_000))
        self.assertEqual((e["observation"], e["ext"]["fixed_in"]), (f"{GIRL} 拉着 {MAN} 进屋", ["w0002"]))
        self.assertIn("牵着", (self.d / "parts/w0001.jsonl").read_text())  # 原记录还在
        r = self.rows("understanding.jsonl")[1]
        self.assertEqual((r["looks"][0]["span_ms"], r["changed"][0]["ms"], r["fixes"][0]["was"]["observation"]), ([20_000, 22_000], 20_500, f"{MAN} 牵着 {GIRL} 走进屋"))
        with gates.Ledger(self.d) as g:
            self.assertEqual(g.audit()["looks"], dict(count=1, seconds=2.0, by_window=dict(w0002=1)))

    def test_overlap_rows_survive_a_later_fix_and_a_split(self):
        """两窗在重叠处写了一模一样的牌子和动作，两条都留；后来修订第一窗那条、把人裁决成两个人，第二窗的都还在。走完整的交卷、修订、裁决、重建。"""
        a, b = self.p["windows"][:2]
        t = b["media_start_ms"] + 300
        self.assertLess(t + 1500, a["media_end_ms"])
        def go(i, w, people, story, **k):
            s = self.sub(i, people, story=story, **k)
            at = dict(start_ms=t - w["media_start_ms"], end_ms=t + 1500 - w["media_start_ms"], track="visual", **MODEL)
            s["events"] = sorted([*s["events"], at | dict(kind="on_screen_text", text="出口", observation="门上的牌子"), at | dict(kind="action", observation=f"{{{MAN}}} 点头", participants=[MAN])], key=lambda e: e["start_ms"])
            with gates.Ledger(self.d) as g:
                r = send(g, s)
            self.assertEqual(r["status"], "done", r["issues"])
        go(0, a, [person(1, name=MAN, seen=seen)], None)
        sign = lambda: [(e["win_id"], e["text"], e["end_ms"] - t) for e in self.rows("tracks/visual.jsonl") if e["kind"] == "on_screen_text"]
        nod = lambda: [(e["win_id"], e["participants"]) for e in self.rows("tracks/visual.jsonl") if e["kind"] == "action"]
        eid = next(e["id"] for e in self.rows("tracks/visual.jsonl") if e["kind"] == "on_screen_text")
        with gates.Ledger(self.d) as g:
            g.issue("w0002")
            local = t - a["media_start_ms"]
            g.look("w0001", local, local + 1500, "核对牌子上的字")
        go(1, b, [person(1, name=MAN, seen=seen, same_as=MAN, why="同一张脸")], dict(so_far="牌子写的是入口", looks=[dict(id="L1", found="第一块写的是入口", changed=True)], no_change="没有新的信息"),
           fixes=[dict(target_id=eid, after=dict(text="入口", end_ms=local + 700), reason="看错了字", look="L1")])
        self.assertEqual(sign(), [("w0001", "入口", 700), ("w0002", "出口", 1500)])
        self.assertEqual(nod(), [("w0001", [A]), ("w0002", [A])])
        (self.d / "cast_decisions.jsonl").write_text(common.jsonl([dict(a=A, b="w0002-p1", verdict="different", reason="脸不一样", by="测试")]))
        with gates.Ledger(self.d):  # 打开就重建
            pass
        self.assertEqual(nod(), [("w0001", [A]), ("w0002", ["w0002-p1"])])
        self.assertEqual(sign(), [("w0001", "入口", 700), ("w0002", "出口", 1500)])

    def test_fix_that_leaves_words_out_is_asked_once(self):
        """改前一窗的一条，而这一窗的几句正和它并成一条：没带上的先退回一次原样列出，再交就收，留下记录；带上了的不问。镜头、台词、声音都一样。走完整的交卷、回看、修订、重建。"""
        a, b = self.p["windows"][:2]
        t = b["media_start_ms"]  # 第二窗的开头落在两窗重叠处
        kinds = dict(shot=("observation", "门口的人手里拿着枪", "他转身进屋，灯灭了", "门口的人手里拿着花盆", {}),
                     speech=("text", "Come on, open", "Come on, open the door and run.", "Come on, over there", dict(kind="dialogue", speaker_id="unknown", speaker_note="背对镜头", candidates=[], visibility="off")),
                     sound=("observation", "远处的敲门声", "远处的敲门声，随后一声巨响", "远处的脚步声", dict(kind="effect", diegetic="diegetic", loudness="clear")))
        for track, (k, first, second, now, more) in kinds.items():
            for take in ("没带上", "带上了"):
                with self.subTest(track=track, take=take):
                    self.start(700_000)
                    def sub(i, w, text, story=None, **x):
                        s, dur = self.sub(i, [], story=story, **x), w["local_dur_ms"]
                        at = t - w["media_start_ms"]
                        row = dict(track=track, **{k: text}, **more, **MODEL)
                        if track == "shot":
                            s["events"] = [row | dict(start_ms=0, end_ms=dur)]
                        else:
                            s["events"] = sorted([*s["events"], row | dict(start_ms=at + 100, end_ms=at + 1500)], key=lambda e: e["start_ms"])
                        return s
                    with gates.Ledger(self.d) as g:
                        r = send(g, sub(0, a, first))
                        self.assertEqual(r["status"], "done", r["issues"])
                    eid = next(e["id"] for e in self.rows(f"tracks/{track}.jsonl") if e[k] == first)
                    with gates.Ledger(self.d) as g:
                        g.issue("w0002")
                        g.look("w0001", 20_000, 22_000, "核对一下")
                    said = now if take == "没带上" else f"{now}。{second}"
                    two = sub(1, b, second, dict(so_far="门口有人", looks=[dict(id="L1", found="看清了", changed=True)], no_change="没有新的信息"),
                              fixes=[dict(target_id=eid, after={k: said}, reason="看错了", look="L1")])
                    with gates.Ledger(self.d) as g:
                        r = send(g, two)
                    if take == "没带上":
                        self.assertEqual([i["code"] for i in r["issues"] if i["level"] == "error"], ["FIX_LEAVES_OUT"])
                        self.assertIn(second, r["issues"][-1]["detail"])
                        self.assertFalse((self.d / "parts/w0002.jsonl").exists())
                        with gates.Ledger(self.d) as g:
                            r = send(g, two)
                    self.assertEqual(r["status"], "done", r["issues"])
                    with gates.Ledger(self.d):  # 重新打开再建一次
                        pass
                    e = next(e for e in self.rows(f"tracks/{track}.jsonl") if e["id"] == eid)
                    self.assertEqual((e[k], [(x["win"], x["text"]) for x in e["ext"].get("left_out", ())]), (said, [("w0002", second)] if take == "没带上" else []))

    def test_own_left_out_in_ext_is_not_ours(self):
        """答卷自留栏里本来就有叫 left_out 的：照收，内容改名留着，不和程序记的混在一起。"""
        own = [dict(win="w0002", text="实验自己记的")]
        s = self.sub(0, [])
        s["events"][0]["ext"] = dict(left_out=own)
        with gates.Ledger(self.d) as g:
            r = send(g, s)
            self.assertEqual(r["status"], "done", r["issues"])
            g.issue("w0002")
            g.look("w0001", 0, 2000, "核对门口")
        s = self.sub(1, [], story=dict(so_far="有人进屋", looks=[dict(id="L1", found="看清了", changed=True)], no_change="没有新的信息"),
                     fixes=[dict(target_id=self.rows("tracks/shot.jsonl")[-1]["id"], after=dict(observation="空屋子"), reason="看错了", look="L1")])
        s["events"][0] |= dict(observation="他又走出来", ext=dict(left_out="别的"))
        for want in ("failed", "done"):
            with gates.Ledger(self.d) as g:
                self.assertEqual(send(g, s)["status"], want)
        e = [e.get("ext") or {} for e in self.rows("tracks/shot.jsonl")]
        self.assertEqual(e[0]["left_out_own"], own)
        self.assertEqual([[y["text"] for y in x["left_out"]] for x in e if "left_out" in x], [["他又走出来"]])

    def test_own_left_out_in_an_older_plan(self):
        """第 30 版的底稿，自留的 left_out 写成什么样都照收，下一窗照常出卡，内容原样留着。"""
        for own in ("一段文字", [dict(win="w0002", text="自己记的")]):
            with self.subTest(own=own), mock.patch.object(workplan, "RULES", 30):
                self.start(700_000)
                self.assertEqual(self.p["rules"], 30)
                for i in (0, 1):
                    s = self.sub(i, [], story=dict(so_far="门口有人", no_change="没有新的信息"))
                    s["events"][0]["ext"] = dict(left_out=own)
                    with gates.Ledger(self.d) as g:
                        r = send(g, s)
                        self.assertEqual(r["status"], "done", r["issues"])
                self.assertEqual(self.rows("tracks/shot.jsonl")[0]["ext"]["left_out"], own)

    def test_own_names_never_cover_each_other(self):
        """答卷同时用了 left_out 和 left_out_own：两份自留的和程序记的都在，和书写先后无关。"""
        shot = lambda n, text, **k: dict(id=f"w000{n}-sh-0001", win_id=f"w000{n}", track="shot", start_ms=(n - 1) * 30_000, end_ms=(n - 1) * 30_000 + 32_000, observation=text, _cut_start=n > 1, _cut_end=n < 2, **MODEL) | k
        wins = [dict(win_id=f"w000{n}", media_start_ms=(n - 1) * 30_000, media_end_ms=(n - 1) * 30_000 + 32_000, assign_start_ms=(n - 1) * 31_000) for n in (1, 2)]
        for ext in (dict(left_out="甲", left_out_own="乙"), dict(left_out_own="乙", left_out="甲")):
            parts = dict(w0001=[shot(1, "开门", ext=ext)], w0002=[shot(2, "进屋")])
            e, = gates.align(dict(rules=31, windows=wins), parts, {}, fixes=dict(w0002=[dict(target_id="w0001-sh-0001", after=dict(observation="推门"), reason="看错了")]))[0]
            self.assertEqual((e["ext"]["left_out_own_own"], e["ext"]["left_out_own"], [x["text"] for x in e["ext"]["left_out"]]), ("甲", "乙", ["进屋"]))

    def test_later_window_is_asked_too(self):
        """看第二窗时改过第一窗的镜头，第三窗又接着写同一个镜头：交第三窗时同样退回一次，不会悄悄没了。"""
        self.start(1_100_000)
        def go(i, text, story=None, **k):
            s = self.sub(i, [], story=story, **k)
            s["events"] = [dict(track="shot", start_ms=0, end_ms=self.p["windows"][i]["local_dur_ms"], observation=text, **MODEL)]
            with gates.Ledger(self.d) as g:
                return send(g, s)
        self.assertEqual(go(0, "门口的人")["status"], "done")
        eid = self.rows("tracks/shot.jsonl")[0]["id"]
        with gates.Ledger(self.d) as g:
            g.issue("w0002")
            g.look("w0001", 20_000, 22_000, "核对一下")
        r = go(1, "他进屋", dict(so_far="门口有人", looks=[dict(id="L1", found="看清了", changed=True)], no_change="没有新的信息"), fixes=[dict(target_id=eid, after=dict(observation="门口的人拿着花盆。他进屋"), reason="看清了", look="L1")])
        self.assertEqual(r["status"], "done", r["issues"])
        with gates.Ledger(self.d) as g:
            g.issue("w0003")
        got = [go(2, "他又走出来", dict(so_far="门口有人", no_change="没有新的信息")) for _ in range(2)]
        self.assertEqual([x["status"] for x in got], ["failed", "done"])
        self.assertIn("没留下“他又走出来”", got[0]["issues"][-1]["detail"])
        e, = self.rows("tracks/shot.jsonl")
        self.assertEqual((e["observation"], [x["text"] for x in e["ext"]["left_out"]]), ("门口的人拿着花盆。他进屋", ["他又走出来"]))

    def test_returned_redo_keeps_the_old_understanding(self):
        """前面的窗重做，后一窗要重交。重交时不管因为什么、退回几次，原来那份理解都只另存一份，不会丢。"""
        me = lambda **k: [person(1, name=MAN, seen=seen, **k)]
        again = me(same_as=MAN, why="同一张脸同一身工装")
        for bad in ("写法不对", "修订没带上"):
            with self.subTest(bad):
                self.start(700_000)
                self.first()
                self.second()
                old = self.rows("understanding.jsonl")[1]
                (self.d / "parts/w0001.jsonl").unlink()
                self.turn(0, me(), visual=f"{{{MAN}}} 独自进屋")
                if bad == "写法不对":
                    self.turn(1, again, visual="有人点头", act=-5000, ok=False)
                    self.turn(1, again, visual="有人点头", act=-6000, ok=False)
                else:
                    with gates.Ledger(self.d) as g:
                        g.issue("w0002")
                        g.look("w0001", 0, 2000, "核对门口")
                    s = self.sub(1, again, story=dict(so_far="有人进屋", looks=[dict(id="L1", found="看清了", changed=True)], no_change="没有新的信息"),
                                 fixes=[dict(target_id=[e["id"] for e in self.rows("tracks/shot.jsonl") if e["win_id"] == "w0001"][-1], after=dict(observation="空屋子"), reason="看错了", look="L1")])
                    s["events"][0]["observation"] = "他又走出来"
                    with gates.Ledger(self.d) as g:
                        r = send(g, s)
                        self.assertEqual(codes(r, "error"), {"FIX_LEAVES_OUT"}, r["issues"])
                kept = self.rows("understanding_later.jsonl")
                self.assertEqual([(x["kind"], x["record"]["sha"]) for x in kept], [("superseded", old["sha"])])
                if bad == "写法不对":
                    self.turn(1, again)
                else:
                    with gates.Ledger(self.d) as g:
                        self.assertEqual(send(g, s)["status"], "done")
                self.assertEqual(self.rows("understanding_later.jsonl"), kept)

    def test_old_understanding_is_kept_once_across_a_break(self):
        """第二窗重交，旧理解刚另存就断了；重开后先补交第一窗，再交第二窗：旧理解仍只有一份。"""
        me = lambda **k: [person(1, name=MAN, seen=seen, **k)]
        self.first()
        self.second()
        old = self.rows("understanding.jsonl")[1]["sha"]
        (self.d / "parts/w0001.jsonl").unlink()
        one, two = self.sub(0, me(), visual=f"{{{MAN}}} 独自进屋"), self.sub(1, me(same_as=MAN, why="同一张脸同一身工装"))
        deaf = one | dict(no_audio="试了几次都没有声音", reads=[{k: v for k, v in r.items() if k != "audio"} | dict(modalities=["frames"]) for r in one["reads"]])
        with gates.Ledger(self.d) as g:
            r = send(g, deaf)
            self.assertEqual(r["status"], "done", r["issues"])
            g.issue("w0002")
            with mock.patch.object(gates, "dump_json", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                g.submit(two | dict(events=[]))
        kinds = lambda: [(x["kind"], x.get("record", {}).get("sha")) for x in self.rows("understanding_later.jsonl")]
        self.assertEqual(kinds(), [("superseded", old)])
        with gates.Ledger(self.d) as g:
            self.assertEqual(g.late(one, "没变")["status"], "done")
            self.assertEqual(send(g, two)["status"], "done")
        self.assertEqual(kinds(), [("superseded", old), ("late_audio", None)])

    def test_cut_off_before_it_was_told(self):
        """退回的话还没送出去就断了：重开后再交，还会再问一次。"""
        self.first()
        s = self.sub(1, [], story=dict(so_far="有人进屋", looks=[dict(id="L1", found="看清了", changed=True)], no_change="没有新的信息"),
                     fixes=[dict(target_id=self.rows("tracks/shot.jsonl")[-1]["id"], after=dict(observation="空屋子"), reason="看错了", look="L1")])
        s["events"][0]["observation"] = "他又走出来"
        with gates.Ledger(self.d) as g:
            g.issue("w0002")
            g.look("w0001", 0, 2000, "核对门口")
        with gates.Ledger(self.d) as g, mock.patch.object(g, "rebuild", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            send(g, s)
        self.assertEqual(common.load_json(self.d / "receipts/w0002.json")["status"], "failed")
        for want in ("failed", "done"):
            with gates.Ledger(self.d) as g:
                self.assertEqual(send(g, s)["status"], want)

    def test_what_counts_as_left_out(self):
        """整句留下才算；反过来说的、差一个空格或符号的都不算。以后各窗接着写的也记；更早那几窗写的，修订时看得到，不记。"""
        row = lambda n, text: dict(id=f"w000{n}-sh-0001", win_id=f"w000{n}", observation=text)
        left = lambda now, *late: [x["text"] for x in gates._left_out(dict(observation=now), late, "observation")]
        for now, late, gone in (("蓝车开过。白车也开过。", "白车也开过", 0), ("Come on. Open the  door, and run", "Open the door", 0), ("Well, don't go!", "Don't go!", 0), ("夜里禁止开灯。", "开灯。", 1),
                                ("开门，关灯。", "关灯", 0), ("开门、关灯。", "关灯", 1), ("禁止开门、关灯。", "关灯", 1), ("他拒绝开门、关灯。", "关灯", 1), ("如果他开门、关灯，就会触发警报。", "关灯", 1),  # 顿号后面的照样问，宁可多问
                                ("牌子写着 5 度", "-5 度", 1), ("-5 度", "5 度", 1),
                                ("Nowhere", "Now here", 1), ("气温为5", "气温为5°", 1), ("气温为5°", "气温为5", 1), ("气温为5.3", "气温为5", 1), ("他走了？", "他走了。", 1)):
            self.assertEqual(left(now, row(2, late)), [late] * gone, (now, late))
        self.assertEqual(left("{p1|甲}进屋\n灯灭", row(2, "{w0002-p3|甲}进屋"), row(3, "灯又亮了")), ["灯又亮了"])
        wins = [dict(win_id=f"w000{i + 1}", media_start_ms=i * 30_000, media_end_ms=i * 30_000 + 32_000, assign_start_ms=i * 30_000 + (1000 if i else 0)) for i in range(3)]
        shot = lambda i, text, **k: row(i + 1, text) | dict(track="shot", start_ms=i * 30_000, end_ms=i * 30_000 + 32_000, _cut_start=i > 0, _cut_end=i < 2, **MODEL) | k
        more = [dict(scene="门口", on_screen=["p1"]), dict(scene="楼顶", on_screen=["p1", "p2"], camera="手持"), {}]
        parts = {f"w000{i + 1}": [shot(i, x, **more[i])] for i, x in enumerate(("开门", "进屋", "关灯"))}
        people = {"w0001": [person(1, id="p1", name="甲")], "w0002": [person(1, id="p1", name="甲", same_as="w0001-p1", why="同一张脸"), person(2, id="p2", name="乙")]}
        for rules, want in ((30, None), (31, [("observation", "进屋"), ("observation", "关灯"), ("scene", "楼顶"), ("on_screen", "乙")])):  # 机位没改过，不记
            e, = gates.align(dict(rules=rules, windows=wins), parts, people, fixes=dict(w0002=[dict(target_id="w0001-sh-0001", after=dict(observation="推门", scene="门外", on_screen=["w0001-p1"]), reason="看错了")]))[0]
            self.assertEqual((e["observation"], e["scene"], [(x["field"], x["text"]) for x in e["ext"]["left_out"]] if "left_out" in e["ext"] else None), ("推门", "门外", want))

    def test_same_title_is_told_apart(self):
        p = lambda i, **k: dict(id=f"w000{i}-p1") | k
        n = un.labels([p(1, name="父亲", relations=[dict(to="w0003-p1", **{"is": "父亲"})]), p(2, name="父亲", relations=[dict(to="w0004-p1", **{"is": "父亲"})]), p(3, name="Mia"), p(4, name="Oscar")])
        self.assertEqual(list(n.values()), ["Mia 的父亲", "Oscar 的父亲", "Mia", "Oscar"])
        n = un.labels([p(1, name="Otto", age_group="儿童"), p(2, name="Otto", age_group="老年"), p(3, name="邻居"), p(4, name="邻居")])
        self.assertEqual(list(n.values()), ["Otto（儿童）", "Otto（老年）", "邻居（第 3 段起）", "邻居（第 4 段起）"])

    def test_card_leaves_nothing_out_in_a_long_film(self):
        long = [(f"w{i:04d}", dict(so_far="概" * 300, new=[dict(fact="事" * 80, key=True, **at(1, "seen", "画面"))])) for i in range(1, 201)]
        ppl = {f"w{i:04d}": [person(j, id=f"p{j}", name=f"路人{i}-{j}".replace("-", "之"), appearance="衣" * 200) for j in range(1, 4)] for i in range(1, 201)}
        from core import cast
        c = un.brief(cast.resolve(ppl), un.state(long))
        self.assertEqual((len(c["roster"]), len(c["story"]["keys"]), {len(p["appearance"]) for p in c["roster"]}), (600, 200, {200}))


class Midway(Watch):
    """单看一部片，看到一半写小传：之后的卡只详细写用得上的人。"""
    for _n in [n for n in dir(Watch) if n.startswith("test_")]:
        locals()[_n] = None  # 不重跑父类的测试

    def test_card_gets_short_after_lives_are_written(self):
        self.start(1_100_000)
        DOG = "门口的邻居"
        with gates.Ledger(self.d) as g:
            with self.assertRaises(common.HarnessError):  # 一窗都没看，没有可写的人
                g.lives(dict(people=[dict(who="谁", text="某人")]))
        self.turn(0, [person(1, name=MAN, seen=seen), person(2, name=GIRL, seen=seen), person(3, name=DOG, seen=seen)], [(5000, GIRL, "Can we go now")], f"{{{MAN}}} 牵着 {{{GIRL}}} 走进屋",
                  dict(so_far="一行人进了屋", open=[dict(kind="guess", what="他可能是女孩的父亲", why="两人牵手进门")]))
        with gates.Ledger(self.d) as g:
            k = g.issue("w0002")
            self.assertEqual((len(k["roster"]), "others" in k, "less" in k["how"]), (3, False, False))  # 没写小传就一直全印
            with self.assertRaises(common.HarnessError):
                g.lives(dict(people=[dict(who=MAN, text="带孩子的人")], faces=[dict(who=MAN)]))
            said = g.lives(dict(people=[dict(who=MAN, text="带着女孩来做客的人。")]))
            self.assertIn("重新出一次", said)
            k = g.issue("w0002")
            self.assertEqual([(r["name"], r["life"]) for r in k["roster"]], [(MAN, "带着女孩来做客的人。")])
            self.assertEqual(sorted(k["others"]), sorted([f"{GIRL}（w0001）", f"{DOG}（w0001）"]))
            self.assertIn("less", k["how"])
            self.assertEqual(len(g._card("w0001")[0]["roster"]), 0)  # 重看前面的窗，读不到后来写的
        self.assertEqual(lookup.who(self.d, MAN)["life"], "带着女孩来做客的人。")
        self.second()  # 没印详细的女孩照样能认领，再出场就又详细写
        with gates.Ledger(self.d) as g:
            k = g.issue("w0003")
            self.assertEqual({r["name"] for r in k["roster"]}, {"父亲", "Mia"})
            self.assertEqual(k["others"], [f"{DOG}（w0001）"])
            g.lives(dict(people=[dict(who="父亲", drop=True), dict(who="Mia", text="父亲的女儿。")]))
            k = g.issue("w0003")
            self.assertEqual([(r["name"], r["life"], "notes" in r) for r in k["roster"]], [("Mia", "父亲的女儿。", False)])
            self.assertIn("1 条", k["roster"][0]["more"])
            g.print_all(True)
            self.assertEqual(len(g.issue("w0003")["roster"]), 3)

    def test_reminds_when_idle_people_fill_the_card(self):
        """久没出场的人印得太多才提醒；有小传的、疑问牵涉到的、刚出过场的都不算。"""
        rows = [dict(tag=f"w0001-p{i}", last_seen="w0001", notes=["记" * 700]) for i in range(1, 13)]
        book, story = dict(people=[], alias={}, labels={}), dict(open=[])
        ask = lambda w, rs=rows, st=story: un.idle(dict(roster=rs), w, book, st)
        self.assertIn("12 人", ask("w0011"))
        self.assertIsNone(ask("w0010"))
        self.assertIsNone(ask("w0011", rows[:7]))
        self.assertIsNone(ask("w0011", [r | dict(life="某人") for r in rows]))
        self.assertIsNone(ask("w0011", st=dict(open=[dict(what="他们是谁", win_id="w0001", who=[r["tag"] for r in rows])])))


class Media(unittest.TestCase):
    """真切一段素材：回看命令交出画面和声音，时间对得上。"""

    def test_look_and_clues_commands(self):
        def run(*a):
            o = io.StringIO()
            with contextlib.redirect_stdout(o), contextlib.redirect_stderr(o):
                c = cli.main([*map(str, a)])
            return c, o.getvalue()
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            src, r = make_source(d), d / "run"
            common.dump_json(d / "t.json", timeline.register_source(src, "SYN"))
            base = ("--source", src, "--timeline", d / "t.json")
            self.assertEqual(run("plan", *base, "--channel", "openai-responses", "--run", r, "--window-ms", 12_000)[0], 0)
            self.assertEqual(run("cut", *base, "--run", r, "--media", d / "m")[0], 0)
            plan, maps = workplan.load(r / "workplan.json"), common.load_json(r / "timeline_map.json")["slices"]
            common.dump_json(d / "tools/whisper.json", dict(transcription=[dict(offsets={"from": x, "to": x + 1000}, text=f"line {x}") for x in (1000, 20_000)]))
            self.assertIn("WINDOW_ORDER", run("clues", "--run", r, "--win", "w0002", "--tools", d / "tools")[1])
            self.assertEqual(run("card", "--run", r, "--win", "w0001")[0], 0)
            out = run("clues", "--run", r, "--win", "w0001", "--tools", d / "tools")[1]
            self.assertIn("line 1000", out)
            self.assertNotIn("line 20000", out)
            peek = ("look", *base, "--run", r, "--out", d / "look", "--why", "核对颜色变化")
            self.assertIn("LOOK_AHEAD", run(*peek, "--win", "w0002", "--range", 0, 2000)[1])
            self.assertIn("LOOK_AHEAD", run("sheet", *base, "--map", r / "timeline_map.json", "--win", "w0002", "--clock", "local", "--times", "9000", "--out", d / "s", "--name", "x")[1])
            with gates.Ledger(r) as g:
                w = workplan.bind(plan["windows"][0], maps["w0001"])
                self.assertEqual(send(g, good(plan, w, events=[dict(track="shot", start_ms=0, end_ms=24_000, observation="渐变", **MODEL)]), maps["w0001"])["status"], "done")
            self.assertEqual(run("card", "--run", r, "--win", "w0002")[0], 0)
            c, o = run(*peek, "--win", "w0001", "--range", 3000, 6000, "--fps", 8)
            self.assertEqual(c, 0, o)
            o = json.loads(o)
            self.assertEqual((o["id"], o["recorded"][0]["observation"], o["use"]), ("L1", "渐变", "本窗已回看 1 次"))
            v = timeline.register_source(o["files"]["clip"], "C")
            self.assertAlmostEqual(v["duration_ms"], 3000, delta=80)
            self.assertIsNotNone(v["audio"])
            self.assertTrue(all(Path(f).stat().st_size for f in (*o["files"]["sheet"], o["files"]["audio"])))
            self.assertNotIn(str(d), (r / "looks.jsonl").read_text())


if __name__ == "__main__":
    unittest.main()

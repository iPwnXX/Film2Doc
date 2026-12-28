"""人物册：登记前必须查册子；编号不受交卷先后影响；认错的能拦、能改、不会一路错下去。"""
import contextlib
import io
import itertools
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import cast, cli, common, gates, schema, understanding as un
from tests.helpers import MODEL, codes, good, make_plan, person, send

A, B = "w0001-p1", "w0002-p1"
who = lambda i, **k: dict(id=f"p{i}", type="person") | k
seen = [dict(ms=1000, pos="only")]


def v(a, b, score, ms=(9000, 9000)):
    return dict(a=a, b=b, score=score, ms=list(ms))


def table(ms, special, base=0.1):
    """补全两两分数：没写明的都是 base。"""
    return [v(a, b, special.get((a, b), base), (ms[a], ms[b])) for a, b in itertools.combinations(sorted(ms), 2)]


class Resolve(unittest.TestCase):
    def groups(self, r):
        return sorted(p["ext"]["members"] for p in r["people"] if len(p["ext"]["members"]) > 1)

    TWO = dict(w0001=[who(1), who(2)], w0002=[who(1), who(2)])
    MS = {n: 9000 for n in (A, "w0001-p2", B, "w0002-p2")}

    def test_same_label_in_two_windows_is_not_the_same_person(self):
        r = cast.resolve(self.TWO)
        self.assertEqual(self.groups(r), [])
        self.assertEqual(len(r["unverified"]), 4)

    def test_voice_joins_parallel_windows(self):
        r = cast.resolve(self.TWO, voice=table(self.MS, {(A, "w0002-p2"): 0.8, ("w0001-p2", B): 0.75}))
        self.assertEqual(self.groups(r), [[A, "w0002-p2"], ["w0001-p2", B]])
        self.assertEqual(r["people"][0]["confidence"], "medium")  # 只有声音一种依据

    def test_voice_steps_back_when_it_cannot_tell_people_apart(self):
        """同一窗里明明是两个人，声音却很像：这部片子不能靠声音并人。"""
        r = cast.resolve(self.TWO, voice=table(self.MS, {(A, "w0001-p2"): 0.8, (A, "w0002-p2"): 0.9}))
        self.assertEqual((self.groups(r), r["voice_can_merge"]), ([], False))
        self.assertEqual([(d["a"], d["b"]) for d in r["doubts"]], [(A, "w0002-p2")])

    def test_close_second_or_short_speech_is_only_a_doubt(self):
        r = cast.resolve(self.TWO, voice=table(self.MS, {(A, B): 0.75, (A, "w0002-p2"): 0.70}))
        self.assertEqual(self.groups(r), [])
        r = cast.resolve(self.TWO, voice=table(self.MS | {B: 3000}, {(A, B): 0.8}))
        self.assertEqual((self.groups(r), len(r["doubts"])), ([], 1))

    def test_wrong_claim_is_stopped_by_voice(self):
        p = dict(w0001=[who(1), who(2)], w0002=[who(1, same_as=A)])
        r = cast.resolve(p, voice=table({n: 9000 for n in (A, "w0001-p2", B)}, {("w0001-p2", B): 0.8}))
        self.assertEqual(self.groups(r), [["w0001-p2", B]])
        self.assertEqual(r["doubts"][0]["against"], ["voice"])

    def test_a_voice_ruled_the_same_person_is_not_asked_again(self):
        """第 2 段捏着嗓子，已裁决仍是他：第 3 段只和第 2 段不像，就不再问。没裁决过的照旧拦下。"""
        C = "w0003-p1"
        p = dict(w0001=[who(1)], w0002=[who(1, same_as=A)], w0003=[who(1, same_as=A)])
        v = table({n: 9000 for n in (A, B, C)}, {(A, B): 0.1, (A, C): 0.5, (B, C): 0.1})
        self.assertEqual(self.groups(cast.resolve(p, voice=v)), [[A, C]])
        rule = [dict(a=A, b=B, verdict="same")]
        r = cast.resolve(p, voice=v, decisions=rule)
        self.assertEqual((self.groups(r), r["doubts"]), ([[A, B, C]], []))
        p["w0003"] = [who(1, closest=B)]  # 写明不是他的，照旧不并
        self.assertEqual(self.groups(cast.resolve(p, voice=v, decisions=rule)), [[A, B]])

    def test_denial_beats_voice(self):
        p = dict(w0001=[who(1), who(2)], w0002=[who(1, closest=A)])
        r = cast.resolve(p, voice=table({n: 9000 for n in (A, "w0001-p2", B)}, {(A, B): 0.8}))
        self.assertEqual((self.groups(r), r["doubts"][0]["against"]), ([], ["denied"]))

    def test_error_does_not_travel_and_can_be_undone(self):
        """第 2 窗认错成第 1 窗的人，第 3 窗跟着认：裁决一条，后面跟着的都改过来。"""
        p = dict(w0001=[who(1)], w0002=[who(1, same_as=A)], w0003=[who(1, same_as=B)])
        self.assertEqual(self.groups(cast.resolve(p)), [[A, B, "w0003-p1"]])
        r = cast.resolve(p, decisions=[dict(a=A, b=B, verdict="different")])
        self.assertEqual((self.groups(r), r["doubts"]), ([[B, "w0003-p1"]], []))
        r = cast.resolve(p, decisions=[dict(a=A, b=B, verdict="different"), dict(a=A, b=B, verdict="same")])  # 后写的为准
        self.assertEqual(len(r["people"]), 1)

    def test_one_window_never_collapses_two_people(self):
        p = dict(w0001=[who(1)], w0002=[who(1, same_as=A), who(2)])
        r = cast.resolve(p, heard=[(A, "w0002-p2")])
        self.assertEqual((self.groups(r), r["doubts"][0]["against"]), ([[A, "w0002-p2"]], ["same_window"]))

    def test_claims_come_before_a_shared_line(self):
        """前一窗把一句话记给了甲，后一窗记给了乙，两人又都写明了是谁：不能因为这一句把甲乙并成一个人。"""
        p = dict(w0001=[who(1), who(2)], w0002=[who(8, same_as=A)], w0003=[who(2, same_as="w0001-p2"), who(3, same_as=A)])
        r = cast.resolve(p, heard=[("w0002-p8", "w0003-p2")])
        self.assertEqual(self.groups(r), [[A, "w0002-p8", "w0003-p3"], ["w0001-p2", "w0003-p2"]])
        self.assertEqual([(d["a"], d["b"], d["against"]) for d in r["doubts"]], [("w0002-p8", "w0003-p2", ["same_window"])])

    def test_split_votes_are_not_trusted(self):
        r = cast.resolve(self.TWO, heard=[(A, B), (A, "w0002-p2")])
        self.assertEqual((self.groups(r), len(r["doubts"])), ([], 1 + 1))
        r = cast.resolve(self.TWO, heard=[(A, B), (A, B), (A, "w0002-p2")])
        self.assertEqual(self.groups(r), [[A, B]])


class Ages(unittest.TestCase):
    """编号按年龄段分：不同年龄段不自动并，也不算没对上。"""
    groups = Resolve.groups

    def test_same_voice_other_age_stays_apart_without_doubt(self):
        kid, old = dict(age_group="儿童"), dict(age_group="老年")
        ms, near = Resolve.MS, {(A, "w0002-p2"): 0.8, ("w0001-p2", B): 0.75}
        p = dict(w0001=[who(1, **kid), who(2, **kid)], w0002=[who(1, **old), who(2, **old)])
        r = cast.resolve(p, voice=table(ms, near))
        self.assertEqual((self.groups(r), r["doubts"], r["unverified"]), ([], [], []))
        self.assertEqual([x["age_group"] for x in r["people"]], ["儿童", "儿童", "老年", "老年"])
        p["w0002"][1] = who(2, **kid)  # 同一年龄段照常归并
        self.assertEqual(self.groups(cast.resolve(p, voice=table(ms, near))), [[A, "w0002-p2"]])

    def test_own_older_self_does_not_spoil_voice_check(self):
        """同一窗里有他的童年和成年，两段声音像不说明这部片子声音不可靠。"""
        p = dict(w0001=[who(1, age_group="青年"), who(2, age_group="老年"), who(3, age_group="青年")], w0002=[who(1, age_group="青年")])
        ms = {n: 9000 for n in (A, "w0001-p2", "w0001-p3", B)}
        r = cast.resolve(p, voice=table(ms, {(A, "w0001-p2"): 0.8, (A, B): 0.85, ("w0001-p2", B): 0.8}))
        self.assertEqual((self.groups(r), r["voice_can_merge"]), ([[A, B]], True))

    def test_unlabelled_person_cannot_bridge_two_ages(self):
        p = dict(w0001=[who(1)], w0002=[who(1, age_group="儿童", same_as=A)], w0003=[who(1, age_group="老年", same_as=A)])
        r = cast.resolve(p)
        self.assertEqual(self.groups(r), [[A, B]])
        self.assertEqual(r["doubts"][0]["against"], ["age"])  # 认领与年龄段打架，要给人看

    def test_same_line_under_two_ages_is_a_doubt_and_human_can_merge(self):
        p = dict(w0001=[who(1, age_group="儿童")], w0002=[who(1, age_group="小孩")], w0003=[who(1, age_group="小孩", same_as=B)])
        r = cast.resolve(p, heard=[(A, B)])
        self.assertEqual((len(r["people"]), r["doubts"][0]["against"]), (2, ["age"]))
        r = cast.resolve(p, heard=[(A, B)], decisions=[dict(a=A, b=B, verdict="same")])
        self.assertEqual((self.groups(r), r["doubts"], r["people"][0]["ext"]["age_labels"]), ([[A, B, "w0003-p1"]], [], ["儿童", "小孩"]))

    def test_told_link_is_kept_but_never_merges(self):
        p = dict(w0001=[who(1)], w0002=[who(1, age_group="老年", other_age_of=A, other_age_why="旁白：这就是当年的奥托"), who(2, age_group="青年", other_age_of="p1", other_age_why="字幕写着二十年前")])
        r = cast.resolve(p, voice=table({n: 9000 for n in (A, B, "w0002-p2")}, {(A, B): 0.9}))
        self.assertEqual((self.groups(r), r["doubts"]), ([], []))
        self.assertEqual({x["id"]: x["other_ages"] for x in r["people"]}, {A: [B], B: [A, "w0002-p2"], "w0002-p2": [B]})
        self.assertEqual(schema.check_entities(dict(entities=r["people"])), [])
        self.assertEqual(un.brief(r, un.state([]))["age_groups"], ["老年", "青年"])


class Gate(unittest.TestCase):
    def setUp(self):
        self.p = make_plan("openai-responses", 60_000)
        self.w = self.p["windows"][0]

    def check(self, people, roster=()):
        s = good(self.p, self.w)
        next(e for e in s["events"] if e["track"] == "speech")["speaker_id"] = "路人1"
        card = dict(roster=list(roster), ages=roster if isinstance(roster, dict) else {}, names={f"册{i}": x for i, x in enumerate(roster)}, info={x: dict(name=f"册{i}", level="look") for i, x in enumerate(roster)})
        return codes(gates.check(self.p, "w0001", s | dict(people=people), card=card), "error")

    def test_first_window(self):
        self.assertEqual(self.check([person(1, seen=seen)]), set())
        self.assertEqual(self.check([dict(name="路人1", level="look", type="voice")]), set())
        self.assertIn("PERSON_UNLISTED", self.check([]))
        self.assertIn("PERSON_NO_PICTURE", self.check([person(1)]))
        self.assertIn("PERSON_SEEN", self.check([person(1, seen=[dict(ms=60_000, pos="only")])]))
        self.assertIn("PERSON_SEEN", self.check([person(1, seen=[dict(ms=5, pos="中间")])]))
        self.assertIn("PERSON_ID", self.check([person(1, seen=seen), dict(id=A, name="旁人", level="look", type="voice")]))
        self.assertIn("NAME_DUPLICATE", self.check([person(1, seen=seen)] * 2))
        self.assertIn("FIELD_UNKNOWN", self.check([person(1, seen=seen, height=7)]))
        self.assertIn("MALFORMED", self.check(["p1"]))

    def test_must_look_up_the_book_first(self):
        n = lambda **k: self.check([person(1, seen=seen, **k)], [A])
        self.assertIn("PERSON_UNCHECKED", n())
        self.assertIn("PERSON_UNCHECKED", n(closest="w0009-p9", why="发型和脸都不同"))
        self.assertIn("PERSON_NO_REASON", n(closest=A, why="…"))
        self.assertEqual(n(closest=A, why="无"), set())  # 只查写没写，不管长短
        self.assertIn("PERSON_NO_REASON", n(same_as=A))
        self.assertIn("PERSON_BAD_REF", n(same_as="w0009-p9", why="同一张脸同一个声音"))
        self.assertEqual(n(closest=A, why="他戴眼镜，声音更尖"), set())
        self.assertEqual(n(same_as=A, why="同一张脸，被叫 Aiden"), set())
        two = [person(i, seen=seen, same_as=A, why="同一张脸同一个声音") for i in (1, 2)]
        self.assertIn("PERSON_DOUBLE_CLAIM", self.check(two, [A]))


    def test_age_groups(self):
        n = lambda roster, **k: self.check([person(1, seen=seen, **k)], roster)
        old, look = {A: "老年"}, dict(closest=A, why="脸型不同，声音更尖")
        self.assertEqual(n({}, age_group="儿童"), set())
        self.assertEqual(n(old, age_group="儿童", why="片里另有六岁孩子的段落"), set())  # 册子里没有同龄人，不必写最像谁
        self.assertIn("PERSON_NO_REASON", n(old, age_group="儿童"))
        self.assertIn("PERSON_UNCHECKED", n(old, age_group="老年"))
        self.assertEqual(n(old, **look), set())  # 册子里只有一种年龄段，不催
        self.assertEqual(n(old | {"w0002-p1": "儿童"}, **look), set())  # 有几种年龄段时只提醒
        self.assertEqual(n(old, age_group="unknown", **look), set())
        self.assertIn("PERSON_AGE_MIXED", n(old, age_group="儿童", same_as=A, why="长得很像他"))
        told = dict(age_group="儿童", why="片里另有六岁孩子的段落", other_age_of=A)
        self.assertEqual(n(old, other_age_why="旁白说这是六岁的奥托", **told), set())
        self.assertIn("PERSON_NO_REASON", n(old, **told))
        self.assertIn("PERSON_BAD_REF", n(old, other_age_why="旁白说这是六岁的奥托", **told | dict(other_age_of="w0009-p1")))
        self.assertIn("PERSON_AGE_MIXED", n(old, other_age_why="旁白说这是他本人", **told | dict(age_group="老年", closest=A)))


class Book(unittest.TestCase):
    """走完整的发卡、交卷、比对、裁决。"""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.p = make_plan("openai-responses", 478_000)
        gates.workplan.freeze(self.p, self.d / "workplan.json")

    def cli(self, *a):
        o = io.StringIO()
        with contextlib.redirect_stdout(o), contextlib.redirect_stderr(o):
            return cli.main([*map(str, a)]), o.getvalue()

    def answer(self, i, people):
        w = self.p["windows"][i]
        s = good(self.p, w) | dict(people=people)
        for e in s["events"]:
            if e["track"] == "speech":
                e["speaker_id"] = people[0]["name"]
        s["events"].append(dict(track="visual", start_ms=5000, end_ms=6000, observation="挥手", kind="action", participants=[people[0]["name"]], **MODEL))
        return s

    def test_card_prints_book_and_gate_enforces_it(self):
        self.assertEqual(self.cli("card", "--run", self.d, "--win", "w0001")[0], 0)
        with gates.Ledger(self.d) as g:
            self.assertEqual(send(g, self.answer(0, [person(1, seen=seen, names_heard=["Ann"])]))["status"], "done")
        self.assertIn('"tag": "w0001-p1"', self.cli("card", "--run", self.d, "--win", "w0002")[1])
        with gates.Ledger(self.d) as g:
            self.assertIn("PERSON_UNCHECKED", codes(send(g, self.answer(1, [person(1, seen=seen)]))))
            self.assertEqual(send(g, self.answer(1, [person(1, seen=seen, same_as=A, why="同一张脸，被叫 Ann")]))["status"], "done")
            a = g.audit()
            self.assertEqual((a["cast"]["people"], a["cast"]["voice_check"], a["complete"]), (1, "todo", False))
        self.assertEqual(self.cli("cast", "--run", self.d, "--skip", "无")[0], 1)
        self.assertEqual(self.cli("cast", "--run", self.d, "--skip", "测试素材没有真人声音")[0], 0)
        with gates.Ledger(self.d) as g:
            a = g.audit()
            self.assertEqual((a["complete"], a["cast"]["face_check"]), (False, "todo"))  # 声音比过了，脸还没比
        self.assertEqual(self.cli("facematch", "--run", self.d, "--skip", "无")[0], 1)
        self.assertEqual(self.cli("facematch", "--run", self.d, "--skip", "测试素材没有真人画面")[0], 0)
        with gates.Ledger(self.d) as g:
            self.assertTrue(g.audit()["complete"])
        rows = [e for t in gates.TRACKS for e in common.read_jsonl(self.d / "tracks" / f"{t}.jsonl")]
        self.assertEqual({x for e in rows for x in cast.speakers(e)}, {A})
        self.assertGreater(common.load_json(self.d / "receipts/w0002.json")["people"][0]["seen"][0]["ms"], 200_000)  # 已换成原片时间
        self.assertEqual(self.cli("decide", "--run", self.d, A, B, "--different", "--reason", "细看不是同一张脸", "--by", "人工")[0], 0)
        self.assertEqual(len(common.load_json(self.d / "entities.json")["entities"]), 2)
        self.assertEqual(self.cli("decide", "--run", self.d, A, "w0009-p1", "--same", "--reason", "同一张脸", "--by", "人工")[0], 1)
        self.assertEqual(self.cli("decide", "--run", self.d, A, "--same", "--reason", "同一张脸", "--by", "人工")[0], 1)

    def test_rule_a_whole_group_at_once(self):
        """几个编号一次裁完：两两都记上，只重算一次。"""
        ids = ["w0001-p1", "w0002-p1", "w0003-p1"]
        common.dump_json(self.d / "cast.json", dict(labels={}, alias={i: i for i in ids}))
        cast.decide(self.d, ids, "same", "同一张脸，压着嗓子说话", "人工")
        self.assertEqual([(r["a"], r["b"]) for r in cast.decisions(self.d)], [(ids[0], ids[1]), (ids[0], ids[2]), (ids[1], ids[2])])
        for bad in (ids[:1], [ids[0], ids[0]]):
            with self.assertRaises(common.HarnessError):
                cast.decide(self.d, bad, "same", "同一张脸", "人工")

    def test_two_ages_finish_clean(self):
        """第 1 窗是老人，第 2 窗是他小时候：两个编号、有关联、收工检查不挑毛病。"""
        self.cli("card", "--run", self.d, "--win", "w0001")
        with gates.Ledger(self.d) as g:
            send(g, self.answer(0, [person(1, seen=seen, age_group="老年")]))
        self.assertIn('"age_groups"', self.cli("card", "--run", self.d, "--win", "w0002")[1])
        with gates.Ledger(self.d) as g:
            self.assertIn("PERSON_AGE_MIXED", codes(send(g, self.answer(1, [person(1, seen=seen, age_group="儿童", same_as=A, why="长得很像他")]))))
            kid = person(1, seen=seen, age_group="儿童", why="黑白旧片里的孩子", other_age_of=A, other_age_why="旁白说这是六岁的他")
            s = self.answer(1, [kid])
            for e in s["events"]:
                if e["track"] == "speech":
                    e["text"] = "等攒够了钱我要开一家灯塔书店"
            self.assertEqual(send(g, s)["status"], "done")
        with mock.patch.object(cast, "voice_ready", lambda *a: True):
            self.assertIn("装了比嗓音的工具", self.cli("cast", "--run", self.d, "--skip", "没装")[1])
        with mock.patch.object(cast, "voice_ready", lambda *a: False):
            out = self.cli("cast", "--run", self.d, "--skip", "测试素材没有真人声音")[1]
            self.assertNotIn("装了比嗓音的工具", out)
            common.dump_json(self.d / "t.json", dict(sha256=common.load_json(self.d / "workplan.json")["source_sha256"]))
            code, text = self.cli("whose", "--run", self.d, "--source", self.d / "没有.mp4", "--timeline", self.d / "t.json")
            self.assertEqual((code, "跟着跳过" in text), (0, True))  # 声音比对写明没做，这一步不报错
        self.assertIn("是同一人的不同年龄段：旁白说这是六岁的他", out)
        with gates.Ledger(self.d) as g:
            a = g.audit()
        self.assertEqual((a["complete"], a["cast"]["people"], a["cast"]["doubts"], a["cast"]["unverified"]), (True, 2, [], []))
        self.assertEqual(a["cast"]["age_groups"], dict(老年=1, 儿童=1))

    def test_order_is_fixed_and_restart_changes_nothing(self):
        """顺序由程序定，隔了多久、断过几次都不影响结果；抢先交后一窗一律不收。"""
        two, got = [self.answer(0, [person(1, seen=seen)]), self.answer(1, [person(2, seen=seen, closest=A, why="发型和脸都不同")])], []
        for stops in (False, True):
            with tempfile.TemporaryDirectory() as d:
                gates.workplan.freeze(self.p, Path(d) / "workplan.json")
                for s in two:
                    with gates.Ledger(d) as g:
                        if stops and s is two[0]:
                            with self.assertRaises(common.LedgerError) as e:
                                send(g, two[1])
                            self.assertEqual(e.exception.code, "WINDOW_ORDER")
                        self.assertEqual(send(g, s)["status"], "done")
                got.append([(Path(d) / f).read_text() for f in ("cast.json", "entities.json", "tracks/speech.jsonl")])
        self.assertEqual(*got)
        self.assertIn(f'"{B}"', got[0][0])


class Clips(unittest.TestCase):
    def test_only_clean_solo_speech(self):
        r = lambda a, b, s, kind="dialogue": dict(track="speech", win_id="w0001", start_ms=a, end_ms=b, speaker_id=s, kind=kind)
        rows = [r(0, 3000, "x"), r(2500, 5000, "y"), r(6000, 6500, "x"), r(7000, 30_000, "x"), r(31_000, 34_000, "x", "song"), r(40_000, 42_000, "unknown")]
        self.assertEqual(cast.voice_clips(rows), dict(x=[[7000, 22_000]]))


if __name__ == "__main__":
    unittest.main()

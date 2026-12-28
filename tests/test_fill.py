"""程序补格式：只补程序本来就知道的，不替模型下判断；例子都改自真实退回过的答卷。"""
import contextlib
import copy
import io
import tempfile
import unittest
from pathlib import Path

from core import fill, gates, schema, understanding as un
from core.answer import Answer
from core.common import HarnessError, load_json
from core import workplan
from tests.helpers import codes, good, make_plan, person, send

CARD = dict(names={"Hank": "w0001-p1", "Hank·老年": "w0001-p2"}, info={"w0001-p1": dict(name="Hank", level="name", type="person")}, ages={"w0001-p1": "成年"})
seen = [dict(ms=1000, pos="only")]


class Tidy(unittest.TestCase):
    def go(self, cuts=(), **k):
        return fill.answer(dict(win_id="w0002") | k, CARD, cuts)[0]

    def test_known_people(self):
        p = self.go(people=[dict(name="{Hank}", level="look", same_as="Hank", before="Hank")])["people"][0]
        self.assertEqual(p, dict(name="Hank", level="name", type="person", same_as="Hank", age_group="成年"))
        p = self.go(people=[dict(name="戴草帽的老人", level="look", same_as="Hank")])["people"][0]
        self.assertEqual((p["level"], p["type"]), ("look", "person"))  # 类型照册子补； 换了叫法就是在下判断，不动，留给检查去说
        for kind, k, want in (("voice", {}, "voice"), ("voice", dict(seen=seen), None), ("group", dict(seen=seen), None), ("person", dict(seen=seen), "person")):  # 露了脸，就不照以前的“只有声音”“一群人”补
            card = CARD | dict(info={"w0001-p1": dict(name="Hank", level="name", type=kind)})
            self.assertEqual(fill.answer(dict(win_id="w0002", people=[dict(same_as="Hank", level="name", **k)]), card, ())[0]["people"][0].get("type"), want)
        self.assertEqual(self.go(people=[dict(name="新来的人", level="look")])["people"][0], dict(name="新来的人", level="look"))

    def test_events(self):
        e = self.go([(5010, "c1"), (9000, "c2")], events=[
            dict(track="shot", start_ms=0, end_ms=5000), dict(track="shot", start_ms=5000, end_ms=8000, time_source="anchor", tol_ms=20),
            dict(track="speech", start_ms=1, end_ms=2, speaker_id="{Hank}", candidates=["{Hank}"], evidence="heard", text="{Hank} came"),
            dict(track="sound", start_ms=1, end_ms=2, evidence=list("heard")), dict(track="visual", start_ms=100, end_ms=200, time_source="anchor")])["events"]
        self.assertEqual((e[0]["anchor_ids"], e[0]["time_source"], e[0]["tol_ms"]), (["c1"], "anchor", 100))
        self.assertEqual((e[1]["anchor_ids"], e[1]["tol_ms"]), (["c1"], 20))
        self.assertEqual((e[2]["speaker_id"], e[2]["evidence"], e[2]["text"]), ("Hank", ["heard"], "{Hank} came"))
        self.assertNotIn("candidates", e[2])
        self.assertEqual(e[4]["time_source"], "model")
        self.assertEqual(e[3]["evidence"], ["heard"])

    def test_rejected_cut_is_not_used(self):
        s = self.go([(5010, "c1")], anchors=[dict(anchor_id="c1", action="reject")], events=[dict(track="shot", start_ms=0, end_ms=5000)])
        self.assertNotIn("anchor_ids", s["events"][0])

    def test_input_is_untouched_and_old_codes_are_dropped(self):
        s = dict(win_id="w0002", read_code="ACDE", lip_codes=dict(M1="ACDE"), rechecks=[dict(who="w0001-p1", code="ACDE")], story=dict(open=[dict(who="{Hank}")]))
        old = copy.deepcopy(s)
        got, did = fill.answer(s, CARD)
        self.assertEqual(s, old)
        self.assertEqual((set(got) & {"read_code", "lip_codes"}, got["rechecks"], got["story"]["open"][0]["who"]), (set(), [dict(who="w0001-p1")], ["Hank"]))
        self.assertTrue(did)
        for junk in (dict(people=3, events="x", story=[]), dict(people=[1], events=[None], story=dict(open=3))):
            fill.answer(junk, CARD)


class Sheet(unittest.TestCase):
    """填表小工具存答卷时当场说清楚，不等交卷退回。"""
    def answer(self, d):
        a = Answer.__new__(Answer)
        a.obs, a.end, a.cuts, a.d = d, 60_000, {}, dict(win_id="w0002", events=[], story={})
        return a

    def test_unclear_mouth_needs_a_reason(self):
        with tempfile.TemporaryDirectory() as d:
            a = self.answer(d)
            a.say(0, 900, "Hank", "Hey", ["heard"], visibility="on", lips="unclear")
            a.say(1000, 1900, "Hank", "You there", ["heard"], visibility="partial", lips="unclear", uncertain=True)
            a.say(2000, 2900, "unknown", "Who", ["heard"], visibility="partial", lips="unclear", speaker_note="背着身，屋里两个人")
            a.say(3000, 3900, "Hank", "Right", ["heard", "seen"], visibility="on", lips="moving")
            with self.assertRaisesRegex(HarnessError, "uncertain_note") as e:
                a.save()
            self.assertEqual([x in str(e.exception) for x in ("Hey", "You there", "Who", "Right")], [True, True, False, False])
            self.assertFalse(list(Path(d).iterdir()))
            for x in a.d["events"][:2]:
                x.update(uncertain=True, uncertain_note="屋里只有他")
            self.assertTrue(Path(a.save()).exists())

    def test_shaky_conclusion_is_only_a_reminder(self):
        with tempfile.TemporaryDirectory() as d:
            a = self.answer(d)
            a.say(0, 900, "unknown", "He left", ["heard"], uncertain=True, uncertain_note="也可能是 She", visibility="off", speaker_note="全程画外")
            a.story(close=[dict(id="t1", result="confirmed", now="帽子破了，像是风刮的", **a.seen(5, "破洞")), dict(id="t2", result="confirmed", now="他走了", **a.heard(300, "He left")),
                           dict(id="t3", result="likely", now="像是他拿的", **a.seen(5, "空桌")), dict(id="t4", result="confirmed", now="他回来了", **a.seen(5, "他进门"))])
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertTrue(Path(a.save()).exists())
            self.assertEqual([t in err.getvalue() for t in ("t1", "t2", "t3", "t4")], [True, True, False, False])


    def test_wrong_options_are_told_at_once(self):
        """选项填错、字段写错，存的时候一次列全，写明能填什么；换得准的中文不拦。"""
        with tempfile.TemporaryDirectory() as d:
            a = self.answer(d)
            a.sound(0, 900, "song", "有人在唱", "clear", "diegetic", ["heard"], vocals="男声", lyrics="大意", song_sure="sure", lyrics_heard="clear")
            a.sound(0, 900, "voices", "人声", "clear", "diegetic", ["heard"])
            a.shot(0, 900, "街上", place="街")
            a.story(so_far="…", close=[dict(id="t1", result="rejected", now="不是他", **a.seen(5, "空桌"))])
            with self.assertRaises(HarnessError) as e:
                a.save()
            t = str(e.exception)
            for x in ("voices", "voice_nonverbal", "rejected", "overturned", "place"):
                self.assertIn(x, t)
            self.assertNotIn("男声", t)
            self.assertFalse(list(Path(d).iterdir()))
            a.d["events"] = a.d["events"][:1]
            a.d["story"]["close"][0]["result"] = "overturned"
            self.assertTrue(Path(a.save()).exists())

    def test_not_clear_in_picture_is_only_a_reminder(self):
        with tempfile.TemporaryDirectory() as d:
            a = self.answer(d)
            a.story(so_far="他出了门。门上的字没拍清。")
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertTrue(Path(a.save()).exists())
            self.assertIn("门上的字没拍清", err.getvalue())
            self.assertNotIn("他出了门", err.getvalue())


class Words(unittest.TestCase):
    def test_chinese_options(self):
        """只有一个意思的中文选项直接换；可能有两种意思的留着；写句子的栏不动。"""
        ev = [dict(track="sound", start_ms=0, end_ms=9, observation="男声", kind="歌曲", vocals="男声", loudness="不确定", diegetic="不知道", evidence=["听到"]),
              dict(track="speech", start_ms=0, end_ms=9, speaker_id="unknown", text="推翻", kind="画外音")]
        got, did = fill.answer(dict(win_id="w0001", events=ev, people=[dict(name="身份", level="身份")], story=dict(so_far="很可能", close=[dict(id="t1", result="很可能", now="推翻")])), {})
        a, b = got["events"]
        self.assertEqual((a["observation"], a["kind"], a["vocals"], a["loudness"], a["diegetic"], a["evidence"]), ("男声", "song", "male", "unsure", "unknown", ["heard"]))
        self.assertEqual((b["text"], b["kind"]), ("推翻", "画外音"))
        self.assertEqual((got["people"][0]["name"], got["people"][0]["level"]), ("身份", "role"))
        self.assertEqual((got["story"]["so_far"], got["story"]["close"][0]["result"], got["story"]["close"][0]["now"]), ("很可能", "likely", "推翻"))
        self.assertTrue(any("中文" in x for x in did))

    def test_usage_lists_every_method(self):
        """说明里每个方法都有，参数和能写的字段从代码里取；去掉说明文字的底座里也一样。"""
        from core import answer
        t = answer.usage()
        for n in vars(Answer):
            if not n.startswith("_") and callable(getattr(Answer, n)):
                self.assertIn(f"a.{n}(", t)
        self.assertLessEqual(set(answer.MORE), set(vars(Answer)))
        self.assertRegex(t, r"a\.person\(name, level.*\n +还能写：.*same_as.*face_ref")
        self.assertRegex(t, r"a\.say\(start.*\n +还能写：.*speaker_note.*lips")

    def test_every_word_fits_somewhere(self):
        rules = [schema.COMMON, *schema.FIELDS.values(), schema.PERSON, schema.STORY["close"][0], schema.GUESSED, schema.NOTE]
        for k, words in fill.SAME.items():
            ok = {v for r in rules if k in r for v in (r[k][0] if isinstance(r[k], list) else r[k])}
            self.assertLessEqual(set(words.values()), ok, k)

    def test_question_names_who_it_asks_about(self):
        f = lambda **k: fill.answer(dict(win_id="w0001", story=dict(open=[dict(kind="question", why="…") | k])), {})[0]["story"]["open"][0].get("who")
        self.assertEqual(f(what="{Hank} 从哪拿到 {Joe} 的钥匙，{Hank} 说谎了吗"), ["Hank", "Joe"])
        self.assertEqual(f(what="{Hank} 去哪了", who=["Joe"]), ["Joe"])
        self.assertIsNone(f(what="钥匙是谁的"))


class Since(unittest.TestCase):
    def fill(self, card=None, events=(), **k):
        p = dict(name="巡夜人", level="role", basis=[dict(ms=5000, what="提着灯"), dict(ms=3200, what="喊话")]) | k
        return fill.answer(dict(win_id="w0002", people=[p], events=list(events)), card or {})

    def test_from_the_earliest_proof(self):
        got, did = self.fill()
        self.assertEqual(got["people"][0]["since"], 3200)
        self.assertTrue(any("从何时起" in x for x in did))
        talk = dict(track="speech", start_ms=2900, end_ms=3600)
        self.assertEqual(self.fill(events=[talk])[0]["people"][0]["since"], 2900)  # 从那句话开头算起
        self.assertEqual(self.fill(basis=[dict(ms=8000, win="w0001", what="前面看到")])[0]["people"][0]["since"], 0)

    def test_left_alone(self):
        self.assertEqual(self.fill(since=4000)[0]["people"][0]["since"], 4000)
        for k in (dict(level="look"), dict(basis=[]), dict(same_as="巡夜人")):
            card = dict(names={"巡夜人": "A"}, info=dict(A=dict(name="巡夜人", level="role")))
            self.assertNotIn("since", self.fill(card, **k)[0]["people"][0])


class Looser(unittest.TestCase):
    """放宽的几条：以前为了过检查，会把人删掉或把话改差。"""

    def setUp(self):
        self.p = make_plan(duration_ms=478_000)

    def check(self, people, roster=None, **speech):
        roster = roster or {}
        s = good(self.p, self.p["windows"][0])
        next(e for e in s["events"] if e["track"] == "speech").update(dict(speaker_id="路人1") | speech)
        card = dict(roster=list(roster), ages=roster, names={f"册{x}": x for x in roster}, info={x: dict(name=f"册{x}", level="look") for x in roster})
        return codes(gates.check(self.p, "w0001", s | dict(people=people), card=card), "error")

    def test_book_person_without_a_face(self):
        self.assertEqual(self.check([person(1, same_as="A1", why="只拍到手，声音是他")], dict(A1="成年")), set())

    def test_group_needs_no_likeness(self):
        self.assertEqual(self.check([person(1, seen=seen, closest="none", why="都不像"), dict(name="一群水手", level="look", type="group", age_group="unknown")], dict(A1="成年")), set())
        self.assertEqual(self.check([person(1, seen=seen, closest="none", why="都不像"), dict(name="A1", level="look", type="group", same_as="A1")], dict(A1=None)), set())  # 又见到同一群人，也不用写依据

    def test_closest_may_be_in_the_same_window(self):
        self.assertEqual(self.check([person(1, seen=seen, closest="路人2", why="鼻形不同"), person(2, seen=seen, closest="none", why="都不像")], dict(A1="成年")), set())

    def test_candidate_needs_no_entry(self):
        who = dict(speaker_id="unknown", candidates=["册A1"], speaker_note="背对镜头")
        self.assertEqual(self.check([], dict(A1="成年"), **who), set())
        self.assertIn("PERSON_UNLISTED", self.check([], dict(A1="成年"), **who | dict(candidates=["没见过的人"])))

    def test_multi_with_names_needs_no_reason(self):
        two = [person(1, seen=seen), person(2, seen=seen)]
        self.assertEqual(self.check(two, speaker_id="multi", candidates=["路人1", "路人2"], speaker_note="…"), set())
        self.assertIn("SPEAKER_NO_REASON", self.check(two, speaker_id="multi", speaker_note="…"))

    def test_message_points_at_the_cell(self):
        r = gates.check(self.p, "w0001", good(self.p, self.p["windows"][0]) | dict(people=[person(1, seen=seen, notes=[dict(text="爱喝酒", about="hobby", ms=1, what="…", **{"from": "seen"})])]), card={})
        self.assertTrue(any("第 1 项 的 about" in i["detail"] for i in r["issues"]), r["issues"])


class Reminders(unittest.TestCase):
    def test_related_threads(self):
        story = dict(open=[dict(id="t1", what="他在找什么", who=["w0001-p1"]), dict(id="t2", what="船去哪了", who=["w0001-p2"]), dict(id="t3", what="没有人物")])
        sub = dict(people=[dict(id="p1", same_as="w0001-p1")], story=dict(changed=[dict(was="{p1} 是路人", now="{p1} 是船长")]))
        self.assertEqual([t["id"] for t in un.related(sub, story, {})], ["t1"])
        self.assertEqual(un.related(sub | dict(story=dict(sub["story"], close=[dict(id="t1")])), story, {}), [])
        self.assertEqual(un.related(dict(people=[], story={}), story, {}), [])


class Helper(unittest.TestCase):
    def test_single_value_is_not_split(self):
        with tempfile.TemporaryDirectory() as t:
            p = make_plan(duration_ms=478_000)
            workplan.freeze(p, Path(t) / "workplan.json")
            with gates.Ledger(t) as g:
                g.issue("w0001")
            a = Answer("w0001", t, t)
            a.read(0, "end", modalities="frames")
            self.assertEqual(a.d["reads"][-1]["modalities"], ["frames"])
            self.assertEqual(a.shot(0, 500, "站在门外", "小明")["on_screen"], ["小明"])
            self.assertEqual(a.see(10, 300, "挥手", "Anna")["participants"], ["Anna"])
            self.assertEqual(a.words(10, 300, "OPEN", "招牌", "Anna")["participants"], ["Anna"])
            self.assertEqual(a.say(10, 300, "Anna", "Hi", "heard")["evidence"], ["heard"])
            self.assertEqual(a.sound(0, 100, "effect", "鸟叫", "weak", "diegetic", "heard")["evidence"], ["heard"])
            self.assertEqual(a.see(10, 300, "挥手", ("小","明"))["participants"], ["小","明"])
            self.assertEqual(a.see(10, 300, "挥手")["participants"], [])

    def test_answer_goes_through(self):
        with tempfile.TemporaryDirectory() as t:
            p = make_plan(duration_ms=478_000, anchors=[dict(anchor_id="c1", ms=100_000, kind="cut")])
            workplan.freeze(p, Path(t) / "workplan.json")
            with gates.Ledger(t) as g:
                g.issue("w0001")
            a = Answer("w0001", t, t)
            base = good(p, p["windows"][0])
            a.put(reads=base["reads"], plan_sha256=base["plan_sha256"])
            a.cut("c1", "室内，桌边有人", "街上，车开过")
            a.person("Hank", "look", seen=[a.face(1200, "left", [0.3, 0.35, 0.2], "短发")])
            a.shot(0, "c1", "{Hank} 在桌边", ["Hank"])
            a.shot("c1", "end", "街上")
            a.say(900, 2100, "Hank", "Where is the boat?", ["heard"], visibility="off")
            a.see(900, 2500, "{Hank} 站起来", ["Hank"])
            a.sound(0, "end", "ambience", "海浪声", "weak", "diegetic", ["heard"])
            a.story(so_far="{Hank} 在找船。", new=[dict(fact="{Hank} 在找船", **a.heard(900, "Where is the boat?"))])
            with gates.Ledger(t) as g:
                r = send(g, load_json(a.save()))
            self.assertEqual(r["status"], "done", r["issues"])


class HelpTest(unittest.TestCase):
    """5 分钟整段验证里，看片的模型去读帮手的用法，读到的是空的。"""

    def test_usage_survives_strip(self):
        import ast
        from core import answer
        t = ast.parse(Path(answer.__file__).read_text(encoding="utf-8"))
        t.body = t.body[1:]  # 派发时会去掉文件头的说明
        self.assertIn("Answer(", ast.unparse(t))
        self.assertIn('a.say(', answer.HELP)


class HeldKeys(unittest.TestCase):
    def test_note_tells_count_who_and_how(self):
        """旧要紧事不印在卡上时，要说清哪一部几条、提到谁、怎么查。"""
        carry = dict(people=[dict(name="Hank"), dict(name="老 Hank"), dict(name="船长")], wins=dict(上部={}))
        t = un._held([dict(fact="（上部）Hank 卖了船"), dict(fact="（上部）老 Hank 又见到 Hank"), dict(fact="没有写出处")], carry)
        for x in ("3 条要紧事", "上部 2 条、更早 1 条", "Hank 2、老 Hank 1", "recall --run", "--keys"):
            self.assertIn(x, t)
        self.assertNotIn("船长", t)


if __name__ == "__main__":
    unittest.main()

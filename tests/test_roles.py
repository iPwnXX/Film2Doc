"""不知道是谁、知道是干什么的：写 [身份]，不用登记人物；用过的写法印在下一张卡上，重放的句子写法不同会提醒。"""
import tempfile
import unittest
from pathlib import Path

from core import gates, lookup, schema, unsure
from tests.helpers import good, make_plan, send

LINE = "All boats must return to the harbour now."


def say(a, who, **k):
    return dict(track="speech", start_ms=a, end_ms=a + 2000, kind="dialogue", text=LINE, evidence=["heard", "inferred"], visibility="off", speaker_id=who) | k


class Roles(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name) / "run"
        self.plan = make_plan(duration_ms=478_000)

    def turn(self, g, n, *rows):
        w = self.plan["windows"][n]
        card = g.issue(w["win_id"])
        x = good(self.plan, w)
        x["events"] += rows
        return card, send(g, x)

    def test_role_needs_no_person(self):
        with gates.Ledger(self.d, self.plan) as g:
            _, r = self.turn(g, 0, say(20_000, "[港口广播员]"), say(30_000, "【背景声音】", text="hm"))
            self.assertEqual(r["status"], "done", r["issues"])
            card, r = self.turn(g, 1, say(60_000, "unknown", speaker_note="没露面"))
            self.assertEqual(len(card["voices"]), 1)  # 背景声音不算一个来源
            self.assertIn("[港口广播员] 1 句", card["voices"][0])
            self.assertIn("SAME_LINE", [i["code"] for i in r["issues"]])
            self.assertEqual(r["status"], "done")
            rows = [e for e in g._rows().values() if schema.role(e)]
        self.assertEqual({(e["speaker_id"], schema.role(e)) for e in rows}, {("unknown", "港口广播员"), ("unknown", "背景声音")})
        got = unsure.collect(self.d)
        self.assertEqual(got["roles"], 2)
        self.assertFalse({e["id"] for e in rows} & {e["id"] for s in got["spots"] for e in s["lines"]})  # 写了身份的不再问是谁
        self.assertTrue(any("[港口广播员]：" in x for x in lookup.recall(self.d, "广播员")["rows"]))

    def test_known_person_is_not_a_role(self):
        e = say(0, "[Hank]")
        self.assertFalse(schema.take_role(e, {"Hank": "p1"}))
        self.assertEqual(e["speaker_id"], "[Hank]")
        self.assertTrue(schema.take_role(e := say(0, "[采访 Hank 的记者]"), {"Hank": "p1"}))
        self.assertFalse(schema.take_role(say(0, "[]")))
        self.assertIsNone(schema.role(e | dict(speaker_id="w0001-p1")))  # 后来认出来了

    def test_seen_mouth_still_needs_a_person(self):
        e = say(0, "[港口广播员]", visibility="on")
        schema.take_role(e)
        self.assertIn("SPEAKER_IN_PICTURE", [c for c, *_ in schema.check_event(e | dict(time_source="model", tol_ms=300))])

    def test_overlap_keeps_the_role(self):
        a, b = say(0, "[港口广播员]"), say(0, "unknown", speaker_note="没露面")
        schema.take_role(a)
        for m, r in ((a, b), (b, a)):
            self.assertEqual(gates._join_speaker(m, r, True)["ext"]["role"], "港口广播员")
        self.assertNotIn("role", gates._join_speaker(a, b | dict(speaker_id="w1-p1"), True)["ext"])

    def test_same_line(self):
        old = say(0, "unknown", id="a", win_id="w0001", ext=dict(role="港口广播员"))
        tell = lambda **k: len(gates.same_line([say(90_000, "unknown") | k], [old]))
        self.assertEqual([tell(), tell(ext=dict(role="港口广播员")), tell(text="All boats."), tell(start_ms=1000)], [1, 0, 0, 0])


if __name__ == "__main__":
    unittest.main()

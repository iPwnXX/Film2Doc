"""拿不准的句子和已知的人比嗓音：挑哪些句子、怎么给结论。真正算声纹的那一步用假的顶替。"""
import unittest
from unittest import mock

from core import cast


def say(i, a, b, who, **k):
    return dict(track="speech", id=i, start_ms=a, end_ms=b, text=i, kind="dialogue", speaker_id=who, visibility="on") | k


class Whose(unittest.TestCase):
    def go(self, rows, open_ids, scores, people=None):
        def fake(src, tl, code, python, pick):
            self.job = pick(lambda a, b: [a, b])
            return self.job and dict(known=sorted(self.job["samples"]), scores=scores)
        self.job = None
        with mock.patch.object(cast, "_run_voice", fake):
            return cast.whose("x", {}, rows, set(open_ids), people)

    KNOWN = [say("a1", 0, 2000, "p1"), say("a2", 3000, 5000, "p1"), say("b1", 6000, 8000, "p2"), say("b2", 9000, 11_000, "p2")]

    def test_samples(self):
        more = [say("c1", 12_000, 14_000, "p3"), say("b3", 15_000, 17_000, "p2", visibility="off"), say("b4", 18_000, 19_000, "p2"), say("d1", 20_000, 22_000, "p4"), say("d2", 23_000, 25_000, "p4"), say("u", 30_000, 32_000, "unknown", visibility="off")]
        self.go(self.KNOWN + more, ["u"], {}, {"p1", "p2", "p3"})
        self.assertEqual(self.job["samples"], dict(p1=[[0, 2000], [3000, 5000]], p2=[[6000, 8000], [9000, 11_000]], p3=[[12_000, 14_000]]))  # 只有一句的也行；画外的、太短的、一群人的都不当样本
        self.assertEqual(self.job["lines"]["u"], [30_000, 32_000])

    def test_short_and_together_get_no_answer(self):
        un = lambda i, a, b, who="unknown": say(i, a, b, who, visibility="off")
        rows = self.KNOWN + [un("短", 20_000, 20_500), un("叠", 30_000, 32_000), say("c", 31_000, 33_000, "p1", visibility="off"), un("几人", 40_000, 42_000, "multi"), un("挨着", 50_000, 52_000), un("后一句", 51_900, 54_000)]
        r = self.go(rows, ["短", "叠", "几人", "挨着", "后一句"], {})
        self.assertEqual((r["short"], r["together"], [x["id"] for x in r["lines"]]), (["短"], ["叠", "几人"], ["挨着", "后一句"]))

    def test_threshold(self):
        ids = ["清", "差不够", "太低"]
        rows = self.KNOWN + [say(i, 20_000 + n * 5000, 22_000 + n * 5000, "unknown", visibility="off") for n, i in enumerate(ids)]
        r = self.go(rows, ids, dict(清=[["p1", 0.7], ["p2", 0.5]], 差不够=[["p1", 0.7], ["p2", 0.55]], 太低=[["p2", 0.45], ["p1", 0.1]]))
        self.assertEqual([x["clear"] for x in r["lines"]], [True, False, False])
        self.assertEqual([x["near"] for x in r["lines"]], [False, True, False])  # 差不够的只够当候选

    def test_near_has_a_floor(self):
        """只比第二名高一点点、或最像的也不到 0.5 分，连候选都不提。"""
        ids = ["刚够", "太近", "太低"]
        rows = self.KNOWN + [say(i, 20_000 + n * 5000, 22_000 + n * 5000, "unknown", visibility="off") for n, i in enumerate(ids)]
        r = self.go(rows, ids, dict(刚够=[["p1", 0.6], ["p2", 0.5]], 太近=[["p1", 0.6], ["p2", 0.55]], 太低=[["p1", 0.45], ["p2", 0.3]]))
        self.assertEqual([x["near"] for x in r["lines"]], [True, False, False])

    def test_named_but_sounds_like_someone_else(self):
        """写了名字、嗓音却明显更像别人的才列；差得不多、和别人叠着、太短的都不列。"""
        rows = self.KNOWN + [say("错", 20_000, 22_000, "p1"), say("差不多", 25_000, 27_000, "p1"), say("叠", 30_000, 32_000, "p1"), say("叠2", 30_500, 33_000, "p2"), say("短", 40_000, 40_500, "p1"), say("一群", 45_000, 47_000, "p9", visibility="off")]
        far = [["p2", 0.7], ["p1", 0.2]]
        r = self.go(rows, [], dict(错=far, 差不多=[["p2", 0.6], ["p1", 0.45]], 叠=far, 短=far, 一群=far), {"p1", "p2"})
        self.assertEqual([(x["id"], x["speaker_id"], x["own"], x["like"][0]["who"]) for x in r["doubt"]], [("错", "p1", 0.2, "p2")])
        self.assertFalse({"叠", "短", "一群"} & set(self.job["lines"]))

    def test_named_but_unlike_himself(self):
        """真正说话的人不在已知的人里时，不像本人也要提醒；短句、只差一点的不提。"""
        rows = self.KNOWN + [say("不像", 20_000, 22_000, "p1"), say("短", 25_000, 26_000, "p1"), say("刚好", 30_000, 32_000, "p1")]
        r = self.go(rows, [], dict(不像=[["p2", 0.34], ["p1", 0.08]], 短=[["p2", 0.3], ["p1", 0.02]], 刚好=[["p2", 0.2], ["p1", 0.1]]))
        self.assertEqual([(x["id"], x["why"], x["own"]) for x in r["doubt"]], [("不像", "unlike_self", 0.08)])

    def test_named_without_a_sample_of_his_own(self):
        """本人没露脸说过话，也和别人比：明显像别人才提醒。"""
        rows = self.KNOWN + [say(i, 20_000 + n * 5000, 22_000 + n * 5000, "p9", visibility="off") for n, i in enumerate(("像别人", "不够像"))]
        r = self.go(rows, [], dict(像别人=[["p2", 0.58], ["p1", 0.3]], 不够像=[["p2", 0.58], ["p1", 0.45]]))
        self.assertEqual([(x["id"], x["why"], x["own"]) for x in r["doubt"]], [("像别人", "like_other", None)])

    def test_role_that_sounds_like_someone(self):
        """只写了身份的，像某个人才列；太短的不比，也不混进拿不准的句子里。"""
        ext = dict(ext=dict(role="港口广播员"), visibility="off")
        rows = self.KNOWN + [say("像", 20_000, 22_000, "unknown", **ext), say("不像", 25_000, 27_000, "unknown", **ext), say("短", 30_000, 31_000, "unknown", **ext)]
        r = self.go(rows, [], dict(像=[["p2", 0.76], ["p1", 0.2]], 不像=[["p2", 0.4], ["p1", 0.1]]))
        self.assertEqual([(x["id"], x["role"], x["like"][0]["who"]) for x in r["roles"]], [("像", "港口广播员", "p2")])
        self.assertEqual((r["lines"], r["doubt"], "短" in self.job["lines"]), ([], [], False))

    def test_nothing_to_compare(self):
        r = self.go(self.KNOWN[:2], [], {})  # 只有一个人能当样本，没有别人可比
        self.assertIsNone(self.job)
        self.assertEqual((r["lines"], r["doubt"]), ([], []))


if __name__ == "__main__":
    unittest.main()

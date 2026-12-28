"""切镜核实：没写前后画面、套话、结论与镜头对不上的都退回；认真写的、敢驳回的都收下。"""
import tempfile
import unittest

from core import cut_review, gates
from tests.helpers import MODEL, codes, good, send, make_plan

SCENES = ("p01 正面近景，嘴在动", "p02 侧面近景，低头", "走廊全景，三人走来", "桌上电话特写", "夜晚街道远景", "p03 推门的中景")


class CutReview(unittest.TestCase):
    def setUp(self):
        self.cuts = [30_000 * i for i in range(1, 6)]
        self.p = make_plan(duration_ms=200_000, anchors=[dict(anchor_id=f"c{i:04d}", ms=t, kind="cut") for i, t in enumerate(self.cuts, 1)])
        self.w = self.p["windows"][0]

    def sub(self, drop=()):
        """drop 里的锚点不切镜。每条写各自的前后画面。"""
        s = good(self.p, self.w, events=[])
        keep = [a for a in self.w["anchors"] if a["anchor_id"] not in drop]
        edge = [(0, []), *((a["local_ms"], [a["anchor_id"]]) for a in keep), (self.w["local_dur_ms"], [])]
        s["events"] = [dict(track="shot", start_ms=a, end_ms=b, observation="镜头", anchor_ids=k, **MODEL) for (a, k), (b, _) in zip(edge, edge[1:])]
        s["anchors"] = [dict(anchor_id=a["anchor_id"], action="confirm", before=SCENES[i], after=SCENES[i + 1]) for i, a in enumerate(self.w["anchors"])]
        return s

    def check(self, s):
        return gates.check(self.p, "w0001", s)

    def test_honest_answers_pass(self):
        v = self.check(self.sub())
        self.assertEqual(v["status"], "done", v["issues"])
        s = self.sub(drop=("c0002", "c0003"))
        s["anchors"][1].update(action="reject", after=SCENES[1], reason="p02 抬手挡住镜头，机位没变")
        s["anchors"][2].update(action="unsure", reason="两侧都是黑场，看不出机位")
        v = self.check(s)
        self.assertEqual(v["status"], "done", v["issues"])

    def test_nodding_is_returned(self):
        for before, after in ((None, None), ("已确认", "是切镜"), ("c0001 前一帧画面", "c0001 后一帧画面"), (SCENES[0], "  ")):
            s = self.sub()
            s["anchors"][0].update(before=before, after=after)
            self.assertIn("CUT_NO_EVIDENCE", codes(self.check(s)), (before, after))
        s = self.sub()
        s["anchors"] = [dict(anchor_id=a["anchor_id"], action="confirm") for a in s["anchors"]]  # 第二波的写法
        self.assertEqual(sum(i["code"] == "CUT_NO_EVIDENCE" for i in self.check(s)["issues"]), 1)

    def test_boilerplate(self):
        s = self.sub()
        for i, a in enumerate(s["anchors"]):
            a.update(before=f"{a['anchor_id']} 之前是人物画面 {i}", after=f"{a['anchor_id']} 之后是另一个人物 {i}")
        r = self.check(s)
        self.assertEqual((r["status"], codes(r)), ("done", {"CUT_BOILERPLATE"}))  # 只提醒

    def test_shot_reverse_shot_is_not_boilerplate(self):
        s = self.sub()
        for i, a in enumerate(s["anchors"]):  # 两人对话来回切，同一对画面本来就会重现
            a.update(before=SCENES[i % 2], after=SCENES[(i + 1) % 2])
        self.assertEqual(self.check(s)["status"], "done")

    def test_conclusion_must_match_the_shots(self):
        s = self.sub()
        s["anchors"][0].update(after=s["anchors"][0]["before"])
        self.assertIn("CUT_SAME_FRAME", codes(self.check(s)))
        s = self.sub()
        s["anchors"][0].update(action="reject", reason="有人挥手")  # 驳回了，镜头却仍在这里断开
        self.assertIn("CUT_CONFLICT", codes(self.check(s)))
        s = self.sub(drop=("c0001",))
        s["events"].append(dict(track="visual", kind="action", start_ms=self.cuts[0], end_ms=self.cuts[0] + 900, observation="挥手", anchor_ids=["c0001"], **MODEL))
        self.assertIn("CUT_CONFLICT", codes(self.check(s)))  # 只被动作引用，不算有镜头支撑
        s = self.sub(drop=("c0001",))
        s["anchors"][0].update(action="unsure")
        self.assertIn("ANCHOR_NO_REASON", codes(self.check(s)))

    def test_fast_run_can_be_grouped(self):
        """一连串快切写成一条：中间的不用逐处写，头尾和没盖住的照旧要写；里面看到什么必须交代。"""
        fast = [60_000 + 100 * i for i in range(20)]
        p = make_plan(duration_ms=200_000, anchors=[dict(anchor_id=f"c{i:04d}", ms=t, kind="cut") for i, t in enumerate([30_000, *fast, 90_000], 1)])
        w = p["windows"][0]
        ids = [a["anchor_id"] for a in w["anchors"]]
        at = {a["anchor_id"]: a["local_ms"] for a in w["anchors"]}

        def sub(end="c0021", say=("c0001", "c0002", "c0021", "c0022"), seen=True, **k):
            s = good(p, w, events=[])
            edge = [0, at["c0001"], at["c0002"], at[end], *([at["c0022"]] if end != "c0022" else []), w["local_dur_ms"]]
            s["events"] = [dict(track="shot", start_ms=a, end_ms=b, observation="镜头", **MODEL) for a, b in zip(edge, edge[1:])]
            for e in s["events"]:
                e.pop("time_source")
            s["events"][2] |= dict(observation="一连串快切", quick_cuts=19) | k
            if seen:
                s["events"].append(dict(track="visual", kind="action", start_ms=60_500, end_ms=60_600, observation="一只红杯子", **MODEL))
            s["anchors"] = [dict(anchor_id=x, action="confirm", before=f"{SCENES[i]}", after=SCENES[i + 1]) for i, x in enumerate(say)]
            return s
        v = gates.check(p, "w0001", sub())
        self.assertEqual((v["status"], codes(v)), ("done", {"QUICK_LOOK"}), v["issues"])
        self.assertEqual([d["anchor_id"] for d in v["sub"]["anchors"] if d["action"] == "grouped"], ids[2:20])
        v = gates.check(p, "w0001", sub(end="c0015", say=("c0001", "c0002", "c0015", "c0022")))  # 没盖住的点出来
        self.assertIn("['c0016', 'c0017', 'c0018', 'c0019', 'c0020', 'c0021']", str(v["issues"]))
        self.assertIn("ANCHOR_MISSING", codes(gates.check(p, "w0001", sub(say=("c0001", "c0022")))))  # 头尾两刀照旧要写
        self.assertIn("QUICK_EMPTY", codes(gates.check(p, "w0001", sub(seen=False))))
        self.assertEqual(gates.check(p, "w0001", sub(seen=False, uncertain=True, uncertain_note="每格都糊成一片，只剩颜色"))["status"], "done")
        self.assertIn("QUICK_COUNT", codes(gates.check(p, "w0001", sub(quick_cuts=1))))
        s = sub()  # 组里单独确认、单独驳回的，照写的算
        s["anchors"] += [dict(anchor_id="c0007", action="confirm", before=SCENES[4], after=SCENES[5]), dict(anchor_id="c0008", action="reject", before=SCENES[4], after=SCENES[4], reason="只是闪了一下")]
        v = gates.check(p, "w0001", s)
        self.assertEqual(v["status"], "done", v["issues"])
        self.assertIn("盖住清单里 17 处", str(v["issues"]))
        s = sub()  # 不写 quick_cuts，就是普通镜头，逐处都要写
        s["events"][2].pop("quick_cuts")
        self.assertIn("ANCHOR_MISSING", codes(gates.check(p, "w0001", s)))
        s["anchors"] += [dict(anchor_id=x, action="grouped") for x in ids[2:20]]  # 也不能自己填成 grouped 混过去
        self.assertIn("ANCHOR_ACTION", codes(gates.check(p, "w0001", s)))

    def test_only_cut_candidates_are_asked(self):
        self.assertEqual([cut_review.is_cut(dict(kind=k)) for k in ("cut", "shot_cut_high", "sound_rise", "music_out", None)], [True, True, False, False, False])
        p = make_plan(duration_ms=100_000, anchors=[dict(anchor_id="a1", ms=30_000, kind="sound_rise")])
        s = good(p, p["windows"][0])
        s["anchors"] = [dict(anchor_id="a1", action="confirm")]
        self.assertEqual(gates.check(p, "w0001", s)["status"], "done")
        s["anchors"][0].update(action="unsure", reason="听不清")
        self.assertIn("ANCHOR_ACTION", codes(gates.check(p, "w0001", s)))

    def test_status_lists_unsure_cuts(self):
        s = self.sub(drop=("c0003",))
        s["anchors"][2].update(action="unsure", reason="画面太暗")
        with tempfile.TemporaryDirectory() as d, gates.Ledger(d, self.p) as g:
            self.assertEqual(send(g, s)["status"], "done")
            a = g.audit()
        self.assertEqual((a["unsure_cuts"], a["complete"]), (["c0003"], True))


if __name__ == "__main__":
    unittest.main()

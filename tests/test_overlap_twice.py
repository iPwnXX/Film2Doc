"""两窗重叠的几秒里，同一个动作写了两遍：存答卷时列出来，只提醒。"""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import common, gates, workplan
from core.answer import Answer
from tests.helpers import make_plan


class Twice(unittest.TestCase):
    PLAN = dict(windows=[dict(win_id="w0001", media_start_ms=0, media_end_ms=32_000), dict(win_id="w0002", media_start_ms=30_000, media_end_ms=62_000)])

    def go(self, new, *old, wid="w0002"):
        act = lambda a, b, t, **k: dict(track="visual", kind="action", start_ms=a, end_ms=b, observation=t) | k
        return gates.twice(self.PLAN, wid, [act(*new)], 30_000, [act(a, b, t, win_id="w0001", **k) for a, b, t, k in old])

    def test_only_overlapping_and_reworded(self):
        old = (30_800, 31_900, "{w0001-p1|老周} 仰头把一杯茶喝干", {})
        self.assertEqual(self.go((1000, 2500, "{老周} 一口气喝光杯里的茶水"), old), ["1000 毫秒“老周 一口气喝光杯里的茶水”，上一窗写过“老周 仰头把一杯茶喝干”"])
        self.assertEqual(self.go((1000, 2500, "{老周} 仰头把一杯茶喝干"), old), [])  # 照抄的程序会合并
        self.assertEqual(self.go((3000, 4000, "{老周} 放下杯子"), old), [])  # 出了重叠处
        self.assertEqual(self.go((1000, 2500, "{老周} 一口气喝光杯里的茶水"), (30_800, 31_900, "茶馆招牌", dict(kind="on_screen_text"))), [])
        self.assertEqual(self.go((1000, 2500, "{老周} 喝茶"), old, wid="w0001"), [])

    def test_told_when_saving(self):
        with tempfile.TemporaryDirectory() as t:
            workplan.freeze(make_plan(duration_ms=60_000), Path(t) / "workplan.json")
            with gates.Ledger(t) as g:
                g.issue("w0001")
            a = Answer("w0001", t, t)
            with mock.patch("core.answer.misfilled", return_value=[]), mock.patch("core.gates.twice", return_value=["甲"]), contextlib.redirect_stderr(io.StringIO()) as e:
                file = a.save()
            self.assertIn("写重了不用改", e.getvalue())
            self.assertTrue(common.load_json(file))  # 只提醒，照样存


class BothStay(unittest.TestCase):
    def test_visual_rows_never_join(self):
        """第 31 版起，两窗写的画面动作和文字，一模一样也两条都留；旧计划、别的轨道照旧。完整的交卷、修订、裁决流程见 test_understanding。"""
        row = lambda wid, a, **k: dict(id=f"{wid}-{k['track'][:2]}-0001", win_id=wid, start_ms=a, end_ms=a + 1300, tol_ms=300, time_source="model", _cut_start=False, _cut_end=False) | k
        for k in (dict(track="visual", kind="action", observation="灯灭了"), dict(track="visual", kind="on_screen_text", text="出口", observation="门上的牌子"), dict(track="sound", kind="effect", observation="关门声")):
            for rules, n in ((30, 1), (31, 2 if k["track"] == "visual" else 1)):
                plan = dict(rules=rules, windows=[dict(win_id="w0001", media_start_ms=0, media_end_ms=32_000, assign_start_ms=0), dict(win_id="w0002", media_start_ms=30_000, media_end_ms=62_000, assign_start_ms=31_000)])
                self.assertEqual(len(gates.merge_events(plan, dict(w0001=[row("w0001", 30_200, **k)], w0002=[row("w0002", 30_300, **k)]))[0]), n, (k, rules))


class EndKept(unittest.TestCase):
    def test_end_is_not_cut_when_it_was_written_on(self):
        """上一窗那条已经和这一窗的并成一条、变长了，就不收短。"""
        row = lambda end: dict(id="w0001-so-0001", win_id="w0001", track="sound", kind="ambience", start_ms=0, end_ms=end, observation="海浪声")
        fix = {"w0002": [dict(target_id="w0001-so-0001", after=dict(end_ms=4000), was=dict(end_ms=9000))]}
        for end, want in ((9000, 4000), (20_000, 20_000)):
            with mock.patch("core.gates.merge_events", return_value=([row(end)], [])):
                self.assertEqual(gates.align({"windows": []}, {}, {}, fixes=fix)[0][0]["end_ms"], want)


if __name__ == "__main__":
    unittest.main()

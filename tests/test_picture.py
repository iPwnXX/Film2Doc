"""逐帧量画幅和快闪：该列的列，晃动和抖动不列；量不成不耽误切点。"""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import cut_anchors, picture
from core.common import HarnessError

T = [i * 40 for i in range(1000)]
SIZE = (320, 180)
full, wide, tall = [0, 0], [22, 0], [0, 40]


class Picture(unittest.TestCase):
    def test_shapes(self):
        """停得住的变化才列；全黑和一两帧的不列，差一格算没变。"""
        got = picture.shapes([[full, 0, 99], [wide, 100, 199], [None, 200, 210], [[23, 0], 211, 299], [tall, 300, 302], [full, 303, 399]], T, SIZE)
        self.assertEqual([(x["ms"], x["bars"]) for x in got], [(0, "没有"), (4000, "上下"), (12_120, "没有")])
        self.assertEqual([x["ratio"] for x in got], [1.78, 2.35, 1.78])

    def test_slow_change_is_one_row(self):
        steps = [[[2 * k, 0], 100 + 12 * (k - 1), 99 + 12 * k] for k in range(1, 10)]
        got = picture.shapes([[full, 0, 99], *steps, [[20, 0], 208, 500]], T, SIZE)
        self.assertEqual([(x["ms"], x.get("to_ms"), x["bars"]) for x in got], [(0, None, "没有"), (4000, 8320, "上下")])

    @unittest.skipUnless(cut_anchors.SCENE_PY.exists(), "没有 numpy 环境")
    def test_dark_cut_but_not_a_flicker(self):
        """很暗的画面在第 40 帧换了布局，要列；第 70 帧只是灯亮了、布局没变，不列；第 95 帧只换了最下面的字幕，也不列。"""
        a, b = (bytes(x for _ in range(180) for x in row) for row in ([i // 8 for i in range(320)], [40 - i // 8 for i in range(320)]))
        lit = bytes(x * 3 for x in b)
        sub = lit[:320 * 160] + bytes([250]) * (320 * 20)
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.mkv"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "gray", "-s", "320x180", "-r", "25", "-i", "pipe:0", "-c:v", "ffv1", str(f)],
                           input=a * 40 + b * 30 + lit * 25 + sub * 25, check=True)
            self.assertEqual(picture.scan(f, (320, 180), cut_anchors.SCENE_PY)["leaps"], [40])

    def test_leaps_are_only_hints(self):
        """别的检测器已报的那一刀，差 3 帧以内并进去；没人报的进弱提示，不进必须表态的清单。"""
        got = cut_anchors.combine(dict(scdet=[dict(ms=1000, score=30.0)], histogram=[dict(ms=3000)], leap=[dict(ms=1120), dict(ms=3000), dict(ms=5000)]))
        self.assertEqual([(x["ms"], x["detectors"]) for x in got[0]], [(1000, ["scdet", "leap"])])
        self.assertEqual([(x["ms"], x["detectors"]) for x in got[1]], [(3000, ["histogram", "leap"]), (5000, ["leap"])])

    def test_only_dense_runs_count(self):
        self.assertEqual([len(x) for x in picture.bursts([0, 40, 80, *range(5000, 5400, 40), 9000])], [10])

    def test_hints_are_local(self):
        got = dict(shapes=[dict(ms=0, ratio=1.78, bars="没有"), dict(ms=70_000, to_ms=72_000, ratio=2.35, bars="上下")], flashes=[dict(ms=61_000 + 40 * i) for i in range(12)])
        self.assertEqual(picture.hints(got, 0, 50_000), {})  # 只有片头的画幅，没有变，不提
        self.assertEqual(picture.hints(got, 100_000, 50_000), {})
        h = picture.hints(got, 60_000, 50_000)
        self.assertEqual([(x["local_ms"], x.get("to_ms"), x["ratio"]) for x in h["picture_shape"]["rows"]], [(0, None, 1.78), (10_000, 12_000, 2.35)])
        self.assertEqual([(x["start_ms"], x["count"]) for x in h["flashes"]["rows"]], [(1000, 12)])
        self.assertEqual(picture.hints({}, 0, 50_000), {})  # 旧的切点清单没有这两样

    def test_failure_keeps_the_cuts(self):
        tl = dict(source_id="x", sha256="y")
        with mock.patch.object(cut_anchors, "frame_times", lambda *a: (T, [])), mock.patch.object(cut_anchors, "scan_scenes", lambda *a: dict(version="0", hits={})), \
                mock.patch.object(cut_anchors, "scan_cuts", lambda *a: [dict(ms=1000, score=30.0)]), mock.patch.object(picture, "measure", side_effect=HarnessError("坏了", "X")):
            r = cut_anchors.run("x.mp4", tl)
        self.assertEqual((len(r["anchors"]), r["picture_error"]), (1, "[X] 坏了"))
        self.assertIn("没量成", picture.hints(r, 0, 9)["picture_shape"]["note"])

    @unittest.skipUnless(cut_anchors.SCENE_PY.exists(), "没有 numpy 环境")
    def test_real_video(self):
        """先满幅，1 秒起上下加黑边，2 秒起每帧换一种画面，共 20 帧。"""
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.mp4"
            draw = ("testsrc2=s=320x180:r=25:d=3,drawbox=0:0:320:24:black:fill:enable='between(t,1,1.99)',drawbox=0:156:320:24:black:fill:enable='between(t,1,1.99)',"
                    "negate=enable='between(t,2,2.79)*mod(n,2)'")
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", draw, "-pix_fmt", "yuv420p", str(f)], check=True)
            r = picture.scan(f, (320, 180), cut_anchors.SCENE_PY)
        got = picture.shapes(r["runs"], [i * 40 for i in range(r["frames"])], r["size"])
        self.assertEqual([(x["ms"], x["bars"]) for x in got], [(0, "没有"), (1000, "上下"), (2000, "没有")])
        self.assertTrue(18 <= len([n for n in r["jumps"] if n >= 50]) <= 21, r["jumps"])


if __name__ == "__main__":
    unittest.main()

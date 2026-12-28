"""在没人说话处切段、看的时候延长。合成素材，不联网、不调用模型。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from core import ear_check, stops, workplan
from core.common import PlanError
from tests.helpers import fake_source, good, truth

ROOT = Path(__file__).resolve().parents[1]
CH = "openai-responses"


def plan(speech, cuts, dur=300_000, **k):
    return workplan.build(fake_source(dur), k.pop("channel", CH), cuts, [dict(anchor_id=f"c{i}", ms=c, kind="cut") for i, c in enumerate(cuts)], speech=speech, **k)


ends = lambda p: [w["assign_end_ms"] for w in p["windows"]]


class Choose(unittest.TestCase):
    def test_cut_in_silence_beats_cut_in_talk(self):
        p = plan([[0, 40_000], [42_000, 70_000], [70_100, 299_000]], [41_000, 60_000, 74_000])
        self.assertEqual(ends(p)[0], 41_000)
        self.assertEqual(p["windows"][0]["boundary"], "cut")

    def test_silence_without_cut(self):
        p = plan([[0, 50_000], [52_000, 299_000]], [20_000, 60_000])
        self.assertEqual((ends(p)[0], p["windows"][0]["boundary"]), (51_000, "quiet"))

    def test_range_is_not_a_ceiling(self):
        self.assertEqual(ends(plan([[0, 100_000], [102_000, 299_000]], [101_000]))[0], 101_000)

    def test_words_that_drag_are_not_talk(self):
        """几个词拖很久，多半是转写编的：中间不算有人说话，两头各留一截；正常的慢话、分人结果里的照旧算。"""
        row = lambda s, e, t: dict(offsets={"from": s, "to": e}, text=t)
        rows = [row(0, 20_000, " Thank you."), row(30_000, 36_000, " No."), row(40_000, 60_000, " The ferry leaves at noon, so pack your bags"), row(70_000, 90_000, " ...")]
        with tempfile.TemporaryDirectory() as t:
            a, b = Path(t) / "a.json", Path(t) / "b.json"
            a.write_text(json.dumps(dict(transcription=rows)))
            b.write_text(json.dumps(dict(turns=[dict(start_ms=5000, end_ms=9000, speaker="A")])))
            rest = [[30_000, 36_000], [40_000, 60_000], [70_000, 90_000]]
            self.assertEqual(stops.speech([a]), [[0, 2500], [17_500, 20_000], *rest])
            self.assertEqual(stops.speech([a, b]), [[0, 2500], [5000, 9000], [17_500, 20_000], *rest])
        self.assertEqual([bool(ear_check.odd(r)) for r in rows], [True, False, False, False])

    def test_talk_all_the_way(self):
        p = plan([[0, 300_000]], [230_000])
        self.assertEqual([w["boundary"] for w in p["windows"]], ["talk", "end"])

    def test_channel_limit_wins(self):
        p = plan([[0, 100_000], [102_000, 299_000]], [101_000], fps=8)  # 590 帧只装得下 73 秒
        self.assertTrue(all(w["expect_frames"] <= 590 for w in p["windows"]))

    def test_no_speech_keeps_old_way(self):
        self.assertNotIn("stops", plan(None, [60_000]))
        with self.assertRaises(PlanError):
            plan([[0, 1000]], [], window_ms=50_000)


class Extend(unittest.TestCase):
    def setUp(self):
        gaps = range(40_000, 300_000, 20_000)
        self.p = plan([[a - 19_000, a - 1_000] for a in gaps], list(gaps))

    def test_next_window_picks_up(self):
        w = self.p["windows"]
        to = workplan.later(self.p, "w0001")[0]["ms"]
        q = workplan.extend(self.p, "w0001", to, "话没完")
        self.assertEqual(q["plan_sha256"], self.p["plan_sha256"])
        self.assertEqual((q["windows"][0]["assign_start_ms"], ends(q)[0], q["windows"][1]["assign_start_ms"]), (0, to, to))
        self.assertNotEqual(q["windows"][0]["file"], w[0]["file"])
        self.assertEqual(q["windows"][2:], w[len(w) - len(q["windows"]) + 2:])
        ids = lambda p: sorted(a["anchor_id"] for x in p["windows"] for a in x["anchors"])
        self.assertEqual(ids(q), ids(self.p))
        r = workplan.extend(q, "w0001", workplan.later(q, "w0001")[0]["ms"], "还没完")
        self.assertEqual(len(r["extended"]), 2)

    def test_to_the_end(self):
        q = workplan.extend(self.p, "w0001", 200_000, "x")
        last = q["windows"][-1]["win_id"]
        q = workplan.extend(q, last, 300_000, "x") if ends(q)[-1] != 300_000 else q
        self.assertEqual(ends(q)[-1], 300_000)
        self.assertFalse(workplan.later(q, last))

    def test_only_listed_stops_and_no_tampering(self):
        with self.assertRaises(PlanError):
            workplan.extend(self.p, "w0001", ends(self.p)[0] + 1_234, "x")
        q = workplan.extend(self.p, "w0001", workplan.later(self.p, "w0001")[0]["ms"], "x")
        q["windows"][0]["fps"] = 9
        with self.assertRaises(PlanError):
            workplan.validate(q)


class EndToEnd(unittest.TestCase):
    def test_cli(self):
        """三个渠道：看到一半延长，下一窗接着，全片照样首尾相接、能收工。"""
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=40", "-f", "lavfi", "-i", "anoisesrc=seed=3:r=48000:d=40",
                            "-c:v", "libx264", "-g", "25", "-pix_fmt", "yuv420p", "-c:a", "aac", str(d / "s.mp4")], check=True)
            cli = lambda *a: subprocess.run([sys.executable, "-m", "core.cli", *map(str, a)], cwd=ROOT, capture_output=True, text=True)
            src = ("--source", d / "s.mp4", "--timeline", d / "t.json")
            self.assertEqual(cli("probe", *src[:2], "--id", "SYN", "--out", d / "t.json").returncode, 0)
            (d / "v.json").write_text(json.dumps(dict(turns=[dict(speaker="A", start_ms=s, end_ms=s + 3_000) for s in range(0, 40_000, 4_000)])))
            for ch in ("gemini-antigravity", "openai-responses", "flash-audio"):
                run, media = d / ch, d / f"m-{ch}"
                for r in (cli("plan", *src, "--channel", ch, "--run", run, "--speech", d / "v.json", "--span", 6, 12), cli("cut", *src, "--run", run, "--media", media)):
                    self.assertEqual(r.returncode, 0, r.stderr)
                more = lambda w, *x: cli("extend", *src, "--run", run, "--media", media, "--win", w, "--why", "话没说完", *x)
                self.assertIn("WINDOW_ORDER", more("w0001").stderr)  # 没出卡不能延长
                before = json.loads(cli("card", "--run", run, "--win", "w0001").stdout)
                self.assertIn("WINDOW_ORDER", more("w0002").stderr)  # 只能延长正在看的
                self.assertIn("BAD_STOP", more("w0001", "--to", before["stops"]["rows"][0]["ms"] + 900).stderr)
                r = more("w0001", "--to", before["stops"]["rows"][1]["ms"])
                self.assertEqual(r.returncode, 0, r.stderr)
                done = 0
                while True:
                    plan = workplan.load(run / "workplan.json")
                    if done == len(plan["windows"]):
                        break
                    w = plan["windows"][done]
                    maps = json.loads((run / "timeline_map.json").read_text())["slices"]
                    self.assertTrue((media / w["file"]).exists())
                    self.assertEqual(list(maps), [x["win_id"] for x in plan["windows"]])
                    cli("card", "--run", run, "--win", w["win_id"])
                    (d / "a.json").write_text(json.dumps(good(plan, workplan.bind(w, maps[w["win_id"]]), events=truth(40_000, 3_100))))
                    r = cli("submit", "--run", run, "--file", d / "a.json")
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                    self.assertTrue(cli("extend", *src, "--run", run, "--media", media, "--win", w["win_id"], "--why", "晚了").stderr)  # 收下以后不能改
                    done += 1
                a = json.loads(cli("status", "--run", run).stdout)
                self.assertTrue(a["complete"], a)
                self.assertEqual(plan["extended"][0]["win_id"], "w0001")


if __name__ == "__main__":
    unittest.main()

"""没有声音的片源：没有声音轨，或声音轨全是零。不要求听音，也不比声音，底稿里写明。"""
import contextlib
import io
import json
import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from core import cli, common, gates, timeline, workplan
from tests.helpers import MODEL, codes, ff, good, make_plan, send


class Silent(unittest.TestCase):
    def source(self, d, sound):
        p = d / "s.mp4"
        ff("-f", "lavfi", "-i", "testsrc=d=12:s=320x180:r=25", *sound, "-t", 12, "-c:v", "libx264", "-g", 25, "-bf", 0, "-c:a", "aac", p)
        return p

    def run_cli(self, *a):
        with contextlib.redirect_stdout(io.StringIO()) as o:
            self.assertFalse(cli.main([str(x) for x in a]))
        return o.getvalue()

    def test_every_channel_gets_through(self):
        for sound in ((), ("-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo")):
            with tempfile.TemporaryDirectory() as t:
                d = Path(t)
                p = self.source(d, sound)
                self.assertIn("没有声音", self.run_cli("probe", "--source", p, "--id", "T", "--out", d / "tl.json"))
                self.run_cli("music", "--source", p, "--timeline", d / "tl.json", "--cache", d / "c", "--out", d / "music.json")
                for c in workplan.CHANNELS:
                    with self.subTest(c, track=bool(sound)):
                        run, media = d / c / "run", d / c / "media"
                        self.run_cli("plan", "--source", p, "--timeline", d / "tl.json", "--channel", c, "--run", run, "--music", d / "music.json")
                        self.run_cli("cut", "--source", p, "--timeline", d / "tl.json", "--run", run, "--media", media)
                        plan = workplan.load(run / "workplan.json")
                        self.assertNotIn("audio", plan["need"])
                        self.assertTrue(all((media / w["file"]).stat().st_size for w in plan["windows"]))
                        self.assertIn('"silent"', self.run_cli("card", "--run", run, "--win", "w0001"))
                        w = workplan.bind(plan["windows"][0], common.load_json(run / "timeline_map.json")["slices"]["w0001"])
                        s = good(plan, w, events=[dict(track="shot", start_ms=0, end_ms=12_000, observation="测试图", **MODEL)])
                        for r in s["reads"]:
                            r.pop("audio", None)
                            r["modalities"] = [m for m in r["modalities"] if m != "audio"]
                        with gates.Ledger(run) as g:
                            got = send(g, s, common.load_json(run / "timeline_map.json")["slices"]["w0001"])
                            self.assertEqual(got["status"], "done", got["issues"])
                            self.assertEqual(g.compare()["people"], [])  # 派发程序照常来叫比声音，也不报错
                            a = g.audit()
                        self.assertEqual((a["cast"]["voice_check"], a["complete"]), ("no_sound", True), a)
                        self.assertIn("没有声音", a["sound"])
                        self.assertTrue(all(x["silent"] for x in common.read_jsonl(run / "coverage.jsonl")))

    def test_one_silent_stretch(self):
        """片子有声音，只有一段全零：照样切得出来，时间按请求的起点算；原片那段有声音就仍然报错。"""
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            p = self.source(d, ("-f", "lavfi", "-i", "aevalsrc='if(lt(t,6),random(0)*0.4,0)':s=48000:d=12"))
            tl = timeline.register_source(p, "T")
            self.assertTrue(timeline.has_sound(tl))
            w = d / "w.wav"
            timeline.cut_audio(p, w, 7000, 12_000)
            m = timeline.map_transcoded(p, w, 7000, tl)
            self.assertEqual((m["origin_ms"], m["local_duration_ms"]), (7000, 5000))
            self.assertTrue(m["pieces"]["audio"][0]["inferred"])
            self.assertIn("SILENT_AUDIO", [x["code"] for x in m["warnings"]])
            with self.assertRaises(common.MapError):  # 切坏了：原片这段明明有声音
                timeline.map_transcoded(p, w, 500, tl)

    def test_quiet_window_needs_no_listening(self):
        """片子有声音，只有这一窗自己那一截全程无声：出卡时写明，交卷不要听音记录。自己那一截有一点声音就照旧要。"""
        plan = make_plan("flash-audio", duration_ms=300_000)
        w = plan["windows"][0]
        mine = round(w["assign_end_ms"] - w["media_start_ms"])
        for at, quiet in ((None, True), (mine + 100, True), (mine - 100, False), (0, False)):
            with self.subTest(at), tempfile.TemporaryDirectory() as t:
                pcm = bytearray(32 * w["local_dur_ms"])
                if at is not None:
                    pcm[32 * at] = 1
                f = Path(t) / w["file"]
                with wave.open(str(f), "wb") as o:
                    o.setparams((1, 2, 16000, 0, "NONE", ""))
                    o.writeframes(pcm)
                with gates.Ledger(Path(t) / "run", plan) as g:
                    g.issue(w["win_id"])
                    self.assertEqual(g.quiet(w["win_id"], f), quiet)
                    s = good(plan, w, events=[dict(track="shot", start_ms=0, end_ms=60_000, observation="黑场", **MODEL)]) | dict(reads=[]) | (dict(no_audio=False) if at is None else {})  # 无声窗多写了这一项，不算欠着声音
                    r = g.submit(s)
                    self.assertEqual("NO_READ" not in codes(r), quiet, r["issues"])
                    self.assertEqual((r["status"] == "done", r.get("quiet", False)), (quiet, quiet), r["issues"])
                    if quiet:
                        self.assertFalse(any(r["gaps"].values()))
                        self.assertEqual(g.owed(), [])
                    else:
                        g.issue(w["win_id"])
                        self.assertFalse(g.quiet(w["win_id"], None))  # 没有 WAV 可查就不判断

    def test_card_says_so(self):
        """真的切片、真的出卡：后半全零的片子，只有末窗的卡上写着无声。"""
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            p = d / "s.mp4"
            ff("-f", "lavfi", "-i", "testsrc=d=100:s=160x90:r=5", "-f", "lavfi", "-i", "aevalsrc='if(lt(t,50),random(0)*0.4,0)':s=16000:d=100", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", p)
            self.run_cli("probe", "--source", p, "--id", "T", "--out", d / "tl.json")
            self.run_cli("plan", "--source", p, "--timeline", d / "tl.json", "--channel", "flash-audio", "--run", d / "run")
            self.run_cli("cut", "--source", p, "--timeline", d / "tl.json", "--run", d / "run", "--media", d / "m")
            plan, maps = workplan.load(d / "run/workplan.json"), common.load_json(d / "run/timeline_map.json")["slices"]
            with mock.patch.dict(os.environ, dict(MEDIA=str(d / "m"))):
                for w in plan["windows"]:
                    last = w is plan["windows"][-1]
                    self.assertEqual("全程无声" in json.loads(self.run_cli("card", "--run", d / "run", "--win", w["win_id"])).get("quiet", ""), last)
                    s = good(plan, workplan.bind(w, maps[w["win_id"]]), events=[dict(track="shot", start_ms=0, end_ms=100_000, observation="测试图", **MODEL)])
                    with gates.Ledger(d / "run") as g:
                        r = g.submit(s | (dict(reads=[]) if last else {}), maps[w["win_id"]])
                    self.assertEqual(r["status"], "done", r["issues"])
            with gates.Ledger(d / "run") as g:
                self.assertFalse(g.audit()["owed_audio"])

    def test_reads_without_sound(self):
        r = gates.normalize_gemini([dict(local_start_ms=0, local_end_ms=12_000, frames=12), dict(local_start_ms=2000, local_end_ms=3000, frames=8)])
        self.assertEqual([x["purpose"] for x in r["reads"]], ["main", "zoom"])

    def test_faint_sound_still_counts(self):
        with tempfile.TemporaryDirectory() as t:
            p = self.source(Path(t), ("-f", "lavfi", "-i", "sine=d=12", "-af", "volume=0.0005"))
            self.assertTrue(timeline.has_sound(timeline.register_source(p, "T")))


if __name__ == "__main__":
    unittest.main()

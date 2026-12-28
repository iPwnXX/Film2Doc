"""10 类故障注入。每类都配正常对照，证明门禁拦的是故障本身，而不是一律拒收。

运行（在 Harness 目录下）：python3 -m unittest discover -s tests -t . -v
素材全部现场合成到临时目录，结束即删；不联网、不调用模型。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import (MODEL, REAL, SPEECH, ROOT, clone, codes, ff, good, send, make_gappy, make_plan, make_source, reads_for, snapshot, spawn, truth)
from core import gates, timeline, workplan
from core.common import ChannelLimitError, DriftError, HarnessError, LedgerError, MapError, OfflineBlocked, PlanError


class Base(unittest.TestCase):
    def rejected(self, v, code, status="failed"):
        self.assertIn(code, codes(v), v["issues"])
        self.assertEqual(v["status"], status, v["issues"])


class F01_FrameLimit(Base):
    """故障 1：602 帧超限请求。"""

    def test_602_frames_blocked(self):
        with self.assertRaises(ChannelLimitError) as e:
            workplan.check_request("openai-responses", 301_000, 2)
        self.assertEqual((e.exception.code, e.exception.data["frames"]), ("FRAME_LIMIT", 602))

    def test_boundary(self):
        self.assertEqual(workplan.check_request("openai-responses", 295_000, 2)["frames"], 590)
        for dur, fps in ((295_001, 2), (300_000, 2), (59_001, 10)):  # 不足一帧也向上取整
            with self.assertRaises(ChannelLimitError):
                workplan.check_request("openai-responses", dur, fps)
        self.assertEqual(workplan.frames_for(3_000, 0.1), 1)  # 浮点算会得到 2
        self.assertEqual(workplan.check_request("openai-responses", 480_000, 2, video=False)["frames"], 0)  # 纯听不占帧数

    def test_planner_never_exceeds(self):
        p = make_plan(duration_ms=2_360_111, window_ms=600_000)
        self.assertTrue(all(w["expect_frames"] <= 590 for w in p["windows"]))

    def test_other_channels(self):
        with self.assertRaises(ChannelLimitError):
            workplan.check_request("gemini-antigravity", 100_000, size_bytes=17_301_505)
        workplan.check_request("flash-audio", 180_000)  # 听音不设时长上限
        workplan.check_request("gemini-antigravity", 100_000, size_bytes=17_301_504)


class F02_InnerError(Base):
    """故障 2：外层 completed，内层工具其实报错。"""

    def test_synthetic(self):
        p = make_plan()
        s = good(p, p["windows"][0])
        self.assertEqual(gates.check(p, "w0001", s)["status"], "done")
        s["reads"] = [dict(start_ms=0, end_ms=s["reads"][0]["end_ms"], status="completed", modalities=["frames", "audio"],
                           diagnostic="Error: Request at most 600 frames.")]
        self.rejected(gates.check(p, "w0001", s), "INNER_TOOL_ERROR")

    def test_no_read_at_all(self):
        p = make_plan()
        self.rejected(gates.check(p, "w0001", dict(good(p, p["windows"][0]), reads=[])), "NO_READ")

    def test_failed_then_full_retry_is_accepted_with_note(self):
        p = make_plan()
        s = good(p, p["windows"][0])
        s["reads"].insert(0, dict(s["reads"][0], diagnostic="timeout", frame_times_ms=[], audio=None))
        v = gates.check(p, "w0001", s)
        self.assertEqual(v["status"], "done", v["issues"])
        self.assertIn("INNER_TOOL_ERROR", codes(v, "warning"))

    @unittest.skipUnless((REAL / "D602.json").exists(), "缺少真实回执")
    def test_real_d602(self):
        """真实记录：外层 completed，内层拒绝 602 帧。"""
        raw = json.loads((REAL / "D602.json").read_text())
        self.assertEqual(raw["status"], "completed")
        p = make_plan(duration_ms=295_000, window_ms=295_000)
        w = p["windows"][0]
        s = dict(good(p, w), **gates.normalize_openai(raw))
        s["reads"][0]["end_ms"] = w["local_dur_ms"]
        self.rejected(gates.check(p, "w0001", s), "INNER_TOOL_ERROR")


class F03_GlobalMs(Base):
    """故障 3：局部时间字段填了原片毫秒。"""

    def setUp(self):
        self.p = make_plan("gemini-antigravity", 2_000_000)
        self.w = next(w for w in self.p["windows"] if w["media_start_ms"] <= 527_000 < w["assign_end_ms"])

    def test_527000(self):
        s = good(self.p, self.w)
        self.assertEqual(gates.check(self.p, self.w["win_id"], s)["status"], "done")
        s["events"][2].update(start_ms=527_000, end_ms=532_000)
        self.rejected(gates.check(self.p, self.w["win_id"], s), "GLOBAL_MS_LEAK")

    def test_call_card_rejects_and_hints(self):
        with self.assertRaises(ChannelLimitError) as e:
            workplan.call_card(self.w, 527_000, 532_000, fps=4)
        self.assertIn(f"局部 {527_000 - self.w['media_start_ms']:.0f}", str(e.exception).replace(".0", ""))
        c = workplan.call_card(self.w, 24_000, 28_500, fps=4, layers=("frames",))
        self.assertEqual((c["purpose"], c["expect_frames"]), ("zoom", 18))
        self.assertEqual(workplan.call_card(self.w, 0, 10_000, fps=4)["expect_frames"], 40)  # 细看多少由模型定，只受工具上限约束
        with self.assertRaises(ChannelLimitError):
            workplan.call_card(self.w, 0, 100_000, fps=8)

    def test_early_window_where_global_fits_in_range(self):
        """第 2 窗的原片时间可能小于窗长，只看范围拦不住。"""
        p = make_plan(duration_ms=400_000, window_ms=150_000)
        w = p["windows"][1]
        ev = [dict(track="speech", start_ms=t, end_ms=t + 900, text=f"line {t}", **SPEECH) for t in (148_050, 148_100, 148_500)]
        s = good(p, w, events=[])
        s["events"] = ev
        self.assertTrue(all(e["start_ms"] < w["local_dur_ms"] for e in ev))
        self.rejected(gates.check(p, w["win_id"], s), "GLOBAL_MS_SUSPECT")

    def test_global_fields_and_clock_strings(self):
        for patch, code in ((dict(global_start_ms=1), "GLOBAL_FIELD"), (dict(tc="08:47"), "GLOBAL_FIELD"), (dict(start_ms="1:18"), "CLOCK_STRING"),
                            (dict(start_ms=-1), "OUT_OF_RANGE"), (dict(start_ms=float("nan")), "TIME_MISSING"), (dict(start_ms=True), "TIME_MISSING")):
            s = good(self.p, self.w)
            s["events"][1].update(patch)
            self.rejected(gates.check(self.p, self.w["win_id"], s), code)


class F04_MinuteSecondConcat(Base):
    """故障 4：1 分 18 秒写成 118 秒。"""

    def plan(self, anchors=()):
        p = make_plan(duration_ms=123_000, anchors=anchors)
        self.assertEqual(p["windows"][0]["local_dur_ms"], 123_000)
        return p, p["windows"][0]

    def ev(self, *starts, track="speech"):
        return [dict(track=track, start_ms=t, end_ms=min(123_000, t + 2_000), text=f"line {i} at {t}", **SPEECH) for i, t in enumerate(starts)]

    def test_beyond_window(self):
        p, w = self.plan()
        s = good(p, w, events=[])
        s["events"] = [dict(track="speech", start_ms=150_000, end_ms=152_000, text="x", **SPEECH)]  # 1 分 50 秒
        self.rejected(gates.check(p, "w0001", s), "MMSS_CONCAT")

    def test_118_inside_123s_window_whole_answer(self):
        p, w = self.plan()
        s = good(p, w, events=[])
        s["events"] = self.ev(5_000, 31_000, 52_000, 118_000)
        self.rejected(gates.check(p, "w0001", s), "MMSS_SUSPECT")

    def test_118_single_slip_breaks_order(self):
        p, w = self.plan()
        s = good(p, w, events=[])
        s["events"] = self.ev(5_000, 70_000, 118_000, 84_000)
        self.rejected(gates.check(p, "w0001", s), "MMSS_CONCAT")

    def test_118_contradicts_anchor(self):
        p, w = self.plan([dict(anchor_id="a1", ms=78_000)])
        s = good(p, w)
        s["events"] = [dict(e, start_ms=118_000, end_ms=119_000) if e.get("anchor_ids") else e for e in s["events"]]
        self.rejected(gates.check(p, "w0001", s), "MMSS_CONCAT")

    def test_sparse_window_not_accused(self):
        """整窗只有一条晚起的事件，前面也没有任何记录：没有连写的旁证，不能冤枉。"""
        p, w = self.plan()
        s = good(p, w, events=[])
        s["events"] = self.ev(118_000)
        self.assertEqual(codes(gates.check(p, "w0001", s)), {"SHOT_MISSING"})  # 这里只考时间写法，故意不带镜头

    def test_legitimate_118_passes(self):
        p, w = self.plan()
        s = good(p, w, events=[])
        s["events"] = self.ev(5_000, 70_000, 84_000, 118_000)
        self.assertEqual(codes(gates.check(p, "w0001", s)), {"SHOT_MISSING"})
        # 一条跨过 60–99 秒的长事件，也说明这段并非没记
        s["events"] = [dict(track="visual", start_ms=40_000, end_ms=105_000, observation="长镜头", kind="action", **MODEL), *self.ev(118_000)]
        self.assertEqual(codes(gates.check(p, "w0001", s)), {"SHOT_MISSING"})


class F05_SelfSplit(Base):
    """故障 5：模型自行拆段，漏掉中间 40 秒。"""

    def split(self, p, w, spans):
        out = []
        for a, b in spans:
            out.append(dict(start_ms=a, end_ms=b, status="completed", modalities=["frames", "audio"],
                            frame_times_ms=[t for t in reads_for(p, w)[0]["frame_times_ms"] if a <= t < b], audio=dict(start_ms=a, bytes=(b - a) * 48)))
        return out

    def test_missing_middle(self):
        p = make_plan(duration_ms=240_000)
        w = p["windows"][0]
        s = dict(good(p, w), reads=self.split(p, w, [(0, 120_000), (160_000, 240_000)]))
        v = gates.check(p, "w0001", s)
        self.rejected(v, "SELF_SPLIT")
        self.rejected(v, "MISSED_RANGE")
        self.assertEqual((v["gaps"]["video"], v["gaps"]["audio"]), ([[120_000, 160_000]],) * 2)

    def test_full_coverage_but_unplanned_split(self):
        p = make_plan(duration_ms=240_000)
        w = p["windows"][0]
        s = dict(good(p, w), reads=self.split(p, w, [(0, 120_000), (120_000, 240_000)]))
        v = gates.check(p, "w0001", s)
        self.rejected(v, "SELF_SPLIT")
        self.assertNotIn("MISSED_RANGE", codes(v))

    @unittest.skipUnless((REAL / "A240s.json").exists(), "缺少真实回执")
    def test_real_a240s_and_a240(self):
        """真实记录：A240s 被拆成 5 段且漏读 120–160 秒；A240 一次读齐。"""
        p = make_plan(duration_ms=240_000)
        w = p["windows"][0]
        load = lambda n: dict(good(p, w), **gates.normalize_openai(json.loads((REAL / f"{n}.json").read_text())))
        v = gates.check(p, "w0001", load("A240s"))
        self.rejected(v, "SELF_SPLIT")
        self.assertEqual(v["gaps"]["audio"], [[120_000, 160_000]])
        self.assertEqual(gates.check(p, "w0001", load("A240"))["status"], "done")


class F06_FakeSuccess(Base):
    """故障 6：丢帧、重复帧时标、有音无画、有画无音，一律记 partial 并给出缺口。"""

    def setUp(self):
        self.p = make_plan(duration_ms=240_000)
        self.w = self.p["windows"][0]
        self.s = good(self.p, self.w)

    def verdict(self, **patch):
        s = clone(self.s)
        s["reads"][0].update(patch)
        return gates.check(self.p, "w0001", s)

    def test_dropped_frames(self):
        t = self.s["reads"][0]["frame_times_ms"]
        v = self.verdict(frame_times_ms=t[:100] + t[120:])
        self.rejected(v, "FRAME_MISSING", "partial")
        self.assertEqual(v["gaps"]["video"], [[50_000, 60_000]])

    def test_duplicate_timestamps_hide_missing(self):
        t = self.s["reads"][0]["frame_times_ms"]
        v = self.verdict(frame_times_ms=t[:-1] + [t[0]])  # 总数仍是 480
        self.rejected(v, "FRAME_DUPLICATE", "partial")
        self.assertIn("FRAME_MISSING", codes(v))

    def test_audio_without_picture(self):
        v = self.verdict(frame_times_ms=[])
        self.rejected(v, "NO_VIDEO", "partial")
        self.assertEqual(v["gaps"], dict(video=[[0, 240_000]], audio=[]))

    def test_short_pcm(self):
        v = self.verdict(audio=dict(start_ms=0, bytes=200_000 * 48))
        self.rejected(v, "AUDIO_MISSING", "partial")
        self.assertEqual(v["gaps"]["audio"], [[200_000, 240_000]])
        self.rejected(self.verdict(audio=None), "NO_AUDIO", "partial")
        self.assertEqual(self.verdict(audio=dict(start_ms=0, bytes=239_960 * 48))["status"], "done")  # 实测尾部常差 40 ms

    def test_partial_is_not_merged(self):
        with tempfile.TemporaryDirectory() as d, gates.Ledger(d, self.p) as g:
            s = clone(self.s)
            s["reads"][0]["frame_times_ms"] = []
            self.assertEqual(send(g, s)["status"], "partial")
            self.assertEqual((Path(d) / "tracks/speech.jsonl").read_text(), "")
            self.assertEqual(json.loads((Path(d) / "coverage.jsonl").read_text())["gaps"]["video"], [[0, 240_000]])
            self.assertEqual(send(g, self.s)["status"], "done")
            self.assertTrue(g.audit()["complete"])


class F07_Closure(Base):
    """故障 7：锚点漏项。"""

    def setUp(self):
        self.p = make_plan(duration_ms=240_000, anchors=[dict(anchor_id=f"a{i}", ms=i * 30_000 + 5_000) for i in range(7)])
        self.s = good(self.p, self.p["windows"][0])
        self.assertEqual(gates.check(self.p, "w0001", self.s)["status"], "done")

    def test_anchor_faults(self):
        A = lambda s: s["anchors"]
        for edit, code in ((lambda s: A(s).pop(), "ANCHOR_MISSING"), (lambda s: A(s).append(dict(anchor_id="zz", action="confirm")), "ANCHOR_UNKNOWN"),
                           (lambda s: A(s)[0].update(action="skip"), "ANCHOR_ACTION"), (lambda s: A(s)[0].update(action="reject", reason=" "), "ANCHOR_NO_REASON"),
                           (lambda s: A(s)[0].update(action="merge", into="a0"), "ANCHOR_BAD_MERGE"), (lambda s: A(s).append(dict(A(s)[0])), "ANCHOR_CONFLICT"),
                           (lambda s: s.update(events=[e for e in s["events"] if e.get("anchor_ids") != ["a3"]]), "ANCHOR_UNBACKED")):
            s = clone(self.s)
            edit(s)
            self.rejected(gates.check(self.p, "w0001", s), code)

    def test_valid_reject_and_merge(self):
        s = clone(self.s)
        s["anchors"][0].update(action="reject", reason="只是换气，不是音乐停止")
        s["anchors"][1].update(action="merge", into="a2")
        self.assertEqual(gates.check(self.p, "w0001", s)["status"], "done")

    def test_malformed_never_crashes(self):
        for bad in (dict(events=[None]), dict(events=["x"]), dict(anchors=[1]), dict(reads=[{}]), dict(reads="x"), dict(events=5)):
            self.assertEqual(gates.check(self.p, "w0001", dict(self.s, **bad))["status"], "failed", bad)


class F08_Drift(Base):
    """故障 8：转码首帧偏移 40 ms 要测得出、换算得对；超过 100 ms 的不可解释漂移必须报错。"""

    @classmethod
    def setUpClass(cls):
        cls._t = tempfile.TemporaryDirectory(prefix="oaa-harness-")
        cls.d = Path(cls._t.name)
        cls.src = make_source(cls.d)
        cls.tl = timeline.register_source(cls.src, "SYN")
        cls.gappy = make_gappy(cls.d, cls.src)
        cls.gtl = timeline.register_source(cls.gappy, "GAP")

    @classmethod
    def tearDownClass(cls):
        cls._t.cleanup()

    def remake(self, name, vf="null", af="anull"):
        out = self.d / name
        ff("-i", self.d / "p.mp4", "-filter_complex", f"[0:v]{vf}[v];[0:a]{af}[a]", "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", out)
        return out

    def proxy(self, a=4_000, b=20_000):
        timeline.make_proxy(self.src, self.d / "p.mp4", a, b)
        return self.d / "p.mp4"

    def near(self, m, origin, stream):
        self.assertLessEqual(abs(m["pieces"][stream][0]["offset_ms"] - origin), 40)

    def test_clean_proxy(self):
        m = timeline.map_transcoded(self.src, self.proxy(), 4_000, self.tl)
        self.near(m, 4_000, "video"), self.near(m, 4_000, "audio")
        self.assertLessEqual(abs(timeline.to_global(m, 10_000) - 14_000), 40)
        self.assertGreaterEqual(m["audio_priming_samples"], 1024)

    def test_first_frame_40ms_late(self):
        self.proxy()
        ff("-i", self.d / "p.mp4", "-vf", "select='gte(n,1)'", "-fps_mode", "passthrough", "-c:v", "libx264", "-preset", "veryfast", "-c:a", "copy", self.d / "late.mp4")
        m = timeline.map_transcoded(self.src, self.d / "late.mp4", 4_000, self.tl)
        self.assertAlmostEqual(m["first_video_local_ms"], 40, delta=1)
        self.assertIn("LATE_FIRST_FRAME", [w["code"] for w in m["warnings"]])
        self.near(m, 4_000, "video")

    def test_whole_shift_40ms_is_measured(self):
        """切片起点其实晚了 40 ms：映射要跟着变，而不是照抄请求起点。"""
        m = timeline.map_transcoded(self.src, self.proxy(4_040, 20_040), 4_000, self.tl)
        self.assertAlmostEqual(m["pieces"]["video"][0]["offset_ms"], 4_040, delta=1)
        self.assertAlmostEqual(m["pieces"]["audio"][0]["offset_ms"], 4_040, delta=5)

    def test_unexplained_audio_jump(self):
        self.proxy()
        bad = self.remake("jump.mp4", af="asplit[x][y];[x]atrim=0:8[p];[y]atrim=8.2,asetpts=PTS-STARTPTS[q];[p][q]concat=v=0:a=1")
        with self.assertRaises(DriftError):
            timeline.map_transcoded(self.src, bad, 4_000, self.tl)

    def test_slow_drift(self):
        """整体变速 1.5%：每一步都很小，累计超过 100 ms。"""
        self.proxy()
        bad = self.remake("slow.mp4", vf="setpts=PTS*1.015", af="atempo=0.98522")
        with self.assertRaises(DriftError):
            timeline.map_transcoded(self.src, bad, 4_000, self.tl)

    def test_av_skew(self):
        self.proxy()
        with self.assertRaises(DriftError):
            timeline.map_transcoded(self.src, self.remake("skew.mp4", af="adelay=180:all=1"), 4_000, self.tl)

    def test_wrong_content(self):
        with self.assertRaises((MapError, DriftError)):
            timeline.map_transcoded(self.src, self.proxy(4_000, 12_000), 13_000, self.tl)

    def test_gap_detected(self):
        g = self.gtl["audio"]["gaps"]
        self.assertEqual(len(g), 1)
        self.assertAlmostEqual(g[0]["at_ms"], 10_000, delta=2)
        self.assertAlmostEqual(g[0]["gap_ms"], 200, delta=2)
        self.assertEqual(len(self.gtl["video"]["jumps"]), 1)
        self.assertEqual(self.tl["audio"]["gap_count"], 0)

    def test_gap_filled(self):
        timeline.make_proxy(self.gappy, self.d / "g.mp4", 4_000, 20_000)
        m = timeline.map_transcoded(self.gappy, self.d / "g.mp4", 4_000, self.gtl)
        self.assertEqual(len(m["pieces"]["audio"]), 1)
        self.assertTrue(m["padding"]["audio"][0]["silent"])
        self.assertGreaterEqual(m["padding"]["video"][0]["repeated_frames"], 4)

    def test_gap_collapsed_is_explained_piecewise(self):
        """转码没补断口：断口后整体提前约 200 ms，应解释为分片映射，而不是报错或当没看见。"""
        out = self.d / "c.mp4"
        ff("-ss", 4, "-i", self.gappy, "-t", 16, "-af", "asetpts=N/SR/TB", "-fps_mode", "cfr", "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", out)
        m = timeline.map_transcoded(self.gappy, out, 4_000, self.gtl)
        self.assertEqual(len(m["pieces"]["audio"]), 2, m["pieces"])
        self.assertAlmostEqual(m["pieces"]["audio"][1]["offset_ms"], 4_200, delta=5)
        self.assertIn("GAP_COLLAPSED", [w["code"] for w in m["warnings"]])
        with self.assertRaises(DriftError):  # 不给时间表就没有依据解释，必须报错
            timeline.map_transcoded(self.gappy, out, 4_000)

    def test_lossless_fingerprint(self):
        timeline.cut_lossless(self.src, self.d / "l.mp4", 7_000, 15_000)
        m = timeline.map_lossless(self.src, self.d / "l.mp4")
        self.assertEqual(m["max_residual_ms"], 0)
        # 首帧必须落在原片的一个关键帧上，且早于请求的 7 秒 —— 这就是不能拿请求起点当真的原因
        first = timeline.to_global(m, m["first_video_local_ms"])
        self.assertEqual(first, max(round(p["ms"]) for p in timeline.packets(self.src) if p["key"] and p["ms"] <= 7_000))
        # 指纹只看画面；用波形独立核一遍声音，两种方法必须一致
        x = timeline.map_transcoded(self.src, self.d / "l.mp4", m["origin_ms"], self.tl)
        self.assertLessEqual(abs(x["pieces"]["audio"][0]["offset_ms"] - m["origin_ms"]), 5)
        timeline.make_proxy(self.src, self.d / "x.mp4", 7_000, 15_000)
        with self.assertRaises(MapError):
            timeline.map_lossless(self.src, self.d / "x.mp4")

    def test_lossless_cut_lands_on_requested_keyframe(self):
        """S01 实跑踩到的坑：请求点正好是关键帧时，ffmpeg 会多退一整组画面，体积随之超限。"""
        keys = [p["ms"] for p in timeline.packets(self.src) if p["key"]]
        for k in keys[2:6]:
            timeline.cut_lossless(self.src, self.d / "k.mp4", k, k + 6_000)
            m = timeline.map_lossless(self.src, self.d / "k.mp4")
            self.assertEqual(timeline.to_global(m, m["first_video_local_ms"]), round(k))

    def test_picture_starts_later_than_sound(self):
        """S01 实跑踩到的坑：原片画面晚于声音开始，转码在片头垫重复帧，不能误报成漂移。"""
        late = self.d / "latev.mkv"
        ff("-i", self.src, "-vf", "select='gte(n,5)'", "-fps_mode", "passthrough", "-c:v", "libx264", "-preset", "veryfast", "-c:a", "copy", late)
        tl = timeline.register_source(late, "LATE")
        self.assertAlmostEqual(tl["av_start_offset_ms"], 200, delta=25)
        timeline.make_proxy(late, self.d / "lp.mp4", 0, 16_000)
        m = timeline.map_transcoded(late, self.d / "lp.mp4", 0, tl)
        self.near(m, 0, "video"), self.near(m, 0, "audio")
        self.assertGreaterEqual(m["padding"]["video"][0]["repeated_frames"], 4)

    def test_ambiguous_fingerprint_refuses_to_guess(self):
        same = [dict(ms=i * 40.0, size=100, hash="same") for i in range(50)]
        with self.assertRaises(MapError) as e:
            timeline.match_packets(same, same[:10])
        self.assertEqual(e.exception.code, "FINGERPRINT_AMBIGUOUS")

    def test_end_to_end_cli(self):
        """登记 → 规划 → 切片回映 → 交卷 → 收工检查，全程走命令行。"""
        d = self.d
        cli = lambda *a: subprocess.run([sys.executable, "-m", "core.cli", *map(str, a)], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(cli("probe", "--source", self.src, "--id", "SYN", "--out", d / "t.json").returncode, 0)
        for ch, extra in (("gemini-antigravity", ["--window-ms", 10_000]), ("openai-responses", ["--window-ms", 12_000]), ("flash-audio", ["--window-ms", 9_000])):
            run = d / f"run-{ch}"
            for r in (cli("plan", "--source", self.src, "--timeline", d / "t.json", "--channel", ch, "--run", run, *extra),
                      cli("cut", "--source", self.src, "--timeline", d / "t.json", "--run", run, "--media", d / f"media-{ch}")):
                self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("WINDOW_ORDER", cli("card", "--run", run, "--win", "w0002").stderr)
            plan, maps = workplan.load(run / "workplan.json"), json.loads((run / "timeline_map.json").read_text())["slices"]
            for w in (workplan.bind(w, maps[w["win_id"]]) for w in plan["windows"]):
                cli("card", "--run", run, "--win", w["win_id"])
                (d / "s.json").write_text(json.dumps(good(plan, w, events=truth(plan["range_ms"][1], 3_100))))
                r = cli("submit", "--run", run, "--file", d / "s.json")
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(json.loads(r.stdout)["clock"], "slice_map")
            a = json.loads(cli("status", "--run", run).stdout)
            self.assertTrue(a["complete"], a)
            text = "".join(p.read_text() for p in run.rglob("*.json*"))
            self.assertNotIn(str(d), text)  # 产物里不许出现本机路径


    def test_late_first_frame_does_not_shift_anchors(self):
        """第二波 A 组踩到的坑：无损切片在首帧前带出约 0.1 秒声音，锚点按计划起点出题、按真实起点回映，切镜整体偏早。"""
        d, run = self.d, self.d / "run"
        cli = lambda *a: subprocess.run([sys.executable, "-m", "core.cli", *map(str, a)], cwd=ROOT, capture_output=True, text=True)
        cuts = [3_000, 6_200, 9_400, 12_600, 15_800, 19_000]  # 25 fps，都落在整帧上
        (d / "t.json").write_text(json.dumps(self.tl))
        (d / "a.json").write_text(json.dumps([dict(anchor_id=f"c{i}", frame=c // 40, kind="cut") for i, c in enumerate(cuts)]))
        self.assertEqual(cli("plan", "--source", self.src, "--timeline", d / "t.json", "--channel", "gemini-antigravity", "--run", run,
                             "--window-ms", 10_000, "--anchors", d / "a.json").returncode, 0)
        self.assertIn("MAP_REQUIRED", cli("card", "--run", run, "--win", "w0001").stderr)  # 没切之前不给调用卡
        self.assertEqual(cli("cut", "--source", self.src, "--timeline", d / "t.json", "--run", run, "--media", d / "m").returncode, 0)
        plan, maps = workplan.load(run / "workplan.json"), json.loads((run / "timeline_map.json").read_text())["slices"]
        lead = {w["win_id"]: w["media_start_ms"] - maps[w["win_id"]]["origin_ms"] for w in plan["windows"]}
        self.assertGreater(max(lead.values()), gates.SHOT_ANCHOR_MS, lead)  # 素材确实复现了这种切片

        def answer(w, anchors):
            at = {a["anchor_id"]: a["local_ms"] for a in anchors}
            edge = [(0, None), *sorted((t, k) for k, t in at.items()), (w["local_dur_ms"], None)]
            s = good(plan, w, events=[])
            s["events"] = [dict(track="shot", start_ms=a, end_ms=b, observation=f"镜头 {k}", anchor_ids=[k] if k else [], tol_ms=50, time_source="anchor" if k else "model")
                           for (a, k), (b, _) in zip(edge, edge[1:])]
            return s
        for raw in plan["windows"]:
            m = maps[raw["win_id"]]
            card = json.loads(cli("card", "--run", run, "--win", raw["win_id"]).stdout)
            w = workplan.bind(raw, m)
            self.assertEqual(card["anchors"], w["anchors"])
            if lead[raw["win_id"]] > gates.SHOT_ANCHOR_MS and raw["anchors"]:  # 沿用旧的计划时间必须被退回
                self.rejected(gates.check(plan, raw["win_id"], answer(w, raw["anchors"]), m), "ANCHOR_CLOCK")
            with gates.Ledger(run) as g:
                r = send(g, answer(w, card["anchors"]), m)
                a = g.audit()
            self.assertEqual(r["status"], "done", r["issues"])
        self.assertTrue(a["complete"], a)
        got = [json.loads(x) for x in (run / "tracks/shot.jsonl").read_text().splitlines()]
        for c in cuts:
            self.assertLessEqual(min(abs(r["start_ms"] - c) for r in got), 1, (c, got))

    def test_detector_frames_use_source_clock(self):
        """帧号要按时间表换算：片源画面从 24 ms 开始时，帧号除以帧率会少 24 ms。"""
        from core.cli import _by_frame
        tl = dict(video=dict(frames=100, jumps=[], is_vfr=False, start_ms=24.0, end_ms=24 + 100 * 1001 / 24, nominal_step_ms=1001 / 24))
        self.assertEqual(_by_frame([dict(frame=34, ms=1418), dict(ms=7)], tl, None), [dict(frame=34, ms=1442), dict(ms=7)])
        with self.assertRaises(HarnessError):
            _by_frame([dict(frame=100)], tl, None)


class F09_Offline(Base):
    """故障 9：offline_only 打开时尝试调用外部后端。"""

    def test_every_external_channel_blocked(self):
        for ch in ("gemini-antigravity", "openai-responses", "flash-audio", "some-unknown-api"):
            with self.assertRaises(OfflineBlocked):
                workplan.require_channel(ch, True)
            with self.assertRaises(OfflineBlocked):
                make_plan(ch, offline_only=True)

    def test_card_and_request_blocked(self):
        w = make_plan("gemini-antigravity", 300_000)["windows"][0]
        with self.assertRaises(OfflineBlocked):
            workplan.call_card(w, offline_only=True)
        with self.assertRaises(OfflineBlocked):
            workplan.check_request("openai-responses", 1_000, offline_only=True)

    def child(self, code, **env):
        import os
        return subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, env=dict(os.environ, **env))

    def test_environment_switch(self):
        r = self.child("from core import workplan as w; w.require_channel('openai-responses')", HARNESS_OFFLINE_ONLY="1")
        self.assertIn("OFFLINE_BLOCKED", r.stderr)
        self.assertEqual(self.child("from core import workplan as w; w.require_channel('openai-responses')", HARNESS_OFFLINE_ONLY="").returncode, 0)

    def test_process_level_block(self):
        """即使绕过渠道入口直接联网，也会在解释器层被拦下；本机 ffmpeg 不受影响。"""
        pre = "from core import workplan as w; w.require_channel('local', True); import socket, subprocess, urllib.request, os\n"
        for bad in ("urllib.request.urlopen('https://example.invalid')", "socket.create_connection(('127.0.0.1', 9))", "subprocess.run(['curl', '-V'])",
                    "subprocess.run(['ffmpeg', '-i', 'https://example.invalid/a.mp4'])", "os.system('true')"):
            self.assertIn("OFFLINE_BLOCKED", self.child(pre + bad).stderr, bad)
        r = self.child(pre + "subprocess.run(['ffmpeg', '-version'], check=True, capture_output=True); print('ok')")
        self.assertEqual(r.stdout.strip(), "ok", r.stderr)


class F10_CrashRecovery(Base):
    """故障 10：写入中途被杀，重跑后零重复、零缺口，且与一次跑完逐字节相同。"""

    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix="oaa-harness-")
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.plan = make_plan(duration_ms=700_000)
        with gates.Ledger(self.d / "control", self.plan):
            pass
        r = spawn(self.d / "control")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.writes = int(r.stdout)
        self.want = snapshot(self.d / "control")

    def fresh(self, name):
        with gates.Ledger(self.d / name, self.plan):
            return self.d / name

    def finish(self, run):
        r = spawn(run)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(snapshot(run), self.want)
        self.assertEqual(list(run.rglob("*.tmp")), [])
        with gates.Ledger(run) as g:
            a = g.audit()
        self.assertEqual((a["complete"], a["duplicate_ids"], a["gaps_ms"], a["pending"]), (True, 0, [], []))

    def test_three_interruptions_in_one_run(self):
        run = self.fresh("three")
        for at, mode in ((8, "half"), (8, "after"), (11, "half")):
            self.assertEqual(spawn(run, at, mode).returncode, -9)
        self.finish(run)

    def test_kill_at_every_write(self):
        self.assertGreater(self.writes, 20)
        for at in range(1, self.writes + 1):
            for mode in ("half", "after"):
                with self.subTest(at=at, mode=mode):
                    run = self.fresh(f"k{at}{mode}")
                    self.assertEqual(spawn(run, at, mode).returncode, -9)
                    self.finish(run)

    def test_merged_events_match_truth(self):
        """重叠区去重后，条数与真值一致：不多、不少、镜头首尾相接。"""
        want = truth(700_000)
        for jitter in (0, 40):
            with self.subTest(jitter=jitter):
                parts = self.d / f"j{jitter}"
                with gates.Ledger(parts, self.plan) as g:
                    for i, w in enumerate(self.plan["windows"]):
                        self.assertEqual(send(g, good(self.plan, w, jitter=jitter * (i % 2)))["status"], "done")
                for t in ("shot", "speech"):
                    got = [json.loads(x) for x in (parts / f"tracks/{t}.jsonl").read_text().splitlines()]
                    ref = [e for e in want if e["track"] == t]
                    self.assertEqual(len(got), len(ref))
                    self.assertTrue(all(abs(a["start_ms"] - b["start_ms"]) <= jitter and abs(a["end_ms"] - b["end_ms"]) <= jitter for a, b in zip(got, ref)))

    def test_event_seen_by_one_window_is_kept_and_flagged(self):
        seam = self.plan["windows"][1]["assign_start_ms"]
        extra = dict(track="speech", start_ms=seam + 100, end_ms=seam + 700, text="only the first window heard this", **SPEECH)
        with gates.Ledger(self.d / "one", self.plan) as g:
            for i, w in enumerate(self.plan["windows"]):
                send(g, good(self.plan, w, events=truth(700_000) + ([extra] if i == 0 else [])))
        hit = [r for r in map(json.loads, (self.d / "one/tracks/speech.jsonl").read_text().splitlines()) if r["text"] == extra["text"]]
        self.assertEqual([r.get("overlap_unconfirmed") for r in hit], [True])

    def test_long_event_across_three_windows(self):
        ev = [dict(track="shot", start_ms=a, end_ms=b, observation=x, **MODEL) for a, b, x in ((0, 200_000, "开场"), (200_000, 640_000, "长镜头"), (640_000, 700_000, "结尾"))]
        with gates.Ledger(self.d / "long", self.plan) as g:
            for w in self.plan["windows"]:
                s = good(self.plan, w, events=ev)
                self.assertEqual(send(g, s)["status"], "done")
        got = [json.loads(x) for x in (self.d / "long/tracks/shot.jsonl").read_text().splitlines()]
        self.assertEqual([(r["start_ms"], r["end_ms"]) for r in got], [(0, 200_000), (200_000, 640_000), (640_000, 700_000)])

    def test_guards(self):
        run = self.d / "control"
        with gates.Ledger(run) as g:
            with self.assertRaises(LedgerError):  # 同一目录只许一个写入者
                gates.Ledger(run).__enter__()
            s = good(self.plan, self.plan["windows"][0])
            self.assertTrue(send(g, s)["replayed"])  # 原样重交不产生新记录
            s["events"].pop()
            with self.assertRaises(LedgerError):
                send(g, s)
        with self.assertRaises(PlanError):  # 冻结计划不许换
            gates.Ledger(run, make_plan(duration_ms=600_000))
        p = run / "parts/w0002.jsonl"
        p.write_text(p.read_text()[:-20])  # 完成后文件损坏 → 自动退回待办
        with gates.Ledger(run) as g:
            self.assertEqual([(x["win_id"], x["status"]) for x in g.pending()], [("w0002", "todo"), ("w0003", "stale")])  # 后面那窗是据它写的，等它补好再看


class F11_ShotContinuity(Base):
    """故障 11：镜头断开、重叠，或在窗口接缝处被合并弄乱。"""

    def setUp(self):
        self.p = make_plan(duration_ms=400_000)
        self.a, self.b = self.p["windows"]
        self.seam = self.b["assign_start_ms"]

    def sub(self, w, cuts, names=None):
        """cuts 是原片时间的切点，镜头铺满整窗。"""
        org, dur = w["media_start_ms"], w["local_dur_ms"]
        e = [0, *[c - org for c in cuts if 0 < c - org < dur], dur]
        s = good(self.p, w, events=[])
        s["events"] = [dict(track="shot", start_ms=a, end_ms=b, observation=f"{w['win_id']}-{i}", **MODEL) for i, (a, b) in enumerate(zip(e, e[1:]))]
        return s

    def merged(self, first, second):
        with tempfile.TemporaryDirectory(prefix="oaa-harness-") as d:
            with gates.Ledger(d, self.p) as g:
                for w, cuts in ((self.a, first), (self.b, second)):
                    r = send(g, self.sub(w, cuts))
                    self.assertEqual(r["status"], "done", r["issues"])
                audit = g.audit()
            rows, log = ([json.loads(x) for x in (Path(d) / f).read_text().splitlines()] for f in ("tracks/shot.jsonl", "merge_log.jsonl"))
        self.assertEqual((audit["shot_breaks"], audit["complete"]), ([], True))
        return rows, log

    def test_gate(self):
        ok = self.sub(self.a, [50_000, 90_000])
        self.assertEqual(gates.check(self.p, "w0001", ok)["status"], "done")
        for i, patch, code in ((1, dict(start_ms=50_400), "SHOT_GAP"), (1, dict(start_ms=49_000), "SHOT_OVERLAP"), (0, dict(start_ms=900), "SHOT_GAP"),
                               (2, dict(end_ms=self.a["local_dur_ms"] - 900), "SHOT_GAP")):
            s = clone(ok)
            s["events"][i].update(patch)
            self.rejected(gates.check(self.p, "w0001", s), code)
        s = clone(ok)
        s["events"][1]["start_ms"] += 40  # 不到 1 帧的取整误差放行
        self.assertEqual(gates.check(self.p, "w0001", s)["status"], "done")
        self.rejected(gates.check(self.p, "w0001", dict(ok, events=[])), "SHOT_MISSING")

    def test_lumped_head_does_not_swallow_neighbours(self):
        """第二波 A 组 w0013/w0014 的真实形态：后一窗把开头几个镜头写成一条，合并后盖住了前一窗的两个镜头。"""
        near = [self.seam - 900, self.seam - 400]
        rows, _ = self.merged([100_000, *near], [self.seam + 30_000])
        self.assertEqual([r["start_ms"] for r in rows], [0, 100_000, *near, self.seam + 30_000])
        self.assertEqual(rows[3]["observation"], "w0001-3\nw0002-0")  # 笼统的那份不能盖掉细的，细的在前；接缝后那 30 秒只有后一窗看到，也要留

    def test_cut_on_the_seam(self):
        for first, second in (([self.seam], [self.seam]), ([self.seam - 30], [self.seam + 20]), ([self.seam], []), ([], [self.seam])):
            with self.subTest(first=first, second=second):
                rows, _ = self.merged(first, second)
                self.assertEqual(len(rows), 2)
                self.assertAlmostEqual(rows[1]["start_ms"], self.seam, delta=30)

    def test_disputed_cut_is_logged(self):
        rows, log = self.merged([self.seam + 500], [])  # 接缝之后归后一窗
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["overlap_unconfirmed"])
        self.assertEqual([x["start_ms"] for x in log if x.get("reason") == "disputed_cut"], [self.seam + 500])
        rows, log = self.merged([], [self.seam - 500])  # 接缝之前归前一窗
        self.assertEqual(len(rows), 1)
        self.assertEqual([x["start_ms"] for x in log if x.get("reason") == "disputed_cut"], [self.seam - 500])

    def test_sealed_run_is_read_only(self):
        """旧规则冻结的运行目录只许读，连收工检查也不能改写四轨。"""
        old = {k: v for k, v in self.p.items() if k not in ("rules", "plan_sha256")}
        old["plan_sha256"] = gates.sha(gates.canonical(old))
        with tempfile.TemporaryDirectory(prefix="oaa-harness-") as d:
            with gates.Ledger(d, dict(old)) as g:
                self.assertTrue(g.legacy)
                with self.assertRaises(LedgerError) as e:
                    send(g, good(old, self.a))
            self.assertEqual(e.exception.code, "LEGACY_PLAN")
            self.assertEqual({p.name for p in Path(d).iterdir()}, {"workplan.json", ".lock"})


class PlanRules(Base):
    """窗口规划本身：无缝、对齐切镜、不可篡改。"""

    def test_snap_and_seam(self):
        p = make_plan(duration_ms=700_000, cuts=[233_000, 470_500], anchors=[dict(anchor_id="x", ms=234_000)])
        w = p["windows"]
        self.assertEqual((w[0]["assign_end_ms"], w[0]["boundary"], w[1]["assign_start_ms"]), (233_000, "cut", 233_000))
        self.assertEqual([len(x["anchors"]) for x in w[:2]], [0, 1])
        self.assertEqual(w[1]["anchors"][0]["local_ms"], 234_000 - w[1]["media_start_ms"])

    def test_gemini_size_and_keyframes(self):
        p = make_plan("gemini-antigravity", 900_000)
        for w in p["windows"]:
            self.assertLessEqual(w["est_bytes"], 17_301_504)
            self.assertEqual(w["media_start_ms"] % 2_000, 0)
        tight = make_plan("gemini-antigravity", 900_000, window_ms=400_000)
        self.assertTrue(all(w["est_bytes"] <= 17_301_504 for w in tight["windows"]))

    def test_tamper(self):
        p = make_plan()
        p["windows"][0]["assign_end_ms"] -= 1
        with self.assertRaises(PlanError):
            workplan.validate(p)


if __name__ == "__main__":
    unittest.main()

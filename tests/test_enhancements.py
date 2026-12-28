"""取帧拼图、长截图选帧与配乐锚点的测试。素材现场合成，不联网；分离步骤用假环境验证失败路径，另有一项真分离测试（缺环境则跳过）。"""
import io
import json
import math
import random
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tests.helpers import ROOT, ff, fake_source
from core import cli, contact_sheet as cs, cut_anchors, music_anchors as ma, timeline, workplan
from core.common import HarnessError, load_json, read_jsonl

STEP = 40


def codes(r):
    return [w["code"] for w in r["warnings"]]


def grid(n, start=0.0, step=STEP):
    return [start + i * step for i in range(n)]


def read_png(path):
    raw = Path(path).read_bytes()
    w, h = struct.unpack(">II", raw[16:24])
    i, data = 8, b""
    while i < len(raw):
        n, kind = struct.unpack(">I4s", raw[i:i + 8])
        assert zlib.crc32(raw[i + 4:i + 8 + n]) == struct.unpack(">I", raw[i + 8 + n:i + 12 + n])[0]
        data += raw[i + 8:i + 8 + n] if kind == b"IDAT" else b""
        i += 12 + n
    px = zlib.decompress(data)
    return w, h, b"".join(px[y * (w * 3 + 1) + 1:(y + 1) * (w * 3 + 1)] for y in range(h))


class SheetBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """每帧亮度由帧序号决定：看画面就能反推是第几帧。"""
        cls.tmp = tempfile.TemporaryDirectory()
        d = cls.d = Path(cls.tmp.name)
        cls.src = d / "count.mkv"
        ff("-f", "lavfi", "-i", "color=c=black:s=64x36:r=25:d=12", "-vf", "geq=lum='16+mod(N,20)*10':cb=128:cr=128",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "8", "-g", "50", "-pix_fmt", "yuv420p", cls.src)
        cls.tl = timeline.register_source(cls.src, "T")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def number(self, rgb):
        """由平均亮度反推帧序号除以 20 的余数。"""
        return round((sum(rgb) / len(rgb) * 219 / 255) / 10) % 20


class FrameTimes(unittest.TestCase):
    def tl(self, times, jumps=(), vfr=False, step=STEP):
        return dict(video=dict(frames=len(times), jumps=list(jumps), start_ms=times[0], end_ms=times[-1] + step, nominal_step_ms=step, is_vfr=vfr))

    def test_long_film_does_not_drift(self):
        """29.97 帧、近一小时：登记的步长只有三位小数，直接累加会在片尾偏出二十多毫秒。"""
        t = grid(100_000, step=1001 / 30)
        got, w = cs.frame_times(self.tl([round(x, 3) for x in t], step=33.367))
        self.assertLess(max(abs(a - b) for a, b in zip(got, t)), 0.01)
        self.assertEqual(w, [])

    def test_jumps_are_rebuilt(self):
        t = grid(100, 120) + grid(50, 120 + 99 * STEP + 200)
        got, _ = cs.frame_times(self.tl(t, [dict(at_ms=t[99], step_ms=200, extra_ms=160)]))
        self.assertEqual([round(x, 3) for x in got], t)

    def test_unusable_table_is_not_guessed(self):
        for bad in (self.tl(grid(50), vfr=True), dict(video=dict(self.tl(grid(50))["video"], frames=47))):
            with self.assertRaises(HarnessError) as e:
                cs.frame_times(bad)
            self.assertEqual(e.exception.code, "TIMES_UNAVAILABLE")


class Grab(SheetBase):
    def test_exact_frames(self):
        ask = [0, 40, 1998, 2000, 5040, 11960]
        g = cs.grab(self.src, self.tl, ask, width=64)
        self.assertEqual([f["ms"] for f in g["frames"]], [0, 40, 1960, 2000, 5040, 11960])
        self.assertEqual([self.number(f["rgb"]) for f in g["frames"]], [int(f["ms"] / 40) % 20 for f in g["frames"]])
        self.assertEqual((g["requested"], g["expected"], g["obtained"], g["warnings"]), (6, 6, 6, []))

    def test_container_start_offset(self):
        """容器不从 0 开始时，-ss 是相对起点算的，容易整体错位。"""
        p = self.d / "late.mkv"
        ff("-i", self.src, "-c", "copy", "-output_ts_offset", "3.2", p)
        tl = timeline.register_source(p, "L")
        self.assertEqual(tl["container_start_ms"], 3200)
        g = cs.grab(p, tl, [3200, 5240, 9200], width=64)
        self.assertEqual([(f["ms"], self.number(f["rgb"])) for f in g["frames"]], [(3200, 0), (5240, 51 % 20), (9200, 150 % 20)])

    def test_warnings(self):
        g = cs.grab(self.src, self.tl, [-500, 1000, 1010, 99_000], width=64)
        self.assertEqual((g["requested"], g["expected"], g["obtained"]), (4, 1, 1))
        self.assertEqual(set(codes(g)), {"OUT_OF_RANGE", "SAME_FRAME"})
        self.assertEqual(g["frames"][0]["requested_ms"], [1000, 1010])

    def test_missing_frame_is_reported(self):
        """时间表声称有、实际解不出来的帧必须报缺，不能悄悄少一格。"""
        g = cs.grab(self.src, self.tl, [1000, 1020, 2000], width=64, times=sorted(grid(300) + [1020]))
        self.assertEqual((g["expected"], g["obtained"], g["missing_ms"]), (3, 2, [1020]))
        self.assertIn("FRAME_COUNT", codes(g))

    def test_crop_and_guards(self):
        g = cs.grab(self.src, self.tl, [1000], width=32, crop=(0, 0.5, 0.5, 0.5))
        self.assertEqual(g["size"], (32, 18))
        for kw, code in ((dict(crop=(0.5, 0, 0.6, 1)), "BAD_GEOMETRY"), (dict(width=4), "BAD_GEOMETRY")):
            with self.assertRaises(HarnessError) as e:
                cs.grab(self.src, self.tl, [0], **kw)
            self.assertEqual(e.exception.code, code)
        with self.assertRaises(HarnessError) as e:
            cs.grab(self.src, dict(self.tl, size_bytes=1), [0])
        self.assertEqual(e.exception.code, "SOURCE_MISMATCH")

    def test_limit_sits_on_input_side(self):
        """-to 若写在 -i 之后，会一路解码到片尾。"""
        with mock.patch.object(cs, "ffmpeg", wraps=cs.ffmpeg) as f:
            cs.grab(self.src, self.tl, [1000], width=64)
        args = [str(x) for x in f.call_args.args]
        self.assertLess(max(args.index("-ss"), args.index("-to")), args.index("-i"))


class Sheets(SheetBase):
    def setUp(self):
        self.out = Path(tempfile.mkdtemp(dir=self.d))
        self.map = dict(local_duration_ms=6000, pieces=dict(video=[dict(local_start_ms=0, offset_ms=2000.0), dict(local_start_ms=3000, offset_ms=2160.0)], audio=[]))

    def test_png_pixels_and_index(self):
        r = cs.make_sheet(self.src, self.tl, [0, 40, 80, 2000], self.out, "a", cols=3, width=64)
        w, h, px = read_png(self.out / "a.png")
        self.assertEqual(([w, h], r["sheets"][0]["cells"]), (r["sheets"][0]["size"], 4))
        self.assertEqual((w, h), (64 * 3 + 6, (36 + cs.LINE_H) * 2 + 3))
        rows = read_jsonl(self.out / "index.jsonl")
        self.assertEqual([(x["cell"], x["row"], x["col"], x["source_ms"]) for x in rows], [(1, 1, 1, 0), (2, 1, 2, 40), (3, 1, 3, 80), (4, 2, 1, 2000)])
        for x in rows:  # 拼图里每格中心的亮度与登记的时间一致
            X, Y = (x["col"] - 1) * 67 + 32, (x["row"] - 1) * (36 + cs.LINE_H + 3) + cs.LINE_H + 18
            self.assertEqual(self.number(px[(Y * w + X) * 3:(Y * w + X) * 3 + 3]), x["source_ms"] // 40 % 20)
        self.assertIn(cs.INK, px[:w * 3 * cs.LINE_H])

    def test_local_clock_maps_through_pieces(self):
        r = cs.make_sheet(self.src, self.tl, [0, 1000, 4000], self.out, "b", self.map, clock="local", label="both", width=160, win_id="w0001")
        self.assertEqual(r["frames_ms"], [2000, 3000, 6160])
        self.assertEqual([x["local_ms"] for x in read_jsonl(self.out / "index.jsonl")], [0, 1000, 4000])
        with self.assertRaises(HarnessError):
            cs.make_sheet(self.src, self.tl, [7000], self.out, "b", self.map, clock="local")
        with self.assertRaises(HarnessError) as e:
            cs.make_sheet(self.src, self.tl, [0], self.out, "b", label="local")
        self.assertEqual(e.exception.code, "NO_SLICE_MAP")

    def test_to_local_inverse(self):
        for ms in (0, 1000, 2999, 3000, 5999):
            self.assertEqual(cs.to_local(self.map, timeline.to_global(self.map, ms)), ms)
        self.assertIsNone(cs.to_local(self.map, 5100))  # 落在被压掉的断口里
        self.assertIsNone(cs.to_local(self.map, 1000))
        r = cs.make_sheet(self.src, self.tl, [1000, 2000], self.out, "c", self.map, label="both")
        self.assertIn("OUTSIDE_SLICE", codes(r))

    def test_paging_and_rerun_replaces_rows(self):
        cs.make_sheet(self.src, self.tl, grid(5), self.out, "keep", width=64)
        r = cs.make_sheet(self.src, self.tl, grid(25), self.out, "p", width=64, max_cells=10)
        self.assertEqual([s["cells"] for s in r["sheets"]], [10, 10, 5])
        cs.make_sheet(self.src, self.tl, grid(25), self.out, "p", width=64, max_cells=10)
        rows = read_jsonl(self.out / "index.jsonl")
        self.assertEqual((len(rows), sum(x["name"] == "keep" for x in rows)), (30, 5))
        self.assertEqual([x["cell"] for x in rows if x["name"] == "p"], list(range(1, 26)))

    def test_nothing_obtained_and_bad_name(self):
        for args, code in ((([99_000], "x"), "NO_FRAMES"), (([0], "../x"), "BAD_NAME"), (([], "x"), "NO_TIMES")):
            with self.assertRaises(HarnessError) as e:
                cs.make_sheet(self.src, self.tl, args[0], self.out, args[1])
            self.assertEqual(e.exception.code, code)

    def test_spread(self):
        t = cs.spread(0, 300, 0.1)
        self.assertEqual((len(t), t[-1] < 300), (3000, True))
        self.assertEqual(cs.spread(1000, 2000, 500), [1000, 1500])

    def test_cli_sheet_and_longshot(self):
        tl, sp, sh = self.out / "tl.json", self.out / "sp.jsonl", self.out / "sh.json"
        tl.write_text(json.dumps(self.tl))
        sp.write_text(json.dumps(dict(id="L1", start_ms=1000, end_ms=3000, speaker_id="A")) + "\n" + json.dumps(dict(id="L2", start_ms=5000, end_ms=5080, speaker_id="A")) + "\n")
        sh.write_text(json.dumps([dict(id="S1", start_ms=0, end_ms=2000, on_screen=["B"]), dict(id="S2", start_ms=2000, end_ms=5040, on_screen=["A"]), dict(id="S3", start_ms=5040, end_ms=12000)]))
        base = ["--source", str(self.src), "--timeline", str(tl), "--out", str(self.out)]
        with redirect_stdout(io.StringIO()) as o:
            self.assertEqual(cli.main(["sheet", *base, "--name", "r", "--range", "0", "1000", "200"]), 0)
            self.assertEqual(json.loads(o.getvalue())["obtained"], 5)
            self.assertEqual(cli.main(["longshot", *base, "--name", "ls", "--speeches", str(sp), "--shots", str(sh), "--per", "3"]), 0)
        r = load_json(self.out / "ls.json")
        self.assertEqual([(x["status"], x.get("picture_role")) for x in r["rows"]], [("ok", "on_screen"), ("none", None)])
        self.assertEqual(r["sheet"]["obtained"], 3)


class SafeFrames(unittest.TestCase):
    T = grid(500)

    def one(self, speech, shots, **k):
        return cs.choose_frames([dict(id="L", speaker_id="A", **speech)], shots, self.T, **k)[0]

    def test_two_frames_away_from_both_cuts(self):
        """镜头 1000–2000：可用帧应为 1080…1880，两端各让开两帧。"""
        r = self.one(dict(start_ms=0, end_ms=9000), [dict(id="S", start_ms=1000, end_ms=2000)], per=100)
        self.assertEqual((r["window_ms"], len(r["candidates_ms"])), ([1080, 1880], 21))
        self.assertGreaterEqual(min(r["frames_from_cut"]), 2)
        self.assertEqual(self.one(dict(start_ms=1000, end_ms=2000), [dict(id="S", start_ms=1000, end_ms=1160)])["status"], "none")  # 只有 4 帧
        self.assertEqual(self.one(dict(start_ms=1000, end_ms=2000), [dict(id="S", start_ms=1000, end_ms=1200)])["frame_ms"], 1080)  # 5 帧只剩正中一帧

    def test_speech_edges_are_half_open(self):
        r = self.one(dict(start_ms=1201, end_ms=1400), [dict(id="S", start_ms=0, end_ms=9000)], per=99)
        self.assertEqual(r["window_ms"], [1240, 1360])

    def test_every_pick_is_safe(self):
        rnd = random.Random(1)
        for _ in range(200):
            cut = sorted(rnd.sample(range(1, 499), 12))
            shots = [dict(id=str(i), start_ms=a * STEP, end_ms=b * STEP) for i, (a, b) in enumerate(zip([0, *cut], [*cut, 500]))]
            a = rnd.randrange(19_000)
            r = self.one(dict(start_ms=a, end_ms=a + rnd.randrange(100, 900)), shots, per=4)
            for t in r.get("candidates_ms", []):
                s = shots[int(r["shot_id"])]
                self.assertTrue(s["start_ms"] + 80 <= t <= s["end_ms"] - 120 and a <= t < a + 900, (t, s))

    def test_prefers_speaker_and_marks_mismatch(self):
        shots = [dict(id="long", start_ms=0, end_ms=4000, on_screen=["B"]), dict(id="short", start_ms=4000, end_ms=4600, on_screen=["A", "B"])]
        r = self.one(dict(start_ms=0, end_ms=4600), shots)
        self.assertEqual((r["shot_id"], r["picture_role"], codes(r)), ("short", "on_screen", []))
        for who, role, code in ((["B"], "off_screen_reaction", "SPEAKER_NOT_IN_PICTURE"), ([], "off_screen", "SPEAKER_NOT_IN_PICTURE"), (None, "unknown", "ROLE_UNKNOWN")):
            r = self.one(dict(start_ms=0, end_ms=4000), [dict(shots[0], on_screen=who)])
            self.assertEqual((r["picture_role"], codes(r)), (role, [code]))
        self.assertEqual(cs.picture_role("unknown", ["B"]), "unknown")

    def test_avoids_overlapping_speech(self):
        shot = [dict(id="S", start_ms=0, end_ms=8000, on_screen=["A"])]
        sp = [dict(id="1", speaker_id="A", start_ms=1000, end_ms=3000), dict(id="2", speaker_id="B", start_ms=1500, end_ms=3500)]
        r = cs.choose_frames(sp, shot, self.T, per=5)
        self.assertTrue(all(t < 1500 for t in r[0]["candidates_ms"]))
        r = cs.choose_frames([dict(sp[0], start_ms=1600)] + sp[1:], shot, self.T)
        self.assertIn("OVERLAP_SPEECH", codes(r[0]))

    def test_overlapping_shots_rejected(self):
        with self.assertRaises(HarnessError) as e:
            self.one(dict(start_ms=0, end_ms=100), [dict(id="a", start_ms=0, end_ms=2000), dict(id="b", start_ms=1000, end_ms=3000)])
        self.assertEqual(e.exception.code, "SHOT_OVERLAP")


def curve(*parts, seed=3):
    """拼一条能量曲线：[(格数, 分贝)]，带 ±3 dB 起伏。"""
    r = random.Random(seed)
    return [db + r.uniform(-3, 3) if db > -80 else db for n, db in parts for _ in range(n)]


def env(music, vocals=None, origin=0):
    return dict(music=music, vocals=vocals or [-90.0] * len(music), origin_ms=origin, range=[origin, origin + len(music) * 10], model="m", weights=[], seed=0,
                device=["cpu"], seconds={}, temp_peak_bytes=0, warnings=[])


def source(gaps=()):
    return dict(fake_source(60_000), audio=dict(gaps=list(gaps)))


class MusicDetect(unittest.TestCase):
    def test_hard_edges_and_quiet(self):
        r = ma.build(env(curve((200, -90), (300, -30), (200, -90)), origin=5000), source())
        self.assertEqual([(a["direction"], a["shape"]) for a in r["anchors"]], [("in", "hard"), ("out", "hard")])
        for a, want in zip(r["anchors"], (7000, 10_000)):
            self.assertLessEqual(abs(a["ms"] - want), 20)
            self.assertEqual((a["evidence"], isinstance(a["warnings"], list)), ("separated", True))
        self.assertEqual([(q["start_ms"], q["end_ms"]) for q in r["quiet"]], [(5000, 7000), (10_000, 12_000)])
        self.assertIn("SEPARATED_EVIDENCE", codes(r))

    def test_stop_under_speech(self):
        """说话一直没断，伴奏停下后只剩比人声低 45 dB 的残留。"""
        r = ma.build(env(curve((300, -42), (300, -63)), curve((600, -18))), source())
        self.assertEqual([(a["direction"], a["speech_active"]) for a in r["anchors"]], [("out", True)])
        self.assertLessEqual(abs(r["anchors"][0]["ms"] - 3000), 20)
        self.assertIn("SPEECH_ACTIVE", codes(r["anchors"][0]))

    def test_leakage_and_short_dips_do_not_trigger(self):
        voice = curve((100, -90), (300, -15), (100, -90))
        leak = [v - 42 for v in voice]
        self.assertEqual(ma.detect(leak, voice)["changes"], [])
        self.assertEqual(ma.detect(curve((200, -30), (12, -90), (200, -30)), [-90.0] * 412)["changes"], [])  # 120 毫秒的停顿
        self.assertEqual(ma.detect(curve((300, -45), (300, -50)), [-90.0] * 600)["changes"], [])
        self.assertIn("NO_CHANGE", codes(ma.build(env([-90.0] * 300), source())))
        self.assertEqual(ma.detect([], []), dict(changes=[], quiet=[]))

    def test_linear_fades(self):
        for ms in (400, 700, 1500):
            n = ms // 10
            down = [-28 + 20 * math.log10(max(1e-4, 1 - i / n)) for i in range(n)]
            x = curve((300, -90)) + down[::-1] + curve((300, -28)) + down + curve((300, -90))
            c = ma.detect(x, [-90.0] * len(x))["changes"]
            self.assertEqual([(q["direction"], q["shape"]) for q in c], [("in", "gradual"), ("out", "gradual")], ms)
            self.assertLessEqual(abs(c[0]["frame"] - 300), 10, ms)
            self.assertLessEqual(abs(c[1]["frame"] - (600 + n)), 15, ms)

    def test_order_is_kept_when_changes_are_dense(self):
        """淡出起点往前推时不能越过前一个变化点。"""
        rnd = random.Random(8)
        for _ in range(300):
            x = curve(*[(rnd.randrange(8, 90), rnd.choice((-90, -55, -45, -30, -20))) for _ in range(14)], seed=rnd.random())
            c = ma.detect(x, [-90.0] * len(x))["changes"]
            f = [q["frame"] for q in c]
            self.assertEqual(f, sorted(f))
            self.assertTrue(all(0 <= q["frame"] <= q["end_frame"] <= len(x) for q in c))
            self.assertTrue(all(p["end_frame"] <= q["frame"] for p, q in zip(c, c[1:])))

    def test_gap_flag_and_level_change(self):
        r = ma.build(env(curve((300, -25), (300, -45))), source([dict(at_ms=2990, gap_ms=120.0, resume_ms=3110)]))
        self.assertEqual(set(codes(r["anchors"][0])), {"NEAR_SOURCE_GAP", "NOT_SILENT"})

    def test_anchors_feed_the_plan(self):
        r = ma.build(env(curve((200, -90), (300, -30), (200, -90)), origin=5000), source())
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "a.json").write_text(json.dumps(r))
            (d / "t.json").write_text(json.dumps(source()))
            args = ["plan", "--source", "-", "--timeline", str(d / "t.json"), "--channel", "openai-responses", "--run", str(d / "run"), "--anchors", str(d / "a.json")]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(args), 0)
            got = [x for w in workplan.load(d / "run/workplan.json")["windows"] for x in w["anchors"]]
            self.assertEqual([(x["anchor_id"], x["kind"]) for x in got], [("m0001", "music_in"), ("m0002", "music_out")])
            (d / "a.json").write_text(json.dumps(dict(r, source_sha256="x")))
            with mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(cli.main(args[:-3] + [str(d / "run2")] + args[-2:]), 1)


class Separation(unittest.TestCase):
    def test_missing_environment_and_weights(self):
        with tempfile.TemporaryDirectory() as d:
            py = Path(d) / "bin/python"
            with self.assertRaises(HarnessError) as e:
                ma.weights(py)
            self.assertEqual(e.exception.code, "DEMUCS_MISSING")
            py.parent.mkdir()
            py.touch()
            y = Path(d) / "lib/python3.11/site-packages/demucs/remote/htdemucs.yaml"
            y.parent.mkdir(parents=True)
            y.write_text("models: ['abc123']\n")
            with mock.patch.dict("os.environ", TORCH_HOME=str(Path(d) / "hub")), self.assertRaises(HarnessError) as e:
                ma.weights(py)
            self.assertEqual(e.exception.code, "WEIGHTS_MISSING")

    def test_chunks_join_without_shift(self):
        """分段分离后拼回的曲线，每一格都要落在原来的时刻。用“伴奏 = 原声”的假分离器检验拼接。"""
        def fake(wav, out, python=None, device=None):
            return dict(stems=dict(vocals=wav, music=wav), device="fake", seconds=0, warnings=[])
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "beep.mkv"
            ff("-f", "lavfi", "-i", "sine=f=500:r=48000:d=20", "-af", "volume='if(between(t,4,7)+between(t,12.5,15),1,0)':eval=frame", "-c:a", "pcm_s16le", src)
            tl = timeline.register_source(src, "B")
            with mock.patch.multiple(ma, separate=fake, weights=lambda *a, **k: [Path("w")], CHUNK_MS=6000, PAD_MS=1000):
                r = ma.separated_envelopes(src, tl, d)
                part = ma.separated_envelopes(src, tl, d, start_ms=3000, end_ms=14_000)
                again = ma.separated_envelopes(src, tl, d)
            self.assertEqual((len(r["music"]), len(part["music"]), again["cached"]), (2000, 1100, True))
            for e in (r, part):
                on = [e["origin_ms"] + i * 10 for i, v in enumerate(e["music"]) if v > -40]
                self.assertLessEqual(abs(on[0] - 4000), 30)
                self.assertTrue(all(3970 <= t <= 7030 or 12_470 <= t <= 15_030 for t in on))

    def test_real_separation_is_repeatable(self):
        try:
            ma.weights()
        except HarnessError as e:
            self.skipTest(e.detail)
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            ff("-f", "lavfi", "-i", "sine=f=220:r=44100:d=6", "-ac", 2, "-af", "volume='lt(t,3)*0.3':eval=frame", d / "x.wav")
            runs = [ma.separate(d / "x.wav", d / str(i), device="cpu")["stems"]["music"].read_bytes() for i in range(2)]
            self.assertEqual(runs[0], runs[1])


class CutAnchors(unittest.TestCase):
    def test_tiers(self):
        ms = lambda *t: [dict(ms=x) for x in t]
        strong, weak = cut_anchors.combine(dict(scdet=[dict(ms=1_000, score=30.0), dict(ms=9_000, score=12.0)], adaptive=ms(1_042, 5_000), histogram=ms(960, 5_040, 7_000)))
        self.assertEqual([(a["anchor_id"], a["ms"], a["detectors"]) for a in strong],
                         [("c0001", 1_000, ["scdet", "adaptive", "histogram"]), ("c0002", 5_000, ["adaptive", "histogram"]), ("c0003", 9_000, ["scdet"])])
        self.assertEqual([(a["ms"], "anchor_id" in a) for a in weak], [(7_000, False)])

    def test_missing_environment(self):
        with self.assertRaises(HarnessError) as e:
            cut_anchors.scan_scenes("x.mp4", "/nonexistent/python")
        self.assertEqual(e.exception.code, "SCENEDETECT_MISSING")

    @unittest.skipUnless(cut_anchors.SCENE_PY.exists(), "没有 PySceneDetect 环境")
    def test_real_cuts_land_on_the_frame(self):
        """画面晚 200 ms 开始：帧号必须按时间表换算，三个检测器才会落在同一刀上。并确认弱提示不进强制清单。"""
        with tempfile.TemporaryDirectory(prefix="oaa-harness-") as d:
            d = Path(d)
            ff("-f", "lavfi", "-i", "testsrc=s=320x240:r=25:d=3", "-f", "lavfi", "-i", "mandelbrot=s=320x240:r=25", "-f", "lavfi", "-i", "smptebars=s=320x240:r=25:d=3",
               "-f", "lavfi", "-i", "anoisesrc=r=48000:d=9.2", "-filter_complex", "[1:v]trim=duration=3,setpts=PTS-STARTPTS[m];[0:v][m][2:v]concat=n=3:v=1:a=0,setpts=PTS+0.2/TB[v]",
               "-map", "[v]", "-map", "3:a", "-fps_mode", "passthrough", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", d / "s.mp4")
            tl = timeline.register_source(d / "s.mp4", "CUT")
            self.assertAlmostEqual(tl["video"]["start_ms"], 200, delta=1)
            (d / "t.json").write_text(json.dumps(tl))
            cli = lambda *a: subprocess.run([sys.executable, "-m", "core.cli", *map(str, a)], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(cli("cutanchors", "--source", d / "s.mp4", "--timeline", d / "t.json", "--out", d / "c.json").returncode, 0)
            r = json.loads((d / "c.json").read_text())
            self.assertEqual([a["ms"] for a in r["anchors"]], [3_200, 6_200])
            self.assertTrue(all("adaptive" in a["detectors"] and "scdet" in a["detectors"] for a in r["anchors"]), r)
            r["hints"] = [dict(ms=4_000, kind="cut", detectors=["histogram"])]
            (d / "c.json").write_text(json.dumps(r))
            p = cli("plan", "--source", d / "s.mp4", "--timeline", d / "t.json", "--channel", "openai-responses", "--run", d / "run", "--cuts", d / "c.json", "--anchors", d / "c.json")
            self.assertEqual(p.returncode, 0, p.stderr)
            card = json.loads(cli("card", "--run", d / "run", "--win", "w0001", "--hints", d / "c.json").stdout)
            self.assertEqual(([a["local_ms"] for a in card["anchors"]], [h["local_ms"] for h in card["hints"]]), ([3_200, 6_200], [4_000]))
            self.assertIn("reject", card["cut_review"]["answer"]["action"])  # 核实规则随调用卡一起给模型


if __name__ == "__main__":
    unittest.main()

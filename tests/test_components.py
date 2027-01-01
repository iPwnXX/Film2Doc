"""组件开关：默认值绑定底座版本；关掉的能一路走到收工，卡上写明没跑；每次留档；旧计划照常能读。"""
import contextlib
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from core import cast, cli, common, config, ear_check, gates, music_anchors, speech_times, voices, workplan
from tests.helpers import MODEL, ff, good, make_plan, send

ALL_OFF = {k: False for k in config.defaults()["components"]}


class Table(unittest.TestCase):
    def test_bound_to_version(self):
        d = config.defaults()
        self.assertEqual(d["version"], workplan.RULES)
        now = config.fingerprint(d)
        self.assertEqual(config.HISTORY.get(workplan.RULES), now, f"组件或默认值变了，却没升底座版本。请按 core/README.md“组件开关”升版本，并记下新指纹 {now}")

    def test_table_tells_truth(self):
        c = config.defaults()["components"]
        for k, x in (("music", music_anchors.MODEL), ("asr", speech_times.MODEL.stem.removeprefix("ggml-")), ("voice_match", cast.VOICE_MODEL.rsplit("-", 2)[-2])):
            self.assertIn(x, c[k]["model"])
        self.assertEqual({c["voices"]["model"], c["voices_clip"]["model"]}, {voices.MODEL})
        self.assertTrue(all(set(x) == {"name", "default", "model", "when", "not_run"} for x in c.values()))
        self.assertEqual([k for k, x in c.items() if not x["not_run"]], ["edge_join"])  # 和看片无关，关着也不印在卡上
        self.assertEqual([k for k, x in c.items() if not x["default"]], ["voices", "music", "edge_join"])  # 前两个是 owner 2026-12-25 定的

    def test_bad_config_is_refused(self):
        for bad in (dict(没有这个=True), dict(music="开"), dict(music=dict(model="别的")), ["music"], dict(music=dict(on=True))):
            with self.subTest(bad), self.assertRaises(common.HarnessError):
                config.resolve(bad)
        with self.assertRaises(common.HarnessError):  # 看片的模型自己听，没有代听可关
            config.fit(config.resolve(dict(ear=False)), False, {})
        self.assertEqual(config.resolve(config.read("ear: {use: on, model: 某个听音模型}"))["ear"]["model"], "某个听音模型")


    def test_ear_check_needs_both(self):
        fit = lambda want, delegated=True: config.fit(config.resolve(want), delegated, {})["ear_check"]
        self.assertTrue(fit({})["use"])
        for x in (fit(dict(asr=False)), fit(dict(ear=False)), fit({}, False)):
            self.assertEqual((x["use"], "why" in x), (False, True))


class EarCheck(unittest.TestCase):
    TEXT = ["Put the kettle on", "The boat leaves at nine", "Nobody told my sister", "Bring two blankets then", "I will wait outside", "Mind the wet paint"]

    def pair(self, late, text=None, ends=" "):
        """每句隔 4 秒；late 是每句听音比转写晚多少。原片从 50 秒开始。"""
        text = text or self.TEXT
        asr = [dict(words=[dict(start_ms=50_000 + 4000 * i + 300 * n, text=w) for n, w in enumerate(x.split(" "))]) for i, x in enumerate(text)]
        return [dict(start_ms=4000 * i + d, end_ms=4000 * i + d + 1500, text=x) for i, (x, d) in enumerate(zip(text, late))], asr

    def test_run_of_late_lines(self):
        r = ear_check.check(*self.pair([50, 1400, 1500, 1800, -60, 0]), 50_000, 30_000)
        self.assertEqual((r["compared"], len(r["off"])), (6, 1))
        o = r["off"][0]
        self.assertEqual((o["side"], o["by_ms"], o["local_ms"], o["lines"][0]["asr_ms"]), ("听音比转写晚", [1400, 1800], [5400, 15_300], 4000))

    def test_stays_quiet(self):
        for late in ([900] * 6, [0, 1500, 1500, 0, 1500, 1500], [1500, -1500] * 3, [0, 6000, 0, 0, 0, 0]):  # 零点几秒、只连着两句、忽早忽晚、单独一句
            with self.subTest(late):
                self.assertEqual(ear_check.check(*self.pair(late), 50_000, 30_000)["off"], [])

    def test_line_that_cannot_be_compared_does_not_break_the_run(self):
        speech, asr = self.pair([-1500] * 3 + [0, 0, 0])
        speech.insert(1, dict(start_ms=1500, end_ms=1900, text="[unclear]"))
        self.assertEqual(ear_check.check(speech, asr, 50_000, 30_000)["off"][0]["side"], "听音比转写早")

    def test_text_without_spaces(self):
        r = ear_check.check(*self.pair([1500] * 3, ["今天晚上下雨", "把灯关掉吧", "我明早再来"]), 50_000, 30_000)
        self.assertEqual((r["compared"], len(r["off"])), (3, 1))


class Voices(unittest.TestCase):
    def test_one_at_a_time(self):
        with tempfile.TemporaryDirectory() as t:
            lock, log = Path(t) / "lock", []
            def job(n):
                with voices.alone(lock):
                    log.append((n, "in")); time.sleep(0.1); log.append((n, "out"))
            ts = [threading.Thread(target=job, args=(n,)) for n in range(3)]
            [x.start() for x in ts]; [x.join() for x in ts]
        self.assertTrue(all(log[i][0] == log[i + 1][0] for i in (0, 2, 4)), log)


class Run(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = tempfile.TemporaryDirectory()
        d = cls.d = Path(cls.t.name)
        cls.src = d / "s.mp4"
        ff("-f", "lavfi", "-i", "testsrc=d=12:s=320x180:r=25", "-f", "lavfi", "-i", "anoisesrc=seed=7:r=48000:d=12", "-c:v", "libx264", "-g", 25, "-bf", 0, "-c:a", "aac", cls.src)
        cls.call(cls, "probe", "--source", cls.src, "--id", "T", "--out", d / "tl.json")
        sha = common.load_json(d / "tl.json")["sha256"]
        cls.tools = d / "tools"
        common.dump_json(cls.tools / "music.json", dict(source_sha256=sha, anchors=[], quiet=[]))
        common.dump_json(cls.tools / "whisper.json", dict(transcription=[dict(offsets={"from": 1000, "to": 2000}, text="hi")]))
        common.dump_json(d / "cuts.json", dict(source_sha256=sha, anchors=[], hints=[]))

    @classmethod
    def tearDownClass(cls):
        cls.t.cleanup()

    def call(self, *a, code=0):
        with contextlib.redirect_stdout(io.StringIO()) as o, contextlib.redirect_stderr(io.StringIO()) as e:
            got = cli.main([str(x) for x in a])
        assert got == code, (got, o.getvalue(), e.getvalue())
        return o.getvalue() + e.getvalue()

    def plan(self, name, want=None, *more, channel="flash-audio", code=0):
        run = self.d / name
        f = self.d / f"{name}.yaml"
        f.write_text(f"model: 某模型\neffort: high\ncomponents: {json.dumps(want or {})}\n")
        out = self.call("plan", "--source", self.src, "--timeline", self.d / "tl.json", "--channel", channel, "--run", run, "--config", f, *more, code=code)
        if not code:
            self.call("cut", "--source", self.src, "--timeline", self.d / "tl.json", "--run", run, "--media", run.with_suffix(".media"))
        return run, out

    def test_everything_off_reaches_the_end(self):
        run, _ = self.plan("off", ALL_OFF, "--output-language", "zh")
        card = json.loads(self.call("card", "--run", run, "--win", "w0001", "--hints", self.d / "没有这个文件"))
        self.assertEqual(set(card["not_run"]), set(ALL_OFF) - {"edge_join"})
        self.assertNotIn("music_on", card)
        clues = json.loads(self.call("clues", "--run", run, "--win", "w0001", "--tools", self.d / "空"))
        self.assertEqual(set(clues["not_run"]), {"asr", "voices", "music"})
        self.assertFalse({"asr", "voices", "music"} & set(clues))  # 不给空列表，免得当成查过没有
        plan = workplan.load(run / "workplan.json")
        w = workplan.bind(plan["windows"][0], common.load_json(run / "timeline_map.json")["slices"]["w0001"])
        s = good(plan, w, events=[dict(track="shot", start_ms=0, end_ms=12_000, observation="测试图", **MODEL)]) | dict(reads=[])
        with gates.Ledger(run) as g:
            got = send(g, s, common.load_json(run / "timeline_map.json")["slices"]["w0001"])
            self.assertEqual(got["status"], "done", got["issues"])
            g.compare()  # 派发程序照常来叫，不比也不报错
            who = [dict(id="w0001-p1")]
            with mock.patch.object(g, "face_list", lambda: who):
                a = g.audit()
                with mock.patch.object(gates.gallery, "pending", lambda _: [dict(node="w0001-p1")]):
                    self.assertEqual(g.face_state(), "todo")  # 有人等着重新核对，还得比
        self.assertEqual((a["cast"]["voice_check"], a["cast"]["face_check"], a["complete"]), ("off", "off", True), a)
        self.assertEqual((a["components"]["on"], a["components"]["base"]), ([], workplan.RULES))
        with mock.patch.object(gates.Ledger, "face_state", lambda _: "off"):
            self.assertIn("不用做", self.call("facecard", "--run", run))
        self.call("seal", "--once", "--run", run, "--out", self.d / "seal")
        self.assertIn("config.yaml", (self.d / "seal/checksums.sha256").read_text())

    def test_direct_records_self_listening(self):
        run, _ = self.plan("self", {}, "--direct")
        parts = config.read((run / "config.yaml").read_text())["components"]
        self.assertEqual(parts["ear"]["model"], "看片的模型自己听")
        self.assertFalse(parts["ear_check"]["use"])

    def test_archive(self):
        run, _ = self.plan("keep", dict(ear=dict(use=True, model="听音模型"), subtitles=False), "--cuts", self.d / "cuts.json", "--music", self.tools / "music.json")
        c = config.read((run / "config.yaml").read_text())
        self.assertEqual((c["base"]["version"], c["watcher"], c["changed"]), (workplan.RULES, "某模型 high", ["music", "subtitles"]))
        self.assertTrue(c["base"]["commit"])
        self.assertEqual({k: v["use"] for k, v in c["components"].items()}, dict(cuts=True, voices=False, voices_clip=True, asr=True, music=True, ear=True, ear_check=True, voice_match=True, face_match=True, subtitles=False, edge_join=False))
        self.assertEqual(c["components"]["ear"]["model"], "听音模型")
        card = json.loads(self.call("card", "--run", run, "--win", "w0001"))
        self.assertIn("music_on", card)
        self.assertEqual(set(card["not_run"]), {"voices", "subtitles"})
        clues = json.loads(self.call("clues", "--run", run, "--win", "w0001", "--tools", self.tools))
        self.assertEqual((clues["asr"][0]["text"], set(clues["not_run"])), ("hi", {"voices"}))

    def test_clues_does_not_quote_past_the_end(self):
        run, _ = self.plan("crossing")
        self.call("card", "--run", run, "--win", "w0001")
        path = self.d / "crossing-tools" / "whisper.json"
        w = lambda a, b, t: dict(start_ms=a, end_ms=b, text=t)
        row = lambda end, *words: dict(offsets={"from": 11000, "to": end}, text="not yet", words=words)
        rows = [row(13000, w(11000, 12000, "not"), w(12000, 12000, "yet")),
                row(12001), row(11999, w(11000, 12001, "yet")),
                row(12000, w(11000, 11500, "not"), w(11500, 12000, "yet"))]
        common.dump_json(path, dict(transcription=rows))
        before = path.read_bytes()
        out = json.loads(self.call("clues", "--run", run, "--win", "w0001", "--tools", path.parent))
        self.assertEqual([r["text"] for r in out["asr"]], ["not…", "…", "…", "not yet"])
        self.assertEqual(out["asr"][0], dict(id="t001", text="not…", clipped=True, ms=[11000, 12000]))
        self.assertNotIn("clipped", out["asr"][3])
        self.assertEqual(path.read_bytes(), before)

    def test_says_what_was_really_used(self):
        run, _ = self.plan("nocuts")  # 开着，但没给切镜清单
        c = config.read((run / "config.yaml").read_text())
        self.assertEqual((c["components"]["cuts"]["use"], c["changed"]), (False, ["cuts"]))
        clues = (self.call("card", "--run", run, "--win", "w0001"), json.loads(self.call("clues", "--run", run, "--win", "w0001", "--tools", self.d / "空")))[1]
        self.assertIn("没查过", clues["not_run"]["asr"])
        self.assertIn("关着", self.plan("clash", dict(music=False), "--music", self.tools / "music.json", code=1)[1])

    def test_voices_on_a_short_piece(self):
        run, _ = self.plan("piece")
        a = ("voices", "--source", self.src, "--timeline", self.d / "tl.json", "--run", run, "--win", "w0001", "--range")
        fake = lambda wav: dict(turns=[dict(speaker="S0", start_ms=100, end_ms=9_999)])
        with mock.patch.object(voices, "split", side_effect=fake) as s:
            self.assertIn("还没轮到", self.call(*a, 2000, 5000, code=1))  # 没出卡
            self.call("card", "--run", run, "--win", "w0001")
            got = json.loads(self.call(*a, 2000, 5000))
            self.assertEqual(got["voices"], [dict(ms=[2100, 5000], label="S0")])
            self.call(*a, 2000, 99_000, code=1)  # 越过本窗
            self.call("voices", "--source", self.src, "--win", "w0001", code=1)
            run, _ = self.plan("nopiece", dict(voices_clip=False))
            self.assertIn("不能临时分人", self.call(*a[:6], run, *a[7:], 2000, 5000, code=1))
            self.assertEqual(s.call_count, 1)
        self.assertFalse((self.d / "piece/looks.jsonl").exists())

    def test_earcheck_command(self):
        run, _ = self.plan("ear")
        ear = self.d / "ear.json"
        common.dump_json(ear, dict(speech=[dict(start_ms=0, end_ms=900, text="hi")]))
        a = ("earcheck", "--run", run, "--win", "w0001", "--ear", ear, "--tools")
        self.assertIn("调用卡", self.call(*a, self.tools, code=1))
        self.call("card", "--run", run, "--win", "w0001")
        r = json.loads(self.call(*a, self.tools))
        self.assertEqual((r["compared"], r["off"]), (0, []))
        self.assertIn("没有转写", self.call(*a, self.d / "空", code=1))

    def test_extra_words_heard(self):
        """听音写了一长串、转写里没有的词，列出来；零星不同和反复哼唱不提。"""
        words = [dict(start_ms=300 * i, text=t) for i, t in enumerate("the ferry leaves at noon so pack your bags".split())]
        say = lambda *t: ear_check.check([dict(start_ms=1000 * i, end_ms=1000 * i + 900, text=x) for i, x in enumerate(t)], [dict(words=words)], 0, 9000).get("extra")
        got = say("The ferry leaves at noon.", "And nobody ever told me why.", "So pack your bags.")
        self.assertEqual([(x["words"], x["local_ms"]) for x in got], [("and nobody ever told me why", [1000, 1900])])
        self.assertIsNone(say("The ferry leaves around noon.", "na na na na na na na", "So pack your bags [unclear]."))

    def test_made_up_lines(self):
        """没人说话的地方转写编的句子：听音没听到、时间又反常，两样都占才标。"""
        row = lambda s, e, t: dict(offsets={"from": s, "to": e}, text=" " + t, words=[dict(start_ms=s, end_ms=e, text=w) for w in t.split()])
        ear = [dict(start_ms=2000, end_ms=4000, text="The ferry leaves at noon.")]
        got = lambda *rows, ear=ear: [x["text"] for x in ear_check.check(ear, rows, 100_000, 60_000).get("made_up", [])]
        real, slow, flash = row(102_000, 104_000, "The ferry leaves at noon."), row(120_000, 135_000, "Thank you."), row(145_000, 145_080, "Oh.")
        self.assertEqual(got(real, slow, flash), ["Thank you.", "Oh."])
        self.assertEqual(got(real, row(120_000, 121_500, "Please pack your bags.")), [])  # 听音漏掉的真话，快慢正常
        self.assertEqual(got(real, row(104_500, 104_580, "What?")), [])  # 听音在旁边听到了人声
        self.assertEqual(got(row(120_000, 120_080, "Please"), row(120_300, 121_500, "pack your bags.")), [])  # 真话拆出的一截
        self.assertEqual(got(row(159_500, 159_580, "Oh."), row(100_500, 100_580, "Oh.")), [])  # 贴着窗边
        self.assertEqual(ear_check.check(ear, [real, slow], 100_000, 60_000)["made_up"][0]["id"], "t002")

    def test_old_plan_still_reads(self):
        p = make_plan("openai-responses", 60_000)
        self.assertNotIn("components", p)
        with tempfile.TemporaryDirectory() as t, gates.Ledger(t, p) as g:
            self.assertEqual(send(g, good(p, p["windows"][0]))["status"], "done")
            self.assertIn("没有记录", g.audit()["components"])
            self.assertEqual(config.not_run(p), {})

    def test_asr_without_turns(self):
        raw = dict(transcription=[dict(text=" Hi there", offsets={"from": 0, "to": 900}, tokens=[dict(text=" Hi", t_dtw=10, offsets={"from": 0, "to": 300}), dict(text=" there", t_dtw=40, offsets={"from": 300, "to": 900})])])
        common.dump_json(self.d / "raw.json", raw)
        self.call("asr", "--source", "x", "--raw", self.d / "raw.json", "--out", self.d / "w.json")
        w = common.load_json(self.d / "w.json")
        self.assertEqual((w["timing"], w["transcription"][0]["offsets"]), ("whisper-dtw", {"from": 100, "to": 900}))


if __name__ == "__main__":
    unittest.main()

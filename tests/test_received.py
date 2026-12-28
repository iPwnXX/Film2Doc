"""看片的对话自己收图收声音：没逐张回报的，不能算看完。"""
import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import cli, common, config, draft_meta, gates, received, timeline, workplan
from tests.helpers import codes, good, make_plan, make_source, person, seal, send

CUT, MID = dict(name="w0001_cut.png", sha256="a", cells=8), dict(name="w0001_mid.png", sha256="b", cells=5)


class Received(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name) / "run"
        self.d.mkdir()
        self.plan = make_plan("flash-audio", 50_000, direct=True)
        self.win = self.plan["windows"][0]
        self.dur = self.win["local_dur_ms"]

    def open(self):
        with gates.Ledger(self.d, self.plan) as g:
            g.issue("w0001")

    def drawn(self, *sheets, win_ms=None):
        received.add(self.d, dict(state="drawn", win="w0001", win_ms=win_ms or self.dur, sheets=list(sheets)))

    def sent(self, n, *sheets, sound=None, silent=False, folder="sheets", later=()):
        a, b = sound or (0, self.dur)
        full = lambda rows: [dict(name=s["name"], sha256=s["sha256"], file=f"/{folder}/{s['name']}") for s in rows]
        received.add(self.d, dict(state="sent", n=n, win="w0001", start_ms=a, end_ms=b, sound=bool(sound), silent=silent,
                                  sheets=full(sheets), later=full(later)))

    def say(self, n, *got, heard=False):
        with contextlib.redirect_stdout(io.StringIO()) as o:
            self.assertFalse(cli.main([str(x) for x in ("received", "--run", self.d, "--win", "w0001", "--send", n, "--got", *got, *(["--heard"] if heard else []))]))
        return json.loads(o.getvalue())

    def whole(self):
        """看全听全了，返回可以照抄的 reads。"""
        self.open()
        self.drawn(CUT, MID)
        self.sent(1, CUT, MID, sound=(0, self.dur))
        return self.say(1, CUT["name"], MID["name"], heard=True)["reads"]

    def hand(self, **k):
        with gates.Ledger(self.d) as g:
            return send(g, good(self.plan, self.win) | k)

    def test_only_what_was_seen_counts(self):
        self.open()
        self.assertLessEqual({"SHEET_UNSEEN", "SOUND_UNCONFIRMED"}, codes(self.hand()))  # 什么都没送
        self.drawn(CUT, MID)
        self.sent(1, CUT, sound=(0, self.dur))
        r = self.say(1, heard=True)  # 送了，没看到
        self.assertEqual((r["complete"], r["this_time"]["missing"]), (False, ["w0001_cut.png"]))
        self.assertIn("w0001_mid.png", r["todo"][0])  # 一次都没送过的也算缺
        self.sent(2, CUT, MID)
        self.assertFalse(self.say(2, "w0001_cut.png")["complete"])
        self.assertIn("SHEET_UNSEEN", codes(self.hand()))
        r = self.say(2, "w0001_mid.png")
        self.assertTrue(r["complete"])
        self.assertEqual((r["reads"][0]["frame_count"], r["reads"][0]["audio"]), (13, dict(start_ms=0, bytes=self.dur * 32)))
        ok = self.hand(reads=r["reads"])  # 照抄就能交
        self.assertEqual((ok["status"], ok["evidence_level"], ok["received"]["sheets"]), ("done", "self_reported", ["w0001_cut.png", "w0001_mid.png"]))
        cov = json.loads((self.d / "coverage.jsonl").read_text())
        self.assertEqual((cov["evidence_level"], cov["frames"]), ("self_reported", 13))

    def test_redrawn_must_be_seen_again(self):
        reads = self.whole()
        self.drawn(CUT | dict(sha256="c", cells=19), MID)  # 重画了，没有重送
        self.assertIn("SHEET_UNSEEN", codes(self.hand(reads=reads)))
        self.sent(2, CUT)  # 送的还是旧的那张
        self.assertFalse(self.say(2, "w0001_cut.png")["complete"])
        self.sent(3, CUT | dict(sha256="c"))
        r = self.say(3, "w0001_cut.png")
        self.assertEqual((r["complete"], r["reads"][0]["frame_count"]), (True, 24))

    def test_drawn_before_the_window_grew(self):
        reads = self.whole()
        self.drawn(CUT, MID, win_ms=self.dur - 5_000)
        self.sent(2, CUT, MID)
        self.assertFalse(self.say(2, "w0001_cut.png", "w0001_mid.png")["complete"])
        self.assertIn("SHEET_UNSEEN", codes(self.hand(reads=reads)))

    def test_same_name_other_content(self):
        """别的目录里同名、内容不同的图，也要单独确认。同一个位置上重画的，只认最后送的那张。"""
        self.whole()
        lips = dict(name="M1.png", sha256="x")
        self.sent(2, CUT | dict(sha256="d"), folder="other")
        self.sent(3, lips); self.sent(4, lips | dict(sha256="y"))
        s = received.state(received.rows(self.d, "w0001"), self.dur)
        self.assertEqual(s["missing"], ["M1.png", "w0001_cut.png"])
        self.say(2, "w0001_cut.png")
        self.assertTrue(self.say(4, "M1.png")["complete"])

    def test_rest_of_the_batch_is_due_too(self):
        """一批嘴形图只送了前几张，没轮到的也要看到才算齐。"""
        reads = self.whole()
        lips = [dict(name=f"M{i}.png", sha256=f"m{i}") for i in range(1, 5)]
        self.sent(2, *lips[:3], later=lips[3:])
        r = self.say(2, "M1.png", "M2.png", "M3.png")
        self.assertEqual((r["complete"], "M4.png" in r["todo"][0]), (False, True))
        self.assertIn("SHEET_UNSEEN", codes(self.hand(reads=reads)))
        self.sent(3, lips[3])
        self.assertTrue(self.say(3, "M4.png")["complete"])

    def test_lost_sheet_can_be_drawn_again(self):
        """登记过的嘴形图丢了：另画一张顶不了，按原编号画回来、看到了才放行。"""
        src = make_source(self.d, 12)
        common.dump_json(self.d / "t.json", tl := timeline.register_source(src, "T"))
        self.plan = workplan.build(tl, "flash-audio", direct=True)
        self.win = self.plan["windows"][0]
        self.dur = self.win["local_dur_ms"]
        reads = self.whole()

        def run(*a, ok=True):
            with contextlib.redirect_stdout(io.StringIO()) as o, contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main([str(x) for x in (a[0], "--source", src, "--timeline", self.d / "t.json", "--run", self.d, "--win", "w0001", *a[1:])]) == 0, ok, o.getvalue())
            return o.getvalue()
        lips = lambda *at: run("lips", "--out", self.d / "img", "--at", *at)
        sheet = lambda n: dict(name=f"{n}.png", sha256=common.file_sha(self.d / f"img/{n}.png"), file=str((self.d / f"img/{n}.png").resolve()))
        send_ = lambda n, now, later=(): received.add(self.d, dict(state="sent", n=n, win="w0001", start_ms=0, end_ms=self.dur, sound=False, silent=False, sheets=now, later=list(later)))
        for k in range(4):
            lips(f"{k * 1000}-{k * 1000 + 600}@0.5,0.5,0.4", f"{k * 1000 + 700}-{k * 1000 + 900}")
        all_ = [sheet(f"M{k}") for k in range(1, 5)]
        send_(2, all_[:3], all_[3:])
        self.assertFalse(self.say(2, "M1.png", "M2.png", "M3.png")["complete"])
        run("redraw", "--sheet", "M1", ok=False)  # 看过的不用补
        for damage in (Path.unlink, lambda f: f.write_bytes(b"bad")):  # 丢了、坏了
            damage(self.d / "img/M4.png")
            run("redraw", "--sheet", "M4")
            self.assertEqual(sheet("M4"), all_[3])  # 画回来的和原来一模一样
        (self.d / "img/M4.png").unlink()
        lips("3000-3600@0.5,0.5,0.4")  # 另画的是 M5
        send_(3, [sheet("M5")])
        self.assertEqual(self.say(3, "M5.png")["todo"][0].count("M4.png"), 1)
        self.assertIn("SHEET_UNSEEN", codes(self.hand(reads=reads)))
        run("redraw", "--sheet", "M4")
        self.assertIn("SHEET_UNSEEN", codes(self.hand(reads=reads)))  # 画了没看，仍拦
        send_(4, [sheet("M4")])
        self.assertTrue(self.say(4, "M4.png")["complete"])
        self.assertEqual(self.hand(reads=reads)["status"], "done")
        rows = [x for x in common.read_jsonl(self.d / "sheets.jsonl") if x["name"] == "M4"]
        self.assertEqual({(x["kind"], json.dumps(x["rows"])) for x in rows}, {("lips", json.dumps(rows[0]["rows"]))})

    def film(self):
        """真有画面的一窗，主图和声音已经收齐。返回照抄的 reads 和跑命令的函数。"""
        src = make_source(self.d, 12)
        common.dump_json(self.d / "t.json", tl := timeline.register_source(src, "T"))
        self.plan = workplan.build(tl, "flash-audio", direct=True)
        self.win = self.plan["windows"][0]
        self.dur = self.win["local_dur_ms"]
        reads = self.whole()

        def run(*a, ok=0):
            with contextlib.redirect_stdout(io.StringIO()) as o, contextlib.redirect_stderr(io.StringIO()) as e:
                self.assertEqual(cli.main([str(x) for x in (a[0], "--source", src, "--timeline", self.d / "t.json", *a[1:])]), ok, e.getvalue())
            return o.getvalue()
        run("cut", "--run", self.d, "--media", self.d / "media")
        return reads, run

    def see(self, n, *names, win="w0001", folder="img"):
        fs = [(self.d / folder / x).resolve() for x in names]
        received.add(self.d, dict(state="sent", n=n, win=win, start_ms=0, end_ms=self.dur, sound=False, silent=False, sheets=[dict(name=f.name, sha256=common.file_sha(f), file=str(f)) for f in fs]))
        return self.say(n, *names)

    def test_every_picture_drawn_is_due(self):
        """嘴形图、放大图、回看图一画出来就算要看：自己打开的、丢了的，交卷时拦下，补看了才收。不用多填一栏。"""
        reads, run = self.film()
        near = ("--run", self.d, "--out", self.d / "img")
        draw = dict(M1=("lips", *near, "--win", "w0001", "--at", "1000-1600"),
                    zoom=("sheet", "--out", self.d / "img", "--name", "zoom", "--map", self.d / "timeline_map.json", "--win", "w0001", "--clock", "local", "--label", "local", "--times", "2000,2400"),
                    L1=("look", *near, "--win", "w0001", "--range", 3000, 4000, "--why", "细看动作"))
        for n, (name, cmd) in enumerate(draw.items(), 2):
            self.assertIn("win 写 w0001", json.loads(run(*cmd))["send"])
            bad = self.hand(reads=reads)
            self.assertIn("SHEET_UNSEEN", codes(bad), name)
            self.assertIn(f"{name}.png", str(bad["issues"]))
            self.assertTrue(self.see(n, f"{name}.png")["complete"])
        ok = self.hand(reads=reads)
        self.assertEqual((ok["status"], ok["received"]["frames"]), ("done", 13), ok["issues"])
        self.assertGreater(ok["received"]["close"], 10)  # 放大图的格数由程序记

    def test_pictures_drawn_at_the_end(self):
        """全部交完以后画的，没有交卷来拦：收工检查说没完，补看了才算完。丢了也能按原编号画回来。"""
        reads, run = self.film()
        self.assertEqual(self.hand(reads=reads)["status"], "done")
        def left():
            with gates.Ledger(self.d) as g:
                return g.audit().get("sheets_unseen")
        self.assertIsNone(left())
        self.assertIn("封存不了", json.loads(run("lips", "--run", self.d, "--out", self.d / "img", "--win", "w0001", "--at", "1000-1600"))["send"])
        self.assertEqual(left(), ["w0001 M1.png"])
        (self.d / "img/M1.png").unlink()
        run("redraw", "--run", self.d, "--win", "w0001", "--sheet", "M1")
        self.see(2, "M1.png")
        self.assertIsNone(left())

    def test_nothing_is_written_after_sealing(self):
        """封存以后再取图、回看，哪怕换了版本的程序，底稿一个字节都不变；也不再登记送看和回报。"""
        src = make_source(self.d, 12)
        run = self.d / "film/01_底稿"
        common.dump_json(self.d / "t.json", tl := timeline.register_source(src, "T"))
        plan = workplan.build(tl, "flash-audio", direct=True, window_ms=7000, overlap_ms=1000)
        near = ("--source", src, "--timeline", self.d / "t.json")

        def go(*a):
            with contextlib.redirect_stdout(io.StringIO()) as o, contextlib.redirect_stderr(o):
                return cli.main([str(x) for x in a]), o.getvalue()
        with gates.Ledger(run, plan):
            pass
        self.assertEqual(go("cut", *near, "--run", run, "--media", self.d / "media")[0], 0)
        for n, w in enumerate(plan["windows"], 1):
            wid = w["win_id"]
            with gates.Ledger(run) as g:
                g.issue(wid)
            cut = CUT | dict(file=f"/{wid}.png")
            received.add(run, dict(state="drawn", win=wid, win_ms=w["local_dur_ms"], sheets=[CUT]))
            received.add(run, dict(state="sent", n=n, win=wid, start_ms=0, end_ms=w["local_dur_ms"], sound=True, silent=False, sheets=[cut]))
            received.confirm(run, wid, n, [CUT["name"]], True)
            s = good(plan, w)
            who = person(1, seen=[dict(ms=1000, pos="only", at=[0.5, 0.5, 0.4], **(dict(keep=True, look="短发") if n == 1 else {}))], **(dict(same_as="路人1", why="同一张脸") if n > 1 else {}))
            with gates.Ledger(run) as g:
                r = send(g, s | dict(people=[who], reads=[s["reads"][0] | dict(frame_count=CUT["cells"])]))
                self.assertEqual(r["status"], "done", r["issues"])
        ask = ("facesheet", *near, "--run", run, "--out", self.d / "img", "--name")
        code, out = go(*ask, "a1", "w0001-p1", "w0002-p1")
        self.assertEqual((code, "封存不了" in out), (0, True), out)
        one = (self.d / "img/a1.png").read_bytes()
        self.assertNotEqual(go(*ask, "a1", "w0001-p1", "w0002-p1")[0], 0)  # 图还在，不用重画
        (self.d / "img/a1.png").unlink()
        self.assertNotEqual(go(*ask, "a1", "w0001-p1")[0], 0)  # 换了格子，不是同一张
        self.assertEqual(go(*ask, "a1", "w0001-p1", "w0002-p1")[0], 0)  # 丢了，照原命令补画
        self.assertEqual((self.d / "img/a1.png").read_bytes(), one)
        self.assertEqual(len(common.read_jsonl(run / "face_looks.jsonl")), 1)

        files = lambda: {str(f.relative_to(run)): common.file_sha(f) for f in run.rglob("*") if f.is_file() and f.name != ".lock"}
        common.atomic_write(self.d / "film/03_封存/校验清单.sha256", "\n".join(f"{h}  ./{n}" for n, h in files().items()))
        was, out = files(), ("--out", self.d / "img")
        zoom = ("sheet", *near, *out, "--name", "zoom", "--map", run / "timeline_map.json", "--win", "w0001", "--clock", "local", "--times", "2000")
        look = ("look", *near, "--run", run, *out, "--win", "w0001", "--range", 1000, 2000, "--why", "核对动作")
        lip = ("lips", *near, "--run", run, *out, "--win", "w0001", "--at", "1000-1600")
        with mock.patch.object(draft_meta, "core_build", lambda: dict(commit="以后的版本", modified=False)):
            for cmd in (zoom, look, look, lip, ("castsheet", *near, "--run", run, *out), (*ask, "a2", "w0001-p1", "w0002-p1"), ("status", "--run", run)):
                code, text = go(*cmd)
                self.assertEqual((code, "send" in text or "封存不了" in text), (0, False), text)
            go("facecheck", *near, "--run", run, *out, "--win", "w0002", "--who", "路人1", "--new", "500@0.5,0.5,0.4")  # 全部看完以后本来就不让用
            self.assertNotEqual(go("received", "--run", run, "--win", "w0001", "--send", 1)[0], 0)
        self.assertEqual(files(), was)
        self.assertTrue(common.sealed(run))
        with gates.Ledger(self.d / "film/又一份", plan) as g:  # 同一份计划、挨着放的另一份底稿，没有封存，照常能写
            g.issue("w0001")
            self.assertFalse(common.sealed(g.dir))
        self.assertEqual(len(list((self.d / "img").glob("L*.png"))), 2)  # 两次回看各有各的图，没有互相盖掉

    def test_sealed_closing_commands(self):
        self.assertEqual(self.hand(reads=self.whole())["status"], "done")
        seal(self.d)
        (self.d / ".lock").unlink(missing_ok=True)
        files = lambda: {p: common.file_sha(p) for p in self.d.rglob("*") if p.is_file()}
        before = files()
        with gates.Ledger(self.d) as g:
            g.asks()
            for fn, args in ((g.compare, ()), (g.match_faces, ()), (g.decide, ([], "", "", "")),
                             (g.rule_name, ("", "", "", "", "")), (g.asks, ([],)), (g.echoes, ({},)),
                             (g.summary, ({},)), (g.rebuild, ()), (g.print_all, (True,))):
                with self.assertRaises(common.LedgerError) as e:
                    fn(*args)
                self.assertEqual(e.exception.code, "SEALED")
        for args in (("cast", "--skip", "test"), ("facematch", "--skip", "test"),
                     ("whose", "--timeline", "t", "--source", "s"), ("seal", "--out", "seal"),
                     ("cut", "--timeline", "t", "--source", "s", "--media", "m"),
                     ("plan", "--timeline", "t", "--source", "s", "--channel", "flash-audio"),
                     ("final", "--out", str(self.d / "tracks"))):
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(cli.main([*args, "--run", str(self.d)]), 1)
            self.assertIn("SEALED", err.getvalue())
        self.assertEqual(files(), before)

    def test_other_lists_do_not_seal(self):
        """旁边的清单是空的、乱码的、只列别的文件的，底稿不算封存：嘴形图照样登记，没看就交不了，送看和回报照收。"""
        reads, run = self.film()
        f = self.d.parent / "03_封存/校验清单.sha256"
        for text in (b"", b"\xff\xfe\x00\x81\n", f"{'0' * 64}  ./对话记录.jsonl\n".encode()):
            common.atomic_write(f, text)
            self.assertFalse(common.sealed(self.d), text)
        run("lips", "--run", self.d, "--out", self.d / "img", "--win", "w0001", "--at", "1000-1600")
        self.assertIn("SHEET_UNSEEN", codes(self.hand(reads=reads)))
        self.assertTrue(self.see(2, "M1.png")["complete"])
        self.assertEqual(self.hand(reads=reads)["status"], "done")

    def test_a_sealed_copy_does_not_seal_the_original(self):
        """看了一窗时把底稿整份复制到旁边，副本看完封存：原来那份还没看完，照常能写。"""
        plan = make_plan(duration_ms=20_000, window_ms=7000, overlap_ms=1000)
        self.assertGreater(len(plan["windows"]), 2)
        a, b = self.d / "film/01_底稿", self.d / "film/副本"

        def go(run, wins):
            for w in wins:
                with gates.Ledger(run) as g:
                    g.issue(w["win_id"])
                    self.assertEqual(send(g, good(plan, w))["status"], "done")
        with gates.Ledger(a, plan):
            pass
        go(a, plan["windows"][:1])
        shutil.copytree(a, b)
        go(b, plan["windows"][1:])
        for name in ("./", "", "副本/"):
            seal(b, name)
            self.assertEqual((common.sealed(a), common.sealed(b)), (False, True), name)
        go(a, plan["windows"][1:2])

    def test_lost_look_keeps_its_number(self):
        """回看图丢了，照原命令再来一次：编号不变，不多算一次回看，补看了就能交。"""
        reads, run = self.film()
        look = ("look", "--run", self.d, "--out", self.d / "img", "--win", "w0001", "--range", 3000, 4000, "--why", "细看动作")
        run(*look)
        (self.d / "img/L1.png").unlink()
        self.assertEqual(json.loads(run(*look))["id"], "L1")
        self.assertEqual(len(common.read_jsonl(self.d / "looks.jsonl")), 1)
        self.assertTrue(self.see(2, "L1.png")["complete"])
        self.assertEqual(json.loads(run(*look))["id"], "L2")  # 没丢，就是又看一次

    def test_sheet_of_another_window(self):
        """第一窗的嘴形图错送进第二窗：丢了也不能重画成第二窗自己的，借它交卷。"""
        src = make_source(self.d, 12)
        common.dump_json(self.d / "t.json", tl := timeline.register_source(src, "T"))
        plan = workplan.build(tl, "flash-audio", direct=True, window_ms=7000, overlap_ms=1000)
        a, b = plan["windows"][:2]
        quiet = lambda *x: cli.main([str(y) for y in (x[0], "--source", src, "--timeline", self.d / "t.json", "--run", self.d, *x[1:])])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            with gates.Ledger(self.d, plan) as g:
                g.issue("w0001")
            self.assertEqual(quiet("lips", "--win", "w0001", "--out", self.d / "img", "--at", "100-900"), 0)
            f = self.d / "img/M1.png"
            row = dict(state="sent", start_ms=0, sound=True, silent=False)
            see = lambda n, w, *s: (received.add(self.d, dict(state="drawn", win=w["win_id"], win_ms=w["local_dur_ms"], sheets=[CUT])),
                                    received.add(self.d, row | dict(n=n, win=w["win_id"], end_ms=w["local_dur_ms"], sheets=[CUT | dict(file=f"/{w['win_id']}/cut.png"), *s])),
                                    received.confirm(self.d, w["win_id"], n, [CUT["name"], *(["M1.png"] if w is a else [])], True))
            see(1, a, dict(name="M1.png", sha256=common.file_sha(f), file=str(f)))
            reads = lambda w: [dict(good(plan, w)["reads"][0], frame_count=CUT["cells"])]
            with gates.Ledger(self.d) as g:
                r = g.submit(good(plan, a) | dict(reads=reads(a)))
                self.assertEqual(r["status"], "done", r["issues"])
                g.issue("w0002")
            see(2, b, dict(name="M1.png", sha256=common.file_sha(f), file=str(f)))
            f.unlink()
            self.assertNotEqual(quiet("redraw", "--win", "w0002", "--sheet", "M1"), 0)
            self.assertFalse(f.exists())
        self.assertIn("w0001", err.getvalue())
        self.assertEqual([x["during"] for x in common.read_jsonl(self.d / "sheets.jsonl")], ["w0001"])

    def test_frame_count_is_checked(self):
        reads = self.whole()
        self.assertIn("FRAME_COUNT", codes(self.hand(reads=[reads[0] | dict(frame_count=99999)])))
        self.assertEqual(self.hand(reads=reads)["status"], "done")

    def test_sound_in_pieces(self):
        self.open()
        self.drawn(CUT)
        self.sent(1, CUT, sound=(0, 20_000))
        self.sent(2, sound=(19_000, self.dur), silent=True)  # 全是零的一截没有东西可听
        self.assertIn("[[0, 19000]]", self.say(1, "w0001_cut.png")["todo"][0])
        self.assertTrue(self.say(1, "w0001_cut.png", heard=True)["complete"])

    def test_cannot_claim_what_was_not_sent(self):
        self.open()
        self.sent(1, CUT)
        for k in (("--send", 2), ("--send", 1, "--got", "w0001_mid.png"), ("--send", 1, "--heard")):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertNotEqual(cli.main([str(x) for x in ("received", "--run", self.d, "--win", "w0001", *k)]), 0)

    def test_plan_that_cannot_listen(self):
        parts = config.fit(config.resolve(dict(ear=False)), True, {})
        with self.assertRaisesRegex(common.PlanError, "ear: off"):
            make_plan("flash-audio", 50_000, direct=True, components=parts)
        with self.assertRaisesRegex(common.PlanError, "flash-audio"):
            make_plan("gemini-antigravity", 50_000, direct=True)

    def test_other_ways_are_untouched(self):
        plan = make_plan("flash-audio", 50_000)
        self.assertNotIn("direct", plan)
        with gates.Ledger(self.d, plan) as g:
            r = send(g, good(plan, plan["windows"][0]))
        self.assertEqual((r["status"], r["evidence_level"], "received" in r), ("done", "measured", False))


class Owed(unittest.TestCase):
    def test_reason_must_be_words(self):
        """no_audio 只收说得出理由的文字；写 false 不能既不听、又不记欠账。"""
        plan = make_plan("flash-audio", 120_000)
        for bad in (False, True, 0, "", " ", [], {}):
            with tempfile.TemporaryDirectory() as t, gates.Ledger(Path(t), plan) as g:
                r = send(g, good(plan, plan["windows"][0]) | dict(no_audio=bad, reads=[]))
                self.assertIn("NO_AUDIO_REASON", codes(r), bad)
                self.assertEqual(r["status"], "failed")


if __name__ == "__main__":
    unittest.main()

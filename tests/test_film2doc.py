"""新手入口只使用临时数据，不需要账号、下载或外部片源。"""
import contextlib
import hashlib
import io
import json
import os
from unittest import mock
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from film2doc import records
from film2doc.__main__ import main


SAMPLE = """# 试验
- 共 3 条记录，1 处修订。
- **核查程度：局部复核**
- **引用前请留意：标了拿不准的台词 1 条。** 请复核。

## w0001｜0:00:00.000–0:00:08.000
- w0001-vi-0001｜0:00:00.000–0:00:02.000｜画面｜蓝帆出现在港湾。｜【后来揭晓：岛屿】
- w0001-sp-0002｜0:00:01.000–0:00:05.000｜台词 对白｜小船：Wait!｜拿不准：是｜拿不准的说明：尾音模糊｜【改过 x1：后文】
- w0001-so-0003｜0:00:02.000–0:00:04.000｜声音｜一声汽笛。｜依据：听到

# 看完全片才知道的
## 总述
- 结局
"""


def sha(f):
    return hashlib.sha256(f.read_bytes()).hexdigest()


class Archive(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(prefix="film2doc space ")
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.root / "preferences"), "LC_ALL": "zh_CN.UTF-8"})
        env.start()
        self.addCleanup(env.stop)
        self.doc = self.root / "final.md"
        self.doc.write_text(SAMPLE, encoding="utf-8")

    def call(self, *argv, expect=0):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = main([str(s) for s in argv])
        self.assertEqual(code, expect, err.getvalue())
        return out.getvalue(), err.getvalue()

    def test_time(self):
        for value in ("3750.123", "62:30.123", "01:02:30.123"):
            self.assertEqual(records.millis(value), 3750123)
        for value in ("", "-1", "0:00:60", "1:60:03", "1.0001", "1.2.3", "NaN"):
            with self.assertRaises(ValueError):
                records.millis(value)

    def test_counts_and_ambiguity(self):
        for src in [SAMPLE.replace("共 3", "共 1"), SAMPLE.replace("so-0003", "vi-0001"),
                    SAMPLE.replace("声音｜", "未知｜"), SAMPLE.replace("04.000", "00.010")]:
            self.doc.write_text(src, encoding="utf-8")
            with self.assertRaises(ValueError):
                records.read(self.doc)

    def test_demo_stories_match(self):
        samples = [records.read(Path(records.__file__).with_name(f"story.{lang}.md")) for lang in ("zh", "en")]
        shape = lambda data: [(row["id"], row["k"], row["a"], row["b"]) for row in data["rows"]]
        self.assertEqual(shape(samples[0]), shape(samples[1]))
        for sample, q in zip(samples, ["汽笛", "horn"]):
            self.assertEqual([r["a"] for r in records.matches(sample, [q], track="sound")], [3550, 5200])

        for sample, terms in zip(samples, [("浮标", "背后"), ("buoy", "moves left")]):
            self.assertEqual([r["id"] for r in records.matches(sample, terms, track="visual", all_words=True)],
                             ["w0001-vi-0005"])

    def test_current_content_only(self):
        data = records.read(self.doc)
        self.assertEqual(data["sections"]["总述"], ["结局"])
        self.assertNotIn("**", "".join(data["warnings"]))
        self.assertEqual(len(list(records.matches(data, ["wait", "汽笛"]))), 2)
        self.assertEqual(len(list(records.matches(data, ["蓝", "港湾"], all_words=True))), 1)
        self.assertEqual(len(list(records.matches(data, ["蓝", "汽笛"], all_words=True))), 0)
        self.assertFalse(list(records.matches(data, ["后文", "岛屿", "结局"])))
        out, _ = self.call("find", self.doc, "w0001", "--track", "speech", "--json")
        self.assertNotIn("后文", out)
        self.assertTrue(json.loads(out)["uncertain"])
        self.assertEqual(self.call("find", self.doc, "Wait", "--before", 4)[0], "")

    def test_empty_search_explains_how_to_retry_without_revealing_later_hits(self):
        out, hint = self.call("find", self.doc, "蓝帆", "船", "--track", "speech",
                              "--all", "--before", "3", "--json")
        self.assertEqual(out, "")
        for word in ["原文", "object", "--track", "--all", "已结束"]:
            self.assertIn(word, hint)
        for spoiler in ["小船", "Wait", "岛屿", "结局"]:
            self.assertNotIn(spoiler, hint)
        out, hint = self.call("find", self.doc, "帆", "--before", "3", "--json")
        self.assertEqual(json.loads(out)["id"], "w0001-vi-0001")
        self.assertNotIn("物件", hint)

    def test_cutoff_excludes_future_and_crossing_rows(self):
        part = self.root / "part.md"
        argv = ["excerpt", self.doc, "--before", 4, "--out", part]
        self.call(*argv)
        text = part.read_text(encoding="utf-8")
        self.assertIn("蓝帆", text)
        self.assertIn("汽笛", text)
        for future in ["岛屿", "后文", "Wait", "小船", "- 结局"]:
            self.assertNotIn(future, text)
        self.call(*argv, expect=1)
        self.assertEqual(text, part.read_text(encoding="utf-8"))

    def test_html_treats_words_as_text_and_paths_as_local(self):
        marker = '</script><img src="x" onerror="alert(1)">'
        self.doc.write_text(SAMPLE.replace("蓝帆", marker), encoding="utf-8")
        film = self.root / "短片#1 & 2.mp4"
        film.touch()
        out = self.root / "sub" / "page.html"
        self.call("player", self.doc, "--video", film, "--out", out, "--title", marker)
        page = out.read_text(encoding="utf-8")
        self.assertNotIn(str(self.root), page)
        self.assertNotIn(marker, page)
        data = json.loads(re.search(r'id="data">(.*?)</script>', page).group(1))
        self.assertEqual(data["title"], marker)
        self.assertIn(marker, data["rows"][0]["text"])
        self.assertTrue(data["video"].startswith("../"))
        self.assertIn("%231%20%26%202.mp4", data["video"])
        self.call("player", self.doc, "--out", out, expect=1)

    def test_output_does_not_write_into_sealed_records(self):
        run = self.root / "archive"
        run.mkdir()
        plan = run / "workplan.json"
        plan.write_text("{}", encoding="utf-8")
        (self.root / "seal").mkdir()
        (self.root / "seal" / "校验清单.sha256").write_text(sha(plan) + "  ./workplan.json\n", encoding="utf-8")
        target = run / "more" / "index.html"
        self.call("player", self.doc, "--out", target, expect=1)
        self.assertFalse(target.parent.exists())

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "需要 FFmpeg 和 ffprobe")
    def test_own_clip(self):
        from core import config
        film = self.root / "a #1.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc2=s=208x112:r=20:d=6",
                        "-f", "lavfi", "-i", "anoisesrc=color=pink:seed=334:duration=6", "-c:v", "ffv1", "-c:a", "pcm_s16le", str(film)], check=True)
        work = self.root / "first film"
        argv = ["prepare", "--source", film, "--work", work]
        self.call("config", "--detected", "en")
        self.call(*argv, "--detected", "zh")
        plan = json.loads((work / "01_draft" / "workplan.json").read_text(encoding="utf-8"))
        self.assertTrue(plan["direct"])
        self.assertEqual(plan["output_language"], "zh")
        self.assertIn("04_final/final.md", (work / "env.sh").read_text())
        self.assertTrue(all(str(f.relative_to(work)).isascii() for f in work.rglob("*")))
        english = self.root / "English run"
        self.call("prepare", "--source", film, "--work", english, "--detected", "en")
        self.assertTrue((english / "02_observations").is_dir())
        self.assertIn("04_final/final.md", (english / "env.sh").read_text())
        self.call("config", "--lang", "zh")
        from core import cli
        with contextlib.redirect_stdout(io.StringIO()) as card:
            self.assertFalse(cli.main(["card", "--run", str(english / "01_draft"), "--win", "w0001"]))
        self.assertEqual(json.loads(card.getvalue())["output_language"], "en")
        self.call("config", "--lang", "en")
        with contextlib.redirect_stdout(io.StringIO()) as card:
            self.assertFalse(cli.main(["card", "--run", str(work / "01_draft"), "--win", "w0001"]))
        self.assertEqual(json.loads(card.getvalue())["output_language"], "zh")
        self.assertIn("中文", json.loads(card.getvalue())["writing"])
        self.assertFalse(config.on(plan, "asr"))
        self.assertTrue((work / "env.sh").is_file())
        self.call(*argv, expect=1)
        still = self.root / "still.png"
        tl = work / "timeline.json"
        args = ["frame", "--doc", self.doc, "--id", "w0001-vi-0001", "--timeline", tl, "--source", film, "--out", still]
        self.call(*args)
        proof = json.loads(still.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual([proof[k + "_sha256"] for k in ("source", "document", "image")], list(map(sha, [film, self.doc, still])))
        self.assertEqual(proof["decoded_ms"], 1000)
        self.assertTrue(proof["source_checked_against_timeline"])
        # 请求时间在记录里，屏幕上显示的帧却可能始于该记录之前。
        self.doc.write_text(SAMPLE.replace("00.000–0:00:02.000", "00.023–0:00:02.000"), encoding="utf-8")
        edge = self.root / "edge.png"
        self.call(*args[:-1], edge, "--at", "0.024")
        got = json.loads(edge.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertTrue(got["inside_record"])
        self.assertFalse(got["decoded_start_inside_record"])
        self.call(*args, expect=1)
        self.call("frame", "--source", film, "--at", 60, "--out", work / "late.png", expect=1)
        wrong = self.root / "other.mp4"
        wrong.write_bytes(b"different edition")
        self.call("frame", "--source", wrong, "--timeline", tl, "--at", 1, "--out", work / "wrong.png", expect=1)
        self.assertFalse((work / "wrong.png").exists())

    def test_user_config(self):
        def config(*args):
            return json.loads(self.call("config", *args)[0])

        self.assertEqual(config()["language"], "zh")
        preference = config("--detected", "en")
        self.assertEqual(preference["mode"], "auto")
        self.assertEqual(json.loads(Path(preference["path"]).read_text())["language"], "en")
        self.assertEqual(config()["language"], "en")
        self.assertEqual(config("--lang", "en")["mode"], "manual")
        self.assertEqual(config("--detected", "zh")["language"], "en")
        self.assertEqual(config("--lang", "auto")["language"], "zh")
        with mock.patch.dict(os.environ, {"LC_ALL": "C.UTF-8", "LC_MESSAGES": "", "LANG": "en_US.UTF-8"}):
            self.assertEqual(config("--lang", "auto")["language"], "en")
        p = Path(preference["path"])
        p.write_text('{"language":"zh","extra":true}')
        self.assertTrue(config("--detected", "en")["extra"])
        self.assertEqual(config()["language"], "zh")
        p.write_text("{")
        self.call("config", expect=1)
        self.assertEqual(p.read_text(), "{")

    def test_english_demo_and_player(self):
        self.call("config", "--detected", "en")
        d = self.root / "demo"
        self.call("demo", "--out", d)
        self.assertTrue((d / "final.md").is_file())
        self.assertIn('href="final.md"', (d / "index.html").read_text())
        self.assertTrue(self.call("find", d / "final.md", "Snail", "--track", "speech")[0])
        self.call("demo", "--out", self.root / "other", "--lang", "zh")
        self.assertTrue((self.root / "other/final.md").is_file())
        page = self.root / "review.html"
        self.call("player", self.doc, "--out", page)
        self.assertIn('"lang":"en"', page.read_text())

    def test_preference_and_one_off_override(self):
        self.call("config", "--lang", "zh")
        for n, (args, lang) in enumerate(((["--detected", "en"], "zh"), (["--lang", "en"], "en"))):
            out = self.root / str(n)
            with mock.patch("film2doc.harbour.demo") as demo:
                self.call("demo", "--test-clip", "--out", out, *args)
                demo.assert_called_once_with(out, lang)
        self.assertEqual(json.loads(self.call("config")[0])["language"], "zh")

    def test_existing_layouts(self):
        from core.output import layout
        for lang, name in [(None, "最终稿.md"), ("zh", "最终稿.md"), ("en", "final.md")]:
            plan = {"output_language": lang} if lang else {}
            (self.root / "workplan.json").write_text(json.dumps(plan))
            self.assertEqual(layout(self.root).document, name)

    def test_chinese_seal_revise_and_rebuild(self):
        from core import cli, common, final, gates
        from tests.helpers import make_plan, good, send
        run, seal = self.root / "01_draft", self.root / "03_seal"
        plan = make_plan(duration_ms=9000, output_language="zh")
        with gates.Ledger(run, plan) as g:
            answer = good(plan, plan["windows"][0])
            answer["events"][0]["observation"] = "一艘船。"
            answer["events"][1].update(text="Wait!", speaker_note="画外音。")
            answer["story"] = dict(so_far="一艘船。", no_change="没有变化。")
            self.assertEqual(send(g, answer)["status"], "done")
        obs = self.root / "02_observations"
        obs.mkdir()
        (obs / "recap.md").write_text("船离开码头。")
        args = ["seal", "--run", str(run), "--out", str(seal), "--obs", str(obs)]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(args), 3)
            self.assertTrue((seal / "pending.json").is_file())
            self.assertFalse(cli.main(args))
        self.assertTrue(common.sealed(run))
        self.call("config", "--lang", "en")
        doc = self.root / "04_final/final.md"
        self.assertEqual(Path(final.write(run)["out"]), doc.resolve())
        self.assertTrue(doc.read_text().startswith("# 最终稿"))
        self.assertIn("船离开码头。", doc.read_text())
        self.assertIn("Wait!", doc.read_text())
        shot = records.read(doc)["rows"][0]["id"]
        final.revise(run, [dict(target_id=shot, op="edit", before={"observation": "一艘船。"},
                                after={"observation": "一艘蓝船。"}, reason="看清了颜色。", **{"from": "seen"})], "Reviewer")
        final.write(run)
        self.assertIn("一艘蓝船。", doc.read_text())
        self.assertTrue((self.root / "corrections.jsonl").is_file())
        self.assertTrue(common.sealed(run))
        self.assertTrue(all(str(f.relative_to(self.root)).isascii() for f in self.root.rglob("*")))

    def test_english_seal_revise_and_excerpt(self):
        from core import cli, common, final, gates, tidy
        from tests.helpers import make_plan, good, send
        run, seal = self.root / "01_draft", self.root / "03_seal"
        plan = make_plan(duration_ms=9000, output_language="en")
        with gates.Ledger(run, plan) as g:
            answer = good(plan, plan["windows"][0])
            answer["events"][0]["observation"] = "A boat."
            answer["events"][1].update(text="待って！", speaker_note="Off camera.")
            answer["story"] = dict(so_far="A boat.", no_change="Nothing new.")
            self.assertEqual(send(g, answer)["status"], "done")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(cli.main(["seal", "--once", "--run", str(run), "--out", str(seal)]))
        manifest = seal / "checksums.sha256"
        digest = sha(manifest)
        self.assertTrue(common.sealed(run))
        tidy.sealed(run, seal)
        self.call("player", self.doc, "--out", run / "private.html", expect=1)
        self.call("config", "--lang", "zh")
        self.assertEqual(Path(final.write(run)["out"]), self.root.resolve() / "04_final/final.md")
        doc = self.root / "04_final/final.md"
        data = records.read(doc)
        self.assertEqual(data["stats"], {"shot": 1, "speech": 1})
        self.assertIn("待って！", doc.read_text())
        shot = data["rows"][0]["id"]
        final.revise(run, [dict(target_id=shot, op="edit", before={"observation": "A boat."},
                                after={"observation": "A blue boat."}, reason="Paint visible.", **{"from": "seen"})], "Reviewer")
        self.assertTrue((self.root / "corrections.jsonl").is_file())
        final.write(run)
        self.assertEqual(sha(manifest), digest)
        self.assertTrue(common.sealed(run))
        self.assertIn("Previous", doc.read_text())
        self.assertIn("Summary", records.read(doc)["sections"])
        out = self.root / "early.md"
        self.call("excerpt", doc, "--before", "9", "--out", out, "--lang", "en")
        self.assertIn("A blue boat.", out.read_text())
        for token in ("A boat.", "Paint visible.", "After viewing"):
            self.assertNotIn(token, out.read_text())

    def test_english_ids_roundtrip(self):
        from core.output import item_id
        for key, alias in (("w0001#事实1", "w0001#fact1"), ("w0002-改2", "w0002-fix2"),
                           ("w0002-p1#收尾小传", "w0002-p1#final-profile"), ("x1", "x1")):
            self.assertEqual(item_id(key), alias)
            self.assertEqual(item_id(alias, internal=True), key)

    def test_english_notes_stay_out_of_search(self):
        self.doc.write_text("# Final record\n- 1 record, 1 revision.\n- **Verification: Partial**\n"
                            "- w0001-sp-0001｜0:00:01.000–0:00:02.000｜Speech dialogue｜Hello!｜Uncertain: yes"
                            "｜【Revealed later: Sam】｜【Revised x1: Alex】\n# After viewing\n## Questions\n- Who?\n")
        data = records.read(self.doc)
        self.assertTrue(data["rows"][0]["uncertain"])
        self.assertTrue(data["warnings"])
        self.assertFalse(list(records.matches(data, ["Sam", "Alex", "Who?"])))

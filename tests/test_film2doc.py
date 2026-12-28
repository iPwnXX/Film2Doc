"""新手入口只使用临时数据，不需要账号、下载或外部片源。"""
import contextlib
import hashlib
import io
import json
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
        self.doc = self.root / "最终稿.md"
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
        self.call(*argv)
        plan = json.loads((work / "01_底稿" / "workplan.json").read_text(encoding="utf-8"))
        self.assertTrue(plan["direct"])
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

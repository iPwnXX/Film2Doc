"""换一台电脑也要能用：找得到工具、离线能建计划、不在 Git 里也写得出版本、缺什么说得清。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import common, doctor, draft_meta

from tests.helpers import make_source

ROOT = Path(common.__file__).parents[1]


def run(*args, cwd=ROOT):
    return subprocess.run([sys.executable, "-B", "-m", *map(str, args)], cwd=cwd, capture_output=True, text=True)


class ToolPython(unittest.TestCase):
    def test_order(self):
        with tempfile.TemporaryDirectory() as d:
            here = Path(d) / "python"
            gone = Path(d) / "gone"
            with mock.patch.dict(os.environ, {"X_PY": "/somewhere/python"}):
                self.assertEqual(common.tool_python("X_PY", "json", here), Path("/somewhere/python"))
            self.assertEqual(common.tool_python("X_PY", "没有这个模块", gone), gone)
            self.assertEqual(common.tool_python("X_PY", "json", gone), Path(sys.executable))
            here.touch()
            self.assertEqual(common.tool_python("X_PY", "json", gone, here), here)


class Offline(unittest.TestCase):
    def test_plan_and_card(self):
        """离线建计划曾被自己拦下：记版本要启动 Git。现在能出卡，外部渠道照样拒绝。"""
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            src, tl, run_dir = d / "a.mp4", d / "tl.json", d / "run"
            made = make_source(d, seconds=12)
            src = made if isinstance(made, (str, Path)) else next(d.glob("*.mp4"))
            self.assertEqual(run("core.cli", "probe", "--source", src, "--id", "demo", "--out", tl).returncode, 0)
            plan = lambda ch, out: run("core.cli", "plan", "--source", src, "--timeline", tl, "--channel", ch, "--offline-only", "--run", out)
            r = plan("local", run_dir)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertEqual(run("core.cli", "cut", "--source", src, "--timeline", tl, "--run", run_dir, "--media", d / "media").returncode, 0)
            r = run("core.cli", "card", "--run", run_dir, "--win", "w0001")
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            r = plan("gemini-antigravity", d / "no")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("OFFLINE", r.stderr + r.stdout)

    def test_git_still_blocked(self):
        code = "from core import workplan; import subprocess; workplan.install_network_block(); subprocess.run(['git', '--version'])"
        r = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, capture_output=True, text=True)
        self.assertIn("OfflineBlocked", r.stderr)


class Build(unittest.TestCase):
    def test_packed_version(self):
        with tempfile.TemporaryDirectory() as d:
            here = Path(d)
            (here / "a.py").write_text("x = 1\n")
            (here / draft_meta.BUILD).write_text(json.dumps(dict(commit="abc", modified=False, content=draft_meta.content(here))))
            got = lambda: draft_meta.core_build.__wrapped__()
            with mock.patch.object(draft_meta, "__file__", str(here / "draft_meta.py")):
                self.assertEqual(got(), dict(commit="abc", modified=False))
                (here / "a.py").write_text("x = 2\n")
                self.assertEqual(got(), dict(commit="abc", modified=True))


class Doctor(unittest.TestCase):
    ROW = dict(name="甲", need="必需", ok=True, found="1.0", without="影响甲", fix="装甲")

    def test_words(self):
        self.assertIn("都齐了", doctor.show([self.ROW]))
        self.assertNotIn("影响甲", doctor.show([self.ROW]))
        soft = doctor.show([self.ROW, self.ROW | dict(name="乙", need="看片要用", ok=False)])
        self.assertIn("还缺：乙", soft)
        self.assertIn("装甲", soft)
        self.assertIn("还不能开始，先补：甲", doctor.show([self.ROW | dict(ok=False)]))

    def test_exit_code(self):
        for ok, need, code in ((True, "必需", 0), (False, "必需", 1), (False, "可选", 0)):
            with mock.patch.object(doctor, "check", return_value=[self.ROW | dict(ok=ok, need=need)]), mock.patch("builtins.print"):
                self.assertEqual(doctor.main([]), code)

    def test_asks_only_the_chosen_ai(self):
        for ai, codex, gemini, want in (("gemini", None, (True, "1"), {"Gemini（Antigravity）": "看片要用"}), ("codex", (False, "没有"), None, {"Codex": "看片要用"}),
                                        (None, (False, "没有"), (True, "1"), {"Codex": "可选", "Gemini（Antigravity）": "看片要用"}),
                                        (None, (False, "没有"), (False, "没有"), {"Codex": "看片要用", "Gemini（Antigravity）": "看片要用"})):
            def probe(got):
                return mock.Mock(return_value=got, side_effect=None if got else AssertionError("不该查这一家"))
            fake = {k: (doctor.AIS[k][0], probe(v), "装") for k, v in dict(codex=codex, gemini=gemini).items()}
            with mock.patch.object(doctor, "AIS", fake), mock.patch.object(doctor, "has", return_value=True):
                self.assertEqual({r["name"]: r["need"] for r in doctor.check(ai=ai) if r["name"] in ("Codex", "Gemini（Antigravity）")}, want)
        with mock.patch("builtins.print"):
            self.assertEqual(doctor.main(["--ai", "别家"]), 2)

    def test_missing_command(self):
        self.assertIsNone(doctor.ask("没有这个命令"))


if __name__ == "__main__":
    unittest.main()

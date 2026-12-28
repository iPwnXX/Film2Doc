"""压缩后没重读规则，底座的命令都先停下，不管是查还是交；没有那份小脚本的照常放行；小脚本出错、没查成的，也停下。"""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import cli


class RereadGate(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.env = dict(KIT=str(self.d), RUN=str(self.d / "run"), OBS=str(self.d / "obs"))

    def go(self, *arg, **env):
        with mock.patch.dict(os.environ, self.env | env), contextlib.redirect_stdout(io.StringIO()) as o, contextlib.redirect_stderr(io.StringIO()):
            return cli.main([str(self.d / "没有") if x == "RUN" else x for x in arg]), o.getvalue()

    def script(self, code):
        (self.d / "window.py").write_text(f"import sys\nassert sys.argv[1:] == ['gate']\nprint('先重读')\nsys.exit({code})\n")

    CMDS = (["facematch", "--run", "RUN", "--skip", "x"], ["decide", "--run", "RUN", "--same", "w0001-p1", "w0002-p1", "--reason", "r", "--by", "b"],
            ["lives", "--run", "RUN", "--file", "x"], ["summary", "--run", "RUN", "--file", "x"],
            ["lives", "--run", "RUN"], ["status", "--run", "RUN"], ["recall", "--run", "RUN", "x"])  # 只查不交的也停：压缩后先凭摘要做，等交时才拦就晚了

    def test_stops_both(self):
        self.script(4)
        for c in self.CMDS:
            self.assertEqual(self.go(*c), (4, "先重读\n"))

    def test_not_checked_is_not_passed(self):
        self.script(5)
        self.assertEqual(self.go("status", "--run", "RUN"), (4, "先重读\n"))
        self.script("1 / 0")
        code, out = self.go("status", "--run", "RUN")
        self.assertEqual((code, "没查成" in out, "ZeroDivisionError" in out), (4, True, True))

    def test_called_by_our_own_scripts(self):
        """开窗小脚本自己查过才来调底座，后台准备和看片无关：都带着 GATE_DONE，不再问。"""
        self.script(4)
        for c in self.CMDS[:4]:
            with self.assertRaises(FileNotFoundError):
                self.go(*c, GATE_DONE="1")

    def test_seal_asks_for_the_times_again(self):
        """封存前先重出压缩记录表；那一步出错也不耽误封存往下走。"""
        (self.d / "window.py").write_text("import sys\nfrom pathlib import Path\n\nif sys.argv[1:] == ['gate']: sys.exit()\nPath(__file__).with_name('叫过').write_text(' '.join(sys.argv[1:]))\nsys.exit(1)\n")
        with self.assertRaises(FileNotFoundError):
            self.go("seal", "--run", "RUN", "--out", str(self.d / "out"))
        self.assertEqual((self.d / "叫过").read_text(), "times --again")

    def test_lets_through(self):
        for code in (None, 0, 2):
            if code is not None:
                self.script(code)
            for c in self.CMDS[:5]:
                with self.assertRaises(FileNotFoundError):  # 往下走到找运行目录这一步，说明没拦
                    self.go(*c)
        self.script(4)
        for c in self.CMDS[:5]:
            with self.assertRaises(FileNotFoundError):
                self.go(*c, KIT="")


if __name__ == "__main__":
    unittest.main()

"""看片途中清拼图：只删早就交卷的窗、有取图记录、交卷前画的普通拼图。"""
import datetime
import json
import os
import tempfile
import unittest
from pathlib import Path

from core import tidy
from core.common import HarnessError, file_sha, jsonl, read_jsonl


class Early(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        d = self.d = Path(t.name)
        for x in ("run", "obs", "media/sheets", "media/close"):
            (d / x).mkdir(parents=True)
        (d / "clip.mp4").write_bytes(b"film")
        sha = file_sha(d / "clip.mp4")
        (d / "tl.json").write_text(json.dumps(dict(sha256=sha, source_id="S")))
        (d / "run/workplan.json").write_text(json.dumps(dict(source_sha256=sha)))
        at = lambda k: datetime.datetime.fromtimestamp(1_000_000 + 100 * k).astimezone().isoformat()
        rows = [dict(win_id=f"w000{k}", status="done", at=at(k)) for k in range(1, 6)] + [dict(win_id="w0006", status="todo")]
        (d / "run/coverage.jsonl").write_text(jsonl(rows))
        self.index = []
        for k in range(1, 7):
            self.pic(f"w000{k}_cut.png", f"w000{k}", 100 * k - 50)

    def pic(self, name, win, at, source="S", record=True, where="sheets"):
        p = self.d / "media" / where / name
        p.write_bytes(name.encode())
        os.utime(p, (1_000_000 + at,) * 2)
        if record:
            self.index.append(dict(sheet=name, name=name[:-4], win_id=win, source_id=source, source_ms=1))
            (self.d / "media/sheets/index.jsonl").write_text(jsonl(self.index))

    def go(self, **k):
        d = self.d
        return tidy.early(d / "clip.mp4", d / "tl.json", d / "run", d / "media", d / "obs", **k)

    def have(self):
        return {p.name for p in (self.d / "media").rglob("*.png")}

    def test_only_old_plain_sheets(self):
        self.pic("w0001_again.png", "w0001", 450)            # 交卷以后又画的，可能正在看
        self.pic("w0001_other.png", "w0001", 10, source="X")  # 别的片源
        self.pic("w0001_lost.png", "w0001", 10, record=False)
        self.pic("cast.png", None, 10)
        self.pic("M1.png", None, 10, record=False, where="close")
        before = self.have()
        self.assertEqual(self.go(dry=True)["cleared"], 2)
        self.assertEqual(self.have(), before)
        self.assertFalse((self.d / "obs" / tidy.EARLY).exists())
        index = (self.d / "media/sheets/index.jsonl").read_bytes()
        self.assertEqual(self.go()["cleared"], 2)
        self.assertEqual(before - self.have(), {"w0001_cut.png", "w0002_cut.png"})
        self.assertEqual((self.d / "media/sheets/index.jsonl").read_bytes(), index)
        log = read_jsonl(self.d / "obs" / tidy.EARLY)
        self.assertEqual([(r["file"], r["cells"][0]["win_id"]) for r in log], [("sheets/w0001_cut.png", "w0001"), ("sheets/w0002_cut.png", "w0002")])
        self.assertFalse((self.d / "obs" / tidy.LOG).exists())  # 有了它，收尾时就不会再清
        self.assertEqual(self.go()["cleared"], 0)
        self.assertEqual(len(read_jsonl(self.d / "obs" / tidy.EARLY)), 2)
        self.assertEqual(self.go(keep=1)["cleared"], 2)
        self.assertEqual(len(read_jsonl(self.d / "obs" / tidy.EARLY)), 4)

    def test_refuses(self):
        before = self.have()
        with self.assertRaises(HarnessError):
            self.go(keep=0)
        (self.d / "clip.mp4").write_bytes(b"part")  # 逐窗放出来的那份还不完整
        with self.assertRaises(HarnessError):
            self.go()
        self.assertEqual(self.have(), before)


if __name__ == "__main__":
    unittest.main()

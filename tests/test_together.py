"""几条命令同时往同一份登记表里写：不坏行、不丢行，也不留临时文件。"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from core import common

ROOT = Path(common.__file__).parents[1]
ADD = "import sys; from core import common\nfor k in range(15): common.add_rows(sys.argv[1], [dict(name=f'{sys.argv[2]}-{k}', note='x' * 300)], lambda r: r['name'] != '旧')"
SAME = "import sys; from core import common\nfor k in range(60): common.atomic_write(sys.argv[1], sys.argv[2] * int(sys.argv[2]) * 4000)"


class Together(unittest.TestCase):
    def go(self, code, f, n):
        ps = [subprocess.Popen([sys.executable, "-B", "-c", code, str(f), str(i)], cwd=ROOT, stderr=subprocess.PIPE, text=True) for i in range(1, n + 1)]
        for p in ps:
            err = p.communicate()[1]
            self.assertEqual(p.returncode, 0, err)
        self.assertEqual(list(f.parent.glob(".*.tmp")), [])

    def test_no_row_is_lost(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "index.jsonl"
            f.write_text(common.jsonl([dict(name="旧"), *(dict(name=f"o{k}", note="y" * 200) for k in range(500))]))
            self.go(ADD, f, 6)
            got = [r["name"] for r in common.read_jsonl(f)]
            self.assertEqual(sorted(got), sorted([f"o{k}" for k in range(500)] + [f"{i}-{k}" for i in range(1, 7) for k in range(15)]))

    def test_whole_file_is_from_one_writer(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "a.json"
            self.go(SAME, f, 6)
            got = f.read_text()
            self.assertEqual((len(set(got)), len(got)), (1, int(got[0]) * 4000))
            self.assertEqual(f.stat().st_mode & 0o777, common.MODE)


if __name__ == "__main__":
    unittest.main()

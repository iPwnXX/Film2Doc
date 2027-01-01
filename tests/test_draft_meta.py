"""底稿版本：新底稿自带版本号；旧的只读可转换；不认识的报错；改了字段必须升版本。"""
import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import cli, common, draft_meta, gates, schema, unsure, workplan
from tests.helpers import good, send, make_plan


class Bump(unittest.TestCase):
    def test_field_change_needs_new_version(self):
        now = draft_meta.fingerprint()
        self.assertEqual(draft_meta.HISTORY[schema.FORMAT], now,
                         f"底稿字段规则变了，却没升版本。请按 core/format-version.md 升 FORMAT 并记下新指纹 {now}")
        self.assertEqual(sorted(draft_meta.HISTORY), list(range(1, schema.FORMAT + 1)))
        prints = [x for x in draft_meta.HISTORY.values() if x]
        self.assertEqual(len(prints), len(set(prints)))

    def test_every_version_is_documented(self):
        text = (Path(schema.__file__).parent / "format-version.md").read_text(encoding="utf-8")
        self.assertEqual([int(x) for x in re.findall(r"^## 第 (\d+) 版", text, re.M)], sorted(draft_meta.HISTORY, reverse=True))

    def test_fingerprint_sees_any_change(self):
        now = draft_meta.fingerprint()
        for table, change in (("COMMON", dict(extra=str)), ("PERSON", dict(extra=str)), ("ENTITY", dict(note=float)), ("REQUIRED", dict(shot=())), ("REVISION", dict(op=("edit",)))):
            with mock.patch.dict(getattr(schema, table), change):
                self.assertNotEqual(draft_meta.fingerprint(), now, table)


class Draft(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name) / "run"
        self.p = make_plan("openai-responses", 60_000)

    def files(self):
        return {str(p): p.read_bytes() for p in self.d.rglob("*") if p.is_file() and p.name != ".lock"}

    def fill(self):
        with gates.Ledger(self.d, self.p) as g:
            self.assertEqual(send(g, good(self.p, self.p["windows"][0]))["status"], "done")
            return g.audit()

    def test_new_draft_carries_version(self):
        a = self.fill()
        m = common.load_json(self.d / "meta.json")
        self.assertEqual((m["format_version"], m["rules_version"]), (schema.FORMAT, workplan.RULES))
        self.assertTrue(m["created_at"] and m["built_with"][0]["commit"])
        self.assertEqual((a["meta"]["format_version"], a["meta"]["latest"]), (schema.FORMAT,) * 2)
        with gates.Ledger(self.d):  # 再打开不改动
            self.assertEqual(common.load_json(self.d / "meta.json"), m)
        with mock.patch.object(draft_meta, "core_build", lambda: dict(commit="f" * 40, modified=False)), gates.Ledger(self.d):
            pass
        n = common.load_json(self.d / "meta.json")
        self.assertEqual((n["created_at"], len(n["built_with"])), (m["created_at"], 2))  # 换了底座代码，添一笔

    def test_old_draft_is_read_only(self):
        self.fill()
        (self.d / "meta.json").unlink()
        before = self.files()
        with gates.Ledger(self.d) as g:
            self.assertTrue(g.legacy)
            self.assertEqual(g.audit()["meta"]["format_version"], 1)
            with self.assertRaises(common.LedgerError):
                send(g, good(self.p, self.p["windows"][0]))
        draft_meta.stamp(self.d, 6)
        self.assertEqual(self.files(), before)  # 不补写

    def test_draft_of_the_last_strict_rules_goes_on(self):
        """第 9 版规则写到一半的底稿，换上新程序接着写；已收下的不变。更旧的仍只能看。"""
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "run"
            p = {k: v for k, v in make_plan(duration_ms=700_000).items() if k != "plan_sha256"} | dict(rules=workplan.WRITABLE)
            p["plan_sha256"] = common.sha(common.canonical(p))
            with gates.Ledger(d, p) as g:
                self.assertEqual(send(g, good(p, p["windows"][0]))["status"], "done")
            first = (d / "receipts/w0001.json").read_bytes()
            with gates.Ledger(d) as g:
                self.assertFalse(g.legacy)
                self.assertEqual(send(g, good(p, p["windows"][1]))["status"], "done")
            self.assertEqual((d / "receipts/w0001.json").read_bytes(), first)
        self.assertTrue(draft_meta.check_rules(dict(rules=workplan.WRITABLE - 1)))

    def test_format_4_goes_on_and_is_marked_when_a_window_is_taken(self):
        p = make_plan(duration_ms=700_000)
        with gates.Ledger(self.d, p) as g:
            self.assertEqual(send(g, good(p, p["windows"][0]))["status"], "done")
        m = common.load_json(self.d / "meta.json") | dict(format_version=schema.WRITABLE)
        common.dump_json(self.d / "meta.json", m)
        first = (self.d / "receipts/w0001.json").read_bytes(), (self.d / "parts/w0001.jsonl").read_bytes()
        with gates.Ledger(self.d) as g:
            self.assertFalse(g.legacy)
            g.audit()
        self.assertEqual(common.load_json(self.d / "meta.json"), m)  # 只看不改版本
        with gates.Ledger(self.d) as g:
            sub = good(p, p["windows"][1])
            next(e for e in sub["events"] if e["track"] == "speech")["evidence"] = ["heard", "subtitle"]
            self.assertEqual(send(g, sub)["status"], "done")
            self.assertEqual(g.audit()["format_issues"], [])
        n = common.load_json(self.d / "meta.json")
        self.assertEqual((n["format_version"], n["upgraded"][0]["from"]), (schema.FORMAT, schema.WRITABLE))
        self.assertEqual(first, ((self.d / "receipts/w0001.json").read_bytes(), (self.d / "parts/w0001.jsonl").read_bytes()))

    def test_unknown_version_is_refused(self):
        self.fill()
        m = common.load_json(self.d / "meta.json")
        for v in (schema.FORMAT + 1, 0, None, "2", True):
            common.dump_json(self.d / "meta.json", m | dict(format_version=v))
            before = self.files()
            for f in (lambda: gates.Ledger(self.d), lambda: unsure.collect(self.d), lambda: schema.convert_run(self.d, self.d.parent / "out")):
                with self.assertRaises(common.HarnessError) as e:
                    f()
                self.assertEqual(e.exception.code, "DRAFT_VERSION")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(["status", "--run", str(self.d)]), 1)
            self.assertEqual(self.files(), before)
        with self.assertRaises(common.HarnessError):
            draft_meta.check_rules(dict(rules=workplan.RULES + 1))

    def test_convert_stamps_the_copy_only(self):
        self.fill()
        with self.assertRaises(common.HarnessError) as e:
            schema.convert_run(self.d, self.d.parent / "out")
        self.assertEqual(e.exception.code, "CONVERT_NOT_NEEDED")
        (self.d / "meta.json").unlink()
        before = self.files()
        schema.convert_run(self.d, self.d.parent / "out")
        m = json.loads((self.d.parent / "out/meta.json").read_text())
        self.assertEqual((m["format_version"], m["converted_from"]), (schema.FORMAT, 1))
        self.assertEqual(self.files(), before)


if __name__ == "__main__":
    unittest.main()

"""某一窗没听到声音：先欠着往下看，补听补交之前不能封存。"""
import tempfile
import unittest
from pathlib import Path

from core import common, gates
from tests.helpers import MODEL, clone, codes, good, make_plan, send

WHY = "试了 4 次，工具都说没收到声音"


def deaf(plan, w, **k):
    """没听到声音的答卷：只有画面读取，台词照转写写。"""
    s = good(plan, w)
    for r in s["reads"]:
        r.pop("audio", None)
        r["modalities"] = ["frames"]
    for e in s["events"]:
        if e["track"] == "speech":
            e["evidence"] = ["asr"]
    return s | dict(no_audio=WHY) | k


class Late(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d, self.plan = Path(t.name) / "run", make_plan(duration_ms=900_000)
        self.wins = self.plan["windows"]
        self.assertGreater(len(self.wins), 2)

    def test_owe_then_repay(self):
        a, b = self.wins[:2]
        with gates.Ledger(self.d, self.plan) as g:
            r = send(g, deaf(self.plan, a))
            self.assertEqual((r["status"], codes(r, "notice")), ("done", {"AUDIO_OWED"}), r["issues"])
            self.assertEqual(g.issue(b["win_id"])["no_audio"]["wins"], [a["win_id"]])
            for w in self.wins[1:]:
                self.assertEqual(send(g, good(self.plan, w))["status"], "done")
            s = g.audit()
            self.assertEqual((s["owed_audio"], s["complete"], s["pending"]), ([a["win_id"]], False, []))
            row = common.read_jsonl(self.d / "coverage.jsonl")[0]
            self.assertEqual((row["no_audio"], bool(row["gaps"]["audio"])), (WHY, True))
            before = {e["id"]: e for e in common.read_jsonl(self.d / "parts" / f"{a['win_id']}.jsonl")}

            new = good(self.plan, a)
            line = next(e for e in new["events"] if e["track"] == "speech")
            line["text"] = "heard it properly this time"
            new["events"].append(dict(track="sound", start_ms=4000, end_ms=5000, observation="门铃响", kind="effect", loudness="clear", diegetic="diegetic", evidence=["heard"], **MODEL))
            with self.assertRaisesRegex(common.LedgerError, "no_audio"):
                g.late(new | dict(no_audio=WHY), "没变")
            with self.assertRaisesRegex(common.LedgerError, "重看"):
                g.late(new, "")
            self.assertEqual(g.late(deaf(self.plan, a) | dict(no_audio=None), "没变")["status"], "partial")  # 仍然没有声音
            got = g.late(new, "重看了第一句，说话人没变")
            self.assertEqual(got["status"], "done", got)
            self.assertEqual((got["status"], got["owed"], len(got["added"]), got["dropped"]), ("done", [], 1, []), got)
            after = {e["id"]: e for e in common.read_jsonl(self.d / "tracks" / "speech.jsonl")}
            self.assertTrue(any(e["text"] == line["text"] and i in before for i, e in after.items()))  # 编号没变
            self.assertTrue(any(e["observation"] == "门铃响" for e in common.read_jsonl(self.d / "tracks" / "sound.jsonl")))
            s = g.audit()
            self.assertEqual((s["owed_audio"], s["late_audio"], s["pending"]), ([], [a["win_id"]], []))
            self.assertEqual(before, {e["id"]: e for e in common.read_jsonl(self.d / "parts" / f"{a['win_id']}.jsonl")})  # 原来那份还在
            self.assertEqual(common.read_jsonl(self.d / "coverage.jsonl")[0]["late_audio"]["why"], WHY)
            with self.assertRaisesRegex(common.LedgerError, "没有欠着"):
                g.late(new, "没变")

    def test_not_a_shortcut(self):
        a, z = self.wins[0], self.wins[-1]
        bad = lambda w, **k: codes(gates.check(self.plan, w["win_id"], deaf(self.plan, w, **k)), "error")
        self.assertIn("NO_AUDIO_REASON", bad(a, no_audio=""))
        self.assertIn("NO_AUDIO_LAST", bad(z))
        s = deaf(self.plan, a)
        s["events"][1]["evidence"] = ["heard"]
        self.assertIn("NO_AUDIO_HEARD", codes(gates.check(self.plan, a["win_id"], s), "error"))
        s = good(self.plan, a) | dict(no_audio=WHY)
        self.assertIn("NO_AUDIO_READ", codes(gates.check(self.plan, a["win_id"], s), "error"))
        s = clone(deaf(self.plan, a))
        s.pop("no_audio")
        self.assertIn("NO_AUDIO", codes(gates.check(self.plan, a["win_id"], s)))  # 不说明就照旧不收

    def test_wav_only_channel(self):
        """看拼图、声音代听的渠道：没听到时 reads 可以是空的。"""
        from core import workplan
        c = next(k for k, v in workplan.CHANNELS.items() if v["media"] == "wav")
        p = make_plan(c, duration_ms=900_000)
        s = deaf(p, p["windows"][0]) | dict(reads=[])
        v = gates.check(p, "w0001", s)
        self.assertEqual(v["status"], "done", v["issues"])


if __name__ == "__main__":
    unittest.main()

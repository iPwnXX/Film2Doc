"""收尾时能做的：拆开漏拆的镜头、回头看嘴形；回放和合成声怎么提醒、怎么避开。"""
import json
import tempfile
import unittest
from pathlib import Path

from core import cast, common, gates, schema
from tests.helpers import good, make_plan, seal, send


class Split(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name) / "01_底稿"
        self.plan = make_plan(duration_ms=60_000)
        with gates.Ledger(self.d, self.plan) as g:
            for w in self.plan["windows"]:
                g.issue(w["win_id"])
                self.assertEqual(send(g, good(self.plan, w))["status"], "done")
            self.shot = next(e for e in g._rows().values() if e["track"] == "shot" and e["end_ms"] - e["start_ms"] > 4000)
            self.org = g._receipt(self.shot["win_id"])["origin_ms"]
        self.tracks = (self.d / "tracks/shot.jsonl").read_bytes()

    def go(self, **k):
        mid = round(self.shot["start_ms"] - self.org + 2000)
        with gates.Ledger(self.d) as g:
            return g.split(dict(id=self.shot["id"], at=mid, shots=[dict(observation="{老人} 在门口"), dict(observation="换到屋里", shot_size="近景")], why="两帧之间机位换了") | k)

    def test_split(self):
        r = self.go()
        a, b = r["after"], r["ext"]["split"][0]
        self.assertEqual((a["start_ms"], a["end_ms"], b["start_ms"], b["end_ms"]), (self.shot["start_ms"], self.shot["start_ms"] + 2000, self.shot["start_ms"] + 2000, self.shot["end_ms"]))
        self.assertEqual((a["observation"], r["before"]["observation"]), ("老人 在门口", self.shot["observation"]))
        self.assertEqual((self.d / "tracks/shot.jsonl").read_bytes(), self.tracks)  # 原稿不动
        self.assertEqual(schema.check_run(self.d), [])
        with self.assertRaises(common.LedgerError) as e:
            self.go()
        self.assertEqual(e.exception.code, "SPLIT_TWICE")

    def test_two_missed_cuts(self):
        t = round(self.shot["start_ms"] - self.org)
        r = self.go(at=[t + 1000, t + 3000], shots=[dict(observation=x) for x in "甲乙丙"])
        self.assertEqual(len(r["ext"]["split"]), 2)

    def test_bad_input_is_not_saved(self):
        for k in (dict(id="没有"), dict(at=-5), dict(at="1"), dict(shots=[dict(observation="只有一段")]), dict(shots=[dict(observation=""), dict(observation="乙")]), dict(why=""),
                  dict(shots=[dict(observation="甲", start_ms=1), dict(observation="乙")]), dict(shots=[dict(observation="甲", on_screen="老人"), dict(observation="乙")])):
            with self.assertRaises(common.HarnessError, msg=k):
                self.go(**k)
        self.assertFalse((self.d / "revisions.jsonl").exists())

    def test_not_after_sealing(self):
        seal(self.d)
        with self.assertRaises(common.LedgerError) as e:
            self.go()
        self.assertEqual(e.exception.code, "SEALED")

    def test_handwritten_split_must_join(self):
        r = dict(id="r1", target_id="e", op="edit", reason="x", after=dict(start_ms=0, end_ms=5, observation="甲"), ext=dict(split=[dict(start_ms=6, end_ms=9, observation="乙")]))
        self.assertEqual([x["code"] for x in schema.check_revisions([r])], ["REVISION_SPLIT"])

    def test_any_window_after_the_end(self):
        """全部看完以后，看嘴形的工具前面哪一窗都能用；存脸的照旧不行。"""
        with gates.Ledger(self.d) as g:
            first = next(iter(g.wins))
            self.assertEqual(g.current(first, after=True)["win_id"], first)
            for k in (dict(), dict(after=True)):
                with self.assertRaises(common.LedgerError):
                    g.current(first if not k else "w9999", **k)


class WhereItComesFrom(unittest.TestCase):
    def test_replay_is_said_in_the_line(self):
        shot = dict(track="shot", start_ms=0, end_ms=5000, observation="屏幕上回放昨晚的画面")
        say = lambda a, b, **k: dict(track="speech", start_ms=a, end_ms=b, text="走吧", visibility="on") | k
        rows = [shot, say(100, 900), say(1000, 2000, speaker_note="回放：昨晚门口那次"), say(2000, 3000, visibility="off"), say(4900, 6000), say(7000, 8000)]
        self.assertEqual(len(schema.replayed(rows)), 1)
        self.assertEqual(schema.replayed(rows[1:]), [])
        rep = gates._Report()
        gates._check_fields(rep, rows)
        self.assertEqual([i["level"] for i in rep.issues if i["code"] == "REPLAY_UNSAID"], ["notice"])

    def test_same_face_is_linked_not_merged(self):
        """看的时候写在 relations 里，或收尾时裁决成长得一样：两边都连上，仍是两个人；改判成普通的“不是同一人”就断开。"""
        man = lambda i, name, **k: dict(id=i, type="person", name=name, level="name", seen=[dict(ms=1)]) | k
        people = dict(w0001=[man("p1", "甲"), man("p2", "乙")], w0002=[man("p1", "丙", relations=[{"to": "w0001-p1", "is": cast.TWIN, "from": "seen", "what": "脸一样"}])])
        rule = dict(a="w0001-p2", b="w0002-p1", verdict="different", reason="两个身份", by="x", face="same")
        ties = lambda *d: {p["name"]: sorted(r["to"] for r in p.get("relations") or ()) for p in cast.resolve(people, decisions=d)["people"]}
        self.assertEqual(ties(), dict(甲=["w0002-p1"], 乙=[], 丙=["w0001-p1"]))
        self.assertEqual(ties(rule), dict(甲=["w0002-p1"], 乙=["w0002-p1"], 丙=["w0001-p1", "w0001-p2"]))
        self.assertEqual(ties(rule, {k: v for k, v in rule.items() if k != "face"}), ties())

    def test_made_voice_is_no_sample(self):
        row = lambda i, a, **k: dict(track="speech", id=i, win_id="w1", kind="dialogue", speaker_id="p1", start_ms=a, end_ms=a + 3000, text=i) | k
        rows = [row("真", 0), row("机器", 5000, speaker_note="电话机器人用合成音念的通知"), row("注在别处", 10_000, ext=dict(note="电子声，不是他本人的声音")), row("夹着噪声", 15_000, uncertain_note="不是本人就是他弟弟")]
        self.assertEqual(cast.voice_clips(rows), dict(p1=[[0, 3000], [15_000, 18_000]]))


if __name__ == "__main__":
    unittest.main()

"""拿不准是谁说的：可以标，但要交代清楚；跨窗合并时不当成新人物；能列成给人看的清单。"""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from core import cast, cli, common, contact_sheet, gates, schema, unsure
from tests.helpers import MODEL, codes, good, send, make_plan

NOTE = "全程画外，两个女声相近，前后没有称呼"
TALK = dict(track="speech", start_ms=0, end_ms=1500, text="Oscar left his kite at the station!", kind="dialogue", **MODEL)
UNSURE = TALK | dict(speaker_id="unknown", visibility="off", speaker_note=NOTE)


class Rules(unittest.TestCase):
    def bad(self, e):
        return {c for c, _, _ in schema.check_event(e)}

    def test_marking_is_allowed(self):
        self.assertEqual(self.bad(UNSURE), set())  # 没有候选也收
        self.assertEqual(self.bad(UNSURE | dict(candidates=["p2", "p1"])), set())
        self.assertEqual(self.bad(TALK | dict(speaker_id="multi", speaker_note="三四个女生一起尖叫", visibility="on")), set())
        self.assertEqual(self.bad(TALK | dict(speaker_id="p1")), set())  # 写定的不受影响

    def test_not_a_lazy_exit(self):
        for note in (None, "", "……"):
            self.assertIn("SPEAKER_NO_REASON", self.bad(UNSURE | dict(speaker_note=note)), note)
        self.assertIn("SPEAKER_IN_PICTURE", self.bad(UNSURE | dict(visibility="on")))
        self.assertIn("FIELD_MISSING", self.bad({k: v for k, v in UNSURE.items() if k != "visibility"}))
        self.assertIn("SPEAKER_MIXED", self.bad(TALK | dict(speaker_id="p1", candidates=["p2"])))
        self.assertIn("FIELD_VALUE", self.bad(TALK | dict(speaker_id="multi", speaker_note=NOTE, candidates=["p1"])))

    def test_not_a_person(self):
        self.assertEqual(cast.check_people([], [UNSURE, TALK | dict(speaker_id="multi")], 60_000), [])
        self.assertEqual([c for c, _ in cast.check_people([], [UNSURE | dict(candidates=["p2"])], 60_000)], ["PERSON_UNLISTED"])  # 候选要登记过
        self.assertEqual(schema.check_entities(dict(entities=[]), [UNSURE, TALK | dict(speaker_id="multi")]), [])
        rows = [dict(TALK, win_id="w0001", speaker_id=x) for x in schema.NOBODY]
        self.assertEqual(cast.voice_clips(rows), {})
        self.assertEqual(contact_sheet.picture_role("multi", ["p1"]), "unknown")

    def test_old_draft(self):
        e = schema.convert_event(TALK | dict(speaker_id="unknown"))
        self.assertEqual((self.bad(e), e["speaker_note"], e["speaker_id"]), (set(), "原稿没写原因", "unknown"))


class Merge(unittest.TestCase):
    def setUp(self):
        self.p = make_plan("openai-responses", 478_000)
        self.seam = self.p["windows"][1]["assign_start_ms"]

    def merged(self, first, second, at=0):
        """同一句话落在重叠区，两窗各记一条。"""
        parts, people = {}, {}
        for w, k in zip(self.p["windows"], (first, second)):
            parts[w["win_id"]] = [dict(TALK, id=w["win_id"] + "-sp", win_id=w["win_id"], start_ms=self.seam + at, end_ms=self.seam + at + 800, _cut_start=False, _cut_end=False, **k)]
            people[w["win_id"]] = [dict(id="p1", type="voice"), dict(id="p2", type="voice")]
        ev, _, book = gates.align(self.p, parts, people)
        self.assertEqual(len(ev), 1)
        return ev[0], book

    def test_known_beats_unsure(self):
        un, me = dict(speaker_id="unknown", speaker_note=NOTE, visibility="off", candidates=["p2"]), dict(speaker_id="p1", visibility="on")
        for at in (-600, 200):  # 接缝前听前一窗、接缝后听后一窗，都不能让“不确定”盖掉已认出的人
            self.assertEqual([self.merged(un, me, at)[0].get(k) for k in ("speaker_id", "visibility", "speaker_note", "candidates")], ["w0002-p1", "on", None, None])
            self.assertEqual([self.merged(me, un, at)[0].get(k) for k in ("speaker_id", "visibility", "speaker_note", "candidates")], ["w0001-p1", "on", None, None])

    def test_two_people_for_one_line(self):
        """两窗把同一句话记给了两个人：用听全的那一份，标出来，不把两个人并到一起。"""
        w1, w2 = (w["win_id"] for w in self.p["windows"][:2])
        row = lambda w, t, a, b, **k: dict(TALK, id=w + "-sp", win_id=w, text=t, start_ms=self.seam + a, end_ms=self.seam + b, visibility="off", **k)
        for cut, text, name in ((True, "Hank?", "p2"), (False, "Hank? Are you there?", "p1")):
            parts = {w1: [row(w1, "Hank? Are you there?", -300, 300, speaker_id="p1", _cut_start=False, _cut_end=cut)],
                     w2: [row(w2, "Hank?", 100, 1200, speaker_id="p2", _cut_start=False, _cut_end=False)]}
            people = {w1: [dict(id="p1", type="person"), dict(id="p2", type="person")], w2: [dict(id="p2", type="person", same_as=f"{w1}-p2")]}
            if not cut:
                parts[w1][0].update(start_ms=self.seam - 900, text=text), parts[w2][0].update(start_ms=self.seam - 700, text="Hank? Are you there")
            ev, log, book = gates.align(self.p, parts, people)
            self.assertEqual([(e["text"], e["speaker_id"], e["overlap_unconfirmed"]) for e in ev], [(text, f"{w1}-{name}", True)])
            self.assertEqual((log[0]["reason"], log[0].get("used")), ("speaker_conflict", f"{w2}-sp" if cut else None))
            self.assertEqual(len(book["people"]), 2)

    def test_both_unsure(self):
        un = lambda c: dict(speaker_id="unknown", speaker_note=NOTE, visibility="off", candidates=[c])
        e, book = self.merged(un("p1"), un("p2"))
        self.assertEqual((e["speaker_id"], e["candidates"]), ("unknown", ["w0001-p1", "w0002-p2"]))
        self.assertEqual((book["links"], len(book["people"])), ([], 4))  # 不当成同一人的证据，也没多出人物
        e, _ = self.merged(un("p1"), dict(speaker_id="multi", speaker_note="几个人一起喊", visibility="on"))
        self.assertEqual((e["speaker_id"], e["speaker_note"]), ("multi", "几个人一起喊"))


class Listing(unittest.TestCase):
    def test_list_for_human(self):
        p = make_plan("openai-responses", 60_000)
        s = good(p, p["windows"][0], events=[])
        say = lambda a, b, **k: dict(TALK, start_ms=a, end_ms=b, text=f"line|{a}", **k)
        un = dict(speaker_id="unknown", speaker_note=NOTE, visibility="off")
        s["events"] = [dict(track="shot", start_ms=0, end_ms=60_000, observation="走廊", **MODEL),
                       say(1000, 9000, speaker_id="Ann", visibility="off"), say(10_000, 11_500, candidates=["Ann"], **un), say(12_000, 13_000, speaker_id="multi", speaker_note="几个人一起喊", visibility="on"),
                       say(30_000, 30_500, **un), dict(say(40_000, 50_000, **un), kind="song", loudness="weak", song_sure="sure", lyrics_heard="unclear")]
        s["people"] = [dict(name="Ann", level="role", type="voice", names_heard=["Ann"], since=1500, basis=[dict(ms=1500, **{"from": "heard"}, what="她自称 Ann")])]
        with tempfile.TemporaryDirectory() as d:
            with gates.Ledger(d, p) as g:
                r = send(g, s)
                self.assertEqual(r["status"], "done", r["issues"])
                a = g.audit()
            self.assertTrue(a["complete"], a)  # 有不确定的也算收工
            self.assertEqual({k: a["unsure_speakers"][k] for k in ("lines", "of", "share", "spots", "recheck")}, dict(lines=3, of=4, share=round(3000 / 11_000, 4), spots=2, recheck=[]))
            out = Path(d) / "待看.md"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["unsure", "--run", d, "--source", __file__, "--out", str(out)]), 0)
            text = out.read_text()
            for x in ("共 1 处。另有 1 处很短，已略过。", "## 1. 00:10.0–00:13.0", f"`{Path(__file__).absolute()}`", "要你判断", NOTE, "w0001-p1（Ann）", "line|10000"):
                self.assertIn(x, text)
            self.assertNotIn("line|30000", text)  # 半秒的一句不列
            fix = dict(id="r1", target_id="w0001-sp-0005", op="edit", after=dict(speaker_id="w0001-p1"), reason="owner 看片确认")
            common.atomic_write(Path(d) / "revisions.jsonl", common.jsonl([fix]))
            r = unsure.collect(d)
            self.assertEqual((r["lines"], r["settled"], len(r["spots"])), (2, 1, 1))

    def test_revising_candidates_does_not_resolve_an_unknown_voice(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "tracks/speech.jsonl"
            common.atomic_write(path, common.jsonl([dict(UNSURE, id="a", candidates=["p1"])]))
            before = path.read_bytes()
            fix = dict(target_id="a", op="edit", after=dict(
                speaker_id="unknown", candidates=["p2", "p1"], speaker_note="重听后仍有多人可能"))
            common.atomic_write(Path(d) / "revisions.jsonl", common.jsonl([fix]))
            result = unsure.collect(d)
            self.assertEqual((result["lines"], result["settled"]), (1, 0))
            self.assertEqual(result["share"], 1)
            self.assertEqual(result["spots"], [])
            self.assertEqual(unsure.items(d), ([], 0))
            self.assertEqual(path.read_bytes(), before)

    def test_later_adopted_speaker_counts_even_when_unresolved(self):
        with tempfile.TemporaryDirectory() as d:
            rows = [dict(UNSURE, id="a"), dict(UNSURE, id="b", speaker_id="p1"),
                    dict(UNSURE, id="c"), dict(UNSURE, id="d")]
            common.atomic_write(Path(d) / "tracks/speech.jsonl", common.jsonl(rows))
            def edit(target, speaker, **extra):
                return dict(op="edit", target_id=target, after=dict(speaker_id=speaker, **extra))
            changes = [edit("a", "p1"), edit("a", "multi"), edit("b", "unknown"),
                       dict(edit("b", "p2"), adopt=False), edit("c", "p1"),
                       edit("d", "unknown", ext=dict(role="播报员"))]
            common.atomic_write(Path(d) / "revisions.jsonl", common.jsonl(changes))
            result = unsure.collect(d)
            self.assertEqual((result["lines"], result["roles"], result["settled"]), (2, 1, 1))
            self.assertEqual(result["spots"], [])

    def test_reviewed_unknowns_do_not_trigger_another_window_review(self):
        with tempfile.TemporaryDirectory() as d:
            rows = [dict(UNSURE, id=f"e{i}", win_id="w0001") for i in range(5)]
            common.atomic_write(Path(d) / "tracks/speech.jsonl", common.jsonl(rows))
            changes = [dict(op="edit", target_id=f"e{i}", after=dict(speaker_id="unknown"))
                       for i in range(4)]
            common.atomic_write(Path(d) / "revisions.jsonl", common.jsonl(changes))
            result = unsure.collect(d)
            self.assertEqual((result["lines"], result["share"]), (5, 1))
            self.assertEqual(result["recheck"], [])
            self.assertEqual([e["id"] for e in result["spots"][0]["lines"]], ["e4"])

    def test_mostly_unsure_window_is_pointed_out(self):
        with tempfile.TemporaryDirectory() as d:
            rows = [dict(UNSURE, id=f"e{i}", win_id="w0001", start_ms=i * 9000, end_ms=i * 9000 + 900, speaker_id="unknown" if i < 3 else "p1") for i in range(5)]
            common.atomic_write(Path(d) / "tracks/speech.jsonl", common.jsonl(rows))
            self.assertEqual(unsure.collect(d)["recheck"], ["w0001"])


if __name__ == "__main__":
    unittest.main()

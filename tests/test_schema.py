"""字段写法统一：门禁拦旧写法，三组旧底稿能转成同一种写法且内容不变。"""
import tempfile
import unittest
from pathlib import Path

from core import common, gates, schema, workplan
from tests.helpers import MODEL, SPEECH, clone, codes, good, send, make_plan

T = dict(start_ms=0, end_ms=1000)
OK = dict(
    shot=dict(track="shot", observation="全景", transition_in="cut", on_screen=["p01"], **T, **MODEL),
    speech=SPEECH | dict(track="speech", text="hi", tone="低声", visibility="off", **T),
    visual=dict(track="visual", observation="挥手", kind="action", participants=["p01"], **T, **MODEL),
    sound=dict(track="sound", observation="门响", kind="effect", loudness="weak", diegetic="diegetic", **T, **MODEL))


class Fields(unittest.TestCase):
    def bad(self, track, code, field, **change):
        e = {k: v for k, v in (OK[track] | change).items() if v is not ...}
        self.assertIn((code, field), [(c, f) for c, f, _ in schema.check_event(e)], e)

    def test_good_events_pass(self):
        for e in OK.values():
            self.assertEqual(schema.check_event(e), [])

    def test_old_spellings_are_rejected(self):
        self.bad("speech", "FIELD_VALUE", "kind", kind="singing")
        self.bad("speech", "FIELD_UNKNOWN", "delivery", delivery="song")
        self.bad("speech", "FIELD_UNKNOWN", "speaker_visibility", speaker_visibility="on")
        self.bad("visual", "FIELD_UNKNOWN", "category", category="action")
        self.bad("shot", "FIELD_UNKNOWN", "anchor_id", anchor_id="c001")
        for v in (True, False, None, "yes"):
            self.bad("sound", "FIELD_VALUE", "diegetic", diegetic=v)

    def test_required_and_types(self):
        for t, f in (("speech", "speaker_id"), ("speech", "kind"), ("sound", "diegetic"), ("visual", "kind"), ("shot", "tol_ms")):
            self.bad(t, "FIELD_MISSING", f, **{f: ...})
        self.bad("speech", "FIELD_VALUE", "speaker_id", speaker_id=" ")
        self.bad("shot", "FIELD_VALUE", "tol_ms", tol_ms=True)
        self.bad("shot", "FIELD_VALUE", "anchor_ids", anchor_ids=None)
        self.bad("shot", "FIELD_MISSING", "anchor_ids", time_source="anchor")
        self.bad("visual", "FIELD_MISSING", "text", kind="on_screen_text")

    def test_gate_returns_the_window(self):
        p = make_plan("flash-audio", 50_000)
        w = p["windows"][0]
        self.assertEqual(gates.check(p, w["win_id"], good(p, w))["status"], "done")
        s = good(p, w)
        for e in s["events"]:
            if e["track"] == "speech":
                e["kind"] = "singing"
        v = gates.check(p, w["win_id"], s)
        self.assertEqual(v["status"], "failed")
        self.assertEqual(sum(i["code"] == "FIELD_VALUE" for i in v["issues"]), 1)  # 同一种错只报一条
        s = good(p, w)
        s["events"][0]["ext"] = dict(global_start_ms=1)
        self.assertIn("GLOBAL_FIELD", codes(gates.check(p, w["win_id"], s)))

    def test_every_channel_same_cut_rules(self):
        """切镜依据和镜头连续，各渠道查得一样严。"""
        for ch in workplan.CHANNELS:
            p = make_plan(ch, 50_000, anchors=[dict(anchor_id="c1", ms=9_300, kind="cut")])
            w = p["windows"][0]
            s = good(p, w)
            s["anchors"] = [dict(anchor_id="c1", action="confirm")]
            self.assertIn("CUT_NO_EVIDENCE", codes(gates.check(p, w["win_id"], s)), ch)
            s["events"] = [e for e in s["events"] if e["track"] != "shot"]
            self.assertIn("SHOT_MISSING", codes(gates.check(p, w["win_id"], s)), ch)

    def test_status_checks_people_and_revisions(self):
        with tempfile.TemporaryDirectory() as d:
            p = make_plan("flash-audio", 50_000)
            with gates.Ledger(d, p) as g:
                s = good(p, p["windows"][0])
                next(e for e in s["events"] if e["track"] == "speech")["speaker_id"] = "旁白"
                self.assertEqual(send(g, clone(s))["status"], "failed")  # 用了编号却没登记
                s["people"] = [dict(name="旁白", level="role", type="voice", since=2000, basis=[dict(ms=2000, **{"from": "heard"}, what="全程只有他在讲述")])]
                self.assertEqual(send(g, s)["status"], "done")
                self.assertEqual([e["id"] for e in common.load_json(Path(d) / "entities.json")["entities"]], ["w0001-p1"])
                common.dump_json(Path(d) / "entities.json", dict(entities=[]))
                self.assertEqual([x["code"] for x in g.audit()["format_issues"]], ["ENTITY_UNREGISTERED"])
                g.rebuild()  # 人物表由程序重算，被改坏也能恢复
                self.assertTrue(g.audit()["complete"])
                common.atomic_write(Path(d) / "revisions.jsonl", common.jsonl([dict(id="r1", target_id="没有这条", op="edit", after={}, reason="x")]))
                a = g.audit()
                self.assertEqual([x["code"] for x in a["format_issues"]], ["REVISION_TARGET"])
                self.assertFalse(a["complete"])

    SONG = dict(track="sound", kind="song", observation="手鼓伴唱的插曲", diegetic="non_diegetic", vocals="both", lyrics="上山采蘑菇，把竹篮装满", loudness="clear", song_sure="sure", lyrics_heard="clear", **T, **MODEL)

    def test_background_song(self):
        self.assertEqual(schema.check_event(self.SONG), [])  # 不写情绪、风格和歌手也收
        self.assertEqual(schema.check_event(self.SONG | dict(mood="轻快", style="民谣流行")), [])
        for change, want in ((dict(vocals=...), "vocals"), (dict(lyrics=" "), "lyrics"), (dict(vocals="男"), "vocals")):
            e = {k: v for k, v in (self.SONG | change).items() if v is not ...}
            self.assertEqual({f for _, f, _ in schema.check_event(e)}, {want})
        sung = dict(OK["speech"], kind="song", visibility="on", speaker_id="p1", loudness="clear", song_sure="sure", lyrics_heard="partly")  # 角色自己唱，规则不变
        self.assertEqual(schema.check_event(sung), [])
        self.assertIn("speaker_id", [f for _, f, _ in schema.check_event({k: v for k, v in sung.items() if k != "speaker_id"})])

    def test_song_across_windows_is_one_event(self):
        p = make_plan("flash-audio", 100_000)
        a, b = p["windows"][:2]
        song = lambda w, text, vocals, **k: dict(self.SONG, start_ms=0, end_ms=w["local_dur_ms"], lyrics=text, vocals=vocals, **k)
        with tempfile.TemporaryDirectory() as d, gates.Ledger(d, p) as g:
            for w, e in ((a, song(a, "上山采蘑菇\n把竹篮装满", "male", mood="轻快")), (b, song(b, "把竹篮装满。\n雾气漫过石桥", "female"))):
                s = good(p, w)
                s["events"].append(e)
                self.assertEqual(send(g, s)["status"], "done")
            rows = [r for r in common.read_jsonl(Path(d) / "tracks/sound.jsonl") if r["kind"] == "song"]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual([rows[0][k] for k in ("start_ms", "vocals", "lyrics", "mood")], [0, "both", "上山采蘑菇\n把竹篮装满\n雾气漫过石桥", "轻快"])
        self.assertGreater(rows[0]["end_ms"], b["assign_start_ms"] + 10_000)


class Convert(unittest.TestCase):
    OLD = dict(  # 第二波三组各自的写法
        A=(dict(track="speech", text="la", speaker_id="p01", kind="singing", delivery="sung_solo", anchor_id="c1"),
           dict(track="sound", observation="风", diegetic="diegetic")),
        B=(dict(track="speech", text="la", speaker_id="p01", kind="song", anchor_id=None, anchor_ids=[], whisper_ids=[3]),
           dict(track="sound", observation="风", diegetic=True)),
        C=(dict(track="speech", text="la", speaker_id="p01", delivery="song", singing=True, speaker_visibility="on", anchor_id=None, source_id="S", run_id="R"),
           dict(track="sound", observation="风", diegetic="diegetic", kind="ambience", time_source="anchor")))

    def test_three_dialects_become_one(self):
        for g, rows in self.OLD.items():
            old = [dict(T, time_source="model", tol_ms=100) | r for r in rows]
            new = [schema.convert_event(e) for e in old]
            with self.subTest(group=g):
                self.assertEqual([schema.check_event(e) for e in new], [[], []])
                self.assertEqual((new[0]["kind"], new[1]["diegetic"]), ("song", "diegetic"))
                self.assertEqual([(e["start_ms"], e["end_ms"]) for e in new], [(0, 1000)] * 2)
                self.assertEqual(new, [schema.convert_event(e) for e in new])  # 再转一次不变
        self.assertEqual(schema.convert_event(T | self.OLD["A"][0])["anchor_ids"], ["c1"])
        self.assertEqual(schema.convert_event(T | self.OLD["A"][1])["kind"], "unknown")  # 原稿没写就是不知道
        self.assertEqual(schema.convert_event(T | self.OLD["B"][0])["ext"], dict(whisper_ids=[3]))

    def test_source_is_never_touched(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d) / "old", Path(d) / "new"
            for t in schema.TRACKS:
                rows = [dict(T, id=f"{t}1", time_source="model", tol_ms=100) | r for r in self.OLD["B"] if r["track"] == t]
                common.atomic_write(src / "tracks" / f"{t}.jsonl", common.jsonl(rows))
            common.dump_json(src / "entities.json", dict(entities=dict(p01=[dict(win_id="w0001", local_id="a", description="红衣")])))
            common.atomic_write(src / "revisions.jsonl", common.jsonl([dict(id="speech1", action="update", before={}, after={}, reason="改字")]))
            before = {p: p.read_bytes() for p in src.rglob("*") if p.is_file()}
            self.assertEqual(schema.convert_run(src, out)["issues"], [])
            self.assertEqual(before, {p: p.read_bytes() for p in src.rglob("*") if p.is_file()})
            for bad in (src, src / "x", out):  # 原目录、其子目录、非空目录
                with self.assertRaises(common.HarnessError):
                    schema.convert_run(src, bad)


if __name__ == "__main__":
    unittest.main()

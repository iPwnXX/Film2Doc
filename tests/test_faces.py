"""看脸对人：该看的没看、超量、违反硬规矩都要拦下；和别的证据打架时不硬并。"""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import cast, cli, common, faces, gates, timeline
from tests.helpers import good, send, make_plan, make_source, person

who = lambda i, **k: dict(id=f"p{i}", type="person", seen=[dict(ms=1000 * i, pos="only")]) | k
newcomer = lambda w: person(1, seen=[dict(ms=1000, pos="only")], **(dict(same_as="w0001-p1", why="看着像同一张脸") if w["win_id"] != "w0001" else {}))
A, A2, B, B2 = "w0001-p1", "w0001-p2", "w0002-p1", "w0002-p2"


def seen(name, *ids):
    return dict(name=name, zoomed=list(ids))


class Check(unittest.TestCase):
    WHO = faces.candidates(dict(w0001=[who(1), who(2)], w0002=[who(1), who(2)]))
    LOOKS = [seen("s1", A, B), seen("s2", A2, B2), seen("wide")]

    def ans(self, **k):
        return dict(groups=[dict(ids=[A, B], sheets=["s1"], match="眉形和耳廓一致", weakest="w0002-p1 略侧，耳朵清楚", sure=True)],
                    singles=[], unsure=[dict(id=A2, maybe=B2, why="侧脸太模糊"), dict(id=B2, why="侧脸太模糊")]) | k

    def codes(self, looks=None, who=None, **k):
        return {c for c, _ in faces.check(self.ans(**k), who or self.WHO, self.LOOKS if looks is None else looks)}

    def group(self, **k):
        return [self.ans()["groups"][0] | k]

    def test_good_answer(self):
        self.assertEqual(self.codes(), set())

    def test_sheet_name_hint_cannot_bypass_evidence(self):
        ans = self.ans(groups=self.group(sheets=["s1.png"]))
        errs = dict(faces.check(ans, self.WHO, self.LOOKS))
        self.assertIn('sheets: ["s1"]', errs["FACE_NO_SHEET"])
        self.assertEqual(faces.check(self.ans(), self.WHO, self.LOOKS), [])

    def test_faces_must_be_fetched(self):
        self.assertLessEqual({"FACE_NOT_LOOKED", "FACE_NO_SHEET"}, self.codes(looks=[]))
        self.assertIn("FACE_NOT_LOOKED", self.codes(looks=[seen("s1", A, B), seen("s2", A2)]))

    def test_everyone_exactly_once(self):
        self.assertIn("FACE_LEFT_OUT", self.codes(unsure=[]))
        self.assertIn("FACE_TWICE", self.codes(singles=[dict(id=A, closest=B2, sheets=["s1"], why_not="鼻形明显不同")]))
        self.assertIn("FACE_UNKNOWN", self.codes(unsure=[*self.ans()["unsure"], dict(id="w0009-p1", why="不在名单里")]))

    def test_no_forced_groups(self):
        self.assertIn("FACE_NOT_SURE", self.codes(groups=self.group(sure=False)))
        self.assertIn("FACE_NO_REASON", self.codes(groups=self.group(match="。")))
        self.assertEqual(self.codes(groups=self.group(match="像")), set())
        self.assertIn("FACE_SAME_WINDOW", self.codes(groups=self.group(ids=[A, A2, B])))
        self.assertIn("FACE_NO_SHEET", self.codes(groups=self.group(sheets=["s2"])))
        aged = [p | dict(age_group="儿童" if p["id"] == A else "老年") for p in self.WHO]
        self.assertIn("FACE_AGE_MIXED", self.codes(who=aged))

    def test_split_sheets_need_a_shared_face(self):
        three = faces.candidates({w: [who(1)] for w in ("w0001", "w0002", "w0003")})
        a = dict(groups=[dict(ids=[p["id"] for p in three], sheets=["x", "y"], match="眉形和耳廓一致", weakest="第三位略侧", sure=True)])
        run = lambda *y: {c for c, _ in faces.check(a, three, [seen("x", A, B), seen("y", *y)])}
        self.assertEqual(run(B, "w0003-p1"), set())
        self.assertEqual(run("w0003-p1"), {"FACE_NO_SHEET"})

    def test_single_must_be_compared(self):
        lone = lambda **k: dict(groups=[], unsure=[dict(id=i, why="侧脸太模糊") for i in (A2, B, B2)], singles=[dict(id=A) | k])
        self.assertIn("FACE_NO_CLOSEST", self.codes(**lone()))
        self.assertIn("FACE_NO_SHEET", self.codes(**lone(closest=B2, sheets=["s1"], why_not="鼻形明显不同")))
        self.assertEqual(self.codes(**lone(closest=B, sheets=["s1"], why_not="鼻形明显不同")), set())

    def test_garbage_is_refused_not_crashed(self):
        for x in (None, [], {}, dict(groups=[1]), dict(groups=[dict(ids=[1])]), dict(singles=[{}]), dict(groups=[dict(ids=[A, B], sheets=[3])])):
            self.assertTrue(faces.check(x, self.WHO, self.LOOKS))


class Resolve(unittest.TestCase):
    P = dict(w0001=[who(1), who(2)], w0002=[who(1), who(2)])
    same = lambda self, *ids: dict(groups=[dict(ids=list(ids))])
    merged = lambda self, r: [p["ext"]["members"] for p in r["people"] if len(p["ext"]["members"]) > 1]

    def test_face_joins_and_is_medium(self):
        r = cast.resolve(self.P, faces=self.same(A, B))
        self.assertEqual((self.merged(r), r["people"][0]["confidence"], r["people"][0]["ext"]["linked_by"]), ([[A, B]], "medium", ["face"]))

    def test_conflicts_are_doubts(self):
        apart = dict(singles=[dict(id=A), dict(id=B)])
        r = cast.resolve(self.P, heard=[(A, B)], faces=apart)
        self.assertEqual((self.merged(r), r["doubts"][0]["against"]), ([], ["face"]))
        r = cast.resolve(self.P, voice=[dict(a=A, b=B, score=0.1, ms=[9000, 9000])], faces=self.same(A, B))
        self.assertEqual((self.merged(r), r["doubts"][0]["against"]), ([], ["voice"]))
        r = cast.resolve(self.P, faces=apart, decisions=[dict(a=A, b=B, verdict="same")])
        self.assertEqual(self.merged(r), [[A, B]])

    def test_ages_stay_apart_and_unsure_is_listed(self):
        p = dict(w0001=[who(1, age_group="儿童")], w0002=[who(1, age_group="老年")])
        self.assertEqual(self.merged(cast.resolve(p, faces=self.same(A, B))), [])
        self.assertEqual(faces.needed(faces.candidates(p)), [])
        r = cast.resolve(self.P, faces=dict(unsure=[dict(id=A, maybe=B, why="侧脸")]))
        self.assertEqual([(d["a"], d["b"], d["support"]) for d in r["doubts"]], [(A, B, ["face"])])


class Run(unittest.TestCase):
    """从任务单、取图、交结论走到收工。"""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.src = make_source(self.d, 6)
        self.tl = timeline.register_source(self.src, "T")
        common.dump_json(self.d / "t.json", self.tl)
        self.p = make_plan("openai-responses", 478_000)
        self.run_dir = self.d / "run"
        gates.workplan.freeze(self.p, self.run_dir / "workplan.json")

    def cli(self, *a):
        o = io.StringIO()
        with contextlib.redirect_stdout(o), contextlib.redirect_stderr(o):
            return cli.main([*map(str, a)]), o.getvalue()

    def fill(self, n):
        with gates.Ledger(self.run_dir) as g:
            for w in self.p["windows"][:n]:
                r = send(g, good(self.p, w) | dict(people=[newcomer(w)]))
                self.assertEqual(r["status"], "done", r["issues"])

    def sheet(self, name, *cells):
        who = [dict(id=A, at_ms=1000), dict(id=B, at_ms=3000)]
        with mock.patch.object(gates.Ledger, "face_list", lambda g: who), \
                mock.patch.dict(self.tl, sha256=self.p["source_sha256"]):
            common.dump_json(self.d / "t.json", self.tl)
            return self.cli("facesheet", "--source", self.src, "--timeline", self.d / "t.json", "--run", self.run_dir, "--out", self.d / "img", "--name", name, *cells)

    def test_whole_way(self):
        self.fill(1)
        self.assertEqual(self.cli("facecard", "--run", self.run_dir)[0], 1)  # 还有窗没看完
        self.rest()
        code, out = self.cli("facecard", "--run", self.run_dir)
        self.assertEqual(code, 0)
        self.assertNotIn("max_views", out)
        code, out = self.sheet("s1", f"{A}@0.5,0.5,0.3", f"{B}-0.5@0.02,0.9,0.4")
        self.assertEqual(code, 0, out)
        self.assertTrue((self.d / "img/s1.png").read_bytes().startswith(b"\x89PNG"))
        self.assertEqual(self.sheet("s1", A)[0], 1)  # 图名不能重用
        ids = [f"{w['win_id']}-p1" for w in self.p["windows"]]
        ans = dict(groups=[dict(ids=ids, sheets=["s1"], match="眉形和耳廓一致", weakest="第二位略侧", sure=True)])
        f = self.d / "a.json"
        common.dump_json(f, ans | dict(groups=[]))
        self.assertEqual(self.cli("facematch", "--run", self.run_dir, "--file", f)[0], 2)
        self.assertFalse((self.run_dir / faces.NAME).exists())
        with gates.Ledger(self.run_dir) as g:
            self.assertEqual((g.audit()["cast"]["face_check"], g.audit()["complete"]), ("todo", False))
        common.dump_json(f, ans)
        code, out = self.cli("facematch", "--run", self.run_dir, "--file", f)
        self.assertEqual(code, 0, out)
        with gates.Ledger(self.run_dir) as g:
            a = g.audit()
        self.assertEqual((a["cast"]["face_check"], a["cast"]["people"]), ("ok", 1))

    def rest(self):
        with gates.Ledger(self.run_dir) as g:
            for w in self.p["windows"][1:]:
                send(g, good(self.p, w) | dict(people=[newcomer(w)]))

    def test_uses_the_place_written_at_registration(self):
        """只写到 @，或一次点了很多人又没写位置，就照登记的脸部位置放大；没登记过位置的要自己写。"""
        at, face = {A: 0, B: 0}, {A: [0.5, 0.4, 0.2]}
        z = lambda *c: [x["zoom"] for x in faces.parse(c, at, face)]
        self.assertEqual(z(A, f"{A}@", f"{A}+1@", f"{A}@0.1,0.2,0.3"), [None, [0.5, 0.4, 0.2], [0.5, 0.4, 0.2], [0.1, 0.2, 0.3]])
        self.assertEqual(z(*[A] * 7), [[0.5, 0.4, 0.2]] * 7)
        for bad in ([f"{B}@"], [B] * 7):
            with self.assertRaises(common.HarnessError):
                z(*bad)

    def test_as_many_views_as_needed(self):
        self.fill(1)
        for i in range(12):
            self.assertEqual(self.sheet(f"n{i}", A)[0], 0)
        self.assertIn("TOO_MANY_CELLS", self.sheet("s3", *[f"{A}@0.5,0.5,0.3"] * 13)[1])
        self.assertIn("BAD_CELL", self.sheet("s4", "w0009-p1")[1])


if __name__ == "__main__":
    unittest.main()

import unittest
from core import gates, understanding


class RevisionEdges(unittest.TestCase):
    def test_join(self):
        def join(a, b, overlap=True):
            return gates._complete_edges(dict(text=a, _cut_end=True, start_ms=1, end_ms=10),
                                         dict(text=b, _cut_start=True, start_ms=5 if overlap else 10, end_ms=15))
        self.assertEqual(join("We left by the riv-", "…by the river."), "We left by the river.")
        self.assertEqual(join("So we left it...", "We left it there."), "So we left it there.")
        self.assertIsNone(join("I left...", "left work"))
        self.assertIsNone(join("He said yes yes yes...", "yes yes and no"))
        self.assertIsNone(join("We left by the riv-", "…by the river.", False))
        self.assertIsNone(join("We left it.", "left it alone."))

    def test_join_is_off_unless_asked(self):
        """拼接默认关：不开时照旧取更长的一份，打开才接。"""
        plan = {"windows": [dict(win_id="w1", assign_start_ms=0, media_end_ms=1000), dict(win_id="w2", assign_start_ms=900, media_start_ms=800, media_end_ms=2000)]}
        row = dict(track="speech", kind="dialogue", speaker_id="w1-p1")
        parts = dict(w1=[row | dict(id="a", win_id="w1", start_ms=500, end_ms=1000, text="So we left it...", _cut_start=False, _cut_end=True)],
                     w2=[row | dict(id="b", win_id="w2", start_ms=800, end_ms=1500, text="We left it there.", _cut_start=True, _cut_end=False)])
        got = lambda p: [e["text"] for e in gates.merge_events(p, parts)[0]]
        self.assertEqual(got(plan), ["We left it there."])
        self.assertEqual(got(plan | dict(components=dict(edge_join=dict(use=True)))), ["So we left it there."])

    def test_partial_fix(self):
        from unittest.mock import patch
        event = dict(id="w0001-sp-1", win_id="w0001", track="speech", text="I went home",
                     merged_ids=["w0002-sp-2"], speaker_id="unknown")
        def replay(w):
            fixes = {w: [dict(target_id=event["id"], was={"text": "I wait..."}, after={"text": "I went..."})]}
            with patch.object(gates, "merge_events", return_value=([event.copy()], [])):
                return gates.align({"windows": []}, {}, {}, fixes=fixes)[0][0]["text"]
        self.assertEqual(replay("w0002"), "I went home")
        self.assertEqual(replay("w0003"), "I went...")

    def test_history(self):
        memo = dict(opened=[dict(id="t1", who=["A", "B"])], changed=[dict(was="A differs from B")])
        story = dict(open=[], closed=[dict(win_id="w1", id="t1", who=["A", "A"])],
                     changed=[dict(win_id="w1", was="A differs from A")])
        understanding.retain_history(story, {"w1": dict(understanding=memo)})
        self.assertEqual(story["closed"][0]["who_then"], ["A", "B"])
        self.assertEqual(story["closed"][0]["who"], ["A", "A"])
        self.assertEqual(story["changed"][0]["was"], "A differs from B")

    def test_role_changes_with_same_names(self):
        b = {"labels": {"a": "Anna", "b": "Ben", "c": "Anna"}}
        def event(**values):
            return {"s": dict(win_id="w1", names=b["labels"], **values)}
        def changed(x,y):
            return understanding.reassigned(b,b,x,y)
        self.assertEqual(changed(event(speaker_id="a"), event(speaker_id="b"))[0]["roles"],
                         {"speaker_id": ["Anna", "Ben"]})
        self.assertIn("candidates", changed(event(candidates=["a","b"]), event(candidates=["b","a"]))[0]["roles"])
        self.assertFalse(changed(event(on_screen=["a","b"]), event(on_screen=["b","a"])))
        self.assertEqual(changed({"s":dict(win_id="w1", speaker_id="a")}, {"s":dict(win_id="w1", speaker_id="c")})[0]["roles"], {})

    def test_affected(self):
        old = {"labels": {"a": "Anna", "b": "Ben"}}
        rows = {"s": dict(win_id="w1", speaker_id="a"), "v": dict(win_id="w1", on_screen=["b"])}
        new = {"s": dict(win_id="w1", speaker_id="b"), "v": dict(win_id="w1", on_screen=["a"])}
        self.assertEqual([r["event"] for r in understanding.reassigned(old, old, rows, new)], ["s", "v"])
        self.assertEqual(understanding.reassigned(old, old, rows, rows), [])

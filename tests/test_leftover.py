"""收工检查顺带的提醒：片尾名单、合并后的旧称呼。没有就不印。"""
import json
import tempfile
import unittest
from pathlib import Path

from core import leftover


class Leftover(unittest.TestCase):
    def go(self, rows, people=(), so_far=""):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "tracks").mkdir()
            for k in leftover.TRACKS:
                (d / f"tracks/{k}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows if r["track"] == k))
            for f, x in (("workplan", dict(range_ms=[0, 100_000])), ("cast", dict(people=list(people), labels={})), ("story", dict(so_far=so_far))):
                (d / f"{f}.json").write_text(json.dumps(x))
            return leftover.collect(d)

    def test_credits(self):
        text = lambda ms, s: dict(track="visual", id=f"v{ms}", kind="on_screen_text", start_ms=ms, text=s)
        said = [dict(track="speech", id="s1", start_ms=5000, text="[听不清], over here", uncertain_note="喊的名字听不准"), dict(track="speech", id="s2", start_ms=6000, text="Fine", uncertain_note="太轻")]
        r = self.go([*said, text(95_000, "DIRECTED BY SOMEONE")])["credits"]
        self.assertEqual((r["rows"], [x["id"] for x in r["unsure_names"]]), (["v95000"], ["s1"]))
        self.assertIn("按出场顺序", r["do"])  # 只有名单写明按出场顺序的，才能照顺序推
        self.assertEqual(self.go([*said, text(2000, "DIRECTED BY SOMEONE"), text(95_000, "Harbour Road")]), {})  # 片头的、片尾的路牌都不算

    def test_old_names_after_merging(self):
        shot = lambda i, n: dict(track="shot", id=i, start_ms=0, observation=n, names={"p1": n})
        man = dict(id="p1", name="老周", former=["修船的人"])
        r = self.go([shot("a", "修船的人"), shot("b", "戴草帽的老人"), shot("c", "老周")], [man], "戴草帽的老人上了船")["old_names"]["rows"]
        self.assertEqual(r, [dict(old="戴草帽的老人", now="老周", events=["b"], in_story=1)])  # 途中自己改的称呼不提
        self.assertEqual(self.go([shot("a", "修船的人"), shot("c", "老周")], [man]), {})

    def test_speaker_changed_against_the_voice(self):
        """改完说话人和嗓音对不上的，再提醒一次；改对了、改成身份、没有分数的不提。称呼和编号都认。"""
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "tracks").mkdir()
            say = lambda i, who: dict(track="speech", id=i, start_ms=0, end_ms=3000, text="夸画", speaker_id=who)
            new = [("反", "老周"), ("编号", "p1"), ("对", "阿敏"), ("身份", "unknown"), ("没分数", "老周"), ("不采用", "老周")]
            (d / "tracks/speech.jsonl").write_text("".join(json.dumps(say(i, "p2")) + "\n" for i, _ in new))
            (d / "revisions.jsonl").write_text("".join(json.dumps(dict(target_id=i, op="edit", after=dict(speaker_id=n)) | (dict(adopt=False) if i == "不采用" else {})) + "\n" for i, n in new))
            (d / "cast.json").write_text(json.dumps(dict(people=[], labels=dict(p1="老周", p2="阿敏"), alias={})))
            self.assertEqual(leftover.voices(d), [])  # 没比过嗓音
            (d / "voice_guess.json").write_text(json.dumps(dict(scores={i: [["p2", 0.71], ["p1", 0.14]] for i, _ in new if i != "没分数"})))
            r = leftover.voices(d)
            self.assertEqual([(x["id"], x["speaker"], x["own"], x["like"]) for x in r], [(i, "老周", 0.14, "阿敏 0.71") for i in ("反", "编号")])


if __name__ == "__main__":
    unittest.main()

"""核查时查出的几处小毛病：不确定的写法自动换、交界处的声音去重、登记的脸回一张小图。"""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import cli, common, fill, gates
from tests.helpers import MODEL, good, make_plan, send

SOUND = dict(track="sound", kind="effect", diegetic="diegetic", loudness="clear", **MODEL)


class Small(unittest.TestCase):
    def test_not_sure_words(self):
        e = [SOUND | dict(diegetic="unsure", loudness="unknown", start_ms=0, end_ms=900, observation="门响"),
             dict(track="speech", speaker_id="unknown", kind="song", song_sure="unsure", text="la", start_ms=0, end_ms=900, **MODEL)]
        out, did = fill.answer(dict(events=e), {})
        self.assertEqual((out["events"][0]["diegetic"], out["events"][0]["loudness"]), ("unknown", "unsure"))
        self.assertEqual((out["events"][1]["speaker_id"], out["events"][1]["song_sure"]), ("unknown", "unsure"))  # 本来就认的不动
        self.assertTrue(any("2 处" in x and "不确定" in x for x in did), did)
        self.assertEqual(fill.answer(dict(events=[SOUND | dict(diegetic="maybe", start_ms=0, end_ms=9, observation="门")]), {})[0]["events"][0]["diegetic"], "maybe")  # 认不出的照旧退回

    def seam(self, a, b, rules=20, **k):
        p = make_plan(duration_ms=900_000) | dict(rules=rules)
        x, y = p["windows"][:2]
        t = y["assign_start_ms"]
        row = lambda w, s, e, text, **kw: SOUND | dict(id=f"{w['win_id']}-so-0001", win_id=w["win_id"], start_ms=t + s, end_ms=t + e, observation=text, _cut_start=False, _cut_end=False) | kw
        ev, log = gates.merge_events(p, {x["win_id"]: [row(x, *a)], y["win_id"]: [row(y, *b, **k)]})
        return len(ev), len(log)

    def test_sound_told_twice(self):
        a, b = (-800, 500, "穿雨衣的女孩滚着铁桶过木桥，一格格颠簸的哐当声"), (-400, 900, "铁桶颠着桥板滚过木桥的哐当声")
        self.assertEqual(self.seam(a, b), (1, 1))
        self.assertEqual(self.seam(a, b, rules=19)[0], 2)  # 旧计划照旧算，封存过的不会变
        self.assertEqual(self.seam(a, b, kind="ambience")[0], 2)  # 不是同一种
        self.assertEqual(self.seam(a, (510, 900, b[2]))[0], 2)  # 时间不重合
        self.assertEqual(self.seam(a, (-400, 900, "远处两声狗叫"))[0], 2)

    def test_music_goes_on_over_the_seam(self):
        """配乐跨段没并上：两条都留，后一条标上接着哪一条。不挨着接缝、分不清谁接谁、旧计划，都不标。"""
        p = make_plan(duration_ms=900_000)
        x, y = (w["win_id"] for w in p["windows"][:2])
        t = p["windows"][1]["assign_start_ms"]
        row = lambda w, n, s, e, text, cut, **k: SOUND | dict(kind="music", id=f"{w}-so-{n}", win_id=w, start_ms=t + s, end_ms=t + e, observation=text, _cut_start=cut and w == y, _cut_end=cut and w == x) | k
        go = lambda *rows, rules=28: gates.merge_events(p | dict(rules=rules), {w: [r for r in rows if r["win_id"] == w] for w in (x, y)})[0]
        one, two = row(x, 1, -9000, 1000, "哀伤的弦乐", True), row(y, 1, -1000, 9000, "鼓点紧密的铜管", True, ext=dict(note="留着"))
        got = go(one, two)
        self.assertEqual([(e["observation"], e.get("ext")) for e in got], [("哀伤的弦乐", None), ("鼓点紧密的铜管", dict(note="留着", continues=f"{x}-so-1"))])
        self.assertIn("continues", str(go(one, two | dict(kind="song", lyrics="离开家乡", vocals="male"))))
        self.assertNotIn("continues", str(go(one, two, rules=27)))
        self.assertNotIn("continues", str(go(one | dict(_cut_end=False), two)))
        self.assertIn("continues", str(go(one, two | dict(_cut_start=False, start_ms=t))))  # 只从自己负责的那一截写起
        self.assertNotIn("continues", str(go(one, row(x, 2, -500, 1000, "远处的手风琴", True), two)))

    def test_music_before(self):
        """上一窗响到这一窗开头的音乐，把名目带过来；中途停了的、环境声、第一窗都没有。"""
        plan = make_plan(duration_ms=900_000)
        w, dur = plan["windows"][0], plan["windows"][0]["local_dur_ms"]
        with tempfile.TemporaryDirectory() as t, gates.Ledger(Path(t) / "run", plan) as g:
            s = good(plan, w)
            snd = lambda a, b, kind, text, **k: SOUND | dict(start_ms=a, end_ms=b, kind=kind, observation=text) | k
            s["events"] += [snd(1000, dur, "song", "男声慢歌", vocals="male", lyrics="大意", song_sure="sure", lyrics_heard="clear"), snd(500, 900, "music", "短促的铜管"), snd(0, dur, "ambience", "风声")]
            r = send(g, s)
            self.assertEqual(r["status"], "done", r["issues"])
            self.assertEqual([(x["kind"], x["vocals"], x["observation"]) for x in g.music_before(plan["windows"][1]["win_id"])], [("song", "male", "男声慢歌")])
            self.assertEqual(g.music_before(w["win_id"]), [])

    def test_songs_say_lyrics_were_not_copied(self):
        """两条轨道里的歌都标“歌词未逐句记录”，听没听清不受影响；没有词的、说话的、旧计划不标。"""
        p = make_plan(duration_ms=900_000)
        w = p["windows"][0]["win_id"]
        row = lambda n, track, kind, **k: dict(track=track, id=f"{w}-{n}", win_id=w, start_ms=n * 5000, end_ms=n * 5000 + 3000, kind=kind, observation="声音", _cut_start=False, _cut_end=False, **MODEL) | k
        rows = [row(1, "sound", "song", lyrics="盼着回家", vocals="male", lyrics_heard="clear"), row(2, "speech", "song", text="（唱）大意：想家", speaker_id="unknown", lyrics_heard="partly"),
                row(3, "sound", "song", lyrics="无词哼唱", vocals="male", lyrics_heard="none"), row(4, "speech", "dialogue", text="走吧", speaker_id="unknown")]
        go = lambda rules: [((e.get("ext") or {}).get("lyrics_note", "")[:7], e.get("lyrics_heard")) for e in gates.merge_events(p | dict(rules=rules), {w: rows})[0]]
        self.assertEqual(go(30), [("歌词未逐句记录", "clear"), ("歌词未逐句记录", "partly"), ("", "none"), ("", None)])
        self.assertEqual({x for x, _ in go(29)}, {""})

    def test_long_take_keeps_every_part(self):
        """一个镜头跨三窗：各窗写的按先后都留，仍算一个镜头。另一窗从头看全了的只用那一份；旧计划照旧。"""
        p = make_plan(duration_ms=900_000)
        ws = p["windows"][:3]
        ids = [w["win_id"] for w in ws]
        t = [w["assign_start_ms"] for w in ws]

        def shot(k, s, e, text, **kw):
            return dict(track="shot", id=f"{ids[k]}-sh-1", win_id=ids[k], start_ms=s, end_ms=e, observation=text, _cut_start=k > 0, _cut_end=k < 2, **MODEL) | kw
        go = lambda rows, rules=29: [e for e in gates.merge_events(p | dict(rules=rules), {w: [r for r in rows if r["win_id"] == w] for w in ids})[0] if e["track"] == "shot"]
        rows = [shot(0, 1000, t[1] + 1000, "跟着{w0001-p1}穿过走廊", scene="走廊", on_screen=["w0001-p1"]), shot(1, t[1] - 1000, t[2] + 1000, "转到厨房", scene="厨房"), shot(2, t[2] - 1000, t[2] + 9000, "推门出去，雨停了", scene="院子", uncertain=True, uncertain_note="看不清门牌")]
        got, = go(rows)
        self.assertEqual((got["observation"], got["scene"], got["start_ms"], got["end_ms"], got["uncertain"]), ("跟着{w0001-p1}穿过走廊\n转到厨房\n推门出去，雨停了", "走廊；厨房；院子", 1000, t[2] + 9000, True))
        self.assertEqual([(x["win_id"], x["observation"]) for x in got["ext"]["parts"]], [(r["win_id"], r["observation"]) for r in rows])
        self.assertEqual(got["on_screen"], ["w0001-p1"])
        old, = go(rows, 28)
        self.assertNotIn("\n", old["observation"])
        got, = go([shot(0, t[1] - 800, t[1] + 1000, "灯亮了"), shot(1, t[1] - 1000, t[1] + 9000, "灯亮了，他坐下", _cut_end=False)])
        self.assertEqual((got["observation"], "ext" in got), ("灯亮了，他坐下", False))

    def test_song_gist_is_not_told_twice(self):
        """歌词大意里重复的开头去掉；从第一句不同的起全部保留。"""
        go = lambda a, b: gates._join_song(*(dict(lyrics=v, vocals="male") for v in (a, b)), True)["lyrics"]
        self.assertEqual(go("大意：离开家乡去远方，叫对方别忘了他", "大意：叫对方别忘了自己；路上下起雨；叫对方别忘了自己"), "大意：离开家乡去远方，叫对方别忘了他\n路上下起雨；叫对方别忘了自己")
        self.assertEqual(go("离开家乡去远方", "大意：路上下起雨"), "离开家乡去远方\n大意：路上下起雨")
        self.assertEqual(go("离开家乡去远方", "离开家乡去了远方"), "离开家乡去远方")

    def test_same_voice_heard_as_two_words(self):
        """两窗把同一个人同一时刻的一句听成不同的字：合成一条，两种写法都留。别的人、时间不同、旧计划都不合。"""
        def go(one, two, rules=24, who="p1", **k):
            p = make_plan(duration_ms=900_000) | dict(rules=rules)
            x, y = p["windows"][:2]
            t = y["assign_start_ms"]
            row = lambda w, s, e, text, by, **kw: dict(track="speech", kind="dialogue", speaker_id=by, text=text, id=f"{w['win_id']}-sp-0001", win_id=w["win_id"], start_ms=t + s, end_ms=t + e, _cut_start=False, _cut_end=False, **MODEL) | kw
            ev, log, _ = gates.align(p, {x["win_id"]: [row(x, *one, "p1")], y["win_id"]: [row(y, *two, who, **k)]}, {},
                                     fixes={y["win_id"]: [dict(target_id=f"{y['win_id']}-sp-0001", after=dict(tone="很轻"))]})
            return ev, log
        real = lambda *a, **k: mock.patch.object(gates.cast, "resolve", lambda *x: dict(alias={"w0002-p1": "w0001-p1"}, people=[], labels={}, doubts=[]))
        a, b = (10, 510, "Mm."), (20, 390, "Here.")
        with real(), mock.patch.object(gates.un, "steps", lambda *x: []), mock.patch.object(gates.cast, "show", lambda e, *x: e):
            ev, log = go(a, b, uncertain=True, uncertain_note="很轻")
            self.assertEqual((len(ev), ev[0]["text"], ev[0]["merged_ids"], ev[0]["uncertain"], ev[0]["tone"]), (1, "Mm.", ["w0002-sp-0001"], True, "很轻"))  # 有把握的那份；改被合掉的那条也落得到
            self.assertEqual(ev[0]["uncertain_note"], "相邻两段听法不同：w0001 听成“Mm.”；w0002 听成“Here.”（很轻）")
            self.assertEqual(log[-1]["reason"], "same_voice")
            self.assertEqual(go(a, b)[0][0]["text"], "Here.")  # 一样有把握，听负责那一窗的
            self.assertEqual(go((-600, -100, "Mm."), (-590, -90, "Here."))[0][0]["text"], "Mm.")
            for bad in (go(a, b, rules=23), go(a, b, who="p2"), go(a, b, who="unknown"), go(a, (20, 900, "Here.")), go(a, (300, 510, "Here.")), go(a, b, kind="song")):
                self.assertEqual(len(bad[0]), 2)

    def test_same_names_do_not_make_same_action(self):
        """两窗的动作不同，只是都提到同样两个人：不并。动作说法相近的照旧并。"""
        def count(x, y, rules=23):
            p = make_plan(duration_ms=900_000) | dict(rules=rules)
            u, v = p["windows"][:2]
            t = v["assign_start_ms"]
            row = lambda w, act, s, e: dict(id=f"{w['win_id']}-vi-0001", win_id=w["win_id"], track="visual", kind="action", start_ms=t + s, end_ms=t + e, _cut_start=False, _cut_end=False,
                                           observation=f"{{{w['win_id']}-p1|戴草帽的老人}} {act} {{{w['win_id']}-p2|卷毛小狗}}", **MODEL)
            return len(gates.merge_events(p, {u["win_id"]: [row(u, x, -800, 500)], v["win_id"]: [row(v, y, -400, 900)]})[0])
        self.assertEqual(count("走到门口看", "弯腰抱起"), 2)
        self.assertEqual(count("走到门口看", "弯腰抱起", rules=22), 1)  # 旧计划照旧算，封存过的不会变
        self.assertEqual(count("走到门口看着", "走到门口看"), 1)

    def test_faces_never_block(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, dict(SRC="无", TL=f"{t}/没有.json", MEDIA=t)):
            with gates.Ledger(Path(t) / "run", make_plan()):
                pass
            self.assertEqual(cli._seen_sheet(Path(t) / "run", "w0001"), {})  # 没登记脸
            with mock.patch.object(cli.spots, "Book", side_effect=common.HarnessError("坏了", "X")):
                self.assertIn("不影响交卷", cli._seen_sheet(Path(t) / "run", "w0001")["faces"]["note"])


if __name__ == "__main__":
    unittest.main()

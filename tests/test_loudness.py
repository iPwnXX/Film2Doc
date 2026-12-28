"""写了慢慢减弱、量出来却是骤降，才提醒；真的渐弱、说完话、本来就很轻的都不提。"""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import cut_anchors, gates, loudness, workplan
from core.answer import Answer
from tests.helpers import make_plan

tone = lambda a, b, text="弦乐长音，慢慢淡出", **k: dict(track="sound", start_ms=a, end_ms=b, observation=text) | k


class Loudness(unittest.TestCase):
    def test_only_a_contradiction_counts(self):
        falls = [dict(ms=109_000, db=20)]
        see = lambda *ev: len(loudness.not_fading(ev, falls, 100_000))
        self.assertEqual(see(tone(0, 9500)), 1)
        self.assertEqual(see(tone(0, 9500, "弦乐，突然停住，余响很短")), 0)
        self.assertEqual(see(tone(0, 9500, "号声一点点变高")), 0)
        self.assertEqual(see(tone(0, 30_000)), 0)  # 掉的地方离结尾远
        self.assertEqual(see(tone(0, 9500), dict(track="speech", start_ms=7000, end_ms=8900)), 0)  # 正好有人说完话
        self.assertEqual(loudness.not_fading([tone(0, 9500), dict(track="sound", start_ms="x")], [], 0), [])

    def test_told_when_saving(self):
        with tempfile.TemporaryDirectory() as t:
            workplan.freeze(make_plan(duration_ms=60_000), Path(t) / "workplan.json")
            with gates.Ledger(t) as g:
                g.issue("w0001")
            f = Path(t) / "cuts.json"
            for data, told in ((dict(sound_drops=[dict(ms=9000, db=20)]), True), ({}, False), (None, False)):
                f.unlink(missing_ok=True)
                if data is not None:
                    f.write_text(json.dumps(data))
                a = Answer("w0001", t, t)
                a.d["events"].append(tone(0, 9500))
                with mock.patch.dict(os.environ, CUTS=str(f)), mock.patch("core.answer.misfilled", return_value=[]), contextlib.redirect_stderr(io.StringIO()) as e:
                    a.save()
                self.assertEqual(loudness.TIP in e.getvalue(), told)

    @unittest.skipUnless(cut_anchors.SCENE_PY.exists(), "没有 numpy 环境")
    def test_measured_on_real_sound(self):
        """10 秒处掐断的要量出来，10 秒起慢慢淡出的不能。"""
        with tempfile.TemporaryDirectory() as t:
            for name, af, want in (("cut", "volume=0.001:enable='gt(t,10)'", [10_000]), ("fade", "afade=t=out:st=10:d=6", [])):
                f = Path(t) / f"{name}.wav"
                subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=440:d=20", "-af", af, str(f)], check=True)
                got = loudness.drops(f, dict(audio=dict(all_zero=False), container_start_ms=0), cut_anchors.SCENE_PY)
                self.assertEqual([round(x["ms"], -3) for x in got], want, got)
            self.assertEqual(loudness.drops(f, dict(audio=None), cut_anchors.SCENE_PY), [])


if __name__ == "__main__":
    unittest.main()

"""量声音突然掉下去的位置：前两秒一直响着，半秒后低了一大截。只记位置和分贝，不判断是音乐、环境声还是别的停了。

模型听不出“慢慢淡出”和“戛然而止”的区别。这份数存进 cut_anchors.json，平时不拿给看片的 AI 看；
只有答卷写了慢慢减弱、量出来却是骤降时，存答卷那一刻提醒一句。
"""
import json
import re
import subprocess

from .common import HarnessError
from .timeline import FILL, has_sound

DROP_DB, FLOOR_DB = 12, -45  # 掉这么多才算；本来就很轻的不算
_SCAN = """
import json, subprocess, sys
import numpy as np
src, af, drop, floor = sys.argv[1], sys.argv[2], float(sys.argv[3]), float(sys.argv[4])
p = subprocess.Popen(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", src, "-map", "0:a:0", "-vn", "-af", af, "-ac", "1", "-ar", "16000", "-f", "s16le", "-"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
r = []
while len(q := p.stdout.read(320000)) >= 3200:
    y = np.frombuffer(q[:len(q) // 3200 * 3200], "<i2").astype("float32").reshape(-1, 1600) / 32768
    r += (20 * np.log10(np.sqrt((y ** 2).mean(1)) + 1e-6)).tolist()
if p.wait():
    sys.exit("ffmpeg")
r, out = np.array(r), []
for t in range(20, len(r) - 14):
    was = float(np.median(r[t - 20:t]))
    d = was - float(r[t + 5:t + 15].max())
    if was > floor and d >= drop and np.median(r[t - 20:t - 10]) - np.median(r[t - 10:t]) < 4:  # 先前已经在往下走的，是慢慢淡出的尾巴
        if out and t - out[-1][2] <= 10:
            out[-1] = [*max(out[-1][:2], [t, d], key=lambda x: x[1]), t]
        else:
            out.append([t, d, t])
at = lambda t: t + 1 + int(np.argmax(r[t:t + 5] - r[t + 1:t + 6]))  # 掉得最猛的那一格
print(json.dumps([[at(t) * 100, round(d)] for t, d, _ in out]))
"""


def drops(src, tl: dict, python) -> list[dict]:
    """返回 [{ms, db}]，ms 是片子时间。没有声音的片子返回空。"""
    if not has_sound(tl):
        return []
    r = subprocess.run([str(python), "-c", _SCAN, str(src), FILL, str(DROP_DB), str(FLOOR_DB)], stdin=subprocess.DEVNULL, capture_output=True)
    if r.returncode:
        raise HarnessError("量声音高低失败：" + r.stderr.decode("utf-8", "replace")[-300:].replace(str(src), "片源"), "LOUDNESS_FAILED")
    return [dict(ms=round(tl["container_start_ms"] + t), db=d) for t, d in json.loads(r.stdout.decode().splitlines()[-1])]


FADE = re.compile("(慢慢|渐渐|逐渐|缓缓)[^，。；]{0,6}(淡|弱|消|散|退|小)|渐弱|淡出|余响|余音")
FAST = re.compile("突然|骤|迅速|戛然|很快|一下子|断")


def not_fading(events, falls, org) -> list[str]:
    """写了慢慢减弱、结尾附近量出来却是骤降的声音。掉的那一刻正好有人说完话的不算：掉的多半是说话声。events 用局部毫秒，falls 用片子时间。"""
    num = lambda e: all(isinstance(e.get(k), (int, float)) for k in ("start_ms", "end_ms"))
    rows = [e for e in events if isinstance(e, dict) and num(e)]
    said = [e["end_ms"] for e in rows if e.get("track") == "speech"]
    falls = [(x["ms"] - org, x["db"]) for x in falls]
    falls = [(t, db) for t, db in falls if not any(-600 < s - t < 900 for s in said)]
    out = []
    for e in rows:
        text = str(e.get("observation"))
        near = [x for x in falls if max(e["start_ms"], e["end_ms"] - 6000) <= x[0] <= e["end_ms"] + 2000]
        if e.get("track") == "sound" and near and FADE.search(text) and not FAST.search(text):
            t, db = max(near, key=lambda x: x[1])
            out.append(f"{round(e['start_ms'])}–{round(e['end_ms'])} “{text[:20]}”，约 {round(t)} 毫秒处半秒里低了 {db} 分贝")
    return out


TIP = "这几处写的是慢慢减弱或余响，程序量到的却是突然低下去。重听那一两秒再定；掉下去的也可能是别的声音"

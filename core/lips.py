"""谁在说话要看嘴：人在画面里开口时，把那一小段加密取帧，看清嘴形再写是谁。

平时每秒看几帧，嘴一张一合常常正好漏掉，容易把话算给画面里最显眼的人。这里只对“说话人在画面里”的句子加密。
看哪一段、看多久、看多密、看几次都由模型定：把握大就少看，拿不准就多看。程序照给的范围全部取出来，放不下就自动分页。
看到嘴动才能写“看到他在说”；闭着嘴的不是说话人；看不清就标 uncertain，或写 unknown；一看就看不清的，不用取图。
"""
import re
from math import ceil

from .common import HarnessError
from .schema import NOBODY

FRAMES, LINES = 8, 6  # 一行几格、一页几行；只管排版，不限制看多少
STEP_MS = (60, 150)   # 没指定密度时每格隔多久：短的密一点，长的疏一点
CELL = re.compile(r"(\d+)-(\d+)(?:@([\d.]+),([\d.]+),([\d.]+))?")


def box(text):
    """X,Y,S → 三个数；写得不对返回 None。X、Y 是脸的中心，S 是脸占画面的宽度，都按画面算 0 到 1。"""
    m = CELL.fullmatch(f"0-0@{text}")
    try:
        z = [float(m[k]) for k in (3, 4, 5)] if m else None
    except ValueError:
        return None
    return z if z and 0 <= z[0] <= 1 and 0 <= z[1] <= 1 and 0.02 <= z[2] <= 1 else None


def parse(cells, dur_ms, step=None) -> list[dict]:
    """step 是每格隔多少毫秒，不给就按长短自动定。给的范围有多长就取多长，不截短。"""
    out = []
    for c in cells:
        m = CELL.fullmatch(c)
        a, b = (int(m[1]), int(m[2])) if m else (0, 0)
        z = [float(m[k]) for k in (3, 4, 5)] if m and m[3] else None
        if not m or not 0 <= a < b <= dur_ms or z and not (0 <= z[0] <= 1 and 0 <= z[1] <= 1 and 0.02 <= z[2] <= 1):
            raise HarnessError(f"看不懂这一段：{c}；写成 起-止@X,Y,S，起止是本窗局部毫秒，X、Y、S 是嘴部所在脸的位置", "BAD_CELL")
        gap = step or min(max((b - a) / FRAMES, STEP_MS[0]), STEP_MS[1])
        out.append(dict(start_ms=a, end_ms=b, zoom=z, step=gap, times=[a + gap * k for k in range(ceil((b - a) / gap))]))
    return out


def pages(rows) -> list[list[dict]]:
    """排成一页页：每段另起一行，一行放不下就接着往下排。每行带上它覆盖的时段。"""
    lines = []
    for i, r in enumerate(rows, 1):
        for k in range(0, len(r["times"]), FRAMES):
            t = r["times"][k:k + FRAMES]
            lines.append(dict(no=i, times=t, zoom=r["zoom"], ms=[t[0], min(r["end_ms"], t[-1] + r["step"])]))
    return [lines[k:k + LINES] for k in range(0, len(lines), LINES)]


def check(events, sheets) -> list[tuple[str, str]]:
    """sheets 是这一窗做过的嘴形图。看过哪些图由程序记，不用模型报。"""
    bad = {}
    spans = [x["ms"] for s in sheets.values() if s.get("kind") == "lips" for x in s["rows"]]

    def looked(e):
        a, b = e["start_ms"], e["end_ms"]
        return any(min(b, y) > max(a, x) for x, y in spans)  # 看多长由模型定，看过这一句就算
    for i, e in enumerate(events):
        if not isinstance(e, dict) or e.get("track") != "speech" or e.get("kind") == "narration":
            continue
        say = lambda code: bad.setdefault(code, []).append(f"{e.get('start_ms')} “{str(e.get('text'))[:16]}”")
        vis, lips, seen = e.get("visibility"), e.get("lips"), "seen" in (e.get("evidence") or ())
        named = e.get("speaker_id") not in NOBODY
        if named and vis in ("on", "partial") and lips is None:
            say("LIPS_MISSING")
        if named and lips == "closed" and (vis == "on" or seen):
            say("LIPS_CLOSED")
        elif named and seen and lips != "moving":
            say("LIPS_NOT_SEEN")
        if lips in ("moving", "closed") and not looked(e):  # 太远、背着身，一看就看不清的，不用再取图
            say("LIPS_NOT_LOOKED")
        if named and lips in ("closed", "unclear") and not e.get("uncertain"):
            say("LIPS_NOT_SURE")
    text = dict(LIPS_MISSING="说话人在画面里，要写 lips：moving | closed | unclear；先用 lips 命令加密看这一小段",
                LIPS_CLOSED="他闭着嘴，就不是看到他在说。改写真正开口的人；画面里没人开口就把 visibility 写 off，拿不准是谁写 unknown",
                LIPS_NOT_SEEN="没看到嘴在动，evidence 不能写 seen；去掉 seen，按听到的或推断的写",
                LIPS_NOT_LOOKED="写了嘴形，却没有用 lips 命令加密看过这一句。看过再写；太远、背着身，本来就看不清的写 unclear，不用看；画外说的写 visibility: off，也不用看",
                LIPS_NOT_SURE="没有看到他开口，要写 uncertain: true 和 uncertain_note，说明凭什么仍算他；没有依据就写 unknown")
    return [(c, f"{text[c]}（{len(v)} 句，例如 {v[:3]}）") for c, v in bad.items()]

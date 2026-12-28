"""切点：在没人说话的空隙里找换镜头处，作为一窗的收尾；看到结尾觉得没完，可以延长到后面的切点。

说话时段取自本机的分人和转写，两样合起来算，宁可把没说话的当成说话，也不切断一句话。
切点只是一个时刻，不带内容。30～75 秒是找切点的起始范围，不是上限：范围里没有合适的就往后找，看片的模型也可以自己延长，只受渠道限制。
"""
from . import ear_check
from .common import HarnessError, load_json

SPAN_MS = (30_000, 75_000)  # 先在这个范围里找收尾处
GAP_MS = 300                # 至少静这么久才算空隙
EDGE_MS = 40                # 换镜头离说话边缘一帧以内，仍算在空隙里
SHOW = 5                    # 调用卡上一次列出后面几处


def speech(paths) -> list[list[int]]:
    """分人（turns）和转写（transcription）里有人说话的时段，合并成不重叠的区间。

    转写里几个词拖很久的，多半是编的，中间不算有人说话；两头各留一小截，真话常夹在那里。"""
    rows = []
    for p in paths:
        d = load_json(p)
        if "turns" in d:
            rows += [(t["start_ms"], t["end_ms"]) for t in d["turns"]]
        elif "transcription" in d:
            for t in d["transcription"]:
                s, e = t["offsets"]["from"], t["offsets"]["to"]
                rows += [(s, s + ear_check.KEEP_MS), (e - ear_check.KEEP_MS, e)] if ear_check.odd(t) else [(s, e)]
        else:
            raise HarnessError("认不出这份说话时段；要分人（turns）或转写（transcription）的结果", "BAD_SPEECH")
    out = []
    for a, b in sorted(r for r in rows if r[1] > r[0]):
        if out and a <= out[-1][1]:
            out[-1][1] = max(b, out[-1][1])
        else:
            out.append([a, b])
    return out


def find(spans, cuts, start, end) -> list[dict]:
    """全片可以收尾的地方。空隙里有换镜头就用换镜头的时刻，没有就取空隙正中。"""
    out, at = [], start
    for a, b in [*spans, [end, end]]:
        if min(a, end) - at >= GAP_MS:
            inside = [c for c in cuts if at - EDGE_MS <= c <= a + EDGE_MS and start < c < end]
            out += [dict(ms=c, kind="cut", gap_ms=min(a, end) - at) for c in inside] or [dict(ms=round((at + min(a, end)) / 2), kind="quiet", gap_ms=min(a, end) - at)]
        at = max(at, b)
    return sorted((x for x in out if start < x["ms"] < end), key=lambda x: x["ms"]) + [dict(ms=end, kind="end", gap_ms=0)]


def choose(stops, a, span, fits, least) -> tuple[int, str] | None:
    """从 a 起的这一窗收在哪。先在范围里挑：换镜头优先，再看空隙长短；没有就往后找最近的，再没有就往前找。都没有返回 None。"""
    lo, hi = span
    ok = [s for s in stops if s["ms"] - a >= least and s["ms"] - a <= 2 * hi and fits(a, s["ms"])]
    if ok and ok[-1]["kind"] == "end" and ok[-1]["ms"] - a <= hi:
        return ok[-1]["ms"], "end"
    now = [s for s in ok if lo <= s["ms"] - a <= hi]
    if now:
        s = max(now, key=lambda s: (s["kind"] == "cut", s["gap_ms"], s["ms"]))
    elif later := [s for s in ok if s["ms"] - a > hi]:
        s = later[0]
    elif ok:
        s = ok[-1]
    else:
        return None
    end = stops[-1]["ms"]
    if end - s["ms"] < lo and ok[-1]["ms"] == end:  # 剩下的尾巴太短，一起看完
        return end, "end"
    return s["ms"], s["kind"]

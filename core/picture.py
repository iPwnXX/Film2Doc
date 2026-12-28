"""逐帧量三样看拼图容易漏的东西：画幅什么时候变宽变窄，一串快闪里画面跳了多少次，哪一帧忽然和前后都不像（暗处的切镜）。

只量，不解释：为什么变、算不算切镜，由看片的 AI 定。逐帧解码在装有 numpy 的独立环境里跑（和找切镜同一个）。
"""
import json
import subprocess
from pathlib import Path

from .common import HarnessError

WIDE = 320     # 缩到这么宽再量，约 0.6% 一格
STAY_MS = 400  # 停留不到这么久的画幅不列；快闪里会一帧一变
STEP = 4       # 一次只挪几格、又没停住，算慢慢变
NEAR = 1       # 差一格是缩小时的误差，算没变
GAP_MS, LEAST = 300, 8  # 相邻两次跳变隔不到 0.3 秒，连着 8 次以上，才算一串快闪

# 画面跳变看缩小后的明暗布局像不像（相关不到 0.5），不看差多少：镜头甩动、手持晃动时差得也多，但布局还像。
# 一行（列）里六成以上是纯黑就算黑边：黑边里常压着字幕和台标，不能要求全黑。两边要对称，免得把画面里的暗处当黑边。
# leaps 找暗处的切镜：暗画面整体差得少，过不了固定的分数线，所以和前后各 7 帧的中位数比，3 倍以上才算。
# 灯光一明一暗也会这样，再看它前两帧和后一帧的布局像不像，还像（相关 0.6 以上）的不算。只看上面八成，免得字幕换行被当成切镜。
_SCAN = """
import json, subprocess, sys
import numpy as np
src, w, h = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
p = subprocess.Popen(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", src, "-map", "0:v:0", "-an", "-fps_mode", "passthrough", "-vf", f"scale={w}:{h}:flags=area,format=gray", "-f", "rawvideo", "-"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
edge = lambda k: len(k) if k.all() else int(np.argmin(k))
runs, jumps, last, n = [], [], None, 0
diff, like, near = [], [], []
while len(q := p.stdout.read(w * h)) == w * h:
    f = np.frombuffer(q, np.uint8).reshape(h, w)
    dark = f <= 4
    r, c = dark.mean(1) >= .6, dark.mean(0) >= .6
    t, b, l, g = edge(r), edge(r[::-1]), edge(c), edge(c[::-1])
    s = [min(t, b), min(l, g)] if t < h and l < w and abs(t - b) <= 2 and abs(l - g) <= 2 else None
    if runs and runs[-1][0] == s:
        runs[-1][2] = n
    else:
        runs.append([s, n, n])
    g = f[:h // 5 * 5, :w // 5 * 5].reshape(h // 5, 5, w // 5, 5).mean((1, 3)).ravel()
    if last is not None and np.abs(g - last).mean() > 8:
        x, y = g - g.mean(), last - last.mean()
        k = float(np.sqrt((x @ x) * (y @ y)))
        if k == 0 or float(x @ y) / k < .5:
            jumps.append(n)
    u = g[:round(h // 5 * .82) * (w // 5)]
    diff.append(0. if last is None else float(np.abs(u - last[:len(u)]).mean()))
    u = u - u.mean()
    near = [*near[-3:], u / (float(np.sqrt(u @ u)) + 30)]
    like.append(float(near[0] @ near[3]) if len(near) == 4 else 1.)  # 第 k 项比的是 k-3 和 k，也就是第 k-1 帧的前两帧和后一帧
    last, n = g, n + 1
if p.wait():
    sys.exit("ffmpeg")
leaps = [i for i in range(7, n - 7) if diff[i] >= 8 and diff[i] == max(diff[i - 3:i + 4]) and like[i + 1] < .6 and diff[i] >= 3 * np.median(diff[i - 7:i] + diff[i + 1:i + 8])]
print(json.dumps(dict(frames=n, runs=runs, jumps=jumps, leaps=leaps)))
"""


def scan(path, size, python) -> dict:
    w, h = WIDE, max(2, round(WIDE * size[1] / size[0] / 2) * 2)
    r = subprocess.run([str(python), "-c", _SCAN, str(path), str(w), str(h)], stdin=subprocess.DEVNULL, capture_output=True)
    if r.returncode:
        raise HarnessError("逐帧量画面失败：" + r.stderr.decode("utf-8", "replace")[-300:].replace(str(path), Path(path).name), "PICTURE_FAILED")
    return json.loads(r.stdout.decode().splitlines()[-1]) | dict(size=[w, h])


def shapes(runs, times, size) -> list[dict]:
    """runs：[黑边格数 [上下, 左右] 或 None（全黑、看不准）, 起帧, 止帧]。返回片头的画幅和之后每一次变化。"""
    (w, h), far = size, lambda a, b: max(abs(a[0] - b[0]), abs(a[1] - b[1]))
    end = lambda n: times[min(n + 1, len(times) - 1)]
    held = []
    for s, a, b in runs:
        if s is None:
            continue
        if held and far(held[-1][0], s) <= NEAR and (a - held[-1][2] <= 1 or end(held[-1][2]) - times[held[-1][1]] >= STAY_MS):
            held[-1][2] = b
        else:
            held.append([s, a, b])
    held = [x for x in held if end(x[2]) - times[x[1]] >= STAY_MS]
    out = []
    for i, (s, a, b) in enumerate(held):
        if out and far(out[-1]["_s"], s) <= NEAR:
            out[-1]["_b"] = b
            continue
        if 0 < i < len(held) - 1:  # 慢慢变宽变窄的途中：前后都只挪几格、朝同一个方向、没停住
            p, q = held[i - 1], held[i + 1]
            way = lambda k: (s[k] - p[0][k]) * (q[0][k] - s[k]) >= 0
            if far(p[0], s) <= STEP and far(s, q[0]) <= STEP and way(0) and way(1) and a - p[2] <= 3 and q[1] - b <= 3 and end(b) - times[a] < 1500:
                continue
        x = dict(ms=round(times[a]), ratio=round((w - 2 * s[1]) / (h - 2 * s[0]), 2),
                 bars="、".join(n for n, k, full in (("上下", 0, h), ("左右", 1, w)) if s[k] > full * 0.02) or "没有", _s=s, _b=b)
        if out and i and held[i - 1][2] > out[-1]["_b"]:  # 中间跳过了几格：从离开旧画幅起算
            x |= dict(ms=round(end(out[-1]["_b"])), to_ms=round(times[a]))
        out.append(x)
    return [{k: v for k, v in x.items() if k[0] != "_"} for x in out]


def bursts(ms) -> list[list]:
    """连得很密的跳变，一串一组。"""
    out = []
    for t in ms:
        out[-1].append(t) if out and t - out[-1][-1] <= GAP_MS else out.append([t])
    return [x for x in out if len(x) >= LEAST]


def measure(src, tl: dict, times, python) -> dict:
    v = tl["video"]
    r = scan(src, (v["width"], v["height"]), python)
    if abs(r["frames"] - len(times)) > 1:
        raise HarnessError(f"逐帧量画面读到 {r['frames']} 帧，时间表有 {len(times)} 帧，对不上", "FRAME_RANGE")
    n = len(times)
    return dict(shapes=shapes([[s, min(a, n - 1), min(b, n - 1)] for s, a, b in r["runs"]], times, r["size"]),
                flashes=[dict(ms=t) for x in bursts([round(times[k]) for k in r["jumps"] if k < n]) for t in x],
                leaps=[round(times[k]) for k in r["leaps"] if k < n])


def hints(got: dict, org: int, dur: int) -> dict:
    """落在这一窗里的，换成局部毫秒。画幅没变过就不提。"""
    if got.get("picture_error"):
        return dict(picture_shape=dict(rows=[], note="程序没量成画幅和快闪，自己留意画面宽窄有没有变"))
    out, rows = {}, got.get("shapes") or []
    say = lambda x: dict(ratio=x["ratio"], bars=x["bars"])
    inside = [x for x in rows if x.get("to_ms", x["ms"]) > org and x["ms"] < org + dur]
    before = [x for x in rows if x.get("to_ms", x["ms"]) <= org]
    if inside and (before or len(inside) > 1):
        loc = lambda t: max(0, min(dur, round(t - org)))
        out["picture_shape"] = dict(rows=[*([dict(local_ms=0) | say(before[-1])] if before else []), *(dict(local_ms=loc(x["ms"]), **({"to_ms": loc(x["to_ms"])} if "to_ms" in x else {})) | say(x) for x in inside)],
                                    note=f"程序逐帧量的画幅：ratio 是去掉黑边后画面宽比高约几比一，bars 是黑边在哪，有 to_ms 的是从 local_ms 慢慢变到那时。停留不到 {STAY_MS / 1000} 秒的没列，很暗的画面可能量不准。看着确实变了，就写进那一条镜头的描述；为什么变看得出再写")
    if flash := bursts([x["ms"] for x in got.get("flashes") or () if org <= x["ms"] < org + dur]):
        out["flashes"] = dict(rows=[dict(start_ms=round(x[0] - org), end_ms=round(x[-1] - org), count=len(x)) for x in flash],
                              note="程序逐帧量的：这一段里前后两帧明显不同的次数。闪光、频闪也会算进去，很像的两个画面可能漏算。成组写快切时，quick_cuts 参照这个数，不用自己估；只是闪光、没换画面，就不要当切镜")
    return out

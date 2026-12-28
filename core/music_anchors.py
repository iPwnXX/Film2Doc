"""配乐锚点：先用 Demucs 把人声和伴奏拆开，再在伴奏轨上找骤变、渐变和静默。

用途是补“人一直在说话、只有配乐停了”这个盲区——总音量几乎不变，直接量响度看不出来。
产出只是提示：伴奏轨里也会混进环境声和没拆干净的人声，所以每条都标 evidence="separated"，须由听过声音的一方确认。

依赖本机 ~/.venvs/demucs。分离在子进程里离线运行，权重缺失时直接报错，不会联网下载。检测部分只用标准库。
"""
import json
import math
import os
import subprocess
import tempfile
import time
from array import array
from pathlib import Path
from statistics import median

from .common import HarnessError, atomic_write, canonical, dump_json, ffmpeg, load_json, sha, tool_python
from .contact_sheet import warning
from .timeline import FILL, _dot, has_sound

DEMUCS_PY = tool_python("OAA_DEMUCS_PY", "demucs", Path.home() / ".venvs/demucs/bin/python")
MODEL = "htdemucs"
HOP_MS = 10
RATE = 16000                              # 量能量用的采样率
CHUNK_MS, PAD_MS = 600_000, 5_000         # 长片分段分离，两侧多带一点再裁掉
SILENT_DB = -120.0
SEED = 0                                  # 固定 Demucs 的随机平移，保证重跑结果相同

PARAMS = dict(
    side_ms=300,      # 边界两侧各看多长；取中位数，短促的音符起伏和单个字的残留不会触发
    step_db=12.0,     # 两侧落差至少这么大
    floor_db=-60.0,   # 低于此值一律当作没有声音
    leak_db=35.0,     # 伴奏比同刻人声低这么多以上，视为没拆干净的人声残留
    apart_ms=400,     # 两个锚点的最小间隔
    ramp_ms=150,      # 变化过程超过这么长，按渐变处理
    fade_ms=2000,     # 找渐变的平台最多看这么远
    fade_drop_db=6.0, # 消失前已比平台低这么多，说明是一路变小而不是突然停
    quiet_ms=500,     # 静默区间至少这么长才登记
)

# 在 Demucs 进程内固定随机种子（它默认随机平移输入，会让每次结果略有不同）、装上断网钩子，再运行它的命令行入口
_GUARD = """
import random, runpy, sys
random.seed(int(sys.argv.pop(1)))
def hook(event, args):
    if event == "socket.getaddrinfo" or (event == "socket.connect" and isinstance(args[1], tuple)):
        raise RuntimeError("OFFLINE_GUARD")
sys.addaudithook(hook)
sys.argv = ["demucs.separate", *sys.argv[1:]]
runpy.run_module("demucs.separate", run_name="__main__")
"""


# ---------------------------------------------------------------- 分离

def weights(python=DEMUCS_PY, model=MODEL) -> list[Path]:
    """确认环境和权重都在本机。返回权重文件；缺任何一样都报错并说明缺什么。"""
    python = Path(python)
    if not python.exists():
        raise HarnessError("找不到 Demucs 虚拟环境", "DEMUCS_MISSING")
    spec = next(python.parents[1].glob(f"lib/python3*/site-packages/demucs/remote/{model}.yaml"), None)
    if spec is None:
        raise HarnessError(f"Demucs 没装好，或不认识模型 {model}", "DEMUCS_MISSING")
    line = next(x for x in spec.read_text().splitlines() if x.startswith("models:"))
    hub = Path(os.environ.get("TORCH_HOME", Path.home() / ".cache/torch")) / "hub/checkpoints"
    out = []
    for sig in line.split("[")[1].split("]")[0].replace("'", "").replace('"', "").split(","):
        hit = next(hub.glob(f"{sig.strip()}-*.th"), None)
        if hit is None:
            raise HarnessError(f"缺少 Demucs 权重 {sig.strip()}；本工具不会自动下载", "WEIGHTS_MISSING")
        out.append(hit)
    return out


def separate(wav, out_dir, python=DEMUCS_PY, model=MODEL, device="mps") -> dict:
    """拆成人声与伴奏两轨。图形处理器失败时退回纯处理器，并如实写进结果。"""
    hub = weights(python, model)[0].parents[2]
    env = dict(HOME=str(Path.home()), PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin", TORCH_HOME=str(hub),
               HF_HUB_OFFLINE="1", PYTHONDONTWRITEBYTECODE="1")
    note, tail = [], ""
    for dev in dict.fromkeys((device, "cpu")):
        t = time.perf_counter()
        # clamp 而不是默认的整体缩放：缩放会让各段音量对不上
        r = subprocess.run([str(python), "-c", _GUARD, str(SEED), "--two-stems", "vocals", "-n", model, "-d", dev, "--clip-mode", "clamp",
                            "-o", str(out_dir), "--filename", "{stem}.{ext}", str(wav)],
                           env=env, stdin=subprocess.DEVNULL, capture_output=True)
        stems = {k: Path(out_dir) / model / f"{n}.wav" for k, n in (("vocals", "vocals"), ("music", "no_vocals"))}
        if r.returncode == 0 and all(p.exists() for p in stems.values()):
            return dict(stems=stems, device=dev, seconds=time.perf_counter() - t, warnings=note)
        tail = r.stderr.decode("utf-8", "replace")[-400:].replace(str(Path.home()), "~")
        note = [warning("DEVICE_FALLBACK", f"{dev} 上分离失败，已改用纯处理器")]
    raise HarnessError(f"Demucs 分离失败：{tail}", "SEPARATION_FAILED")


def envelope(path) -> list[float]:
    """每 10 毫秒一个能量值（dBFS）。"""
    x = array("f")
    x.frombytes(ffmpeg("-loglevel", "error", "-i", path, "-map", "0:a:0", "-ac", "1", "-ar", RATE, "-f", "f32le", "-").stdout)
    n = RATE * HOP_MS // 1000
    out = []
    for i in range(0, len(x) - n + 1, n):
        w = x[i:i + n]
        e = _dot(w, w) / n
        out.append(round(10 * math.log10(e), 2) if e > 1e-12 else SILENT_DB)
    return out


def separated_envelopes(src, tl: dict, cache, start_ms=0, end_ms=None, python=DEMUCS_PY, device="mps", keep_stem=False) -> dict:
    """提取音频 → 分离 → 两轨能量曲线。曲线第 0 格对应原片 origin_ms。

    音频断口在提取时按时间戳补成静音，因此整段只有一个固定偏移。结果按片源、范围、模型缓存；中间的大文件用完即删。"""
    if not has_sound(tl):
        raise HarnessError("片源没有声音", "NO_AUDIO")
    if Path(src).stat().st_size != tl["size_bytes"]:
        raise HarnessError("片源文件与时间表登记的大小不符", "SOURCE_MISMATCH")
    zero = tl["container_start_ms"]
    limit = zero + tl["duration_ms"]
    a, b = max(start_ms, zero), limit if end_ms is None else min(end_ms, limit)
    if b - a < 1000:
        raise HarnessError("范围不足 1 秒，或不在片长内", "BAD_RANGE")
    ident = dict(schema=2, source=tl["sha256"], range=[a, b], model=MODEL, weights=[w.name for w in weights(python)], hop=HOP_MS, rate=RATE, seed=SEED)
    cache = Path(cache)
    file = cache / f"env-{sha(canonical(ident))[:16]}.json"
    stems = sorted(cache.glob(f"{file.stem}-*.flac"))
    if file.exists() and (stems or not keep_stem):
        return load_json(file) | dict(cached=True)
    cache.mkdir(parents=True, exist_ok=True)
    env, sec, warns, dev, peak = dict(vocals=[], music=[]), dict(extract=0.0, separate=0.0, envelope=0.0), [], set(), 0
    for c, s in enumerate(range(a, b, CHUNK_MS)):
        e = min(b, s + CHUNK_MS)
        ps, pe = max(a, s - PAD_MS), min(b, e + PAD_MS)
        with tempfile.TemporaryDirectory(dir=cache, prefix="sep-") as d:
            t0 = time.perf_counter()
            wav, dur = Path(d) / "mix.wav", f"{(pe - ps) / 1000:.3f}"
            ffmpeg("-loglevel", "error", "-ss", f"{(ps - zero) / 1000:.3f}", "-i", src, "-t", dur, "-map", "0:a:0", "-vn",
                   "-af", f"{FILL},apad=whole_dur={dur}", "-ac", "2", "-ar", "44100", "-c:a", "pcm_f32le", wav)
            t1 = time.perf_counter()
            r = separate(wav, d, python, device=device)
            t2 = time.perf_counter()
            for k, p in r["stems"].items():
                got, want = envelope(p), (pe - ps) // HOP_MS
                if abs(len(got) - want) > 2:
                    raise HarnessError(f"分离后的长度变了：应有 {want} 格，实得 {len(got)} 格", "STEM_LENGTH")
                got += [SILENT_DB] * (want - len(got))
                env[k] += got[(s - ps) // HOP_MS:(e - ps) // HOP_MS]
            peak = max(peak, sum(p.stat().st_size for p in Path(d).rglob("*") if p.is_file()))
            if keep_stem:
                ffmpeg("-loglevel", "error", "-i", r["stems"]["music"], "-ac", "1", "-c:a", "flac",
                       cache / f"{file.stem}-{c:03d}-from{ps}ms.flac")
            sec["extract"] += t1 - t0
            sec["separate"] += t2 - t1
            sec["envelope"] += time.perf_counter() - t2
            dev.add(r["device"])
            warns += [w for w in r["warnings"] if w not in warns]
    rec = dict(ident, origin_ms=a, device=sorted(dev), seconds={k: round(v, 2) for k, v in sec.items()}, temp_peak_bytes=peak,
               warnings=warns, **env)
    atomic_write(file, json.dumps(rec) + "\n")
    return rec | dict(cached=False)


# ---------------------------------------------------------------- 检测（纯计算）

def effective(music, vocals, p=PARAMS) -> list[float]:
    """把静音和人声残留压到同一个底，只留下可信的伴奏能量。"""
    out = []
    for i, m in enumerate(music):
        loud = max(vocals[max(0, i - 5):i + 6], default=SILENT_DB)
        out.append(p["floor_db"] if m < max(p["floor_db"], loud - p["leak_db"]) else m)
    return out


def _split(x) -> int:
    """把一段曲线切成两截、使两截各自最平的位置。"""
    n, total = len(x), sum(x)
    best, at, left = float("-inf"), 1, 0.0
    for k in range(1, n):
        left += x[k - 1]
        gain = left * left / k + (total - left) ** 2 / (n - k)
        if gain > best + 1e-9:
            best, at = gain, k
    return at


def detect(music, vocals, params=None) -> dict:
    """在能量曲线上找变化点。返回 changes（格序号、方向、形状、两侧电平）与 quiet（静默区间）。"""
    p = PARAMS | (params or {})
    x = effective(music, vocals, p)
    n, side, apart = len(x), p["side_ms"] // HOP_MS, p["apart_ms"] // HOP_MS
    if not n:
        return dict(changes=[], quiet=[])
    pad = [x[0]] * side + x + [x[-1]] * side
    med = [median(pad[i:i + side]) for i in range(n + side + 1)]
    step = [med[i + side] - med[i] for i in range(n)]  # 第 i 格：右侧中位数减左侧中位数
    peaks = []
    for i in sorted((i for i in range(n) if abs(step[i]) >= p["step_db"]), key=lambda i: -abs(step[i])):
        if all(abs(i - j) >= apart for j in peaks):
            peaks.append(i)

    rows, peaks = [], sorted(peaks)
    for q, i in enumerate(peaks):
        # 只在与左右邻点的中线之间定位，也不越过上一条的终点，保证结果不乱序、不重叠
        left = max((peaks[q - 1] + i) // 2, rows[-1]["end_frame"]) if q else 0
        right = (i + peaks[q + 1]) // 2 if q + 1 < len(peaks) else n
        lo, hi = max(left, i - side), min(right, i + side)
        a = b = k = lo + _split(x[lo:hi]) if hi - lo > 1 else max(lo, i)
        before, after = med[i], med[i + side]
        first, last = max(left, k - 2 * side), min(right, k + 2 * side)
        top = max(before, after)

        def loud(j):
            return median(x[max(0, j - 2):j + 3]) >= top - 3
        # 从变化点往两边走，直到回到两侧各自的平台；走得远就是渐变
        if after < before:
            while a > first and not loud(a - 1):
                a -= 1
            while b < last and x[b] > after + 3:
                b += 1
        else:
            while a > first and x[a - 1] > before + 3:
                a -= 1
            while b < last and not loud(b):
                b += 1
        ramp, reach = (b - a) * HOP_MS >= p["ramp_ms"], p["fade_ms"] // HOP_MS
        far = max(left, k - reach) if after < before else min(right, k + reach)
        # 平台取更远处的电平：长淡出的末尾掉得很快，紧邻处已经是变小后的声音，只看它会误判成骤停
        flat = max(med[min(far + side, i):i + 1] if after < before else med[i + side:max(far, i + side) + 1], default=top)
        top = max(top, flat)
        if after < before and (ramp or top - before >= p["fade_drop_db"]):
            # 找跌落 3 dB 的位置，再按“振幅匀速降到零”推回起点：跌 3 dB 时全程已过 29.3%
            j = b
            while j > far and not loud(j - 1):
                j -= 1
            a, before = max(far, min(a, round((j - 0.293 * b) / 0.707))), top
        elif after > before and ramp:
            # 起点就是离开静音的一刻；升到差 3 dB 时已走完 70.7%，据此推出终点
            j = a
            while j < far and not loud(j):
                j += 1
            b, after = min(far, max(b, round(a + (j - a) / 0.707))), top
        else:
            a = b = k
        rows.append(dict(frame=a, end_frame=b, direction="in" if after > before else "out", shape="gradual" if b > a else "hard",
                         before_db=round(before, 1), after_db=round(after, 1), step_db=round(after - before, 1)))

    merged = []  # 同一处渐变可能冒出两个峰，合并成一条
    for r in rows:
        q = merged[-1] if merged else None
        if q and q["direction"] == r["direction"] and r["frame"] <= q["end_frame"] + apart:
            q.update(end_frame=max(q["end_frame"], r["end_frame"]), shape="gradual", after_db=r["after_db"], step_db=round(r["after_db"] - q["before_db"], 1))
        else:
            merged.append(r)

    quiet, s = [], None
    for i in range(n + 1):
        low = i < n and x[i] <= p["floor_db"]
        if low and s is None:
            s = i
        elif not low and s is not None:
            if (i - s) * HOP_MS >= p["quiet_ms"]:
                quiet.append([s, i])
            s = None
    return dict(changes=merged, quiet=quiet)


# ---------------------------------------------------------------- 锚点

def playing(quiet, start_ms, end_ms, least_ms=1000) -> list[list[int]]:
    """伴奏轨没有静下来的时段。伴奏轨混有环境声和残留人声，只说明“可能还有音乐”。"""
    out, cur = [], start_ms
    for a, b in [*sorted((q["start_ms"], q["end_ms"]) for q in quiet), (end_ms, end_ms)]:
        a = min(max(a, start_ms), end_ms)
        if a - cur >= least_ms:
            out.append([round(cur), round(a)])
        cur = max(cur, min(b, end_ms))
    return out


def build(env: dict, tl: dict, params=None) -> dict:
    """能量曲线 → 带编号的锚点，时间换成原片毫秒。可直接交给 plan --anchors。"""
    p, org, gaps = PARAMS | (params or {}), env["origin_ms"], tl["audio"]["gaps"]
    found = detect(env["music"], env["vocals"], p)
    rows = []
    for i, c in enumerate(found["changes"], 1):
        ms, end = org + c["frame"] * HOP_MS, org + c["end_frame"] * HOP_MS
        near = [v > -45 for v in env["vocals"][max(0, c["frame"] - 30):c["frame"] + 30]]
        talk = sum(near) >= 0.3 * len(near)
        w = []
        if talk:
            w.append(warning("SPEECH_ACTIVE", "变化发生时有人在说话，可能是没拆干净的人声，须听辨"))
        if any(g["at_ms"] - 50 <= ms <= g["resume_ms"] + 50 for g in gaps):
            w.append(warning("NEAR_SOURCE_GAP", "紧挨片源的声音断口，可能只是补进去的静音"))
        if c["shape"] == "gradual":
            w.append(warning("ONSET_APPROXIMATE", "渐变起点由电平回推，误差大于骤变"))
        if min(c["before_db"], c["after_db"]) > p["floor_db"]:
            w.append(warning("NOT_SILENT", "只是音量变化，伴奏轨并未完全静下来"))
        rows.append(dict(anchor_id=f"m{i:04d}", ms=ms, end_ms=end, kind=("music_fade_" if c["shape"] == "gradual" else "music_") + c["direction"],
                         direction=c["direction"], shape=c["shape"], before_db=c["before_db"], after_db=c["after_db"], step_db=c["step_db"],
                         speech_active=talk, evidence="separated", warnings=w))
    notes = list(env["warnings"]) + [warning("SEPARATED_EVIDENCE", "伴奏轨含环境声、音效与残留人声；锚点只作提示，不能直接入档")]
    if not rows:
        notes.append(warning("NO_CHANGE", "没有找到变化点；极慢的渐变和落差小于门槛的变化不会报出"))
    return dict(schema="oaa-music-anchors/0.1", source_id=tl["source_id"], source_sha256=tl["sha256"], range_ms=env["range"], model=env["model"],
                weights=env["weights"], device=env["device"], seed=env["seed"], params=p, evidence="separated",
                time_map=dict(origin_ms=org, hop_ms=HOP_MS, gaps_filled=len(gaps)), anchors=rows,
                quiet=[dict(start_ms=org + a * HOP_MS, end_ms=org + b * HOP_MS) for a, b in found["quiet"]],
                seconds=env["seconds"], temp_peak_bytes=env["temp_peak_bytes"], warnings=notes)


def run(src, tl: dict, cache, out=None, params=None, **k) -> dict:
    r = build(separated_envelopes(src, tl, cache, **k), tl, params)
    if out:
        dump_json(out, r)
    return r

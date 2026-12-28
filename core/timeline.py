"""L0 统一时钟：给片源建一张可信的时间表，再把任何切片、转码件上的局部时间换算回原片。

时间约定：毫秒 = 容器时间戳（PTS）× 1000。局部毫秒从切片自己的 0 点起算。
映射记录 slice_map 的核心是 pieces：每一片给出 local_start_ms 与 offset_ms，原片时间 = 局部时间 + offset_ms。
"""
import math
import re
import wave
from array import array
from bisect import bisect_right
from collections import Counter
from itertools import accumulate
from operator import mul
from statistics import median

from .common import DriftError, HarnessError, MapError, ffmpeg, ffprobe_json, file_sha, run

FP_LEN = 5            # 视频包指纹长度
AUDIO_OK_MS = 40.0    # 音频误差目标
DRIFT_ERR_MS = 100.0  # 超过即报错
GAP_MIN_MS = 1.0      # 音频时间戳断口的判定下限
HW, HH = 72, 64       # 感知哈希工作尺寸：可整除出 9×8（dHash）与 8×8（aHash）
SR = 8000             # 互相关采样率

try:
    from math import sumprod as _dot  # 3.12+
except ImportError:
    def _dot(a, b):
        return sum(map(mul, a, b))


# ---------------------------------------------------------------- 片源登记

def _streams(path) -> tuple[dict, dict | None, dict | None]:
    info = ffprobe_json(path, "-show_format", "-show_streams")
    pick = lambda kind: next((s for s in info["streams"] if s["codec_type"] == kind
                              and not s.get("disposition", {}).get("attached_pic")), None)
    return info["format"], pick("video"), pick("audio")


def packets(path, stream="v:0") -> list[dict]:
    """按文件存储顺序列出封包：时间戳、大小、内容校验、是否关键帧。"""
    out = run(["ffprobe", "-v", "error", "-select_streams", stream, "-show_data_hash", "CRC32",
               "-show_entries", "packet=pts_time,size,flags,data_hash", "-of", "compact=p=0", path]).stdout.decode()
    rows = []
    for line in out.splitlines():
        kv = dict(x.split("=", 1) for x in line.split("|") if "=" in x)
        if kv.get("pts_time", "N/A") == "N/A":
            continue
        rows.append(dict(ms=float(kv["pts_time"]) * 1000, size=int(kv["size"]),
                         hash=kv.get("data_hash", ""), key="K" in kv.get("flags", "")))
    return rows


def _decoded_video_ms(path) -> list[float]:
    out = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "frame=best_effort_timestamp_time",
               "-of", "csv=p=0", path]).stdout.decode()
    return [float(m) * 1000 for m in re.findall(r"^(-?[\d.]+)", out, re.M)]


def _decoded_audio(path) -> tuple[int, list[tuple[int, int]]]:
    err = ffmpeg("-copyts", "-i", path, "-map", "0:a:0", "-af", "ashowinfo", "-f", "null", "-").stderr.decode("utf-8", "replace")
    rate = int(re.search(r"Parsed_ashowinfo.*? rate:(\d+)", err)[1])
    return rate, [(int(p), int(n)) for p, n in re.findall(r"Parsed_ashowinfo.*? pts:(-?\d+) .*?nb_samples:(\d+)", err)]


def _all_zero(path) -> bool:
    """声音轨从头到尾一个声音样本都没有（全是零）。哪怕只有极轻的底噪也不算。"""
    log = ffmpeg("-i", path, "-map", "0:a:0", "-af", "astats=measure_perchannel=none:measure_overall=Peak_level", "-f", "null", "-").stderr.decode("utf-8", "replace")
    return re.findall(r"Peak level dB: (\S+)", log) == ["-inf"]


def has_sound(tl: dict) -> bool:
    """片源有没有声音。没有声音轨，或整条声音轨全是零，都算没有。"""
    return bool(tl.get("audio")) and not tl["audio"].get("all_zero")


def all_zero(wav, start_ms, end_ms) -> bool:
    """切好的 WAV 里这一截的样本是不是全是零。和 astra-ear/listen.py 决定送不送听用的是同一个算法，要改一起改。"""
    with wave.open(str(wav), "rb") as f:
        r = f.getframerate()
        a = max(0, round(start_ms)) * r // 1000
        f.setpos(min(a, f.getnframes()))
        raw = f.readframes(max(0, round(end_ms) * r // 1000 - a))
    return bool(raw) and not any(raw)


def _priming(path, stream: dict) -> int:
    """AAC 等编码器在开头预留的样本数；MP4 里通常只写在首包的 skip_samples 里。"""
    d = ffprobe_json(path, "-select_streams", "a:0", "-read_intervals", "%+#1", "-show_entries", "packet=pts:packet_side_data=skip_samples")
    side = [x.get("skip_samples", 0) for p in d.get("packets", []) for x in p.get("side_data_list", [])]
    return int(max([int(stream.get("initial_padding") or 0), *map(int, side)]))


def find_audio_gaps(rate, frames, min_ms=GAP_MIN_MS) -> list[dict]:
    """相邻解码帧首尾不相接即断口。gap_ms 为正是缺了一段，为负是重叠。"""
    k = rate / 1000
    return [dict(at_ms=round((p + n) / k), gap_ms=round((q - p - n) / k, 1), resume_ms=round(q / k))
            for (p, n), (q, _) in zip(frames, frames[1:]) if abs(q - p - n) > min_ms * k]


def register_source(path, source_id: str) -> dict:
    """片源体检。结果不含本机路径和文件名。"""
    fmt, v, a = _streams(path)
    rec = dict(schema="oaa-timeline/0.1", source_id=source_id, sha256=file_sha(path), size_bytes=int(fmt["size"]),
               duration_ms=round(float(fmt["duration"]) * 1000), container_start_ms=round(float(fmt.get("start_time", 0)) * 1000),
               time_axis="毫秒 = 容器时间戳 × 1000", video=None, audio=None)
    if v:
        num, den = map(int, v["r_frame_rate"].split("/"))
        pk = sorted(p["ms"] for p in packets(path))
        fr = _decoded_video_ms(path)
        steps = [b - a_ for a_, b in zip(fr, fr[1:])]
        step = median(steps) if steps else 1000 * den / num
        # 容忍容器时间基的取整误差（如毫秒级时间基下 33/34 交替）
        on = [abs(s - step) <= 1.5 for s in steps]
        share = sum(on) / len(on) if on else 1.0
        rec["video"] = dict(
            codec=v["codec_name"], width=v["width"], height=v["height"], fps=v["r_frame_rate"], avg_fps=v["avg_frame_rate"],
            timebase=v["time_base"], packets=len(pk), frames=len(fr), start_ms=round(fr[0], 3), end_ms=round(fr[-1] + step, 3),
            nominal_step_ms=round(step, 3), share_at_nominal_step=round(share, 6),
            packet_steps_irregular=sum(abs(b - a_ - step) > 1.5 for a_, b in zip(pk, pk[1:])),
            cadence="cfr" if all(on) else "cfr_with_jumps" if share >= 0.99 else "vfr", is_vfr=share < 0.99,
            jumps=[dict(at_ms=round(fr[i], 1), step_ms=round(steps[i], 1), extra_ms=round(steps[i] - step, 1))
                   for i, ok in enumerate(on) if not ok][:500])
    if a:
        rate, frames = _decoded_audio(path)
        k = rate / 1000
        gaps = find_audio_gaps(rate, frames)
        rec["audio"] = dict(
            codec=a["codec_name"], profile=a.get("profile"), sample_rate=rate, channels=a["channels"], timebase=a["time_base"],
            start_ms=round(frames[0][0] / k, 3), end_ms=round(sum(frames[-1]) / k, 3), decoded_samples=sum(n for _, n in frames),
            priming_samples=_priming(path, a), gap_threshold_ms=GAP_MIN_MS, gap_count=len(gaps),
            total_gap_ms=round(sum(g["gap_ms"] for g in gaps), 1), gaps=gaps, **(dict(all_zero=True) if _all_zero(path) else {}))
    if v and a:
        rec["av_start_offset_ms"] = round(rec["video"]["start_ms"] - rec["audio"]["start_ms"], 3)
        rec["av_end_offset_ms"] = round(rec["video"]["end_ms"] - rec["audio"]["end_ms"], 3)
    return rec


def scan_cuts(path, min_score=10.0) -> list[dict]:
    """ffmpeg scdet 硬切候选。只求给窗口规划提供落刀点，不代替人工裁决。"""
    out = ffmpeg("-loglevel", "error", "-copyts", "-i", path, "-map", "0:v:0", "-an", "-fps_mode", "passthrough",
                 "-vf", "scdet=t=100:sc_pass=0,metadata=print:file=-", "-f", "null", "-").stdout.decode()
    rows, t = [], 0.0
    for line in out.splitlines():
        if line.startswith("frame:"):
            t = float(re.search(r"pts_time:(-?[\d.]+)", line)[1]) * 1000
        elif line.startswith("lavfi.scd.score="):
            s = float(line.split("=")[1])
            if s >= min_score:
                if rows and t - rows[-1]["ms"] <= 120:
                    if s > rows[-1]["score"]:
                        rows[-1] = dict(ms=round(t), score=s)
                else:
                    rows.append(dict(ms=round(t), score=s))
    return rows


# ---------------------------------------------------------------- 切片与转码

def cut_lossless(src, out, start_ms, end_ms) -> None:
    """不重新编码的切片。实际起点会退到 start_ms 之前最近的关键帧，所以切完必须回映，不能拿请求起点当真。

    片源带 B 帧时，ffmpeg 会把定位点再往前挪 3/23 秒（约 130.4 ms），恰好落在关键帧上的请求会因此多退一整组画面、撑破体积，这里预先抵消。"""
    v = _streams(src)[1]
    ss = start_ms + (131 if start_ms > 0 and v and int(v.get("has_b_frames") or 0) else 0)
    ffmpeg("-loglevel", "error", "-ss", f"{ss / 1000:.3f}", "-i", src, "-t", f"{(end_ms - ss) / 1000:.3f}",
           "-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy", "-avoid_negative_ts", "make_zero", out)


FILL = "aresample=async=1:first_pts=0:min_hard_comp=0.01"  # 按时间戳补齐断口


def make_proxy(src, out, start_ms, end_ms, height=None, cfr=True) -> None:
    """转码代理片：断口按时间戳补静音；cfr=True 时画面跳变处会补重复帧。"""
    ffmpeg("-loglevel", "error", "-ss", f"{start_ms / 1000:.3f}", "-i", src, "-t", f"{(end_ms - start_ms) / 1000:.3f}",
           "-map", "0:v:0?", "-map", "0:a:0?", *(["-vf", f"scale=-2:{height}"] if height else []), "-af", FILL,
           "-fps_mode", "cfr" if cfr else "vfr", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "96k", "-ac", "1", "-movflags", "+faststart", out)


def blank_audio(out, start_ms, end_ms, rate=16000) -> dict:
    """片源没有声音时占位的空白 WAV，让后面按窗取文件的步骤照常走。返回 slice_map，起止就是计划的起止。"""
    ffmpeg("-loglevel", "error", "-f", "lavfi", "-i", f"anullsrc=r={rate}:cl=mono", "-t", f"{(end_ms - start_ms) / 1000:.3f}", "-c:a", "pcm_s16le", out)
    piece = [dict(local_start_ms=0, offset_ms=round(start_ms, 3))]
    return dict(schema="oaa-slice-map/0.1", method="blank", local_duration_ms=round(end_ms - start_ms), origin_ms=round(start_ms, 3), first_video_local_ms=None,
                pieces=dict(video=piece, audio=piece), max_residual_ms=0.0, padding=dict(video=[], audio=[]), warnings=[dict(code="NO_SOUND", detail="片源没有声音，这是占位的空白文件，不用听")])


def cut_audio(src, out, start_ms, end_ms, rate=16000) -> None:
    ffmpeg("-loglevel", "error", "-ss", f"{start_ms / 1000:.3f}", "-i", src, "-t", f"{(end_ms - start_ms) / 1000:.3f}",
           "-map", "0:a:0", "-vn", "-af", f"{FILL},apad=whole_dur={(end_ms - start_ms) / 1000:.3f}",
           "-ac", "1", "-ar", str(rate), "-c:a", "pcm_s16le", out)


# ---------------------------------------------------------------- 无损切片：视频包指纹

def match_packets(orig: list[dict], seg: list[dict], fp_len=FP_LEN) -> dict:
    """用开头连续 fp_len 个包的（大小, 内容校验）在原片里找唯一落点，再逐包核对整段。
    画面静止时短指纹可能撞车，此时加长指纹直到唯一；加到整段仍不唯一就报错，不猜。"""
    if len(seg) < fp_len:
        raise MapError(f"切片只有 {len(seg)} 个视频包，不足 {fp_len}", "FINGERPRINT_TOO_SHORT")
    for key in (lambda p: (p["size"], p["hash"]), lambda p: p["size"]):  # 换容器可能改写内容，退到只比大小
        o, s = [key(p) for p in orig], [key(p) for p in seg]
        hits = [i for i in range(len(o) - fp_len + 1) if o[i] == s[0] and o[i:i + fp_len] == s[:fp_len]]
        n = fp_len
        while len(hits) > 1 and n < len(s):
            n = min(n * 2, len(s))
            hits = [i for i in hits if o[i:i + n] == s[:n]]
        if hits:
            break
    if not hits:
        raise MapError("原片中找不到该视频包指纹", "FINGERPRINT_NOT_FOUND")
    if len(hits) > 1:
        raise MapError(f"指纹在原片中命中 {len(hits)} 处，无法唯一定位", "FINGERPRINT_AMBIGUOUS")
    i = hits[0]
    pairs = list(zip(orig[i:], seg))
    bad = sum(key(p) != key(q) for p, q in pairs) + len(seg) - len(pairs)
    # 切片末尾常因重排少几个包，比对只容忍极少量不符
    if bad > max(2, 0.01 * len(seg)):
        raise MapError(f"{len(seg)} 个包里有 {bad} 个与原片不符", "PACKET_MISMATCH")
    return dict(orig_index=i, fp_len=n, checked=len(pairs), mismatched=bad,
                points=[(q["ms"], p["ms"] - q["ms"]) for p, q in pairs if key(p) == key(q)])


def _late_first_frame(ms) -> list[dict]:
    return [dict(code="LATE_FIRST_FRAME", detail=f"首帧从局部 {ms:.0f} ms 才开始，之前有声无画", ms=round(ms, 1))] if ms > 1 else []


def map_lossless(src, seg, orig_packets=None) -> dict:
    """无损切片回映：返回 slice_map。orig_packets 可传入缓存，批量切片时免得反复扫描原片。"""
    sp = packets(seg)
    m = match_packets(orig_packets or packets(src), sp)
    offs = [o for _, o in m["points"]]
    origin = median(offs)
    drift = max(abs(o - origin) for o in offs)
    if drift > DRIFT_ERR_MS:
        raise DriftError(f"同一切片内包时间差漂移 {drift:.1f} ms", residual_ms=drift)
    fmt, _, a = _streams(seg)
    dur = round(float(fmt["duration"]) * 1000)
    first = min(p["ms"] for p in sp)
    piece = [dict(local_start_ms=0, offset_ms=round(origin, 3))]
    return dict(schema="oaa-slice-map/0.1", method=f"packet-fingerprint-{m['fp_len']}", local_duration_ms=dur,
                origin_ms=round(origin, 3), first_video_local_ms=round(first, 3),
                pieces=dict(video=piece, audio=piece if a else []), max_residual_ms=round(drift, 3),
                evidence=dict(orig_packet_index=m["orig_index"], packets_checked=m["checked"], packets_mismatched=m["mismatched"]),
                padding=dict(video=[], audio=[]), warnings=_late_first_frame(first))


# ---------------------------------------------------------------- 转码件：感知哈希 + 波形互相关

def gray_frames(path, a_ms, b_ms) -> list[tuple[float, bytes]]:
    """解出 [a, b) 内的小灰度图与真实时间戳。"""
    start = float(ffprobe_json(path, "-show_entries", "format=start_time")["format"].get("start_time", 0))
    ss = max(0.0, a_ms / 1000 - start)
    # 时长限制必须放在输入端：select 会丢掉范围外的帧，放在输出端就永远等不到结束，会一路解码到片尾
    r = ffmpeg("-copyts", "-ss", f"{ss:.3f}", "-t", f"{b_ms / 1000 - start - ss + 0.5:.3f}", "-i", path, "-map", "0:v:0", "-an",
               "-vf", f"select='between(t,{a_ms / 1000 - 0.0005:.4f},{b_ms / 1000 - 0.0005:.4f})',scale={HW}:{HH}:flags=area,format=gray,showinfo=checksum=0",
               "-fps_mode", "passthrough", "-f", "rawvideo", "-")
    ts = [float(x) * 1000 for x in re.findall(rb"Parsed_showinfo.*? pts_time:\s*(-?[\d.]+)", r.stderr)]
    n = HW * HH
    return [(t, r.stdout[i * n:(i + 1) * n]) for i, t in enumerate(ts) if len(r.stdout) >= (i + 1) * n]


def phash(img: bytes) -> int:
    """dHash（左右相邻亮度比较，64 位）拼 aHash（与均值比较，64 位）。"""
    def pool(cols, rows):
        w, h = HW // cols, HH // rows
        return [[sum(sum(img[(y * h + j) * HW + x * w:(y * h + j) * HW + (x + 1) * w]) for j in range(h)) for x in range(cols)] for y in range(rows)]
    bits = 0
    for row in pool(9, 8):
        for p, q in zip(row, row[1:]):
            bits = bits << 1 | (p > q)
    cells = [c for row in pool(8, 8) for c in row]
    mean = sum(cells) / 64
    for c in cells:
        bits = bits << 1 | (c > mean)
    return bits


def _mad(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def _match_frames(proxy, source) -> dict:
    """代理片一小段连续帧对原片一段帧：哈希粗选偏移，像素差精选。"""
    st = [t for t, _ in source]
    sh, ph = [phash(f) for _, f in source], [phash(f) for _, f in proxy]
    anchor = proxy[len(proxy) // 2][0]  # 用中间帧提出候选偏移，首尾即使没有对应画面也不影响
    half = median([b - a for a, b in zip(st, st[1:])]) / 2 if len(st) > 1 else 20.0

    def pairs(off):
        out = []
        for k, (t, _) in enumerate(proxy):
            j = bisect_right(st, t + off + half) - 1
            if t + off > st[-1] + 2 * half:
                return None
            out.append((k, max(0, j)))  # 原片画面尚未开始的位置，转码会用第一帧垫上
        return out if sum(t + off + half < st[0] for t, _ in proxy) <= len(proxy) // 3 else None

    cand = []
    for t in st:
        ps = pairs(t - anchor)
        if ps:
            cand.append((sum((ph[k] ^ sh[j]).bit_count() for k, j in ps) / len(ps), t - anchor, ps))
    if not cand:
        return dict(ok=False, why="搜索范围内没有可比对的原片画面")
    cand.sort(key=lambda c: c[0])
    fine = sorted((sum(_mad(proxy[k][1], source[j][1]) for k, j in ps[::3]) / len(ps[::3]), off, h) for h, off, ps in cand[:12])
    mad, off, ham = fine[0]
    if ham > 24 or mad > 12:
        return dict(ok=False, why=f"画面对不上：哈希差 {ham:.1f}/128，像素差 {mad:.1f}")
    # 与最佳几乎一样好的其他偏移 → 画面静止，分不清是哪一帧
    same = [o for m, o, _ in fine if m - mad < max(0.12, 0.15 * mad)]
    return dict(ok=True, offset_ms=off, hamming=round(ham, 2), mad=round(mad, 2), ambiguous=max(same) - min(same) > 2 * half + 1,
                span_ms=round(max(same) - min(same), 1))


def _pcm(path, a_ms, dur_ms) -> array:
    r = ffmpeg("-loglevel", "error", "-ss", f"{max(0, a_ms) / 1000:.3f}", "-i", path, "-t", f"{dur_ms / 1000:.3f}", "-map", "0:a:0",
               "-af", FILL, "-ac", "1", "-ar", str(SR), "-f", "s16le", "-")
    x = array("h")
    x.frombytes(r.stdout[:len(r.stdout) // 2 * 2])
    if a_ms < 0:
        x = array("h", bytes(2 * round(-a_ms * SR / 1000))) + x
    return x


def _rms(x) -> float:
    return math.sqrt(_dot(x, x) / len(x)) if len(x) else 0.0


def _ncc(t, s, lags) -> list[tuple[float, int]]:
    """归一化互相关：模板 t 在 s 的各个起点上的相似度。"""
    n = len(t)
    mt = sum(t) / n
    tt = [x - mt for x in t]
    et = math.sqrt(_dot(tt, tt)) or 1.0
    c1, c2 = [0, *accumulate(s)], [0, *accumulate(x * x for x in s)]
    out = []
    for g in lags:
        if g < 0 or g + n > len(s):
            continue
        e = c2[g + n] - c2[g] - (c1[g + n] - c1[g]) ** 2 / n
        out.append((_dot(tt, s[g:g + n]) / (et * math.sqrt(e)) if e > n else 0.0, g))
    return out


def _match_audio(tpl, win) -> dict:
    """返回模板在窗口内的起点（样本）。先在 1 kHz 上粗找，再在 8 kHz 上精修到单个样本。"""
    d = SR // 1000
    dec = lambda x: [sum(x[i:i + d]) / d for i in range(0, len(x) - d + 1, d)]
    ct, cw = dec(list(tpl)), dec(list(win))
    r = _ncc(ct, cw, range(len(cw) - len(ct) + 1))
    if not r:
        return dict(ok=False, why="窗口太短")
    pk, g = max(r)
    rival = max((v for v, i in r if abs(i - g) > 8), default=0.0)
    f = _ncc(list(tpl), list(win), range(max(0, (g - 3) * d), (g + 3) * d + 1))
    fp, fg = max(f)
    # 纯音、循环音乐会出现多个等高峰，此时不能定位
    return dict(ok=fp >= 0.6 and rival < 0.92 * pk, start=fg, peak=round(fp, 3), rival=round(rival, 3),
                why=None if fp >= 0.6 and rival < 0.92 * pk else "相似度低或有并列峰")


def fit_pieces(points, jumps, kind="") -> tuple[list[dict], float]:
    """把若干（局部毫秒, 偏移）观测拟合成分片常数映射。

    jumps 是原片自带断口（局部位置, 大小）。相邻观测的偏移变化若等于其间断口之和，说明转码把断口压没了，属可解释，另起一片；
    其余变化计为漂移，单步或同一片内累计超过 100 ms 都报错。"""
    points = sorted(points)
    pieces, group, worst = [dict(local_start_ms=0)], [points[0][1]], 0.0

    def close():
        nonlocal worst
        spread = max(group) - min(group)
        worst = max(worst, spread)
        if spread > DRIFT_ERR_MS:
            raise DriftError(f"{kind}偏移在同一片内变化 {spread:.1f} ms，超过 {DRIFT_ERR_MS:.0f} ms 且没有断口可以解释", residual_ms=round(spread, 1))
        pieces[-1]["offset_ms"] = round(median(group), 3)

    for (t0, o0), (t1, o1) in zip(points, points[1:]):
        inside = [j for j in jumps if t0 < j[0] <= t1]
        opts = [(0.0, None)] + ([(sum(j[1] for j in inside), inside[0][0])] if inside else [])
        total, at = min(opts, key=lambda x: abs(o1 - o0 - x[0]))
        if at is not None:
            close()
            pieces.append(dict(local_start_ms=round(at, 3), explained_by_source_gap_ms=round(total, 1)))
            group = [o1]
            if abs(o1 - o0 - total) > DRIFT_ERR_MS:
                raise DriftError(f"{kind}偏移变化 {o1 - o0:.1f} ms，断口只能解释 {total:.1f} ms", residual_ms=round(abs(o1 - o0 - total), 1))
            worst = max(worst, abs(o1 - o0 - total))
        else:
            group.append(o1)
    close()
    return pieces, worst


def _video_points(src, proxy, dur, origin, search) -> list[dict]:
    """首、中、尾三处各取约 2 秒连续帧；某处画面静止就在邻近再找，最多挪 4 次。"""
    span = min(2000.0, dur / 3)
    out = []
    for name, base, step in (("head", 0.0, span), ("mid", dur / 2 - span / 2, span), ("tail", dur - span, -span)):
        best = None
        for k in range(5):
            a = base + k * step
            if a < 0 or a + span > dur + 1:
                break
            pf = gray_frames(proxy, a, a + span + 1)
            if len(pf) < 3:
                continue
            sf = gray_frames(src, max(0.0, a + origin - search), a + origin + span + search)
            m = _match_frames(pf, sf) if sf else dict(ok=False, why="原片该处无画面")
            m.update(probe=name, local_ms=round(pf[0][0], 1))
            if best is None or (m["ok"] and (not best["ok"] or best["ambiguous"])):
                best = m
            if m["ok"] and not m["ambiguous"]:
                break
        if best:
            out.append(best)
    return out


def _loudest(pcm) -> float:
    """最响的 1.5 秒有多响。和 _audio_points 挑探针的办法一样：低于 20 就没东西可比。"""
    m = min(len(pcm), round(1.5 * SR))
    return max((_rms(pcm[i:i + m]) for i in range(0, len(pcm) - m + 1, SR // 4)), default=0.0) if m else 0.0


def _audio_points(src, proxy, dur, origin, search, jumps) -> tuple[list[dict], array]:
    """在首、中、尾以及每个断口两侧取最响的 1.5 秒做互相关。"""
    n = round(min(1500.0, dur / 4) * SR / 1000)
    px, sx = _pcm(proxy, 0, dur), _pcm(src, origin - search, dur + 2 * search)
    edges = [0.0, *[j[0] for j in jumps if 0 < j[0] < dur], dur]
    zones = []
    for a, b in zip(edges, edges[1:]):
        if b - a < 800:
            continue
        w = (b - a) / 3
        zones += [(a, a + w), (a + w, b - w), (b - w, b)] if b - a >= 6000 else [(a, b)]
    out = []
    for a, b in zones:
        i0, i1 = round(a * SR / 1000), min(len(px), round(b * SR / 1000))
        m = min(n, i1 - i0)
        starts = sorted(range(i0, i1 - m + 1, max(1, SR // 4)), key=lambda i: -_rms(px[i:i + m]))
        best = dict(ok=False, why="该段近乎静音", local_ms=round(a, 1))
        tried = []
        for i in starts:
            if len(tried) == 4 or _rms(px[i:i + m]) < 20:
                break
            if any(abs(i - t) < m // 2 for t in tried):
                continue
            tried.append(i)
            # 断口被压没时，断口后的真实位置会晚于预期，搜索窗要把累计断口算进去
            late = sum(max(0.0, j[1]) for j in jumps if j[0] <= a + 1)
            w1 = min(len(sx), i + m + round((2 * search + late) * SR / 1000))
            r = _match_audio(px[i:i + m], sx[i:w1])
            r["local_ms"] = round(i * 1000 / SR, 1)
            if r["ok"]:
                r["offset_ms"] = round(r.pop("start") * 1000 / SR + origin - search, 3)
                best = r
                break
            r.pop("start", None)
            best = r
        out.append(best)
    return out, px


def map_transcoded(src, proxy, expected_origin_ms, timeline=None, search_ms=1000.0) -> dict:
    """转码代理片回映。expected_origin_ms 是切片时请求的起点，真实偏移由画面与波形测出。

    timeline 传 register_source 的结果时，会用原片断口解释偏移跳变，并核对断口处是否补了帧、补了静音。"""
    fmt, v, a = _streams(proxy)
    dur = float(fmt["duration"]) * 1000
    org = float(expected_origin_ms)
    tl = timeline or {}
    local = lambda items, at, size: [(j[at] - org, j[size]) for j in items if 0 < j[at] - org < dur]
    aj = local((tl.get("audio") or {}).get("gaps", []), "at_ms", "gap_ms")
    vj = local((tl.get("video") or {}).get("jumps", []), "at_ms", "extra_ms") if not (tl.get("video") or {}).get("is_vfr") else []
    step = (tl.get("video") or {}).get("nominal_step_ms", 40.0)
    warn, pieces, worst, first_v = [], dict(video=[], audio=[]), {}, None
    vp, ap, padding = [], [], dict(video=[], audio=[])

    if v:
        times = sorted(p["ms"] for p in packets(proxy))
        first_v = times[0]
        vp = _video_points(src, proxy, dur, org, search_ms)
        good = [(p["local_ms"], p["offset_ms"]) for p in vp if p["ok"] and not p["ambiguous"]]
        if not any(p["ok"] for p in vp):
            raise MapError("首、中、尾画面都无法与原片对上：" + "；".join(p["why"] for p in vp), "NO_VIDEO_MATCH")
        lost = [p["probe"] for p in vp if not p["ok"]]
        if lost:
            raise DriftError(f"{'、'.join(lost)} 画面在预期位置 ±{search_ms:.0f} ms 内找不到，可能中途错位或内容被换", residual_ms=search_ms)
        if good:
            pieces["video"], worst["video"] = fit_pieces(good, vj, "画面")
        else:
            warn.append(dict(code="STATIC_PICTURE", detail="画面全程静止，无法独立测出画面偏移"))
        warn += _late_first_frame(first_v)
        lead = (tl.get("video") or {}).get("start_ms", 0) - org
        if lead > step / 2:
            padding["video"].append(dict(local_ms=0, source_gap_ms=round(lead, 1), repeated_frames=max(0, sum(t < lead - step / 2 for t in times))))
        for at, extra in vj:
            fr = gray_frames(proxy, max(0.0, at - step / 2), at + extra + 1.5 * step)
            dup = sum(_mad(p[1], q[1]) < 0.6 for p, q in zip(fr, fr[1:]))
            if dup and extra > step / 2:
                padding["video"].append(dict(local_ms=round(at, 1), source_gap_ms=extra, repeated_frames=dup))
    if a:
        ap, px = _audio_points(src, proxy, dur, org, search_ms, aj)
        good = [(p["local_ms"], p["offset_ms"]) for p in ap if p["ok"]]
        if good:
            pieces["audio"], worst["audio"] = fit_pieces(good, aj, "声音")
        elif any(p.get("peak") is not None for p in ap):
            raise MapError("代理片有声音，但波形与原片对不上", "NO_AUDIO_MATCH")
        else:
            warn.append(dict(code="SILENT_AUDIO", detail="全程近乎静音，无法独立测出声音偏移"))
        if len(pieces["audio"]) == 1:
            for at, gap in aj:
                hole = px[round((at + 5) * SR / 1000):round((at + gap - 5) * SR / 1000)]
                padding["audio"].append(dict(local_ms=round(at, 1), source_gap_ms=gap, silent=bool(len(hole)) and _rms(hole) < 60))
    if not pieces["video"] and not pieces["audio"]:
        # 片子有声音，只是这一段静音（片尾名单、黑场）：原片同一段也这么静，就不是切坏了，按请求的起点算
        if not a or _loudest(_pcm(src, org, dur)) >= 40:
            raise MapError("声音和画面都没有可用的对齐证据", "NO_EVIDENCE")
        pieces["audio"] = [dict(local_start_ms=0, offset_ms=round(org, 3), inferred=True)]

    # 音画各自的偏移必须互相吻合，否则模型看到和听到的不是同一刻
    skew = None
    if pieces["video"] and pieces["audio"]:
        skew = round(pieces["audio"][0]["offset_ms"] - pieces["video"][0]["offset_ms"], 3)
        if abs(skew) > DRIFT_ERR_MS:
            raise DriftError(f"音画相对错开 {skew:.1f} ms", residual_ms=abs(skew))
        if abs(skew) > AUDIO_OK_MS:
            warn.append(dict(code="AV_SKEW", detail=f"音画相对错开 {skew:.1f} ms，超过 {AUDIO_OK_MS:.0f} ms 目标"))
    if len(pieces["audio"]) > 1 or len(pieces["video"]) > 1:
        warn.append(dict(code="GAP_COLLAPSED", detail="转码时没有补齐原片断口，断口后的局部时间必须按分片换算"))
    for k in ("video", "audio"):
        pieces[k] = pieces[k] or [dict(p, inferred=True) for p in pieces["audio" if k == "video" else "video"]] if (v if k == "video" else a) else []
    for k, lim in (("video", step), ("audio", AUDIO_OK_MS)):
        if worst.get(k, 0) > lim + 0.5:
            warn.append(dict(code=f"{k.upper()}_DRIFT", detail=f"{k} 残余漂移 {worst[k]:.1f} ms，超过目标 {lim:.0f} ms"))
    first = (pieces["video"] or pieces["audio"])[0]["offset_ms"]
    return dict(schema="oaa-slice-map/0.1", method="dhash+ahash+xcorr", local_duration_ms=round(dur), origin_ms=first,
                expected_origin_ms=org, first_video_local_ms=None if first_v is None else round(first_v, 3), pieces=pieces,
                max_residual_ms=round(max(worst.values(), default=0.0), 3), av_skew_ms=skew,
                audio_priming_samples=_priming(proxy, a) if a else 0,
                evidence=dict(video=vp, audio=ap), padding=padding, warnings=warn)


# ---------------------------------------------------------------- 换算

def to_global(slice_map: dict, local_ms, stream="video") -> int:
    """局部毫秒 → 原片毫秒。整个 Harness 只有这里做这件事。"""
    if not 0 <= local_ms <= slice_map["local_duration_ms"]:
        raise HarnessError(f"局部时间 {local_ms} 不在 0..{slice_map['local_duration_ms']} 内", "LOCAL_OUT_OF_RANGE")
    ps = slice_map["pieces"][stream] or slice_map["pieces"]["audio" if stream == "video" else "video"]
    i = bisect_right([p["local_start_ms"] for p in ps], local_ms) - 1
    return round(local_ms + ps[max(0, i)]["offset_ms"])


def to_local(slice_map: dict, source_ms) -> int | None:
    """原片毫秒 → 切片局部毫秒。落在切片外，或落在被转码压掉的断口里，返回 None。"""
    ps = slice_map["pieces"]["video"] or slice_map["pieces"]["audio"]
    ends = [p["local_start_ms"] for p in ps[1:]] + [slice_map["local_duration_ms"]]
    for p, end in zip(ps, ends):
        t = source_ms - p["offset_ms"]
        if p["local_start_ms"] - 0.5 <= t <= end + 0.5:
            return max(0, round(t))
    return None


def timeline_map(source: dict, slices: dict[str, dict]) -> dict:
    """片源时间表 + 各切片映射，合成一份可以整体归档的 timeline_map。"""
    return dict(schema="oaa-timeline-map/0.1", source=source, slices=slices, methods=dict(Counter(
        p["method"] for p in slices.values())))

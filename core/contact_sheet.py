"""按准确时间取帧拼图，以及台词长截图的安全选帧。服务所有“只能看图”或“帧数有限”的路线。

三步：时间表定出每个请求时刻屏幕上是哪一帧 → ffmpeg 只解码附近一小段 → 用解码器报告的真实时间戳核对。
拼图、角标和 PNG 编码都用标准库完成，不依赖字体文件，也不要求 ffmpeg 带文字滤镜。
"""
import json
import re
import struct
import zlib
from bisect import bisect_left, bisect_right
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from pathlib import Path

from .common import HarnessError, add_rows, atomic_write, ffmpeg, load_json, read_jsonl, sha
from .timeline import _streams, packets, to_global, to_local

GROUP_GAP_MS, GROUP_SPAN_MS = 4_000, 20_000  # 相距很近的帧合并成一次解码
JUMP_CAP = 500                               # register_source 最多登记这么多处帧间跳变
CUT_MARGIN = 2                               # 长截图离切镜至少隔开的帧数


SHRINK_PX = 2000  # 长边超过这么多，常用的看图工具会先缩小再给模型看（各家不同，取较小的）。只提醒


def shrunk(size) -> str | None:
    """图大到会被缩小时，说一声。"""
    if max(size) > SHRINK_PX:
        return f"这张图 {size[0]}×{size[1]}，打开时可能先被缩小，小字会更糊。要看字或细节，就少放几格，或用 --crop 左,上,宽,高 加大 --width 单独放大那一块"


def warning(code, detail, **data) -> dict:
    return dict(code=code, detail=detail, **data)


def timecode(ms) -> str:
    ms = round(ms)
    h, m, s = ms // 3_600_000, ms // 60_000 % 60, ms // 1000 % 60
    return (f"{h}:" if h else "") + f"{m:02d}:{s:02d}.{ms % 1000:03d}"


# ---------------------------------------------------------------- 帧时间表

def frame_times(tl: dict, src=None) -> tuple[list[float], list[dict]]:
    """从片源登记结果还原每一帧的时间戳。登记信息不足以还原时（可变帧率、跳变过多），改为只扫封包重读，并给警告。"""
    v = tl.get("video")
    if not v:
        raise HarnessError("片源没有画面", "NO_VIDEO")
    n, jumps, first, last = v["frames"], v["jumps"], v["start_ms"], v["end_ms"] - v["nominal_step_ms"]
    if n == 1:
        return [first], []
    regular = n - 1 - len(jumps)
    if not v["is_vfr"] and len(jumps) < JUMP_CAP and regular > 0:
        # 步长用全片反推，不用登记里取整过的数，否则长片尾部会累计偏出半帧
        step = (last - first - sum(j["step_ms"] for j in jumps)) / regular
        out, t0 = [], first
        for j in jumps:
            k = round((j["at_ms"] - t0) / step)
            out += [t0 + i * step for i in range(k + 1)]
            t0 = j["at_ms"] + j["step_ms"]
        out += [t0 + i * step for i in range(round((last - t0) / step) + 1)]
        if len(out) == n and abs(step - v["nominal_step_ms"]) <= 1.5:  # 反推的步长须与登记一致，否则说明帧数或跳变记录有误
            return out, []
    if src is None:
        raise HarnessError("时间表不足以还原逐帧时间，需要提供片源重读", "TIMES_UNAVAILABLE")
    return sorted(p["ms"] for p in packets(src)), [warning("TIMES_REPROBED", "登记结果不足以还原逐帧时间，已改为重读封包时间戳")]


def window_edges(tl, src, mapping, end_ms) -> list[int]:
    """当前窗内开始显示的第一帧和最后一帧，返回局部毫秒。"""
    times, _ = frame_times(tl, src)
    # 切片按毫秒归属，帧时标由帧率累计。11 秒可能算成 10999.99984
    # 毫秒，若先按浮点数分窗再取整，会在前窗和后窗各漏一帧。
    first = bisect_left(times, to_global(mapping, 0), key=round)
    stop = bisect_left(times, to_global(mapping, end_ms), key=round)
    if first >= stop:
        return []
    return sorted({t for i in (first, stop - 1)
                   if (t := to_local(mapping, times[i])) is not None and 0 <= t < end_ms})


def snap(times, ms) -> int:
    """该时刻屏幕上正显示的那一帧的序号；1 毫秒容差吸收取整。"""
    return max(0, bisect_right(times, ms + 1) - 1)


# ---------------------------------------------------------------- 取帧

def _aspect(path) -> float:
    """显示宽高比：计入像素宽高比和旋转标记（ffmpeg 解码时会自动转正）。"""
    v = _streams(path)[1]
    num, den = map(int, (v.get("sample_aspect_ratio") or "1:1").split(":"))
    r = v["width"] * (num or 1) / (v["height"] * (den or 1))
    turn = next((abs(int(s["rotation"])) for s in v.get("side_data_list", []) if "rotation" in s), 0)
    return 1 / r if turn % 180 == 90 else r


def _decode(src, group, start_ms, vf, size) -> list[tuple[float, bytes]]:
    """group 为 [(毫秒, 容差)]。-ss 与 -to 都写在 -i 之前：写在后面会一路解码到片尾。"""
    expr = "+".join(f"between(t,{(m - h) / 1000:.5f},{(m + h) / 1000:.5f})" for m, h in group)
    a, b = max(0.0, group[0][0] - start_ms - 200), group[-1][0] - start_ms + 500
    r = ffmpeg("-copyts", "-ss", f"{a / 1000:.3f}", "-to", f"{b / 1000:.3f}", "-i", src, "-map", "0:v:0", "-an",
               "-vf", f"select='{expr}',showinfo=checksum=0,{vf}", "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
    log = r.stderr.decode("utf-8", "replace")
    tb = re.search(r"showinfo.*?config in time_base: (\d+)/(\d+)", log)
    pts = [int(x) * 1000 * int(tb[1]) / int(tb[2]) for x in re.findall(r"Parsed_showinfo.*? pts:\s*(-?\d+)", log)]
    n = size[0] * size[1] * 3
    if len(r.stdout) != n * len(pts):
        raise HarnessError(f"解码器报告 {len(pts)} 帧，画面数据却是 {len(r.stdout) / n:g} 帧", "FRAME_DATA_MISMATCH")
    return [(t, r.stdout[i * n:(i + 1) * n]) for i, t in enumerate(pts)]


def grab(src, tl: dict, times_ms, width=256, crop=None, times=None) -> dict:
    """按原片毫秒取帧。返回 frames（真实时间戳 + RGB）、请求与实得的数目、缺了哪些、warnings。

    crop 为 (左, 上, 宽, 高)，取 0–1 的比例。times 可传入 frame_times 的结果，批量取帧时免得重算。"""
    if Path(src).stat().st_size != tl["size_bytes"]:
        raise HarnessError("片源文件与时间表登记的大小不符", "SOURCE_MISMATCH")
    asked = [float(t) for t in times_ms]
    if not asked:
        raise HarnessError("没有给出取帧时间", "NO_TIMES")
    x, y, cw, ch = crop or (0, 0, 1, 1)
    if not (0 <= x < 1 and 0 <= y < 1 and 0 < cw <= 1 - x + 1e-9 and 0 < ch <= 1 - y + 1e-9) or width < 16:
        raise HarnessError("裁切须为 0–1 的比例且不越界，宽度不小于 16", "BAD_GEOMETRY")
    warns = []
    if times is None:
        times, warns = frame_times(tl, src)
    step = tl["video"]["nominal_step_ms"]
    want, outside, far = {}, [], []
    for t in asked:
        if not times[0] - step <= t <= times[-1] + step:
            outside.append(round(t))
            continue
        i = snap(times, t)
        want.setdefault(i, []).append(round(t, 3))
        if t - times[i] > 1.5 * step:
            far.append(round(t))
    if outside:
        warns.append(warning("OUT_OF_RANGE", f"{len(outside)} 个时间不在画面范围内，已跳过", ms=outside))
    if far:
        warns.append(warning("PICTURE_GAP", f"{len(far)} 个时间落在画面断口里，取的是断口前最后一帧", ms=far))
    if len(want) < len(asked) - len(outside):
        warns.append(warning("SAME_FRAME", f"{len(asked) - len(outside) - len(want)} 个请求与别的请求落在同一帧，已合并"))

    def tol(i):  # 不到与邻帧间隔的一半，保证一次只选中一帧
        return 0.45 * min([times[k + 1] - times[k] for k in (i - 1, i) if 0 <= k < len(times) - 1] or [step])

    groups = []
    for i in sorted(want):
        p = (times[i], tol(i))
        if groups and p[0] - groups[-1][-1][0] < GROUP_GAP_MS and p[0] - groups[-1][0][0] < GROUP_SPAN_MS:
            groups[-1].append(p)
        else:
            groups.append([p])
    size = (width, max(1, round(width / (_aspect(src) * cw / ch))))
    vf = f"crop=iw*{cw}:ih*{ch}:iw*{x}:ih*{y}:exact=1,scale={size[0]}:{size[1]}:flags=lanczos,setsar=1"
    with ThreadPoolExecutor(4) as ex:
        got = [f for r in ex.map(lambda g: _decode(src, g, tl["container_start_ms"], vf, size), groups) for f in r]
    frames, left = [], dict(want)
    for t, rgb in got:
        i = min((k for k in left), key=lambda k: abs(times[k] - t), default=None)
        if i is None or abs(times[i] - t) > tol(i) + 0.5:
            warns.append(warning("UNEXPECTED_FRAME", f"多解出一帧 {t:.3f} ms，未采用", ms=round(t, 3)))
            continue
        frames.append(dict(ms=round(t, 3), requested_ms=left.pop(i), rgb=rgb))
    missing = [round(times[i], 3) for i in sorted(left)]
    if missing:
        warns.append(warning("FRAME_COUNT", f"应取 {len(want)} 帧，实得 {len(frames)} 帧", ms=missing))
    return dict(frames=sorted(frames, key=lambda f: f["ms"]), size=size, requested=len(asked), expected=len(want),
                obtained=len(frames), missing_ms=missing, warnings=warns)


# ---------------------------------------------------------------- 角标与 PNG

_ROWS = {  # 5×7 点阵，每行一个十六进制数
    "0": "0E 11 13 15 19 11 0E", "1": "04 0C 04 04 04 04 0E", "2": "0E 11 01 02 04 08 1F", "3": "1F 02 04 02 01 11 0E",
    "4": "02 06 0A 12 1F 02 02", "5": "1F 10 1E 01 01 11 0E", "6": "06 08 10 1E 11 11 0E", "7": "1F 01 02 04 08 08 08",
    "8": "0E 11 11 0E 11 11 0E", "9": "0E 11 11 0F 01 02 0C", "A": "0E 11 11 1F 11 11 11", "B": "1E 11 11 1E 11 11 1E",
    "C": "0E 11 10 10 10 11 0E", "D": "1E 11 11 11 11 11 1E", "E": "1F 10 10 1E 10 10 1F", "F": "1F 10 10 1E 10 10 10",
    "G": "0E 11 10 17 11 11 0F", "H": "11 11 11 1F 11 11 11", "I": "0E 04 04 04 04 04 0E", "J": "07 02 02 02 02 12 0C",
    "K": "11 12 14 18 14 12 11", "L": "10 10 10 10 10 10 1F", "M": "11 1B 15 15 11 11 11", "N": "11 11 19 15 13 11 11",
    "O": "0E 11 11 11 11 11 0E", "P": "1E 11 11 1E 10 10 10", "Q": "0E 11 11 11 15 12 0D", "R": "1E 11 11 1E 14 12 11",
    "S": "0F 10 10 0E 01 01 1E", "T": "1F 04 04 04 04 04 04", "U": "11 11 11 11 11 11 0E", "V": "11 11 11 11 11 0A 04",
    "W": "11 11 11 15 15 15 0A", "X": "11 11 0A 04 0A 11 11", "Y": "11 11 11 0A 04 04 04", "Z": "1F 01 02 04 08 10 1F",
    ":": "00 0C 0C 00 0C 0C 00", ".": "00 00 00 00 00 0C 0C", "#": "0A 0A 1F 0A 1F 0A 0A", "-": "00 00 00 1F 00 00 00",
    "/": "00 01 02 04 08 10 00", "+": "00 04 04 1F 04 04 00", "_": "00 00 00 00 00 00 1F", "?": "0E 11 01 02 04 00 04", " ": "00 00 00 00 00 00 00"}
FONT = {c: [int(x, 16) for x in r.split()] for c, r in _ROWS.items()}
LINE_H = 18
INK, PAPER = b"\xff\xe6\x00", b"\x00\x00\x00"


def _label(lines, width, s) -> bytes:
    """黑底黄字的角标条，s 为放大倍数。放不下就截断。"""
    out = []
    for text in lines:
        text = [FONT.get(c, FONT["?"]) for c in text.upper()[:width // (6 * s)]]
        top = (LINE_H - 7 * s) // 2
        for y in range(LINE_H):
            k = (y - top) // s
            row = b"".join((INK if x < 5 and g[k] >> (4 - x) & 1 else PAPER) * s for g in text for x in range(6)) if 0 <= k < 7 else b""
            out.append(row.ljust(width * 3, b"\0"))
    return b"".join(out)


def png(width, height, rgb: bytes) -> bytes:
    if len(rgb) != width * height * 3:
        raise HarnessError("像素数据与尺寸不符", "BAD_GEOMETRY")
    n = width * 3
    raw = b"".join(b"\0" + rgb[i:i + n] for i in range(0, len(rgb), n))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


def compose(cells, size, cols, gap=3) -> tuple[int, int, bytes]:
    """cells 为 [(rgb, [角标行])]，每格角标行数相同。"""
    w, h = size
    cols = min(cols, len(cells))
    tall = h + LINE_H * len(cells[0][1])
    zoom = 2 if 12 * max(len(t) for _, lines in cells for t in lines) <= w else 1  # 整张图用同一字号
    pics = [_label(lines, w, zoom) + rgb for rgb, lines in cells]
    n, pad, out = w * 3, bytes(gap * 3), []
    for r in range(0, len(pics), cols):
        row = pics[r:r + cols] + [bytes(tall * n)] * (cols - len(pics[r:r + cols]))
        out += [pad.join(p[y * n:(y + 1) * n] for p in row) for y in range(tall)]
        out.append(bytes((cols * w + (cols - 1) * gap) * 3 * gap))
    out.pop()
    rows = ceil(len(pics) / cols)
    return cols * w + (cols - 1) * gap, rows * tall + (rows - 1) * gap, b"".join(out)


# ---------------------------------------------------------------- 拼图

def make_sheet(src, tl: dict, times_ms, out_dir, name, slice_map=None, clock="source", label="source", cols=6, width=256, crop=None,
               max_cells=60, tags=None, win_id=None) -> dict:
    """取帧、拼图、写 index.jsonl（每格一行）。重跑同名拼图会替换旧记录。

    clock 说明 times_ms 是原片毫秒（source）还是切片局部毫秒（local，须给 slice_map）。
    label 决定角标印哪种时间：source、local 或 both。交给只认局部时间的模型时用 local，免得它把原片时间抄进答卷。
    tags 可为每个请求附一个短标记（英文、数字），印在角标末尾。"""
    if not re.fullmatch(r"[\w.-]+", name):
        raise HarnessError("拼图名只能用字母、数字、下划线、点和短横", "BAD_NAME")
    if clock not in ("source", "local") or label not in ("source", "local", "both") or cols < 1 or max_cells < 1:
        raise HarnessError("clock、label、cols 或 max_cells 取值不对", "BAD_ARGUMENT")
    if slice_map is None and (clock == "local" or label != "source"):
        raise HarnessError("用到局部时间时必须提供切片映射", "NO_SLICE_MAP")
    asked = list(times_ms)
    if tags is not None and len(tags) != len(asked):
        raise HarnessError("tags 与请求时间的个数不一致", "BAD_ARGUMENT")
    source_ms = [to_global(slice_map, t) for t in asked] if clock == "local" else asked
    g = grab(src, tl, source_ms, width, crop)
    if not g["frames"]:
        raise HarnessError("一帧也没有取到：" + "；".join(w["detail"] for w in g["warnings"]), "NO_FRAMES")
    tag_of = {}
    for t, tag in zip(source_ms, tags or []):
        tag_of.setdefault(round(float(t), 3), []).append(str(tag))
    out, warns = Path(out_dir), list(g["warnings"])
    rows, sheets, off_slice = [], [], 0
    pages = [g["frames"][i:i + max_cells] for i in range(0, len(g["frames"]), max_cells)]
    for p, frames in enumerate(pages, 1):
        file, cells = f"{name}.png" if len(pages) == 1 else f"{name}_{p:02d}.png", []
        for k, f in enumerate(frames):
            loc = to_local(slice_map, f["ms"]) if slice_map else None
            off_slice += bool(slice_map) and loc is None
            tag = " ".join(dict.fromkeys(x for t in f["requested_ms"] for x in tag_of.get(t, [])))
            stamp = dict(source=timecode(f["ms"]), local="LOC " + (timecode(loc) if loc is not None else "----"))
            lines = [stamp["source"], stamp["local"]] if label == "both" else [stamp[label]]
            lines[0] = f"#{len(rows) + 1} {lines[0]}" + (f" {tag}" if tag else "")
            cells.append((f["rgb"], lines))
            rows.append(dict(sheet=file, name=name, cell=len(rows) + 1, row=k // cols + 1, col=k % cols + 1, source_id=tl["source_id"],
                             source_ms=round(f["ms"]), source_pts_ms=f["ms"], requested_ms=f["requested_ms"], source_tc=timecode(f["ms"]),
                             local_ms=loc, win_id=win_id, tag=tag or None, crop=crop and list(crop), width=width, label=label))
        w, h, rgb = compose(cells, g["size"], cols)
        data = png(w, h, rgb)
        atomic_write(out / file, data)
        sheets.append(dict(file=file, sha256=sha(data), size=[w, h], cells=len(cells)))
    if big := next((x for s in sheets if (x := shrunk(s["size"]))), None):
        warns.append(warning("SHEET_SHRUNK", big))
    if off_slice:
        warns.append(warning("OUTSIDE_SLICE", f"{off_slice} 帧不在该切片内，没有局部时间"))
    add_rows(out / "index.jsonl", rows, lambda r: r.get("name") != name)
    return dict(schema="oaa-contact-sheet/0.1", name=name, source_id=tl["source_id"], source_sha256=tl["sha256"], win_id=win_id, clock=clock,
                requested=g["requested"], expected=g["expected"], obtained=g["obtained"], missing_ms=g["missing_ms"],
                frames_ms=[r["source_ms"] for r in rows], sheets=sheets, warnings=warns)


def spread(start_ms, end_ms, step_ms) -> list[float]:
    """[起, 止) 内等距取时刻；用序号相乘，避免步长累加出误差。"""
    if step_ms <= 0 or end_ms <= start_ms:
        raise HarnessError("范围或步长不对", "BAD_ARGUMENT")
    return [start_ms + i * step_ms for i in range(ceil((end_ms - start_ms) / step_ms))]


# ---------------------------------------------------------------- 长截图安全选帧

ROLES = {"on_screen": "画面中说话", "off_screen_reaction": "画外音 · 画面是听者（反应镜头）", "off_screen": "画外音 · 画面无人", "unknown": "画面人物未核对"}
ROLE_TAG = {"on_screen": "ON", "off_screen_reaction": "REACTION", "off_screen": "OFF", "unknown": "ROLE?"}


def picture_role(speaker_id, on_screen) -> str:
    """画面里有没有说话人。名单缺失或说话人未知时不猜。"""
    if on_screen is None or (on_screen and speaker_id in (None, "", "unknown", "multi")):
        return "unknown"
    return "on_screen" if speaker_id in on_screen else "off_screen_reaction" if on_screen else "off_screen"


def safe_windows(speech: dict, shots, times, margin=CUT_MARGIN) -> list[dict]:
    """发言区间与每个单一镜头的交集，再从镜头两端各让开 margin 帧。区间左闭右开。

    shots 每项含 id、start_ms、end_ms，可选 on_screen（画面里人物编号的列表；不知道就不要写，不要写成空列表）。"""
    out = []
    for s in shots:
        first, stop = bisect_left(times, s["start_ms"] - 0.6), bisect_left(times, s["end_ms"] - 0.6)
        a = max(first + margin, bisect_left(times, speech["start_ms"] - 0.6))
        b = min(stop - margin, bisect_left(times, speech["end_ms"] - 0.6))
        if b > a:
            out.append(dict(shot_id=s["id"], frames=range(a, b), shot_frames=(first, stop), role=picture_role(speech.get("speaker_id"), s.get("on_screen"))))
    return out


def choose_frames(speeches, shots, times, per=1, margin=CUT_MARGIN) -> list[dict]:
    """逐句给出可截图的帧。优先选说话人在画面里的镜头，其次选可用帧最多的镜头；一句话找不到安全帧时如实返回 none。"""
    if per < 1 or margin < 0:
        raise HarnessError("per 至少为 1，margin 不能为负", "BAD_ARGUMENT")
    shots = sorted(shots, key=lambda s: s["start_ms"])
    if any(b["start_ms"] < a["end_ms"] - 0.6 for a, b in zip(shots, shots[1:])):
        raise HarnessError("镜头表有重叠，无法判断单一镜头", "SHOT_OVERLAP")
    out = []
    for sp in speeches:
        row = dict(speech_id=sp["id"], speaker_id=sp.get("speaker_id"), status="none", warnings=[])
        out.append(row)
        ws = safe_windows(sp, shots, times, margin)
        if not ws:
            row["warnings"].append(warning("NO_SAFE_FRAME", f"发言与任一镜头的交集里，没有离切镜至少 {margin} 帧的画面"))
            continue
        w = max(ws, key=lambda x: (x["role"] == "on_screen", len(x["frames"])))
        rivals = [o for o in speeches if o is not sp and (o.get("speaker_id") is None or o.get("speaker_id") != sp.get("speaker_id"))]
        solo = [i for i in w["frames"] if not any(o["start_ms"] <= times[i] < o["end_ms"] for o in rivals)]
        pool = solo or list(w["frames"])
        n = min(per, len(pool))
        pick = [pool[round((k + 0.5) * len(pool) / n - 0.5)] for k in range(n)]
        mid = pick[n // 2]
        row.update(status="ok", shot_id=w["shot_id"], frame_ms=round(times[mid], 3), candidates_ms=[round(times[i], 3) for i in pick],
                   window_ms=[round(times[w["frames"][0]], 3), round(times[w["frames"][-1]], 3)], frames_from_cut=[mid - w["shot_frames"][0], w["shot_frames"][1] - 1 - mid],
                   picture_role=w["role"], picture_note=ROLES[w["role"]], windows=len(ws))
        if w["role"].startswith("off_screen"):
            row["warnings"].append(warning("SPEAKER_NOT_IN_PICTURE", ROLES[w["role"]] + "，截图不能当作说话人的样子"))
        elif w["role"] == "unknown":
            row["warnings"].append(warning("ROLE_UNKNOWN", "缺少画面人物名单或说话人未知，没有判断是否画外音"))
        if not solo:
            row["warnings"].append(warning("OVERLAP_SPEECH", "可用画面全程有别人同时说话"))
    return out


def load_rows(path) -> list[dict]:
    """读 JSON 数组或 JSONL。"""
    return read_jsonl(path) if str(path).endswith(".jsonl") else load_json(path)

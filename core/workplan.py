"""L2 窗口规划：把片子切成一文件一窗的冻结清单，并在请求发出前拦下任何超出渠道硬约束的参数。

本模块只产出计划和调用卡，不联网、不调用任何模型。
"""
import json
import os
import sys
from bisect import bisect_left
from fractions import Fraction
from itertools import accumulate
from math import ceil
from pathlib import Path

from . import stops
from .common import ChannelLimitError, OfflineBlocked, PlanError, atomic_write, canonical, load_json, sha
from .timeline import has_sound

RULES = 31             # 计划规则版本：2 起锚点按切片真实起点换算、镜头按接缝归属合并；3 起字段写法按 schema.py 强制；4 起切镜候选须写前后画面依据；5 起人物按 cast.py 登记对齐；6 起拿不准的说话人须写原因；7 起各窗看完后须看脸比对；8 起按顺序逐窗看，人物写称呼，说话人看嘴形；9 起伴奏还在响而没写音乐的，要重听后写明；10 起不限概述和每条的字数、条数，套话、漏标花括号、同外貌的脸只提醒；11 起各渠道用同一套镜头和切镜检查，看嘴形不限时长和张数；理由只查有没有写，称呼、存脸、比脸图、回看不再限长短和数量；12 起任务卡只详写眼下用得上的人，其余只印称呼和片子编号，册子里的人都能认领；群众可以合写。没有加严；13 起在没人说话的空隙里切段，看的时候可以延长；14 起裁歪的典型脸可以途中换掉，不连带重新核对，前面登记过的露脸也能挑来存。没有加严；15 起不再要求每 40 秒写一段，配乐和“听到”的时刻只提醒；看片途中也收小传；片源没有声音就不要求听音。没有加严；16 起组件可以开关，见 components.yaml，没跑的印在调用卡上。没有加严；17 起不用抄图上和卡上的码，程序知道的格式由程序补（见 fill.py），几处必填放宽。没有加严；18 起两窗交界处接回被截断的台词改成默认关。没有加严；19 起某一窗反复送听都没听到时，可以先写 no_audio 欠着往下看，补听补交（late）之前不能封存；片中一段完全无声照常切。没有加严；20 起交界处同一种声音写法差得多一点也并成一条，旧计划照旧算。没有加严；21 起一看就看不清嘴的，不用取图就能写 unclear；声音不像、但已裁决是同一人的，别段不再逐个问。没有加严；22 起新称呼有依据、没写从何时起的，由程序从最早的依据算起。没有加严；23 起程序核对过全程无声的一窗，不要求听音记录；交界处比对先去掉人名，只因提到同样的人就并成一条的不再并；疑问的结论可以写 likely。没有加严；24 起相邻两窗记到同一个人同一时刻的两句、只是写法不同，合成一条，两种写法都留。没有加严；25 起卡上久没露面的人印得太多时提醒写小传；一次可以裁完一组编号；取脸图可以直接用登记的位置。没有加严；26 起更正以前的理解时，可以在 rows 里点名跟着写错的旧记录，程序标上“已更正”，原文不动。没有加严；27 起一连串极快的切换可以成组写一条镜头，夹在中间的切点不用逐处写前后画面，头尾两刀和普通切点照旧；28 起跨段的音乐没并成一条时，后一条的 ext.continues 由程序标上接着哪一条；同一首歌跨段，大意里重复的开头去掉。没有加严；29 起一个镜头跨几段时，各段的描述按先后都留在合并后的镜头里，分段的放在 ext.parts；30 起歌词只写大意，程序在歌曲上标明“歌词未逐句记录”。没有加严；31 起交界处画面上的动作和文字一律不并，两条都留；修订前面一条时，后一窗写在同一条里、修订没带上的句子，先退回一次原样列出，再交就收，记在 ext.left_out
WRITABLE = 9           # 这一版起的底稿可以接着写：10 只放宽；11 对另外取图看画面的渠道多查镜头和切镜，只查新交的窗，已收的不重查。以后加严要把它提上来

# 每条渠道的硬约束。external 表示内容会离开本机。数字出处见 core/README.md。
CHANNELS = {
    "gemini-antigravity": dict(external=True, media="lossless", need=["video", "audio"], max_bytes=17_301_504, fps=1,
                               window_ms=145_000, overlap_ms=4_000, receipt="self_reported"),
    "openai-responses": dict(external=True, media="proxy", need=["video", "audio"], max_frames=590, fps=2,
                             window_ms=240_000, overlap_ms=2_000, receipt="measured", pcm=dict(rate=24_000, channels=1, width=2)),
    "flash-audio": dict(external=True, media="wav", need=["audio"], fps=0,
                        window_ms=55_000, overlap_ms=2_000, receipt="measured", pcm=dict(rate=16_000, channels=1, width=2)),
    "local": dict(external=False, media="none", need=[], fps=0, window_ms=120_000, overlap_ms=2_000, receipt="self_reported"),
}
ZOOM_MAX_FRAMES = 600  # Gemini 看片工具单次最多给的帧数，是工具的限制；出处见《Gemini视频能力测试/观测记录》


# ---------------------------------------------------------------- 离线开关

def require_channel(name: str, offline_only: bool = False) -> dict:
    """所有渠道的唯一入口。任一处声明离线即离线；离线时外部渠道与来历不明的渠道一律拒绝。"""
    offline = bool(offline_only) or os.environ.get("HARNESS_OFFLINE_ONLY", "").lower() in ("1", "true", "yes")
    spec = CHANNELS.get(name)
    if offline and (spec is None or spec["external"]):
        raise OfflineBlocked(f"offline_only 已开启，拒绝渠道 {name}", channel=name)
    if spec is None:
        raise PlanError(f"未登记的渠道 {name}", "UNKNOWN_CHANNEL")
    if offline:
        install_network_block()
    return spec


_blocked = False
LOCAL_TOOLS = {"ffmpeg", "ffprobe", "whisper-cli"}


def install_network_block() -> None:
    """在解释器层面切断本进程的联网能力：禁止域名解析与网络连接，子进程只放行本机工具且参数里不能带网址。安装后不可撤销。"""
    global _blocked
    if _blocked:
        return
    from . import draft_meta  # 放在这里引，免得两个文件互相引用
    draft_meta.core_build()  # 查代码版本要启动本机的 Git，趁还没封上先查好记住；封上以后一样拦
    _blocked = True

    def hook(event, args):
        if event == "socket.getaddrinfo" or (event in ("socket.connect", "socket.sendto") and isinstance(args[1], tuple)):
            raise OfflineBlocked(f"offline_only 已开启，拦下联网动作 {event}")
        if event in ("subprocess.Popen", "os.posix_spawn"):
            argv = args[1] if isinstance(args[1], (list, tuple)) else [args[1]]
            if Path(os.fsdecode(args[0] or argv[0])).name not in LOCAL_TOOLS or any("://" in os.fsdecode(a) for a in argv):
                raise OfflineBlocked("offline_only 已开启，拦下未登记的外部程序")
        if event in ("os.system", "os.exec"):
            raise OfflineBlocked(f"offline_only 已开启，拦下 {event}")

    sys.addaudithook(hook)


# ---------------------------------------------------------------- 渠道硬约束

def frames_for(duration_ms, fps) -> int:
    """用有理数算帧数，避免 0.1×3 一类浮点误差恰好放过一帧。"""
    return ceil(Fraction(str(duration_ms)) * Fraction(str(fps)) / 1000)


def check_request(channel: str, duration_ms, fps=None, size_bytes=None, video=True, offline_only=False) -> dict:
    """请求发出前的最后一道闸。通过则返回预计帧数等，超限抛 ChannelLimitError。"""
    spec = require_channel(channel, offline_only)
    if duration_ms <= 0:
        raise ChannelLimitError("时长必须为正", "EMPTY_WINDOW")
    fps = spec["fps"] if fps is None else fps
    n = frames_for(duration_ms, fps) if video else 0
    if n > spec.get("max_frames", n):
        raise ChannelLimitError(f"{duration_ms / 1000:g} 秒 × {fps:g} fps = {n} 帧，超过 {spec['max_frames']} 帧安全线（接口上限 600）；请降帧率或缩短窗口",
                                "FRAME_LIMIT", frames=n)
    if size_bytes is not None and size_bytes > spec.get("max_bytes", size_bytes):
        raise ChannelLimitError(f"文件 {size_bytes / 1048576:.2f} MiB，超过 {spec['max_bytes'] / 1048576:.2f} MiB", "SIZE_LIMIT")
    return dict(channel=channel, frames=n, fps=fps, duration_ms=duration_ms)


def call_card(window: dict, start_ms=0, end_ms=None, fps=None, resolution="low", layers=("frames", "audio"), offline_only=False) -> dict:
    """Gemini 调用卡：局部毫秒由程序填好并校验，执行者照抄即可。局部变焦传 fps 与起止。"""
    require_channel("gemini-antigravity", offline_only)
    dur = window["local_dur_ms"]
    end_ms = dur if end_ms is None else end_ms
    fps = window["fps"] if fps is None else fps
    if not (isinstance(start_ms, int) and isinstance(end_ms, int) and 0 <= start_ms < end_ms <= dur):
        org = window["media_start_ms"]
        hint = f"；看起来是原片时间，对应局部 {start_ms - org}..{end_ms - org}" if org <= start_ms < end_ms <= org + dur else ""
        raise ChannelLimitError(f"{window['win_id']} 只接受局部毫秒 0..{dur}，收到 {start_ms}..{end_ms}{hint}", "CALL_CARD_RANGE")
    n = frames_for(end_ms - start_ms, fps)
    main = start_ms == 0 and end_ms == dur
    if not main and n > ZOOM_MAX_FRAMES:
        raise ChannelLimitError(f"局部变焦 {n} 帧，超过 {ZOOM_MAX_FRAMES} 帧", "ZOOM_FRAME_LIMIT")
    return dict(tool="read_file", file=window["file"], win_id=window["win_id"], purpose="main" if main else "zoom",
                VideoOptions=dict(StartTime=start_ms, EndTime=end_ms, FPS=fps, MediaResolution=resolution, ContentLayers=list(layers)),
                expect_frames=n if "frames" in layers else 0)


# ---------------------------------------------------------------- 规划

def bind(window: dict, slice_map: dict | None) -> dict:
    """把计划窗口对到切好的文件上：锚点局部时间、窗长、应收帧数都按切片真实起点重算。

    计划冻结时文件还没切，只能假定局部 0 点就是 media_start_ms。无损切片会在首个关键帧之前带出约 0.1 秒声音，
    真实 0 点因此更早；出题若沿用计划值、交卷却按真实起点换算，锚点事件就会整体偏早。出题与收卷都必须用本函数的结果。"""
    if not slice_map:
        return window
    if slice_map.get("file", window["file"]) != window["file"]:  # 延长之后还没按新的起止切好
        raise PlanError(f"{window['win_id']} 延长后的切片还没切好；稍等几秒再试，自己切片的请运行 cut --changed", "MEDIA_PENDING")
    from .timeline import to_local
    out = dict(window)
    org = (slice_map["pieces"]["video"] or slice_map["pieces"]["audio"])[0]["offset_ms"]
    if slice_map["method"].startswith("packet-fingerprint"):  # 转码件与 WAV 的长度由请求决定，不变
        dur = min(slice_map["local_duration_ms"], round(window["media_end_ms"] - org))
        out.update(local_dur_ms=dur, planned_reads=[[0, dur]],
                   expect_frames=frames_for(dur, window["fps"]) if window["expect_frames"] else 0)
    anchors = []
    for a in window["anchors"]:
        ms = to_local(slice_map, a["local_ms"] + window["media_start_ms"])
        if ms is None:
            raise PlanError(f"锚点 {a['anchor_id']} 不在 {window['win_id']} 的切片里", "ANCHOR_OUTSIDE_SLICE")
        anchors.append(dict(a, local_ms=min(ms, out["local_dur_ms"] - 1)))
    out.update(anchors=anchors, media_start_ms=org, bound=True)
    return out


def byte_index(path) -> dict:
    """原片逐包大小，用来在动刀前就算准一段无损切片有多大。"""
    from .timeline import _streams, packets
    _, v, a = _streams(path)
    vp = packets(path, "v:0") if v else []
    rows = sorted([(p["ms"], p["size"]) for p in vp] + [(p["ms"], p["size"]) for p in (packets(path, "a:0") if a else [])])
    return dict(t=[r[0] for r in rows], cum=[0, *accumulate(r[1] + 24 for r in rows)], keys=sorted(p["ms"] for p in vp if p["key"]))


def _bytes(ix, a, b) -> int:
    return round((ix["cum"][bisect_left(ix["t"], b)] - ix["cum"][bisect_left(ix["t"], a)]) * 1.01) + 65_536


class _Cutter:
    """按渠道约束算一窗的媒体起止、装不装得下，并写成计划里的一行。"""

    def __init__(self, channel, start, end, overlap_ms, fps, index=None):
        self.spec = CHANNELS[channel]
        self.channel, self.start, self.end, self.half, self.fps, self.index = channel, start, end, overlap_ms // 2, fps, index
        self.lossless = self.spec["media"] == "lossless"
        if self.lossless and not index:
            raise PlanError("无损切片渠道需要 byte_index 才能核算体积")

    def media(self, a, b):
        ma, mb = max(self.start, a - self.half), min(self.end, b + self.half)
        if self.lossless:
            ks = [k for k in self.index["keys"] if k <= ma + 1]
            ma = ks[-1] if ks else 0
        return ma, mb

    def fits(self, a, b):
        ma, mb = self.media(a, b)
        try:
            check_request(self.channel, mb - ma, self.fps, _bytes(self.index, ma, mb) if self.lossless else None, video="video" in self.spec["need"])
            return True
        except ChannelLimitError:
            return False

    def row(self, wid, file, a, b, how, anchors):
        """anchors 是 [(原片毫秒, 编号, 种类)]。"""
        ma, mb = self.media(a, b)
        dur = round(mb - ma)
        return dict(win_id=wid, file=file, assign_start_ms=a, assign_end_ms=b,
                    media_start_ms=round(ma, 3), media_end_ms=mb, local_dur_ms=dur, boundary=how, fps=self.fps,
                    expect_frames=frames_for(dur, self.fps) if "video" in self.spec["need"] else 0, planned_reads=[[0, dur]],
                    anchors=[dict(anchor_id=i, local_ms=round(ms - ma), kind=k) for ms, i, k in anchors if a <= ms < b],
                    **(dict(est_bytes=_bytes(self.index, ma, mb)) if self.lossless else {}))


def build(source: dict, channel: str, cuts=(), anchors=(), start_ms=0, end_ms=None, window_ms=None, overlap_ms=None,
          fps=None, index=None, offline_only=False, snap_ms=8_000, ext=None, music=None, speech=None, span_ms=stops.SPAN_MS, components=None, direct=False, output_language=None) -> dict:
    """生成冻结前的计划。

    assign 区间首尾相接、无缝铺满全片，决定谁负责交哪段；media 区间在两侧多带一点重叠。
    给了 speech（有人说话的时段）就在没人说话的空隙里落刀，优先换镜头处，见 stops.py；没给就按 window_ms 切，优先取附近的切镜。
    gemini 渠道须传 index（byte_index 的结果），起点对齐关键帧并预先核算体积。
    """
    spec = require_channel(channel, offline_only)
    silent = "audio" in source and not has_sound(source)
    deaf = silent or not (components or {}).get("ear", {}).get("use", True)  # 没有声音，或没有 AI 听
    need = [x for x in spec["need"] if not (deaf and x == "audio")]
    if silent and speech is None and not window_ms:
        speech = []  # 没有声音，处处都没人说话，直接按换镜头处切
    end = source["duration_ms"] if end_ms is None else end_ms
    size, ov = window_ms or spec["window_ms"], spec["overlap_ms"] if overlap_ms is None else overlap_ms
    fps = spec["fps"] if fps is None else fps
    if not 0 <= start_ms < end <= source["duration_ms"]:
        raise PlanError(f"范围 {start_ms}..{end} 不在片长 {source['duration_ms']} 内")
    if speech is not None and window_ms:
        raise PlanError("按没人说话的空隙切，就不要再定死窗长")
    if size <= ov:
        raise PlanError(f"窗长 {size} 必须大于重叠 {ov}")
    k = _Cutter(channel, start_ms, end, ov, fps, index)
    cut_ms = sorted({round(c["ms"] if isinstance(c, dict) else c) for c in cuts})
    marks = [(x["ms"], x["anchor_id"], x.get("kind")) for x in anchors]
    ends = stops.find(speech, cut_ms, start_ms, end) if speech is not None else None

    wins, a, min_len = [], start_ms, 5_000
    while a < end:
        got = stops.choose(ends, a, span_ms, k.fits, min_len) if ends else None
        if got:
            b, how = got
        else:
            b = min(end, a + size - ov)
            while not k.fits(a, b):
                b = a + int((b - a) * 0.94)
                if b - a < min_len:
                    raise PlanError(f"从 {a} ms 起即使缩到 {min_len} ms 仍超出渠道约束", "WINDOW_UNFIT")
            if b < end:
                near = [c for c in cut_ms if max(a + min_len, b - snap_ms) <= c <= b]
                b, how = (near[-1], "cut") if near else (b, "even")
                if end - b < min_len and k.fits(a, end):
                    b, how = end, "end"
            else:
                how = "end"
            if ends and how != "end":
                how = "talk"  # 渠道装得下的范围里一直有人说话
        wid = f"w{len(wins) + 1:04d}"
        wins.append(k.row(wid, f"{wid}.{ext or ('wav' if spec['media'] == 'wav' else 'mp4')}", a, b, how, marks))
        a = b
    if direct and spec["media"] != "wav":
        raise PlanError("--direct 只用于画面看拼图、声音单独一个文件的渠道（flash-audio）", "BAD_ARGUMENT")
    if direct and not (components or {}).get("ear", {}).get("use", True):
        raise PlanError("--direct 是看片的对话自己听，任务配置里却写着 ear: off。去掉其中一个", "BAD_CONFIG")
    plan = dict(schema="oaa-workplan/0.1", rules=RULES, source_id=source["source_id"], source_sha256=source["sha256"], channel=channel,
                offline_only=bool(offline_only), range_ms=[start_ms, end], need=need, receipt=spec["receipt"],
                pcm=spec.get("pcm"), overlap_ms=ov, windows=wins, **(dict(silent=True) if silent else {}), **(dict(direct=True) if direct else {}), **(dict(music=music) if music and not silent else {}), **(dict(stops=ends, span_ms=list(span_ms)) if ends else {}), **(dict(components=components) if components else {}))
    if output_language is not None:
        plan["output_language"] = output_language
        plan["output_layout"] = "english"
    plan["plan_sha256"] = sha(canonical(plan))
    return validate(plan)


def later(plan: dict, win_id: str, index=None) -> list[dict]:
    """这一窗还能延长到哪些地方：后面的切点里，渠道装得下的。没有 index 时，无损切片的体积按这一窗的平均码率估。"""
    w = next(w for w in plan["windows"] if w["win_id"] == win_id)
    a, out = w["assign_start_ms"], []
    k = None if plan["channel"] == "gemini-antigravity" and not index else _Cutter(plan["channel"], *plan["range_ms"], plan["overlap_ms"], w["fps"], index)
    for s in plan.get("stops", ()):
        if s["ms"] <= w["assign_end_ms"]:
            continue
        grow = 1 + (s["ms"] - w["assign_end_ms"]) / w["local_dur_ms"]
        if not (k.fits(a, s["ms"]) if k else w["est_bytes"] * grow <= CHANNELS[plan["channel"]]["max_bytes"]):
            break
        out.append(s)
    return out


def extend(plan: dict, win_id: str, to_ms: int, why: str, index=None) -> dict:
    """把一窗延长到后面的某个切点，下一窗从那里接着。起点不变；再往后的窗一律不动，被整个并进来的窗去掉，编号不重排。

    plan_sha256 是这份计划的身份，延长后不变，已收下的回执照旧认得；现在的内容另用 now_sha256 封住。"""
    if to_ms not in [s["ms"] for s in later(plan, win_id, index)]:
        raise PlanError(f"{win_id} 不能延长到 {to_ms}：不是后面的切点，或超出渠道一次能装下的长度", "BAD_STOP")
    ws = plan["windows"]
    n = next(i for i, w in enumerate(ws) if w["win_id"] == win_id)
    marks = sorted({(round(a["local_ms"] + w["media_start_ms"]), a["anchor_id"], a["kind"]) for w in ws[n:] for a in w["anchors"]}, key=lambda m: m[:2])
    k = _Cutter(plan["channel"], *plan["range_ms"], plan["overlap_ms"], ws[n]["fps"], index)

    def redo(w, a, b, how):
        stem, _, ext = w["file"].rpartition(".")
        base, _, v = stem.partition(".")
        return k.row(w["win_id"], f"{base}.{int(v or 1) + 1}.{ext}", a, b, how, marks)
    kind = next(s["kind"] for s in plan["stops"] if s["ms"] == to_ms)
    out, rest = [*ws[:n], redo(ws[n], ws[n]["assign_start_ms"], to_ms, kind)], [w for w in ws[n + 1:] if w["assign_end_ms"] > to_ms]
    if rest and rest[0]["assign_start_ms"] < to_ms:
        w = rest.pop(0)
        if rest and w["assign_end_ms"] - to_ms < plan["span_ms"][0] and k.fits(to_ms, rest[0]["assign_end_ms"]):  # 剩得太短，并进再下一窗
            w = rest.pop(0)
        out.append(redo(w, to_ms, w["assign_end_ms"], w["boundary"]))
    new = {x: v for x, v in plan.items() if x != "now_sha256"} | dict(windows=[*out, *rest], extended=[*plan.get("extended", ()), dict(win_id=win_id, from_ms=ws[n]["assign_end_ms"], to_ms=to_ms, why=why)])
    new["now_sha256"] = sha(canonical(new))
    return validate(new)


def validate(plan: dict) -> dict:
    """冻结计划的自检：哈希未变、一文件一窗、归属无缝、约束全部满足。"""
    seal = "now_sha256" if "extended" in plan else "plan_sha256"  # 延长过的计划，身份不变，内容另封
    if plan.get(seal) != sha(canonical({k: v for k, v in plan.items() if k != seal})):
        raise PlanError("计划内容与冻结哈希不符，已被改动", "PLAN_TAMPERED")
    ws = plan["windows"]
    for key in ("win_id", "file"):
        if len({w[key] for w in ws}) != len(ws):
            raise PlanError(f"{key} 重复，违反一文件一窗", "NOT_ONE_FILE_PER_WINDOW")
    cur = plan["range_ms"][0]
    for w in ws:
        if w["assign_start_ms"] != cur or w["assign_end_ms"] <= cur:
            raise PlanError(f"{w['win_id']} 的归属区间没有接上 {cur}", "ASSIGN_GAP")
        if w["media_start_ms"] > w["assign_start_ms"] or w["media_end_ms"] < w["assign_end_ms"]:
            raise PlanError(f"{w['win_id']} 的媒体没有盖住归属区间", "MEDIA_SHORT")
        check_request(plan["channel"], w["local_dur_ms"], w["fps"], w.get("est_bytes"), "video" in plan["need"], plan["offline_only"])
        cur = w["assign_end_ms"]
    if cur != plan["range_ms"][1]:
        raise PlanError("归属区间没有铺到终点", "ASSIGN_GAP")
    ids = [x["anchor_id"] for w in ws for x in w["anchors"]]
    if len(ids) != len(set(ids)):
        raise PlanError("锚点编号重复", "ANCHOR_DUPLICATE")
    return plan


def freeze(plan: dict, path) -> None:
    """写入 workplan.json。已存在且内容不同则拒绝覆盖。"""
    validate(plan)
    if Path(path).exists():
        if load_json(path).get("plan_sha256") == plan["plan_sha256"]:
            return
        raise PlanError("已有另一份冻结计划，拒绝覆盖；请换运行目录", "PLAN_FROZEN")
    atomic_write(path, json.dumps(plan, ensure_ascii=False, indent=1) + "\n")


def load(path) -> dict:
    return validate(load_json(path))


def check_file(plan: dict, window: dict, path) -> int:
    """切完之后按真实文件再核一次体积。"""
    size = Path(path).stat().st_size
    check_request(plan["channel"], window["local_dur_ms"], window["fps"], size, "video" in plan["need"], plan["offline_only"])
    return size

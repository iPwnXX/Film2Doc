"""L3 交卷门禁与断点恢复。

模型交回来的东西先当作不可信输入：逐项核对时间、读取区间、实收帧与音频、锚点处置，全部通过才落盘。
结论三档：done 收下；partial 媒体没收全，列出缺口待整窗重读；failed 答卷本身不可信，退回重交。

落盘规则：每窗一个 parts 文件加一张 receipt，都用原子改名写入；receipt 是唯一的完成标志。
tracks 与 coverage.jsonl 每次都从 parts 和 receipts 全量重建，因此任何时刻中断，重跑都会得到同一结果。
"""
import datetime
import difflib
import fcntl
import json
import re
import time
from collections import Counter
from pathlib import Path

from . import cast, config, cut_review, draft_meta, faces, fill, gallery, lips, music_anchors, recap, received, schema, series, understanding as un, unsure, workplan
from .common import LedgerError, atomic_write, canonical, dump_json, file_sha, jsonl, load_json, read_jsonl, sealed, sha
from .timeline import all_zero, to_global

READ_TOL_MS = 100        # 读取区间与 PCM 时长的容差
ANCHOR_TOL_MS = 1_500    # 事件挂靠锚点时允许的时间差
SHOT_ANCHOR_MS = 45      # 镜头声明时间取自锚点时，切点与锚点最多差约 1 帧
SHOT_STEP_MS = 50        # 相邻镜头首尾允许的取整误差
SHOT_EDGE_MS = 200       # 首镜头、末镜头离窗口两端的容差
SEAM_MS = 250            # 接缝两侧这么近的切点视为同一刀
NEAR_CUT_MS = 400        # 自己报的切点离已知切点这么近，多半是同一刀写偏了
FORBIDDEN_KEY = re.compile(r"^(global|origin|abs|source|film)_|^(tc|timecode|mmss|time)$|_tc$", re.I)
CLOCK_TEXT = re.compile(r"^\s*\d{1,3}:\d{2}([:.]\d+)*\s*$")
EMPTY_TEXT = re.compile(r"^[\s\W]*(无|没有|同上|略|none|n/?a|null|todo|tbd|待补)?[\s\W]*$", re.I)
TRACKS = schema.TRACKS


# ---------------------------------------------------------------- 回执归一化

def normalize_openai(raw: dict) -> dict:
    """Responses API 托管 video_read 的记录 → 统一回执。秒转毫秒，内层诊断原样保留。"""
    reads = []
    for r in raw.get("reads", []):
        x = dict(start_ms=round(r["start_seconds"] * 1000), end_ms=round(r["end_seconds"] * 1000), modalities=r.get("modalities", []),
                 status=r.get("status"), diagnostic=r.get("diagnostic"), fps=(r.get("frames") or {}).get("fps"))
        if "times" in r:
            x["frame_times_ms"] = [round(t * 1000, 3) for t in r["times"]]
        if "bytes" in r:
            x["audio"] = dict(start_ms=round((r.get("audio_start") or 0) * 1000), bytes=r["bytes"])
        reads.append(x)
    return dict(status=raw.get("status"), reads=reads)


def normalize_gemini(rows: list[dict]) -> dict:
    """Antigravity 执行者自己登记的读取记录 → 统一回执。只有帧数没有逐帧时间，证据等级是自报。"""
    reads, heard = [], any(r.get("audio") for r in rows)
    whole = None if heard else max(rows, key=lambda r: r["local_end_ms"] - r["local_start_ms"], default=None)  # 都没有声音（比如片源没有声音）时，读得最长的那次算通看
    for r in rows:
        x = dict(start_ms=r["local_start_ms"], end_ms=r["local_end_ms"], status=r.get("status", "completed"), diagnostic=r.get("diagnostic"),
                 modalities=(["frames"] if r.get("frames") else []) + (["audio"] if r.get("audio") else []), frame_count=r.get("frames", 0))
        x["purpose"] = "main" if r.get("audio") or r is whole else "zoom"
        reads.append(x)
    return dict(status="completed", reads=reads)


# ---------------------------------------------------------------- 单窗校验

def _gaps(spans, dur, tol) -> list[list[int]]:
    cur, out = 0, []
    for a, b in sorted(spans):
        if a > cur + tol:
            out.append([round(cur), round(a)])
        cur = max(cur, b)
    if cur < dur - tol:
        out.append([round(cur), round(dur)])
    return out


def _unconcat(ms):
    """把误连写的 118 秒还原成 1 分 18 秒。返回毫秒，不像连写则返回 None。"""
    m, s = divmod(int(ms // 1000), 100)
    return (m * 60 + s) * 1000 + ms % 1000 if m >= 1 and s < 60 else None


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf")


NOTICE = {"NAME_UNMARKED", "THREADS_MANY", "CUT_BOILERPLATE", "FACE_NO_CHANGE", "FACE_NOT_REPLACED", "HEARD_FAR", "PERSON_NO_AGE", "THREAD_MAYBE_DONE", "QUICK_LOOK", "TEXT_SECONDS", "NAME_SHORT", "REPLAY_UNSAID"}  # 只提醒，不退回。程序判断不准的、管到写什么的，都放这里


class _Report:
    def __init__(self):
        self.issues, self.gaps, self.received = [], dict(video=[], audio=[]), None

    def add(self, code, detail, level=None, **data):
        level = level or ("notice" if code in NOTICE else "error")
        self.issues.append(dict(code=code, level=level, detail=detail, **data))


def _check_times(rep, win, events):
    """局部毫秒铁律 + 分秒连写。"""
    dur, org = win["local_dur_ms"], max(0, win["media_start_ms"])
    anchors = {a["anchor_id"]: a["local_ms"] for a in win["anchors"]}
    flagged, last, starts = set(), {}, []
    for i, e in enumerate(events):
        if not isinstance(e, dict) or e.get("track") not in TRACKS:
            rep.add("EVENT_INVALID", f"第 {i} 条事件缺少合法的 track")
            continue
        for k in e:
            if FORBIDDEN_KEY.search(k):
                rep.add("GLOBAL_FIELD", f"第 {i} 条事件带有字段 {k}；原片时间只能由程序换算", event=i)
        for k in ("start_ms", "end_ms"):
            v = e.get(k)
            if isinstance(v, str) and CLOCK_TEXT.match(v):
                rep.add("CLOCK_STRING", f"第 {i} 条 {k}={v!r} 用了分秒写法，只接受局部毫秒整数", event=i)
            elif not _is_num(v):
                rep.add("TIME_MISSING", f"第 {i} 条缺少数值型 {k}", event=i)
            elif not (0 <= v < dur or k == "end_ms" and v == dur):  # 半开区间，终点可以等于窗长
                flagged.add(i)
                fix = _unconcat(v)
                if org and org <= v <= org + dur:
                    rep.add("GLOBAL_MS_LEAK", f"第 {i} 条 {k}={v} 是原片时间，对应局部 {round(v - org)}", event=i)
                elif fix is not None and fix < dur:
                    rep.add("MMSS_CONCAT", f"第 {i} 条 {k}={v} 超出窗长 {dur}，疑似把 {fix // 60000:.0f} 分 {fix % 60000 / 1000:g} 秒连写", event=i)
                else:
                    rep.add("OUT_OF_RANGE", f"第 {i} 条 {k}={v} 不在 0..{dur}", event=i)
        a, b = e.get("start_ms"), e.get("end_ms")
        if not (_is_num(a) and _is_num(b)) or i in flagged:
            continue
        if b < a:
            rep.add("REVERSED", f"第 {i} 条终点早于起点", event=i)
        fix = _unconcat(a)
        for aid in e.get("anchor_ids", []):
            if aid in anchors and abs(a - anchors[aid]) > ANCHOR_TOL_MS and not a <= anchors[aid] <= b:
                hit = fix is not None and abs(fix - anchors[aid]) <= ANCHOR_TOL_MS
                rep.add("MMSS_CONCAT" if hit else "ANCHOR_TIME_MISMATCH",
                        f"第 {i} 条起点 {a} 与锚点 {aid} 的 {anchors[aid]} 相差过大" + ("，按分秒连写还原后吻合" if hit else ""), event=i)
                flagged.add(i)
        last.setdefault(e["track"], []).append((i, a))
        starts.append(a)
    # 同一轨按时间书写；某条突然跳到后面、还原后却正好落在前后两条之间，就是连写
    for rows in last.values():
        for (_, p), (i, v), (_, n) in zip([(None, 0), *rows], rows, rows[1:]):
            fix = _unconcat(v)
            if i not in flagged and v > n and fix is not None and p <= fix <= n:
                rep.add("MMSS_CONCAT", f"第 {i} 条起点 {v} 比下一条 {n} 还晚，按分秒连写还原为 {fix} 才顺", event=i)
                flagged.add(i)
    # 整份都连写时：一分钟以内照常有记录，60–99 秒必然一条都没有，100 秒以后的末两位全都小于 60
    late = [x for x in starts if x >= 60_000]
    spans = [(e["start_ms"], e["end_ms"]) for i, e in enumerate(events) if i not in flagged and isinstance(e, dict)
             and _is_num(e.get("start_ms")) and _is_num(e.get("end_ms"))]
    if late and min(starts) < 60_000 and all(_unconcat(x) is not None for x in late) and not any(a < 100_000 and b > 60_000 for a, b in spans):
        rep.add("MMSS_SUSPECT", "60–99 秒之间没有任何事件，之后的时间都符合分秒连写特征，需要重交", events=len(late))
    # 前几个窗口的原片时间可能碰巧小于窗长，单看范围拦不住
    if 0 < org < dur and len(starts) >= 3 and min(starts) >= org and min(starts) > 20_000:
        rep.add("GLOBAL_MS_SUSPECT", f"所有事件都不早于 {min(starts):.0f}，且窗口原片起点是 {org:.0f}，疑似整份填了原片时间")


def other_cuts(plan, win, rejected=()) -> list[dict]:
    """归别的窗负责、但落在本窗画面里的切点（重叠处）。前面的窗已经判为不是切镜的不算。"""
    org, out = win["media_start_ms"], []
    for w in plan["windows"]:
        for a in w["anchors"] if w["win_id"] != win["win_id"] else ():
            t = w["media_start_ms"] + a["local_ms"] - org
            if cut_review.is_cut(a) and 0 <= t < win["local_dur_ms"] and a["anchor_id"] not in rejected:
                out.append(dict(anchor_id=a["anchor_id"], local_ms=round(t), owner=w["win_id"]))
    return out


def shot_breaks(rows, lo, hi, step=SHOT_STEP_MS, edge=SHOT_EDGE_MS) -> list[dict]:
    """镜头应当首尾相接、铺满 lo..hi。返回每一处断开；gap_ms 为正是漏了一段，为负是重叠。"""
    rows = sorted(rows, key=lambda r: (r["start_ms"], r["end_ms"]))
    if not rows:
        return [dict(at_ms=round(lo), gap_ms=round(hi - lo), where="none")]
    out, cur, prev = [], lo, None
    for r in rows:
        d = r["start_ms"] - cur
        if abs(d) > (edge if prev is None else step):
            out.append(dict(at_ms=round(cur), gap_ms=round(d), where="head" if prev is None else "between", ids=[x["id"] for x in (prev, r) if x and "id" in x]))
        cur, prev = max(cur, r["end_ms"]) if prev else r["end_ms"], r
    if abs(hi - cur) > edge:
        out.append(dict(at_ms=round(cur), gap_ms=round(hi - cur), where="tail", ids=[prev["id"]] if "id" in prev else []))
    return out


def _check_shots(rep, plan, win, events):
    """镜头轨首尾连续；声明取自锚点的切点必须真的落在锚点上。"""
    rows = [e for e in events if e.get("track") == "shot" and _is_num(e.get("start_ms")) and _is_num(e.get("end_ms"))]
    for b in shot_breaks(rows, 0, win["local_dur_ms"]):
        if b["where"] == "none":
            rep.add("SHOT_MISSING", "本窗没有任何镜头记录")
        else:
            rep.add("SHOT_GAP" if b["gap_ms"] > 0 else "SHOT_OVERLAP",
                    f"镜头在局部 {b['at_ms']} ms 处{'漏了' if b['gap_ms'] > 0 else '重叠'} {abs(b['gap_ms'])} ms；镜头须首尾相接、从窗首铺到窗尾")
    at = {a["anchor_id"]: a["local_ms"] for a in win["anchors"]}
    for e in rows:
        near = [at[x] for x in e.get("anchor_ids", []) if x in at]
        if e.get("time_source") == "anchor" and near and min(abs(e[k] - t) for t in near for k in ("start_ms", "end_ms")) > SHOT_ANCHOR_MS:
            rep.add("ANCHOR_CLOCK", f"镜头 {e['start_ms']}..{e['end_ms']} 声明时间取自锚点，却与锚点 {near} 差超过 {SHOT_ANCHOR_MS} ms；请照抄调用卡上的局部时间")


def _check_near_cuts(rep, win, sub, others):
    """清单外的切点离已知切点太近，多半是同一刀写偏了。others 是归相邻窗负责、但本窗也看得到的切点。"""
    gone = {d.get("anchor_id") for d in sub.get("anchors", []) if d.get("action") == "reject"}
    known = [(a["local_ms"], a["anchor_id"]) for a in win["anchors"] if cut_review.is_cut(a) and a["anchor_id"] not in gone] + [(a["local_ms"], a["anchor_id"]) for a in others]
    rows = sorted((e for e in sub.get("events", []) if e.get("track") == "shot"), key=lambda e: e["start_ms"])
    starts = [e["start_ms"] for e in rows]
    bad = []
    for i, e in enumerate(rows):
        t = e["start_ms"]
        if t <= SHOT_EDGE_MS or e.get("time_source") == "anchor" or un.bare(e.get("cut_note")):
            continue
        d, aid = min(((abs(t - k), a) for k, a in known), default=(None, None))
        if d is not None and SHOT_ANCHOR_MS < d <= NEAR_CUT_MS:
            bad.append(f"{t}（离 {aid} 只有 {round(d)} 毫秒）")
        elif not (d is not None and d <= SHOT_ANCHOR_MS) and i and starts[i - 1] > SHOT_EDGE_MS and 0 < t - starts[i - 1] <= NEAR_CUT_MS:
            bad.append(f"{t}（离上一刀只有 {round(t - starts[i - 1])} 毫秒）")
    if bad:
        rep.add("CUT_NEAR_KNOWN", f"这些切点离已知切点不到 {NEAR_CUT_MS} 毫秒，请重看画面核对：{bad[:6]}。同一刀就照抄清单的时间，不要另报；真有两刀，在这条 shot 的 cut_note 写明两刀各换了什么")


def _check_faces(rep, sub, card):
    """存脸、对照、重新核对，以及开口的人看没看嘴形。"""
    form = schema.check_faces(sub)
    for x in form:
        rep.add(x["code"], x["detail"])
    if not form and not schema.check_people(sub["people"]):
        sheets = card.get("sheets", {})
        for code, detail in [*gallery.check(sub, card, sheets), *lips.check(sub.get("events", []), sheets)]:
            rep.add(code, detail)


def _check_fields(rep, events):
    """字段写法统一：规则只有 schema.py 一份。"""
    for x in schema.check_events(events):
        rep.add(x["code"], x["detail"], count=x["count"])
    if told := schema.clocked(events):
        rep.add("TEXT_SECONDS", f"{schema.CLOCK_TIP}：" + "；".join(x[:40] for x in told[:5]), count=len(told))
    if bare := schema.short_called(events):
        rep.add("NAME_SHORT", f"{schema.CALL_TIP}：" + "；".join(x[:30] for x in bare[:3]), count=len(bare))
    if past := schema.replayed(events):
        rep.add("REPLAY_UNSAID", f"{schema.REPLAY_TIP}：" + "；".join(past[:5]), count=len(past))
    for i, e in enumerate(events):
        hit = [k for k in (e.get("ext") if isinstance(e, dict) and isinstance(e.get("ext"), dict) else {}) if FORBIDDEN_KEY.search(k)]
        if hit:
            rep.add("GLOBAL_FIELD", f"第 {i} 条事件的 ext 带有字段 {hit}；原片时间只能由程序换算", event=i)


def _check_people(rep, win, sub, roster):
    """每个用到的编号都要登记；登记新人之前要查过调用卡上的人物册。"""
    people = sub.get("people", [])
    for x in schema.check_people(people):
        rep.add(x["code"], x["detail"])
    for code, detail in cast.check_people(people, sub.get("events", []), win["local_dur_ms"], roster):
        rep.add(code, detail)


def _says_heard(x, wid) -> int:
    """答卷里有几处说是这一窗听到的。依据写在别的窗的不算。"""
    if isinstance(x, list):
        return sum(_says_heard(v, wid) for v in x)
    if not isinstance(x, dict):
        return 0
    here = x.get("win") in (None, wid)
    return int(here and x.get("from") == "heard") + int("heard" in (x.get("evidence") or ()) if isinstance(x.get("evidence"), list) else x.get("evidence") == "heard") + sum(_says_heard(v, wid) for k, v in x.items() if k != "evidence")


def _check_reads(rep, plan, win, sub, quiet=False):
    """实际读取区间逐窗销账，并按内层回执核对收到的帧与声音。"""
    dur, need = win["local_dur_ms"], plan["need"]
    if quiet:  # 出卡时程序核对过，这一窗自己那一截全程无声，没有送听，也就没有听音记录可写
        need = [x for x in need if x != "audio"]
    if sub.get("no_audio") is not None and "audio" in need:  # 反复送听都没听到：先欠着往下看，补听补交之前不能封存
        need = [x for x in need if x != "audio"]
        if not isinstance(sub["no_audio"], str) or not un.bare(sub["no_audio"]):
            rep.add("NO_AUDIO_REASON", "no_audio 要写明试了几次、报了什么错")
        if win["win_id"] == plan["windows"][-1]["win_id"]:
            rep.add("NO_AUDIO_LAST", "这是最后一窗，后面没有要赶着看的，不能先欠着；等听音恢复再交")
        if any(isinstance(r, dict) and ("audio" in (r.get("modalities") or ()) or r.get("audio")) for r in sub.get("reads", [])):
            rep.add("NO_AUDIO_READ", "写了 no_audio，reads 里却写着收到了声音；没听到就不要写")
        if claims := _says_heard(sub, win["win_id"]):
            rep.add("NO_AUDIO_HEARD", f"这一窗没有听到原声，{claims} 处依据却写着 heard。事件的 evidence 改写 asr、subtitle 或 seen；人物和情节的 from 改写 seen、text 或 inferred；只在转写里出现的名字先写进 maybe，补听后再升级")
        rep.gaps["audio"] = [[0, dur]]
        rep.add("AUDIO_OWED", "这一窗缺着声音收下。之后要补听，用 late 补交；补上之前不能封存", "notice")
        if not need and not sub.get("reads"):
            return
    if sub.get("status") != "completed":
        rep.add("OUTER_FAILED", f"外层状态为 {sub.get('status')!r}")
    ok, failed = [], []
    for r in sub.get("reads", []):
        if not (_is_num(r.get("start_ms")) and _is_num(r.get("end_ms")) and 0 <= r["start_ms"] < r["end_ms"] <= dur + READ_TOL_MS):
            rep.add("READ_RANGE", f"读取区间 {r.get('start_ms')}..{r.get('end_ms')} 不在局部 0..{dur}")
            continue
        bad = r.get("diagnostic") or r.get("error") or r.get("status") not in ("completed", "ok")
        (failed if bad else ok).append(r)
    if not need:
        return
    main = [r for r in ok if r.get("purpose", "main") == "main"]
    if failed:
        why = "；".join(str(r.get("diagnostic") or r.get("error") or r.get("status"))[:120] for r in failed)
        covered = not _gaps([(r["start_ms"], r["end_ms"]) for r in main], dur, READ_TOL_MS)
        rep.add("INNER_TOOL_ERROR", f"外层 {sub.get('status')}，内层工具报错：{why}", "warning" if covered else "error")
    if not main and not failed:
        rep.add("NO_READ", "没有任何成功的读取记录")
    want = [tuple(x) for x in win["planned_reads"]]
    got = [(r["start_ms"], r["end_ms"]) for r in main]
    unplanned = [g for g in got if not any(abs(g[0] - w[0]) <= READ_TOL_MS and abs(g[1] - w[1]) <= READ_TOL_MS for w in want)]
    if len(got) > len(want) or unplanned:
        rep.add("SELF_SPLIT", f"计划读 {len(want)} 次，实际读 {len(got)} 次：{[list(g) for g in got]}；只能按计划区间读取")
    missed = _gaps(got, dur, READ_TOL_MS)
    if missed and main:
        rep.add("MISSED_RANGE", f"漏读 {missed}")

    measured = plan["receipt"] == "measured"
    if "video" in need:
        step = 1000 / win["fps"]
        n = workplan.frames_for(dur, win["fps"])
        times = [t for r in main for t in r.get("frame_times_ms", [])]
        if times or measured:
            idx = [round(t / step) for t in times]
            off = [t for t, i in zip(times, idx) if abs(t - i * step) > max(2.0, step * 0.1) or not 0 <= i < n]
            if off:
                rep.add("FRAME_OFF_GRID", f"{len(off)} 个帧时标不在采样网格上，例如 {off[:3]}", "gap")
            if len(times) != len(set(times)):
                rep.add("FRAME_DUPLICATE", f"{len(times)} 帧里只有 {len(set(times))} 个不同时标", "gap")
            miss = sorted(set(range(n)) - set(idx))
            if miss:
                spans = []
                for i in miss:
                    if spans and i == spans[-1][1]:
                        spans[-1][1] = i + 1
                    else:
                        spans.append([i, i + 1])
                rep.gaps["video"] = [[round(a * step), min(dur, round(b * step))] for a, b in spans]
                rep.add("NO_VIDEO" if len(miss) == n else "FRAME_MISSING", f"应收 {n} 帧，缺 {len(miss)} 帧", "gap")
        else:
            cnt = sum(r.get("frame_count", 0) for r in main if "frames" in r.get("modalities", []))
            if cnt < n - 1:
                rep.gaps["video"] = [[0, dur]]
                rep.add("NO_VIDEO" if not cnt else "FRAME_MISSING", f"自报收到 {cnt} 帧，应收 {n} 帧", "gap")
    if "audio" in need:
        spans = []
        for r in main:
            au = r.get("audio")
            if au and measured:
                k = plan["pcm"]["rate"] * plan["pcm"]["channels"] * plan["pcm"]["width"] / 1000
                spans.append((au.get("start_ms", r["start_ms"]), au.get("start_ms", r["start_ms"]) + au["bytes"] / k))
            elif not measured and "audio" in r.get("modalities", []):
                spans.append((r["start_ms"], r["end_ms"]))
        rep.gaps["audio"] = _gaps(spans, dur, READ_TOL_MS)
        if rep.gaps["audio"]:
            rep.add("NO_AUDIO" if not spans else "AUDIO_MISSING", f"声音缺口 {rep.gaps['audio']}", "gap")


def _check_received(rep, plan, win, sub, card):
    """看片的对话自己收图收声音的：没逐张确认看到、没确认听到的，不能算看完。别的走法没有这份记录，不查。"""
    if not plan.get("direct"):
        return
    s = received.state(card.get("received") or (), next(w for w in plan["windows"] if w["win_id"] == win["win_id"])["local_dur_ms"])
    rep.received = dict(by="self_reported", **{k: s[k] for k in ("sheets", "missing", "sound", "frames", "close")})
    listen = "audio" in plan["need"] and not card.get("quiet") and sub.get("no_audio") is None
    for code, why in received.check(s, _gaps(s["sound"], win["local_dur_ms"], READ_TOL_MS), listen):
        rep.add(code, why)
    said = sum(len(r.get("frame_times_ms") or ()) or r.get("frame_count") or 0 for r in sub.get("reads", []) if r.get("purpose", "main") == "main")
    if s["main"] and said != s["frames"]:
        rep.add("FRAME_COUNT", f"主图一共 {s['frames']} 格，reads 里写的是 {said}；照抄 received 给出的 reads")


def _check_closure(rep, win, sub):
    """锚点清单闭环：每个都要有处置。"""
    todo = {a["anchor_id"] for a in win["anchors"]}
    cuts = {a["anchor_id"] for a in win["anchors"] if cut_review.is_cut(a)}
    seen = {}
    inner = {a["anchor_id"] for _, inside in cut_review.groups(win["anchors"], sub.get("events", [])) for a in inside}
    refs = inner | {x for e in sub.get("events", []) if isinstance(e, dict) for x in e.get("anchor_ids", [])}
    for d in sub.get("anchors", []):
        aid = d.get("anchor_id")
        if aid not in todo:
            rep.add("ANCHOR_UNKNOWN", f"锚点 {aid} 不在本窗清单里")
            continue
        if aid in seen:
            rep.add("ANCHOR_CONFLICT", f"锚点 {aid} 被处置了不止一次")
        seen[aid] = d
        act = d.get("action")
        if act not in ("confirm", "reject", "merge") and not (act == "unsure" and aid in cuts) and not (act == "grouped" and aid in inner):
            rep.add("ANCHOR_ACTION", f"锚点 {aid} 的处置 {act!r} 不合法")
        elif act == "confirm" and aid not in refs:
            rep.add("ANCHOR_UNBACKED", f"锚点 {aid} 声称确认，却没有任何事件引用它")
        elif act == "reject" and EMPTY_TEXT.match(str(d.get("reason") or "")):
            rep.add("ANCHOR_NO_REASON", f"驳回锚点 {aid} 没写理由")
        elif act == "merge" and (d.get("into") not in todo or d.get("into") == aid):
            rep.add("ANCHOR_BAD_MERGE", f"锚点 {aid} 并入的目标 {d.get('into')!r} 不存在")
    for aid, d in seen.items():
        if d.get("action") == "merge" and seen.get(d.get("into"), {}).get("action") not in ("confirm", "reject", "unsure"):
            rep.add("ANCHOR_BAD_MERGE", f"锚点 {aid} 并入的 {d.get('into')} 自己没有定论")
    if todo - set(seen):
        rep.add("ANCHOR_MISSING", f"{len(todo - set(seen))} 个锚点没有处置：{sorted(todo - set(seen))[:10]}")


def _check_cuts(rep, plan, win, sub):
    """切镜候选要有切点前后的画面依据。各渠道同一套：不管画面是随片段送的还是另外取图看的。"""
    for code, why in cut_review.check(win["anchors"], sub.get("anchors", []), sub.get("events", [])):
        rep.add(code, why)


def _check_understanding(rep, raw, sub, notes, card, dur):
    """称呼凭什么这样叫、情节理解写了没有。写法不对的先退回，再谈内容。"""
    for code, detail in notes:
        rep.add(code, detail)
    form = schema.check_story(sub.get("story"), sub.get("fixes") or ())
    for x in form:
        rep.add(x["code"], x["detail"])
    if not form and not schema.check_people(sub["people"]):
        for code, detail in un.check(sub, raw, card, dur):
            rep.add(code, detail)


def check(plan: dict, win_id: str, sub: dict, slice_map: dict | None = None, card=None) -> dict:
    """校验一份交卷，返回 dict(status, issues, gaps, sub)，其中 sub 是称呼换成编号后的答卷。card 是发给这窗的调用卡底稿。
    有切片映射时按切片真实起点核对。不落盘、不抛业务异常。"""
    win = next((w for w in plan["windows"] if w["win_id"] == win_id), None)
    if win is None:
        raise LedgerError(f"计划里没有窗口 {win_id}")
    win = workplan.bind(win, slice_map)
    rep, card, notes, filled = _Report(), card or {}, [], []
    try:
        cuts = [(a["local_ms"], a["anchor_id"]) for a in [*(a for a in win["anchors"] if cut_review.is_cut(a)), *other_cuts(plan, win, card.get("rejected_cuts", ()))]]
        sub, filled = fill.answer(sub, card, cuts)
        if more := cut_review.grouped(win["anchors"], sub.get("anchors", []), sub.get("events", [])):
            sub = sub | dict(anchors=[*sub.get("anchors", []), *more])
    except (TypeError, KeyError, ValueError, AttributeError):
        pass  # 写法太乱补不了，照原样往下查，由后面说清楚哪里不对
    raw = sub
    try:
        sub, notes = un.translate(raw, card)
    except (TypeError, KeyError, ValueError, AttributeError) as e:
        rep.add("MALFORMED", f"人物或情节的写法不合法：{type(e).__name__} {e}")
        sub = dict(raw, people=[])
    roster = {i: card.get("ages", {}).get(i) for i in card.get("roster", ())}
    if sub.get("win_id") != win_id:
        rep.add("WRONG_WINDOW", f"答卷写的是 {sub.get('win_id')}，应为 {win_id}")
    if sub.get("plan_sha256", plan["plan_sha256"]) != plan["plan_sha256"]:
        rep.add("WRONG_PLAN", "答卷对应的不是这份冻结计划")
    for step in (lambda: _check_reads(rep, plan, win, sub, bool(card.get("quiet"))), lambda: _check_received(rep, plan, win, sub, card), lambda: _check_times(rep, win, sub.get("events", [])),
                 lambda: _check_fields(rep, sub.get("events", [])), lambda: _check_people(rep, win, sub, roster), lambda: _check_understanding(rep, raw, sub, notes, card, win["local_dur_ms"]), lambda: _check_shots(rep, plan, win, sub.get("events", [])),
                 lambda: _check_near_cuts(rep, win, sub, other_cuts(plan, win, card.get("rejected_cuts", ()))), lambda: _check_faces(rep, sub, card), lambda: _check_closure(rep, win, sub),
                 lambda: _check_cuts(rep, plan, win, sub)):
        try:
            step()
        except (TypeError, KeyError, ValueError, AttributeError) as e:  # 答卷是不可信输入，结构不对就退回，不能让门禁崩掉
            rep.add("MALFORMED", f"答卷结构不合法：{type(e).__name__} {e}")
    title = {i: n for n, i in card.get("names", {}).items()} | {p["id"]: p.get("name") or p["id"] for p in sub.get("people", []) if isinstance(p, dict) and "id" in p}
    for i in rep.issues:
        if i["code"].startswith(("PERSON", "PROOF", "NAME_NO", "NAME_DOWN")):
            i["detail"] = un.plain(i["detail"], title)
    levels = {i["level"] for i in rep.issues}
    return dict(win_id=win_id, status="failed" if "error" in levels else "partial" if "gap" in levels else "done",
                evidence_level="self_reported" if rep.received else plan["receipt"], issues=rep.issues, gaps=rep.gaps, sub=sub, filled=filled, received=rep.received)


# ---------------------------------------------------------------- 合并去重

def _text(e, bare=True) -> str:
    """比对用的文字：去掉人名、空格和标点。bare 为假是第 22 版以前的写法：名字前有空格就漏去，两条都提到同样的人，动作不同也会被当成相近。"""
    s = str(e.get("text") or e.get("observation") or "")
    return re.sub(r"[\W_]+", "", re.sub(r"\{[^{}]*\}", "", s)).lower() if bare else re.sub(r"\{[^{}]*\}|[\W_]+", "", s).lower()


def _touch(a, b):
    return min(a["end_ms"], b["end_ms"]) - max(a["start_ms"], b["start_ms"])


def _same(a, b, loose=False, bare=True) -> bool:
    """重叠区里的两条记录是不是同一件事：时间挨着，文字相近。镜头另由 _merge_shots 处理。

    loose：声音没有原话可对，两窗的说法常差得多。同一种声音、时间确实重合的，文字要求放低一点。第 31 版起，画面上的动作和文字不再合并，不走这里。"""
    if a["track"] != b["track"]:
        return False
    touch = _touch(a, b)
    if "song" in (a.get("kind"), b.get("kind")) and a["track"] == "sound":  # 一首歌跨窗，前后两窗听到的词本来就不同
        return a.get("kind") == b.get("kind") and touch > 0
    if touch < 0 and abs(a["start_ms"] - b["start_ms"]) > 600:
        return False
    x, y = _text(a, bare), _text(b, bare)
    if (a["_cut_end"] or b["_cut_start"]) and min(len(x), len(y)) >= 4 and (x in y or y in x):
        return True  # 被窗口边缘截断的句子，较短的一份只是较长一份的一截
    alike = SOUND_ALIKE if loose and a["track"] == "sound" and a.get("kind") == b.get("kind") and touch > 0 else 0.6
    return difflib.SequenceMatcher(None, x, y).ratio() >= alike


def twice(plan, wid, events, org, before) -> list[str]:
    """答卷里的动作，和上一窗在重叠那几秒里写过的撞在一起的。第 31 版起两条都会留下，旧计划只列程序不会合并的。只列出来，是不是同一件由模型定。

    events 是答卷里的（本窗局部毫秒，org 是本窗起点），before 是已收下的记录。只看动作：声音、镜头跨窗接着写是正常的。"""
    ids = [w["win_id"] for w in plan["windows"]]
    if wid == ids[0]:
        return []
    last = plan["windows"][ids.index(wid) - 1]
    old = [e for e in before if e["win_id"] == last["win_id"] and e["track"] == "visual" and e.get("kind") == "action" and e["end_ms"] > org]
    out = []
    for e in events:
        if e.get("track") != "visual" or e.get("kind") != "action" or not all(isinstance(e.get(k), (int, float)) for k in ("start_ms", "end_ms")) or e["start_ms"] + org >= last["media_end_ms"]:
            continue
        b = e | dict(start_ms=e["start_ms"] + org, end_ms=e["end_ms"] + org, _cut_start=e["start_ms"] <= 40)
        for a in old:
            a = a | dict(_cut_end=a["end_ms"] >= last["media_end_ms"] - 40)
            if _touch(a, b) > 0 and (plan.get("rules", 1) >= 31 or not _same(a, b)):
                say = lambda x: re.sub(r"[{}]", "", un.then(str(x.get("observation")), str))
                out.append(f"{round(e['start_ms'])} 毫秒“{say(e)[:40]}”，上一窗写过“{say(a)}”")
    return out


SOUND_ALIKE = 0.45  # 拿 8 份真实底稿定的：到这个数的，照文字和时间看都是同一声音；再低就混进不同的声音。没有逐条重听


def same_line(rows, before) -> list[str]:
    """这一窗没定是谁的句子，前面有没有一字不差、说话人却写得不同的。五个词以上才比，短句碰巧相同的多。"""
    key = lambda e: " ".join(re.findall(r"[^\W_]+", str(e.get("text")).lower()))
    long = lambda k: len(k.split()) >= 5 or len(re.findall(r"[\u4e00-\u9fff\u3040-\u30ff]", k)) >= 8
    talk = lambda es: [e for e in es if e["track"] == "speech" and e.get("kind") != "song" and long(key(e))]
    who = lambda e: f"[{schema.role(e)}]" if schema.role(e) else (e.get("names") or {}).get(e["speaker_id"], e["speaker_id"])
    old, out = {}, []
    for e in talk(before):
        old.setdefault(key(e), e)
    for e in talk(rows):
        x = old.get(key(e))
        if x and abs(e["start_ms"] - x["start_ms"]) > 5000 and schema.UNKNOWN in (e["speaker_id"], x["speaker_id"]) and (e["speaker_id"], schema.role(e)) != (x["speaker_id"], schema.role(x)):
            out.append(f"“{str(e['text'])[:40]}”前面 {x['win_id']}（{x['id']}）写的是 {who(x)}")
    return out


BEST = dict(loudness=schema.LOUDNESS, song_sure=("sure", "unsure"), lyrics_heard=("clear", "partly", "unclear", "none"))


def _new_words(a: list[str], line: str) -> str:
    """后一窗写的歌词大意，开头几小句和前一窗写过的几乎一样，就从第一个新的小句留起。只看开头：后面再出现的可能是副歌，不动。"""
    cut = lambda s: [m.span() for m in re.finditer(r"[^，。；、,.;!?！？\s][^，。；、,;!?！？]*", re.sub(r"^\s*(歌词)?大意(是|：|:)?", lambda m: "，" * len(m[0]), s))]
    said = [x[i:j].lower() for x in a for i, j in cut(x)]
    for n, (i, j) in enumerate(cut(line)):
        if not any(difflib.SequenceMatcher(None, x, line[i:j].lower()).ratio() >= 0.8 for x in said):
            return line[i:] if n else line
    return ""


def _join_song(m, r, gist=False) -> dict:
    """同一首歌的前后两截：歌词接起来，重叠处重复的行去掉；男声女声合并。gist：连大意里重复的开头也去掉。"""
    a, b = ([x.strip() for x in str(e["lyrics"]).splitlines() if x.strip() and x.strip() != schema.UNKNOWN] for e in (m, r))
    near = lambda x, y: difflib.SequenceMatcher(None, x.lower(), y.lower()).ratio() >= 0.8
    k = next((k for k in range(min(len(a), len(b)), 0, -1) if all(map(near, a[-k:], b[:k]))), 0)
    b = b[k:]
    if gist and not k and a and b:
        b = [x for x in (_new_words(a, b[0]), *b[1:]) if x]
    v = {m["vocals"], r["vocals"]} - {schema.UNKNOWN}
    return dict(lyrics="\n".join(a + b) or schema.UNKNOWN, vocals=v.pop() if len(v) == 1 else "both" if v else schema.UNKNOWN,
                **{k: min((e.get(k) or order[-1] for e in (m, r)), key=order.index) for k, order in BEST.items()})  # 强弱、歌词清楚程度取听得更真切的那一窗


def _join_speaker(m, r, use_r) -> dict | None:
    """两窗对同一句话：一窗认出是谁、另一窗拿不准，听认出来的；都拿不准，候选并在一起。返回 None 表示两边都写定了，照常处理。"""
    a, b = m["speaker_id"], r["speaker_id"]
    if a not in schema.NOBODY and b not in schema.NOBODY:
        return None
    pick = (r if a == schema.UNKNOWN else m) if (a == schema.UNKNOWN) != (b == schema.UNKNOWN) else r if use_r else m
    out = {k: pick[k] for k in ("speaker_id", "candidates", "speaker_note", "visibility") if k in pick}
    both = list(dict.fromkeys([*(m.get("candidates") or ()), *(r.get("candidates") or ())]))
    if a == b == schema.UNKNOWN and bool(schema.role(m)) != bool(schema.role(r)):  # 只有一窗写了身份，听写了的
        pick = m if schema.role(m) else r
        out |= {k: pick[k] for k in ("speaker_note", "visibility") if k in pick}
    ext = {k: v for k, v in (m.get("ext") or {}).items() if k != "role"} | (dict(role=schema.role(pick)) if schema.role(pick) else {})
    return out | (dict(candidates=both) if both and a == b else {}) | (dict(ext=ext) if ext or m.get("ext") else {})


def _complete_edges(left, right):
    """同一句两端都被截断时，只接有唯一重叠的原文。不同说法留给回看。"""
    if not (left["_cut_end"] and right["_cut_start"] and _touch(left, right) > 0):
        return None
    a, b = left.get("text") or "", right.get("text") or ""
    x, y = re.sub(r"(?:\.{3}|…|-)\s*$", "", a).rstrip(), re.sub(r"^(?:\.{3}|…)", "", b).lstrip()
    if x == a or not x or not y or "{" in a + b:
        return None
    # 保留原来两端的拼写和标点。重叠内有空白才有多个词可供比对。
    for n in range(min(len(x), len(y)), 0, -1):
        shared = x[-n:].lower()
        if shared != y[:n].lower():
            continue
        if (len(shared.split()) < 2 or n == len(x) or not any(c.isalnum() for c in y[n:])
                or x.lower().find(shared) != len(x) - n or y.lower().rfind(shared) != 0):
            return None
        return x + y[n:]
    return None


def _join(m, r, seam, edges=False, bare=True, gist=False) -> None:
    """把后一窗的 r 并进前一窗的 m。起点在接缝之前归前一窗，之后归后一窗；终点越过接缝则以看得更远的后一窗为准。"""
    late = m["start_ms"] >= seam
    start = r["start_ms"] if late and not r["_cut_start"] else m["start_ms"]
    from_r = m["_cut_end"] or r["end_ms"] >= seam
    end = r["end_ms"] if from_r else m["end_ms"]
    cut = m["_cut_end"] or r["_cut_start"]
    song = _join_song(m, r, gist) if m["track"] == "sound" and m["kind"] == "song" else {}
    use_r = len(_text(r, bare)) > len(_text(m, bare)) if cut else late
    completed = _complete_edges(m, r) if edges and m["track"] == "speech" and m.get("kind") == r.get("kind") and m.get("kind") in ("dialogue", "narration") else None
    who = _join_speaker(m, r, use_r) if m["track"] == "speech" else None
    if use_r:
        m.update({k: v for k, v in r.items() if k not in ("id", "win_id", "merged_ids")})
    if completed:
        m["text"] = completed
    if who:
        for k in ("candidates", "speaker_note", "visibility"):
            m.pop(k, None)
        m.update(who)
    m.update(start_ms=start, end_ms=max(start, end), _cut_end=from_r and r["_cut_end"], merged_ids=[*m.get("merged_ids", []), r["id"]], **song)


def _merge_shots(out, rows, seam, log) -> list[dict]:
    """镜头是对时间轴的切分，不能像台词那样两两配对：后一窗开头常把几个镜头笼统写成一条，配上谁都会盖住别的镜头。

    按归属定切点：接缝之前听前一窗的，之后听后一窗的，跨接缝的镜头各取一头。另一方多报的切点不进底稿，但写进 merge_log 备查。"""
    left = [o for o in out if o["start_ms"] <= seam + SEAM_MS]
    right = [r for r in rows if r["start_ms"] > seam + SEAM_MS]
    span = [r for r in rows if r["start_ms"] <= seam + SEAM_MS]
    lost = [o for o in out if o["start_ms"] > seam + SEAM_MS and not any(abs(o["start_ms"] - r["start_ms"]) <= SEAM_MS for r in right)]
    if not left or not span:
        return left + rows
    m, r = left[-1], span[-1]
    lost += [x for x in span if not x["_cut_start"] and x["start_ms"] < seam - SEAM_MS and not any(abs(x["start_ms"] - o["start_ms"]) <= SEAM_MS for o in left)]
    if r["start_ms"] >= seam - SEAM_MS and not r["_cut_start"] and r["start_ms"] > m["start_ms"] + SEAM_MS:  # 这一刀正好在接缝上，只有后一窗写了
        m.update(end_ms=r["start_ms"], _cut_end=False)
        left.append(r)
    elif r["end_ms"] > m["start_ms"]:
        # 描述取看得更全的一份；后一窗的若把更早的镜头也写了进去，就不能用
        was = m.get("quick_cuts")
        m["_told"] = [*(m.get("_told") or [dict(m)]), dict(r)]  # 各窗写的都先留着，最后由 _whole_shot 拼
        lump = r["start_ms"] < m["start_ms"] - SEAM_MS
        keep = ("id", "win_id", "merged_ids", "start_ms", "anchor_ids", "time_source", "tol_ms", "_cut_start")
        if not lump and r["end_ms"] - r["start_ms"] > m["end_ms"] - m["start_ms"]:
            m.update({k: v for k, v in r.items() if k not in keep})
        if m.get("quick_cuts") and r.get("quick_cuts"):  # 一串快切跨了两窗：各窗数的刀数都留着，重叠的那几刀两边都数过
            m["ext"] = (m.get("ext") or {}) | dict(quick_cuts_by_window=[was, r["quick_cuts"]])
        ids = [*m.get("anchor_ids", []), *(x for x in r.get("anchor_ids", []) if x not in m.get("anchor_ids", []))]
        m.update(end_ms=r["end_ms"], _cut_end=r["_cut_end"], merged_ids=[*m.get("merged_ids", []), r["id"]], **(dict(anchor_ids=ids) if ids else {}))
        log.append(dict(kept=m["id"], dropped=r["id"]))
    for x in lost:
        left[-1]["overlap_unconfirmed"] = True
        log.append(dict(kept=left[-1]["id"], dropped=x["id"], reason="disputed_cut", start_ms=x["start_ms"], end_ms=x["end_ms"]))
    seen = {x["dropped"] for x in log}
    log += [dict(kept=left[-1]["id"], dropped=x["id"], reason="other_window_owns") for x in [*(o for o in out if o["start_ms"] > seam + SEAM_MS), *span[:-1]] if x["id"] not in seen]
    return left + right


def _whole_shot(e) -> dict:
    """一个镜头跨了几窗，各窗只描述了自己看到的那一截：按先后都留下，仍算一个镜头。

    另一窗把这一截从头到尾都看全了的，用看全的那份。开头连着更早的镜头一起写的那一窗，不能顶替别人，只能并列。"""
    told, late = e.get("_told") or (), e["start_ms"] - SEAM_MS
    full = lambda x, y: y["start_ms"] >= late and y["start_ms"] <= x["start_ms"] + SEAM_MS and y["end_ms"] >= x["end_ms"] - SEAM_MS
    size = lambda x: x["end_ms"] - x["start_ms"]
    rows = [x for i, x in enumerate(told) if not any(i != j and full(x, y) and (not full(y, x) or (size(y), -j) > (size(x), -i)) for j, y in enumerate(told))]
    if len(rows) < 2:
        return e
    def line(k, sep):
        out = []
        for v in (str(x[k]) for x in rows if x.get(k)):
            if not any(_text(dict(text=v)) == _text(dict(text=o)) for o in out):
                out.append(v)
        return sep.join(out)
    new = {k: v for k, sep in (("observation", "\n"), ("scene", "；"), ("camera", "；"), ("shot_size", "；"), ("uncertain_note", "；")) if (v := line(k, sep))}
    if any(x.get("on_screen") for x in rows):
        new["on_screen"] = list(dict.fromkeys(i for x in rows for i in x.get("on_screen") or ()))
    if any(x.get("uncertain") for x in rows):
        new["uncertain"] = True
    keep = ("id", "win_id", "track", "start_ms", "end_ms", "observation", "scene", "camera", "shot_size", "on_screen", "uncertain", "uncertain_note")
    return e | new | dict(ext=(e.get("ext") or {}) | dict(parts=[{k: x[k] for k in keep if k in x} for x in rows]))


def _one_cut(shots, log) -> list[dict]:
    """相邻两窗把同一刀写成了两个相近的时间，会夹出一个假的短镜头：只留一刀，听取自清单的；都不是就听先写的那一窗。写了 cut_note 的是真有两刀，不动。"""
    out = []
    for b in shots:
        a = out[-1] if out else None
        if a and a["win_id"] != b["win_id"] and 0 < b["start_ms"] - a["start_ms"] <= NEAR_CUT_MS and not b.get("cut_note") and not a.get("cut_note") \
                and not (a.get("time_source") == b.get("time_source") == "anchor"):
            late = b.get("time_source") == "anchor"
            if late and len(out) > 1:
                out[-2]["end_ms"] = b["start_ms"]
            ids = list(dict.fromkeys([*a.get("anchor_ids", []), *b.get("anchor_ids", [])]))
            src = b if late else a
            out[-1] = b | {k: src[k] for k in ("time_source", "tol_ms", "_cut_start") if k in src} | dict(id=a["id"], win_id=a["win_id"], start_ms=b["start_ms"] if late and len(out) > 1 else a["start_ms"],
                                                                                          merged_ids=[*a.get("merged_ids", []), b["id"], *b.get("merged_ids", [])], **(dict(anchor_ids=ids) if ids else {}))
            log.append(dict(kept=a["id"], dropped=b["id"], reason="same_cut", start_ms=a["start_ms"], end_ms=b["start_ms"]))
        else:
            out.append(b)
    return out


def _goes_on(old, rows, used, seam):
    """接缝两边各有一条没并上的音乐，前一条到窗尾没停、后一条一开始就在响：多半是同一段。返回（前一条, 后一条）的编号。

    两条都留：接缝上音乐可能正好换了情绪，并成一条会丢掉。先配两边都写成配乐的；配不上，再看一边写成配乐、一边写成歌的。
    还配不上，把起止正好落在接缝上的也算没停：有的 AI 只从自己负责的那一截写起。哪边不止一条就分不清谁接谁，不标。"""
    song = lambda e: e["track"] == "sound" and e.get("kind") in ("music", "song")
    for slack in (-1, 40):
        a = [o for o in old if song(o) and o["id"] not in used and (o["_cut_end"] or abs(o["end_ms"] - seam) <= slack)]
        b = [r for r in rows if song(r) and not r.get("_gone") and (r["_cut_start"] or abs(r["start_ms"] - seam) <= slack)]
        for x, y in (([o for o in a if o["kind"] == "music"], [r for r in b if r["kind"] == "music"]), (a, b)):
            if len(x) == len(y) == 1 and _touch(x[0], y[0]) > min(0, -2 * slack):
                return x[0]["id"], y[0]["id"]
    return None


def merge_events(plan: dict, parts: dict[str, list[dict]]) -> tuple[list[dict], list[dict]]:
    """各窗事件 → 全片事件。只在相邻窗的重叠区去重；只有一窗记到的保留并打上 overlap_unconfirmed，不静默丢弃。"""
    rules = plan.get("rules", 1)
    same = lambda o, r: not (rules >= 31 and r["track"] == "visual") and _same(o, r, rules >= 20, rules >= 23)  # 画面上的动作和文字两条都留：先并了，后来修订、改判其中一条，另一条就找不回来
    out, shots, log, prev, goes_on = [], [], [], None, {}
    for w in plan["windows"]:
        if w["win_id"] not in parts:
            prev = None
            continue
        rows, seam = [dict(r) for r in parts[w["win_id"]]], w["assign_start_ms"]
        mine = sorted((r for r in rows if r["track"] == "shot"), key=lambda r: (r["start_ms"], r["end_ms"]))
        rows = [r for r in rows if r["track"] != "shot"]
        shots = _merge_shots(shots, mine, seam, log) if prev else shots + mine
        if prev:
            old, used = [o for o in out if o["end_ms"] >= w["media_start_ms"] - 600], set()
            for r in rows:
                c = [o for o in old if o["id"] not in used and same(o, r)] if r["start_ms"] <= prev["media_end_ms"] + 600 else []
                if c:
                    m = min(c, key=lambda o: (-_touch(o, r), abs(o["start_ms"] - r["start_ms"])))
                    used.add(m["id"])
                    _join(m, r, seam, config.on(plan, "edge_join", False), rules >= 23, rules >= 28)
                    log.append(dict(kept=m["id"], dropped=r["id"]))
                    r["_gone"] = True
                elif r["start_ms"] < seam and r["end_ms"] <= prev["media_end_ms"]:
                    r["overlap_unconfirmed"] = True
            if plan.get("rules", 1) >= 28 and (pair := _goes_on(old, rows, used, seam)):
                goes_on[pair[1]] = pair[0]
            for o in old:
                if o["start_ms"] >= seam and o["id"] not in used:
                    o["overlap_unconfirmed"] = True
        out += [r for r in rows if not r.get("_gone")]
        prev = w
    shots = _one_cut(shots, log)
    if plan.get("rules", 1) >= 29:
        shots = [_whole_shot(e) for e in shots]
    out = [{k: v for k, v in r.items() if not k.startswith("_")} for r in shots + out]
    if plan.get("rules", 1) >= 30:  # 免得读的人把没抄当成没听到；听没听清看 lyrics_heard
        out = [r | dict(ext=(r.get("ext") or {}) | dict(lyrics_note="歌词未逐句记录，只写大意")) if r.get("kind") == "song" and r.get("lyrics_heard") != "none" else r for r in out]
    out = [r | dict(ext=(r.get("ext") or {}) | dict(continues=goes_on[r["id"]])) if r["id"] in goes_on else r for r in out]
    return sorted(out, key=lambda r: (r["start_ms"], r["id"])), log


SAME_VOICE_MS = 200  # 起点和终点都差不到这么多。33 份旧底稿的 93 对交界处重叠台词里，只有该合的那 1 对符合


def _same_voice(plan, events, log, alias) -> list[dict]:
    """相邻两窗记到同一个人、起止几乎相同的两句，只是写法不同：一个人不会同时说两句话，合成一条，两种写法都留在备注里。

    先用写得有把握的那份；一样的话，归哪一窗负责就用哪一窗的。认不出是谁的、唱歌的不合。"""
    order = {w["win_id"]: i for i, w in enumerate(plan["windows"])}
    talk = [e for e in events if e["track"] == "speech" and e.get("kind") != "song" and e["speaker_id"] not in schema.NOBODY]
    gone, who = set(), lambda e: alias.get(e["speaker_id"], e["speaker_id"])
    for b in talk:
        for a in talk:
            if a["id"] in gone or b["id"] in gone or order[b["win_id"]] - order[a["win_id"]] != 1 or a.get("kind") != b.get("kind") or who(a) != who(b) \
                    or max(abs(a["start_ms"] - b["start_ms"]), abs(a["end_ms"] - b["end_ms"])) > SAME_VOICE_MS \
                    or _touch(a, b) * 2 < min(a["end_ms"] - a["start_ms"], b["end_ms"] - b["start_ms"]):
                continue
            seam = plan["windows"][order[b["win_id"]]]["assign_start_ms"]
            use = b if (bool(a.get("uncertain")), a["start_ms"] >= seam) > (bool(b.get("uncertain")), a["start_ms"] < seam) else a
            note = "相邻两段听法不同：" + "；".join(f"{e['win_id']} 听成“{e.get('text')}”" + (f"（{e['uncertain_note']}）" if e.get("uncertain_note") else "") for e in (a, b))
            keep = dict(id=a["id"], win_id=a["win_id"], merged_ids=[*a.get("merged_ids", []), b["id"], *b.get("merged_ids", [])])
            new = {k: v for k, v in use.items() if k != "overlap_unconfirmed"} | keep | dict(uncertain=True, uncertain_note=note)
            a.clear()
            a.update(new)
            gone.add(b["id"])
            log.append(dict(kept=a["id"], dropped=b["id"], reason="same_voice"))
    return [e for e in events if e["id"] not in gone]


def _disputed(log, rows, by, alias) -> None:
    """重叠区里同一句台词，两窗写的是两个人：不猜谁对。只有一窗听全了的，用听全的那一份；都标上 overlap_unconfirmed，merge_log 写明另一份在哪。"""
    for x in log:
        a, b, e = rows.get(x["kept"]), rows.get(x["dropped"]), by.get(x["kept"])
        if not (a and b and e) or a["track"] != "speech" or {a["speaker_id"], b["speaker_id"]} & set(schema.NOBODY) \
                or alias.get(a["speaker_id"], a["speaker_id"]) == alias.get(b["speaker_id"], b["speaker_id"]):
            continue
        x["reason"] = "speaker_conflict"
        if a.get("_cut_end") and not b.get("_cut_start") and e["speaker_id"] == a["speaker_id"]:
            keep = {k: e[k] for k in ("id", "win_id", "merged_ids") if k in e}
            e.clear()
            e.update({k: v for k, v in b.items() if not k.startswith("_")} | keep)
            x["used"] = x["dropped"]
        e["overlap_unconfirmed"] = True


SAID = ("observation", "text", "lyrics")  # 修订盖掉了要退回来问的；下面几栏只记，不退回
NOTED = ("scene", "camera", "shot_size", "cut_note", "tone", "mood", "style", "speaker_note", "uncertain_note", "on_screen", "participants")


def _left_out(e, late, k, who=lambda i: (i, i)) -> list[dict]:
    """一条记录的 k 这一栏改过以后，后来几窗写在同一条里、没有整句留下的。只比字，不判断该不该留；空格和符号不一样就算不一样，只有句首大小写不计较。who：人物编号 → (归并后的编号, 称呼)。"""
    flat = lambda v: re.sub(r"[^\S\n]+", " ", un.then(str(v or "")))
    out = []
    for r in late:
        if isinstance(r.get(k), list):
            kept = {who(i)[0] for i in e.get(k) or ()}
            lines = [who(i)[1] for i in r[k] if who(i)[0] not in kept]
        else:
            lines = [x for x in flat(r.get(k)).split("\n") if (y := re.sub(r"[\s。.，,；;]+$", "", x).strip())
                     and not re.search(rf"(?:^|[。！？；，\n]|[.!?;,]\s)\s*(?i:{re.escape(y[0])}){re.escape(y[1:])}(?:(?<=[！？!?])|\s*(?:$|[。；，、\n]|[.;,](?:\s|$)))", flat(e.get(k)))]
        out += [dict(win=r["win_id"], id=r["id"], field=k, text=x.strip()) for x in lines]
    return out


def align(plan, parts, people, voice=(), decisions=(), looked=None, fixes=None, again=None) -> tuple[list[dict], list[dict], dict]:
    """合并各窗事件，把每窗自己的人物编号换成全片编号，再套上后来回看时的修正（fixes：窗口 → 修正；各窗原记录不动）。返回（事件, 合并日志, 人物册）。"""
    parts = {wid: [cast.rename(e, lambda x: x if x.startswith("w") else f"{wid}-{x}") for e in rows] for wid, rows in parts.items()}
    events, log = merge_events(plan, parts)
    # 重叠区里两窗记到的同一句对白，说话的必是同一人；歌声常是多人合唱，不能这样推
    say = {e["id"]: e["speaker_id"] for rows in parts.values() for e in rows if e["track"] == "speech" and e["kind"] != "song" and e["speaker_id"] not in schema.NOBODY}
    heard = [(say[x["kept"]], say[x["dropped"]]) for x in log if x["kept"] in say and x["dropped"] in say]
    book = cast.resolve(people, heard, voice, decisions, looked, again)
    if plan.get("rules", 1) >= 24:
        events = _same_voice(plan, events, log, book["alias"])
    by = {e["id"]: e for e in events}
    _disputed(log, {e["id"]: e for rows in parts.values() for e in rows}, by, book["alias"])
    home, since = {m: e["id"] for e in events for m in e.get("merged_ids") or ()}, {}
    for wid, rows in (fixes or {}).items():
        for x in rows:
            if e := by.get(home.get(x["target_id"], x["target_id"])):
                change = cast.rename(x["after"], lambda n: n if n.startswith("w") else f"{wid}-{n}")
                if "end_ms" in change and e["end_ms"] != (x.get("was") or {}).get("end_ms"):  # 这一窗又把它接着写长了，两边说法相反，不收短
                    change = {k: v for k, v in change.items() if k != "end_ms"}
                # 写修订时只能看到前一窗。若本窗刚补全同一句，保留已核对的完整后缀。
                if (e["track"] == "speech" and "text" in change
                        and any(mid.startswith(wid + "-") for mid in e.get("merged_ids", ()))
                        and (x.get("was") or {}).get("text") != e.get("text")):
                    prefix = re.sub(r"(?:\.{3}|…)\s*$", "", change["text"]).rstrip()
                    if prefix and prefix != change["text"] and e["text"].startswith(prefix + " "):
                        change = {**change, "text": e["text"]}
                e.update(change)
                ext = e.get("ext") or {}
                if x.get("mark"):  # 更正情节时点名的旧记录：原文不动，只标明后来怎么说
                    e["ext"] = ext | dict(corrected=[*ext.get("corrected", ()), dict(win=wid, now=un.then(x["reason"], lambda n: book["labels"].get(book["alias"].get(n if n.startswith("w") else f"{wid}-{n}", n), n)))])
                    continue
                e["ext"] = ext | dict(fixed_in=[*ext.get("fixed_in", ()), wid])
                for k in set(change) & {*SAID, *NOTED}:
                    since.setdefault((e["id"], k), wid)
    if plan.get("rules", 1) >= 31:
        raw, order = {e["id"]: e for rows in parts.values() for e in rows}, [w["win_id"] for w in plan["windows"]]
        who = lambda i: (a := book["alias"].get(i, i), book["labels"].get(a, a))
        for e in events:
            if "left_out" in (e.get("ext") or {}):  # 答卷自己也用了这个名字：改名留着，left_out 只放程序记的
                own = "left_out_own"
                while own in e["ext"]:  # 这个名字也用了，就再往后加，谁也不盖掉谁
                    own += "_own"
                e["ext"] = {own if k == "left_out" else k: v for k, v in e["ext"].items()}
        for i, k in sorted(since, key=lambda x: (*SAID, *NOTED).index(x[1])):  # 写修订时看不到这一窗和以后写的；没留在修订里的，原样记下来
            late = [raw[m] for m in by[i].get("merged_ids") or () if order.index(raw[m]["win_id"]) >= order.index(since[i, k])]
            if left := _left_out(by[i], late, k, who):
                by[i]["ext"] = by[i]["ext"] | dict(left_out=[*by[i]["ext"].get("left_out", ()), *left])
    line = un.steps(plan, people, book)
    def show(e):
        e = cast.show(cast.rename(e, lambda x: book["alias"].get(x, x)), book, line)
        old = (e.get("ext") or {}).get("parts")
        return e | dict(ext=e["ext"] | dict(parts=[show(x) for x in old])) if e["track"] == "shot" and old else e
    return [show(e) for e in events], log, book


# ---------------------------------------------------------------- 账本

class Ledger:
    """一个运行目录的唯一写入者。用法：with Ledger(目录) as g: g.submit(...)"""
    WAIT_S = 20  # 几条命令同时跑时，后来的等前面那条写完；各条占用都很短

    def __init__(self, run_dir, plan: dict | None = None):
        self.dir = Path(run_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        if plan is not None:
            workplan.freeze(plan, self.dir / "workplan.json")
        self.plan = workplan.load(self.dir / "workplan.json")
        self.wins = {w["win_id"]: w for w in self.plan["windows"]}
        self.carry = series.load(self.dir)  # 前面的片子带来的认识；只看一部片时没有
        old = draft_meta.version(self.dir)
        self.legacy = draft_meta.check_rules(self.plan) or (old or schema.FORMAT) < schema.WRITABLE  # 旧规则或旧格式，都只许读
        self._lock = None

    def __enter__(self):
        # 封存盘可以是只读的。查阅时也不要创建或截短锁文件。
        if sealed(self.dir):
            return self
        self._lock = open(self.dir / ".lock", "w")
        end = time.monotonic() + self.WAIT_S
        while True:
            try:
                fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > end:
                    self._lock.close()
                    raise LedgerError("该运行目录已有写入者", "LEDGER_LOCKED") from None
                time.sleep(0.05)
        if self.legacy:  # 旧规则下封存的底稿：重建会改写四轨，只许读
            return self
        if sealed(self.dir):  # 封存以后只读：换了版本的程序来看一眼，也不能重写里面的文件
            return self
        for t in self.dir.rglob(".*.tmp"):  # 上次中断留下的半截临时文件
            t.unlink()
        draft_meta.stamp(self.dir, self.plan["rules"])
        self.rebuild()
        return self

    def __exit__(self, *_):
        if self._lock is not None:
            self._lock.close()

    def require_writable(self):
        if sealed(self.dir):
            raise LedgerError("底稿已经封存，不能改写。纠错请用 revise，重新生成最终稿用 final", "SEALED")

    def _receipt(self, wid):
        """读回执；done 的还要确认 parts 文件在且哈希一致，否则视为没做过。"""
        p = self.dir / "receipts" / f"{wid}.json"
        if not p.exists():
            return None
        r = load_json(p)
        if r["plan_sha256"] != self.plan["plan_sha256"]:
            raise LedgerError(f"{wid} 的回执属于另一份计划", "LEDGER_PLAN_MISMATCH")
        if r["status"] == "done":
            part = self._part(wid, r)
            if not part.exists() or file_sha(part) != r["part_sha256"]:
                return None
        return r

    def _part(self, wid, r=None) -> Path:
        """这一窗的事件文件。补听补交过的另存一份，原来那份不动。"""
        return self.dir / "parts" / (r or self._receipt(wid) or {}).get("part", f"{wid}.jsonl")

    def owed(self) -> list[str]:
        """缺着声音收下、还没补听的窗。"""
        return [w for w in self.wins if (r := self._receipt(w)) and r["status"] == "done" and r.get("no_audio") is not None]

    def pending(self) -> list[dict]:
        """还要做的窗口，按先后排。partial 的附带缺口说明，补做以窗口为单位整窗重读。前面的窗换过内容，后面据它写的理解就作废，标 stale，等前面收下后按顺序重看。"""
        out, prev, off = [], None, False
        for wid in self.wins:
            r = self._receipt(wid)
            if r is None or r["status"] != "done":
                out.append(dict(win_id=wid, status=r["status"] if r else "todo", gaps=r["gaps"] if r else None))
            elif not self.legacy and (off or un.broken(r["understanding"], prev)):
                out.append(dict(win_id=wid, status="stale", gaps=None))
            prev, off = r["understanding"]["sha"] if r and r["status"] == "done" and "understanding" in r else None, bool(out)
        return out

    def next_win(self) -> str | None:
        """现在该看哪一窗：最靠前、还没收下的那一窗。"""
        todo = self.pending()
        return todo[0]["win_id"] if todo else None

    def _data(self, before=None):
        """已收下各窗的回执、事件和人物；before 只取这一窗之前的。"""
        ids = list(self.wins)
        ids = ids[:ids.index(before)] if before else ids
        rec = {w: r for w in ids if (r := self._receipt(w)) and r["status"] == "done"}
        old = {series.WIN: self.carry["people"]} if self.carry else {}
        return rec, {w: read_jsonl(self._part(w, r)) for w, r in rec.items()}, old | {w: r.get("people", []) for w, r in rec.items()}

    def _stories(self, rec) -> list:
        return ([(series.WIN, self.carry["story"])] if self.carry else []) + [(w, un.place(r["story"], w)) for w, r in rec.items()]

    def _known(self, wid, extra=None) -> tuple[dict, dict]:
        """看这一窗之前，对人物和情节知道多少。extra 是（事件, 人物, 情节），用来算看完之后。"""
        rec, parts, people = self._data(wid)
        fixes = {w: r.get("fixes") or () for w, r in rec.items()}
        story = self._stories(rec)
        faced = self._faced(rec) + ([(wid, extra[1], *extra[3:5])] if extra else [])
        g = gallery.fold(faced, self._used())
        if extra:
            parts[wid], people[wid] = extra[:2]
            fixes[wid] = extra[5]
            story.append((wid, un.place(extra[2], wid)))
        events, _, book = align(self.plan, parts, people, cast.evidence(self.dir)["voice"], cast.decisions(self.dir), faces.load(self.dir), fixes, {n: v["result"] for n, v in g["verdicts"].items()})
        self._ends = {e["id"]: e["end_ms"] for e in events}
        self._left = [(e, x["text"]) for e in events for x in (e.get("ext") or {}).get("left_out", ()) if x["win"] == wid and x["field"] in SAID] if self.plan.get("rules", 1) >= 31 else []  # 以前的底稿里，这个名字是答卷自己用的
        self._wrong = [dict(id=e["id"], win_id=e["win_id"], wrong=list(e["wrong_name"].values()), now=[e["names"][i] for i in e["wrong_name"]], who=list(e["wrong_name"]), text=next(e[k] for k in un.TEXTS if any(x in str(e.get(k)) for x in e["wrong_name"].values()))) for e in events if e.get("wrong_name")]
        return book, un.state(story, (self.carry or {}).get("wins", ())), g

    def _faced(self, rec) -> list:
        old = [(series.WIN, self.carry["people"], None, None)] if self.carry else []
        return old + [(w, r.get("people", []), r.get("face_checks"), r.get("rechecks")) for w, r in rec.items()]

    def _used(self) -> int:
        """前面的片子里，典型脸编到第几号。"""
        return (self.carry or {}).get("faces_used", 0)

    def gallery(self) -> dict:
        """现在的典型脸册，只含已收下的窗口。"""
        return gallery.fold(self._faced(self._data()[0]), self._used())

    def sheets(self, wid=None) -> dict:
        """为存脸和看嘴形做过的图；wid 只取看这一窗时做的。"""
        f = self.dir / "sheets.jsonl"
        return {x["name"]: x for x in (read_jsonl(f) if f.exists() else []) if wid is None or x["during"] == wid}

    def log_sheet(self, row) -> None:
        if sealed(self.dir):
            return
        f = self.dir / "sheets.jsonl"
        atomic_write(f, jsonl([*(read_jsonl(f) if f.exists() else []), dict(row, during=row.get("during") or self.next_win() or "after", at=datetime.datetime.now().astimezone().isoformat(timespec="seconds"))]))

    def current(self, wid, after=False) -> dict:
        """正在看的这一窗（时间已按切片真实起点校正）。没出过卡或没轮到就不给。after：全部看完以后，前面哪一窗都行。"""
        if self.legacy:
            raise LedgerError("旧规则的底稿只能查看", "LEGACY_PLAN")
        now = self.next_win()
        if not (after and now is None and wid in self.wins) and wid != now or not (self.dir / "cards" / f"{wid}.json").exists():
            raise LedgerError(f"只能用于正在看的窗（{now or '已全部看完'}），且要先出调用卡", "WINDOW_ORDER")
        m = self.dir / "timeline_map.json"
        return workplan.bind(self.wins[wid], load_json(m)["slices"][wid] if m.exists() else None)

    def rejected(self) -> list[str]:
        """已收下的窗里判为不是切镜的候选。"""
        return [d["anchor_id"] for r in self._data()[0].values() for d in r.get("anchors", ()) if d.get("action") == "reject"]

    def looks(self, wid=None) -> dict:
        """回看记录；wid 只取看这一窗时做的。看当前窗自己的细节不算回看。"""
        f = self.dir / "looks.jsonl"
        return {x["id"]: x for x in (read_jsonl(f) if f.exists() else []) if wid is None or x["during"] == wid and x["win_id"] != wid}

    def _card(self, wid):
        book, story, g = self._known(wid)
        mine, again = gallery.of(g, book["alias"]), gallery.pending(g)
        ids, full = list(self.wins), (self.dir / "card_full").exists()
        fix = [i for w in self._wrong for i in w["who"]]
        shown = un.brief(book, story, mine, again, self.carry, full, wid == ids[0], fix, self._own_lives(wid))
        if not full and (hint := un.idle(shown, wid, book, story, again, fix)):
            shown["lives_due"] = hint
        far = [f"{ep}/{w}" for ep, ws in (self.carry or {}).get("wins", {}).items() for w in ws]
        if used := self._voices(wid):
            shown["voices"] = used
        if self._wrong:
            shown["to_fix"] = dict(count=len(self._wrong), rows=[{k: v for k, v in w.items() if k != "who"} for w in self._wrong], note="这些旧句用了后来撤掉的称呼。逐条回看，当时就写错的才在 fixes 里自己重写；当时那样写合理的不改，一直列着也不用管")
        if owed := [w for w in self.owed() if w < wid]:
            shown["no_audio"] = dict(wins=owed, note="这几窗是缺着声音写的，台词只有转写，谁在说也没核对过。拿它们当依据时留个心眼；听音通了就先补听，用 late 补交")
        return shown, un.snapshot(wid, book, shown, story, [*far, *ids[:ids.index(wid)]], {}, mine, again) | dict(rejected_cuts=self.rejected())

    def _voices(self, wid) -> list[str]:
        """前面写过的 [身份]，好让同一个来源沿用同一个写法。"""
        got = {}
        for e in sorted((e for e in self._rows().values() if schema.role(e) and e["win_id"] < wid), key=lambda e: e["start_ms"]):
            got.setdefault(schema.role(e), []).append(e)
        return [f"[{k}] {len(v)} 句，上次在 {v[-1]['win_id']}：{str(v[-1].get('text'))[:30]}" for k, v in got.items() if k != "背景声音"]

    def _own_lives(self, wid=None) -> list[dict]:
        """看片途中写的小传；wid 只取看这一窗之前写的，前面的窗重看时不会读到后来的认识。"""
        return [x for x in series.own_lives(self.dir) if wid is None or x["after"] < wid]

    def print_all(self, on) -> None:
        """任务卡上的人要不要全部印详细。默认只详写用得上的；觉得漏认了人，可以随时切回全印，档案没有变。"""
        self.require_writable()
        f = self.dir / "card_full"
        f.write_text("任务卡全部印详细\n", encoding="utf-8") if on else f.unlink(missing_ok=True)

    def lives(self, data) -> str:
        """收小传，什么时候写都行。全部看完时只核对写得对不对，导出时才用；第一窗出卡之前，直接写进带来的认识里；看片途中的另记一份，下一张卡就按它少印。"""
        from . import spots
        book = load_json(self.dir / "cast.json")
        if not self.pending():
            a, b, _ = series.read_lives(data, book, spots.Book(self))
            return f"核对通过：小传 {sum(v is not None for v in a.values())} 份，放下 {sum(v is None for v in a.values())} 人，补典型脸 {sum(map(len, b.values()))} 张。留着文件，导出下一部时用"
        self.require_writable()
        if not self.carry or self.next_win() != next(iter(self.wins)) or any((self.dir / "cards").glob("w*.json")):
            return self._lives_midway(data, book)
        series.add_lives(self.carry, book, spots.Book(self), data, self.carry["after"])
        dump_json(self.dir / series.NAME, self.carry)
        self.rebuild()
        return f"已写进 {series.NAME}：现在有小传的 {sum(bool(p.get('life')) for p in self.carry['people'])} 人，这次收下补的典型脸 {len(data.get('faces', ()))} 张。典型脸的 F 编号会重排，以新的为准"

    def _lives_midway(self, data, book) -> str:
        now, ids = self.next_win(), list(self.wins)
        if now == ids[0]:
            raise LedgerError("还没收下任何一窗，没有可写小传的人；先看完第一窗", "WINDOW_ORDER")
        if data.get("faces") if isinstance(data, dict) else None:
            raise LedgerError("看片途中补典型脸不走小传文件：等他在当前窗露脸，用 facecheck 比过，在答卷里写 keep: true", "LIFE_FACES")
        from . import spots
        lives, *_ = series.read_lives(data, book, spots.Book(self))
        if not lives:
            raise LedgerError("小传文件里一个人都没写", "LIFE_FORMAT")
        who = {p["id"]: p["ext"]["members"] for p in book["people"]}
        at = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        after = ids[ids.index(now) - 1]
        atomic_write(self.dir / series.LIVES, jsonl([*series.own_lives(self.dir), *(dict(who=i, name=book["labels"][i], members=who[i], text=t, after=after, at=at) for i, t in lives.items())]))
        less = self._card(now)[0].get("others", ())
        return f"已收下：小传 {sum(t is not None for t in lives.values())} 份，放下 {sum(t is None for t in lives.values())} 人。" + (f"接下来只印称呼的 {len(less)} 人：{'；'.join(less)}。要给谁留详细的，再给他写一份" if less else "目前没有只印称呼的人") + (f"。{now} 的卡已经出过，请重新出一次再交卷" if (self.dir / "cards" / f"{now}.json").exists() else "")

    def issue(self, wid) -> dict:
        """发调用卡：只发该看的那一窗。返回印在卡上的人物册和情节，并留底。"""
        self.require_writable()
        if self.legacy:
            raise LedgerError("旧规则的底稿只能查看", "LEGACY_PLAN")
        if wid not in self.wins:
            raise LedgerError(f"计划里没有窗口 {wid}", "UNKNOWN_WINDOW")
        now = self.next_win()
        if wid != now:
            raise LedgerError(f"{wid} 已经收下，不再发卡；要回看用 look" if now is None or wid < now else f"要按时间顺序看：{now} 还没收下，不能先发 {wid}", "WINDOW_ORDER")
        shown, snap = self._card(wid)
        dump_json(self.dir / "cards" / f"{wid}.json", snap)
        return shown

    def extend(self, wid, why, to_local=None, index=None) -> dict:
        """正在看的这一窗没说完，延长到后面的切点；不指明就到最近的一处。发过的卡作废，要重新出。"""
        self.require_writable()
        w, ids = self.current(wid), list(self.wins)
        if not un.bare(why):
            raise LedgerError("请写明哪里没完、为什么要延长", "EXTEND_NO_REASON")
        if any(r and r["status"] == "done" for r in map(self._receipt, ids[ids.index(wid):])):
            raise LedgerError(f"{wid} 或后面的窗已经收下过，不能再改起止", "ALREADY_DONE")
        ways = workplan.later(self.plan, wid, index)
        if not ways:
            raise LedgerError(f"{wid} 后面没有能延长到的地方：这份计划没有切点，或已到片尾，或已到渠道一次能装下的长度", "NO_STOP")
        s = ways[0] if to_local is None else min(ways, key=lambda s: abs(s["ms"] - w["media_start_ms"] - to_local))
        if to_local is not None and abs(s["ms"] - w["media_start_ms"] - to_local) > 50:
            raise LedgerError(f"{to_local} 不是能收尾的地方；照抄调用卡 stops 里的 ms", "BAD_STOP")
        self.plan = workplan.extend(self.plan, wid, s["ms"], why.strip(), index)
        atomic_write(self.dir / "workplan.json", json.dumps(self.plan, ensure_ascii=False, indent=1) + "\n")
        self.wins = {x["win_id"]: x for x in self.plan["windows"]}
        (self.dir / "cards" / f"{wid}.json").unlink()
        self.rebuild()
        return self.wins[wid]

    def quiet(self, wid, wav) -> bool:
        """这一窗自己那一截是不是全程无声，记进调用卡底稿。没给切好的 WAV 就不判断，照旧要听音记录。"""
        self.require_writable()
        w, f = self.wins[wid], self.dir / "cards" / f"{wid}.json"
        got = "audio" in self.plan["need"] and bool(wav) and str(wav).endswith(".wav") and Path(wav).is_file() and all_zero(wav, w["assign_start_ms"] - w["media_start_ms"], w["assign_end_ms"] - w["media_start_ms"])
        dump_json(f, load_json(f) | dict(quiet=got))
        return got

    def music_on(self, wid) -> list[list[int]] | None:
        """这一窗里伴奏轨没静下来的时段（局部毫秒），并记进调用卡底稿。计划没带配乐提示时返回 None。要等这一窗的材料放出来再取。"""
        self.require_writable()
        name = self.plan.get("music")
        if not name:
            return None
        d, m, f = load_json(self.dir / name), self.dir / "timeline_map.json", self.dir / "cards" / f"{wid}.json"
        if d.get("source_sha256") != self.plan["source_sha256"]:
            raise LedgerError("配乐提示与计划不是同一片源", "SOURCE_MISMATCH")
        w = workplan.bind(self.wins[wid], load_json(m)["slices"][wid] if m.exists() else None)
        org, lo, hi = w["media_start_ms"], *d.get("range_ms", self.plan["range_ms"])
        a, b = max(org, lo), min(org + w["local_dur_ms"], hi)
        on = [[x - round(org), y - round(org)] for x, y in music_anchors.playing(d["quiet"], a, b)] if b > a else []
        dump_json(f, load_json(f) | dict(music_on=on))
        return on

    def music_before(self, wid) -> list[dict]:
        """上一窗记的、一直响到这一窗开头的音乐。各窗各听各的，同一首歌容易一窗叫歌、一窗叫配乐，合并时就接不成一条。"""
        ids = list(self.wins)
        i = ids.index(wid)
        r = self._receipt(ids[i - 1]) if i else None
        if not r or r["status"] != "done":
            return []
        at = self.wins[wid]["media_start_ms"]
        return [{k: e[k] for k in ("id", "kind", "vocals", "observation") if e.get(k)} for e in read_jsonl(self._part(ids[i - 1], r))
                if e["track"] == "sound" and e.get("kind") in ("music", "song") and (e.get("_cut_end") or e["end_ms"] >= at)]

    def seen_until(self) -> float:
        """目前允许看到原片的哪一毫秒：正在看的那一窗的末尾。没发过卡的窗不算。"""
        now = self.next_win()
        if now is None:
            return float("inf")
        ids = list(self.wins)
        k = ids.index(now) if (self.dir / "cards" / f"{now}.json").exists() else ids.index(now) - 1
        return self.wins[ids[k]]["media_end_ms"] + READ_TOL_MS if k >= 0 else self.plan["range_ms"][0]

    def _place(self, wid, w, smap, sub) -> list[dict]:
        """答卷里的事件编上号，换成原片时间。"""
        rows = []
        for i, e in enumerate(sub.get("events", []), 1):
            stream = "audio" if e["track"] in ("speech", "sound") else "video"
            lo, hi = self.plan["range_ms"]  # 首窗的 0 点可能早于片头，换算后收回片内
            a, b = (min(hi, max(lo, to_global(smap, min(e[k], smap["local_duration_ms"]), stream))) for k in ("start_ms", "end_ms"))
            rows.append(dict(id=f"{wid}-{e['track'][:2]}-{i:04d}", win_id=wid, **{k: x for k, x in e.items() if k not in ("id", "win_id")})
                        | dict(start_ms=a, end_ms=b, _cut_start=e["start_ms"] <= 40 and w["media_start_ms"] > self.plan["range_ms"][0],
                               _cut_end=e["end_ms"] >= w["local_dur_ms"] - 40 and w["media_end_ms"] < self.plan["range_ms"][1]))
        return rows

    def late(self, sub: dict, impact: str, slice_map: dict | None = None) -> dict:
        """补听以后补交一窗。只换这一窗的事件；人物、情节和切镜照当时的算，要改写进眼下这一窗。原来那份留着。"""
        self.require_writable()
        if self.legacy:
            raise LedgerError("旧规则的底稿只能查看", "LEGACY_PLAN")
        wid = sub.get("win_id")
        old = self._receipt(wid) if wid in self.wins else None
        if wid not in self.owed():
            raise LedgerError(f"{wid} 没有欠着声音，不用补交；现在欠着的：{self.owed() or '没有'}", "NOT_OWED")
        if sub.get("no_audio") is not None:
            raise LedgerError("还写着 no_audio。听到了才补交，把它删掉，reads 写上整窗的声音", "STILL_NO_AUDIO")
        if not un.bare(impact):
            raise LedgerError("写明补听以后重看了哪几处、哪些判断改了；都没变也写一句", "LATE_NO_IMPACT")
        first = load_json(self.dir / "attempts" / f"{wid}.{old['attempt']:02d}.json")
        kept = ("people", "story", "anchors", "face_checks", "rechecks", "fixes")
        new = {k: v for k, v in sub.items() if k not in kept} | {k: first[k] for k in kept if k in first}
        w = workplan.bind(self.wins[wid], slice_map)
        v = check(self.plan, wid, new, slice_map, load_json(self.dir / "cards" / f"{wid}.json") | dict(looks=self.looks(wid), sheets=self.sheets(wid), received=received.rows(self.dir, wid)))
        if v["status"] != "done":
            return dict(win_id=wid, status=v["status"], issues=v["issues"], gaps=v["gaps"], owed=self.owed())
        smap = slice_map or dict(local_duration_ms=w["local_dur_ms"], pieces={k: [dict(local_start_ms=0, offset_ms=w["media_start_ms"])] for k in ("video", "audio")})
        was, rows = read_jsonl(self._part(wid, old)), self._place(wid, w, smap, v["sub"])
        at, n = {}, max((int(e["id"].rsplit("-", 1)[1]) for e in was), default=0)
        for e in was:
            at.setdefault((e["track"], e["start_ms"], e["end_ms"]), []).append(e["id"])
        for e in rows:  # 起止没变的沿用原编号，后面几窗引用它的才接得上；其余往后编
            if same := at.get((e["track"], e["start_ms"], e["end_ms"])):
                e["id"] = same.pop(0)
            else:
                n += 1
                e["id"] = f"{wid}-{e['track'][:2]}-{n:04d}"
        gone = {e["id"] for e in was} - {e["id"] for e in rows}
        if held := sorted(gone & {x["target_id"] for y in self.wins for x in (self._receipt(y) or {}).get("fixes") or ()}):
            raise LedgerError(f"{held} 后面几窗已经改过，补交里要留着，起止照原来的写", "LATE_FIXED")
        a, b = {e["id"]: e for e in was}, {e["id"]: e for e in rows}
        diff = dict(added=sorted(set(b) - set(a)), dropped=sorted(gone), changed=sorted(i for i in set(a) & set(b) if a[i] != b[i]))
        when = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        m = len(list((self.dir / "parts").glob(f"{wid}.late*.jsonl"))) + 1
        data, name = jsonl(rows).encode(), f"{wid}.late{m}.jsonl"
        atomic_write(self.dir / "attempts" / f"late{m}_{wid}.json", canonical(sub))
        atomic_write(self.dir / "parts" / name, data)
        read = v["sub"].get("reads", [])
        rec = {k: x for k, x in old.items() if k != "no_audio"} | dict(
            part=name, part_sha256=sha(data), events=len(rows), issues=v["issues"], gaps=v["gaps"],
            reads=[{k: r.get(k) for k in ("start_ms", "end_ms", "modalities", "status", "diagnostic", "purpose") if r.get(k) is not None}
                   | dict(frames=len(set(r.get("frame_times_ms", []))) or r.get("frame_count", 0), pcm_bytes=(r.get("audio") or {}).get("bytes", 0)) for r in read],
            **(dict(evidence_level=v["evidence_level"], received=v["received"]) if v["received"] else {}),
            late_audio=dict(at=when, during=self.next_win() or "after", why=old["no_audio"], impact=impact.strip(), **diff))
        dump_json(self.dir / "receipts" / f"{wid}.json", rec)
        self._later(dict(kind="late_audio", win_id=wid, impact=impact.strip(), **diff))
        self.rebuild()
        return dict(win_id=wid, status="done", issues=v["issues"], gaps=v["gaps"], owed=self.owed(), **diff)

    def submit(self, sub: dict, slice_map: dict | None = None) -> dict:
        """校验并落盘一窗。原始答卷无论是否通过都先存档；已完成的窗口拒绝重复提交。"""
        self.require_writable()
        if self._lock is None:
            raise LedgerError("请在 with Ledger(...) 内提交")
        if self.legacy:
            raise LedgerError("这份底稿的规则或格式是旧版，只能查看；请重新规划并换运行目录", "LEGACY_PLAN")
        wid = sub.get("win_id")
        if wid not in self.wins:
            raise LedgerError(f"计划里没有窗口 {wid}")
        w, old = workplan.bind(self.wins[wid], slice_map), self._receipt(wid)
        now = self.next_win()
        if old and old["status"] == "done" and wid != now:
            if old["submission_sha256"] == sha(canonical(sub)):
                return dict(old, replayed=True)
            raise LedgerError(f"{wid} 已完成并封存，修改请走修订记录", "ALREADY_DONE")
        if wid != now:
            raise LedgerError(f"要按时间顺序看：{now} 还没收下，{wid} 先不收", "WINDOW_ORDER")
        f, looked = self.dir / "cards" / f"{wid}.json", self.looks(wid)
        if not f.exists():
            raise LedgerError(f"还没有给 {wid} 出过调用卡；先出卡、读完最新的人物册和情节再看", "CARD_MISSING")
        card = load_json(f)
        if self._card(wid)[1]["stamp"] != card.get("stamp"):
            raise LedgerError(f"发卡之后人物册或情节又有更新，请重新出 {wid} 的调用卡，读过再交", "CARD_STALE")
        if self.plan.get("music") and "music_on" not in card:
            raise LedgerError(f"{wid} 的调用卡还没印完整，请重新出卡", "CARD_STALE")
        d = self.dir / "attempts"
        n = len(list(d.glob(f"{wid}.*.json")))
        if not n or (d / f"{wid}.{n:02d}.json").read_bytes() != canonical(sub):  # 中断后重交同一份，不重复存档
            n += 1
            atomic_write(d / f"{wid}.{n:02d}.json", canonical(sub))
        sheets = self.sheets(wid)
        v = check(self.plan, wid, sub, slice_map, card | dict(looks=looked, sheets=sheets, received=received.rows(self.dir, wid)))
        raw, sub = sub, v["sub"]
        for detail in self._bad_fixes(wid, sub.get("fixes") or ()) if v["status"] != "failed" else ():
            v["issues"].append(dict(code="FIX_TARGET", level="error", detail=detail))
            v["status"] = "failed"
        smap = slice_map or dict(local_duration_ms=w["local_dur_ms"], pieces={k: [dict(local_start_ms=0, offset_ms=w["media_start_ms"])] for k in ("video", "audio")})
        if slice_map and abs(slice_map["local_duration_ms"] - w["local_dur_ms"]) > READ_TOL_MS + 1000 / (w["fps"] or 1000):
            v["issues"].append(dict(code="FILE_DURATION", level="error", detail=f"文件实长 {slice_map['local_duration_ms']}，计划 {w['local_dur_ms']}"))
            v["status"] = "failed"
        rec = dict(schema="oaa-receipt/0.1", win_id=wid, channel=self.plan["channel"], status=v["status"], attempt=n,
                   plan_sha256=self.plan["plan_sha256"], submission_sha256=sha(canonical(raw)), clock="slice_map" if slice_map else "planned",
                   evidence_level=v["evidence_level"], issues=v["issues"], gaps=v["gaps"], origin_ms=w["media_start_ms"], local_dur_ms=w["local_dur_ms"],
                   reads=[{k: r.get(k) for k in ("start_ms", "end_ms", "modalities", "status", "diagnostic", "purpose") if r.get(k) is not None}
                          | dict(frames=len(set(r.get("frame_times_ms", []))) or r.get("frame_count", 0), pcm_bytes=(r.get("audio") or {}).get("bytes", 0))
                          for r in sub.get("reads", [])],
                   need=self.plan["need"], **(dict(no_audio=sub["no_audio"]) if sub.get("no_audio") is not None and "audio" in self.plan["need"] and not card.get("quiet") else {}), **(dict(quiet=True) if card.get("quiet") else {}), **(dict(received=v["received"]) if v["received"] else {}), **(dict(filled=v["filled"]) if v["filled"] else {}), at=datetime.datetime.now().astimezone().isoformat(timespec="seconds"))
        f = self.dir / "rejections.jsonl"
        turned = read_jsonl(f) if f.exists() else []
        if old and old["status"] == "done":  # 前面的窗换过内容，这一窗重看：旧的理解不删，另存。这次收不收下，原来的回执都会被换掉，先存好
            self._later(dict(kind="superseded", win_id=wid, record=old["understanding"]))
        if v["status"] == "done":
            rows = self._place(wid, w, smap, sub)
            data = jsonl(rows).encode()

            def conv(ms, stream, win):
                if win and "/" in win:  # 依据在前面的片子里：换成那一部的原片毫秒，win 里写着是哪一部
                    ep, w0 = win.split("/", 1)
                    return round(self.carry["wins"][ep][w0][0] + ms)
                return round(self._receipt(win)["origin_ms"] + ms) if win and win != wid else to_global(smap, min(ms, smap["local_duration_ms"]), stream)
            rows_now = self._rows()
            fixes = [x | dict(after=x["after"] | dict(end_ms=self._fix_end(x, looked))) if "end_ms" in x["after"] else x for x in sub.get("fixes") or ()]
            fixes = [x | dict(was={k: rows_now[x["target_id"]].get(k) for k in x["after"]}) for x in fixes]
            work = dict(sub, people=un.dated(sub.get("people", []), conv), story=un.dated(sub["story"], conv))
            marked, unsure = un.marks(work["story"].get("changed"), rows_now)
            work["fixes"] = fixes = fixes + marked
            if again := same_line(rows, rows_now.values()):  # 只提醒
                v["issues"].append(dict(code="SAME_LINE", level="notice", detail="这几句前面有一字不差的，说话人写法却不同。是同一段重放，就写成一样的：" + "；".join(again[:5]) + "。前面写得更准，以后沿用前面的；前面当时就写错了，下一窗写 fixes。后来才认出是谁的，两处本来就不同，不用管。只是碰巧说了一样的话，不用管"))
            if unsure:  # 只提醒
                v["issues"].append(dict(code="MARK_UNSURE", level="notice", detail="更正以前的理解时，旧记录还没标上“已更正”：" + "；".join(unsure) + "。确实是那条写错了，下一窗在 changed 里再写一次，rows 写编号；不是就不用管"))
            work.update(face_checks=un.dated(gallery.stored(sub, sheets), conv), rechecks=sub.get("rechecks") or [])
            before, story, old_faces = self._known(wid)
            after, _, new_faces = self._known(wid, (rows, work["people"], work["story"], work["face_checks"], work["rechecks"], fixes))
            told = {t for x in turned if x["win_id"] == wid and old and old["status"] != "done" for i in x["issues"] for t in i.get("left_out", ())}
            if new := [(e, t) for e, t in self._left if t not in told]:  # 只问一次：同样的句子再交就收下
                v["issues"].append(dict(code="FIX_LEAVES_OUT", level="error", left_out=[t for _, t in new], detail="这一窗写的几句和前面的记录并成了一条，那一条又被 fixes 改过，这几句不在改后的文字里：" + "；".join(
                    f"{e['id']} 现在是“{un.then(e.get('text') or e.get('observation'))}”，没留下“{t}”" for e, t in new) + "。该留的，写进 fixes 里那一条（没回看过的先 look）；写错了的、别的镜头的、意思已经有的，不用管，原样再交就收，没留下的程序会记在那一条的 ext.left_out"))
                v["status"] = rec["status"] = "failed"
            if kept := [x["target_id"] for x in fixes if "end_ms" in x["after"] and self._ends.get(x["target_id"], x["after"]["end_ms"]) != x["after"]["end_ms"]]:  # 只提醒
                v["issues"].append(dict(code="FIX_END_KEPT", level="notice", detail=f"{'、'.join(kept)} 的结束时间没有往前收：这一窗又接着写了同一条，程序已经把两截并成一条，两边说法相反。哪边对，下一窗回看后在 fixes 里写清"))
            if self._wrong:  # 只提醒，不退回，也不代改
                v["issues"].append(dict(code="WRONG_NAME_LEFT", level="notice", detail=f"前面还有 {len(self._wrong)} 句用了已经撤掉的称呼，下一张卡的 to_fix 会列出；逐条回看，当时就写错的才在 fixes 里自己重写"))
            if near := un.related(sub, story, before["alias"]):  # 只提醒
                v["issues"].append(dict(code="THREAD_MAYBE_DONE", level="notice", detail="这一窗改了判断，下面几条疑问牵涉同样的人，还挂着：" + "；".join(f"{t['id']} {un.then(t['what'], lambda x: before['labels'].get(before['alias'].get(x, x), x))}" for t in near) + "。已经有结论的，下一窗写进 close；没关系的不用管"))
            was = {f["id"]: f["status"] for f in old_faces["faces"]}
            moved = [{k: f[k] for k in ("id", "node", "look", "ms")} | dict(was=was.get(f["id"]), now=f["status"], why=(f["log"][-1]["why"] if f["log"] else f["why"])) for f in new_faces["faces"] if was.get(f["id"]) != f["status"]]
            ids = list(self.wins)
            last = self._receipt(ids[ids.index(wid) - 1]) if wid != ids[0] else None
            memo = un.record(w, work, before, after, story, last["understanding"]["sha"] if last else None, looked, moved)
            if v["status"] == "done":
                rec.update(events=len(rows), part_sha256=sha(data), anchors=sub.get("anchors", []), people=work["people"], story=work["story"], fixes=fixes, face_checks=work["face_checks"], rechecks=work["rechecks"], understanding=memo)
                atomic_write(self.dir / "parts" / f"{wid}.jsonl", data)
        if v["status"] == "done":
            draft_meta.upgrade(self.dir)
        dump_json(self.dir / "receipts" / f"{wid}.json", rec)  # 完成标志，必须最后写
        self.rebuild()
        if v["status"] != "done":  # 为什么没收下，留底备查。放在最后：中途断了就当没问过，重交时再问
            row = dict(win_id=wid, attempt=n, status=v["status"], issues=v["issues"])
            if not any({k: x.get(k) for k in row} == row for x in turned):
                atomic_write(f, jsonl([*turned, row | dict(at=rec["at"])]))
        return rec

    ASKS = ("asks_before.json", "asks_after.json")  # 收尾时单独过一遍旧疑问，过之前和过之后各一份

    def asks(self, data=None) -> dict:
        """全部看完以后，单独过一遍还挂着的疑问。第一次来就把当时的样子存一份；data 是有了结论的几条，可以分几次交，同一条以后交的为准。各窗的原记录不动。"""
        if self.legacy:
            raise LedgerError("旧规则的底稿只能查看", "LEGACY_PLAN")
        if self.pending():
            raise LedgerError("还有窗口没看完。看的途中有了结论，写进当窗的 story.close", "WINDOWS_PENDING")
        f, g = (self.dir / x for x in self.ASKS)
        now = lambda: datetime.datetime.now().astimezone()
        if data is not None:
            self.require_writable()
        if not f.exists():
            s = load_json(self.dir / "story.json")
            was = dict(at=None, open=s["open"], closed=s["closed"])
            if not sealed(self.dir):
                was["at"] = now().isoformat(timespec="seconds")
                dump_json(f, was)
        else:
            was = load_json(f)
        ids = {x["id"]: x for x in was["open"]}
        done = {x["id"]: x for x in load_json(g)["close"]} if g.exists() else {}
        if data is not None:
            bad, new = un.check_asks(data, ids, self.wins, (self.carry or {}).get("wins", {}))
            if bad:
                raise LedgerError("没收下。" + "；".join(bad), "ASKS_FORMAT")
            for x in new:  # 局部毫秒换成原片毫秒，和各窗里的写法一样
                if x.get("win") in self.wins and "ms" in x:
                    x["ms"] = round(x["ms"] + self._receipt(x["win"])["origin_ms"])
            done |= {x["id"]: x for x in new}
            left = [x for i, x in ids.items() if i not in done] + un.halves(ids.values(), done)
            dump_json(g, dict(at=now().isoformat(timespec="seconds"), minutes=round((now() - datetime.datetime.fromisoformat(was["at"])).total_seconds() / 60, 1),
                              counts=dict(before=len(ids), still_open=len(left), **Counter(x["result"] for x in done.values())), close=list(done.values()), open=left))
            self.rebuild()
        return dict(open=[x for i, x in ids.items() if i not in done] + un.halves(ids.values(), done), closed=list(done.values()), since=was["at"])

    def split(self, data) -> dict:
        """收尾时把漏拆了一刀的镜头拆开：只往修订记录里添一行，四轨原稿不动。在哪拆、每段写什么都由看片的 AI 给。

        data 写 {"id": 镜头编号, "at": 本窗局部毫秒或一列毫秒, "shots": [每段一项], "why": 怎么看出来的}。"""
        if self.legacy:
            raise LedgerError("旧规则的底稿只能查看", "LEGACY_PLAN")
        if self.pending():
            raise LedgerError("还有窗口没看完；前面的窗当时就写错了的，在答卷的 fixes 里改", "WINDOWS_PENDING")
        if sealed(self.dir):
            raise LedgerError("这份底稿已经封存，不能再改；发现的错写进勘误", "SEALED")
        data = data if isinstance(data, dict) else {}
        e, f = self._rows().get(data.get("id")), self.dir / "revisions.jsonl"
        if not e or e["track"] != "shot":
            raise LedgerError(f"没有编号是 {data.get('id')} 的镜头；编号见 look 印出的前文", "SPLIT_TARGET")
        rows = read_jsonl(f) if f.exists() else []
        if old := next((r for r in rows if r["target_id"] == e["id"] and r.get("adopt") is not False and "split" in (r.get("ext") or {})), None):
            raise LedgerError(f"这条已经拆过（{old['id']}）。拆错了，先把那一行加上 \"adopt\": false，再重拆", "SPLIT_TWICE")
        at, shots, bad = data.get("at"), data.get("shots"), []
        at, org = at if isinstance(at, list) else [at], self._receipt(e["win_id"])["origin_ms"]
        if not all(isinstance(t, (int, float)) and not isinstance(t, bool) for t in at) or at != sorted(set(at)):
            bad.append("at 写局部毫秒，几刀就从早到晚写一列")
        elif not all(e["start_ms"] < t + org < e["end_ms"] for t in at):
            bad.append(f"at 要落在这条镜头里面：{e['win_id']} 的局部 {round(e['start_ms'] - org)}–{round(e['end_ms'] - org)} 毫秒")
        if not isinstance(shots, list) or not all(isinstance(x, dict) for x in shots) or len(shots) != len(at) + 1:
            bad.append(f"shots 要正好 {len(at) + 1} 项，一段一项")
        else:
            allow = {"observation", "on_screen", "shot_size", "camera", "scene", "cut_note", "uncertain", "uncertain_note"}
            book, plain = load_json(self.dir / "cast.json"), lambda v: re.sub(r"\{([^{}]*)\}", r"\1", v) if isinstance(v, str) else v
            shots = [{k: plain(v) for k, v in x.items()} for x in shots]
            for n, x in enumerate(shots, 1):
                if set(x) - allow:
                    bad.append(f"第 {n} 段不能写 {sorted(set(x) - allow)}，能写的是 {sorted(allow)}")
                if not un.bare(str(x.get("observation") or "")):
                    bad.append(f"第 {n} 段要写 observation，说这一段看到什么")
                if isinstance(x.get("on_screen"), list):
                    x["on_screen"] = [un.require_name(book, w) for w in x["on_screen"]]
                bad += [f"第 {n} 段的 {k}：{why}" for _, k, why in schema.check_event(dict(e, **x), stored=True)]
        if not un.bare(str(data.get("why") or "")):
            bad.append("why 要写怎么看出来的")
        if bad:
            raise LedgerError("没收下。" + "；".join(dict.fromkeys(bad)), "SPLIT_FORMAT")
        edge = [e["start_ms"], *(round(t + org) for t in at), e["end_ms"]]
        parts = [dict(start_ms=a, end_ms=b, **x) for a, b, x in zip(edge, edge[1:], shots)]
        used = {r.get("id") for r in rows}
        row = dict(id=next(f"r{n}" for n in range(1, len(rows) + 2) if f"r{n}" not in used), target_id=e["id"], op="edit", before={k: e[k] for k in ("start_ms", "end_ms", *shots[0]) if k in e},
                   after=parts[0], reason=data["why"], at=datetime.datetime.now().astimezone().isoformat(timespec="seconds"), ext=dict(split=parts[1:]))
        if issues := schema.check_revisions([row], {e["id"]}):
            raise LedgerError("没收下。" + "；".join(x["detail"] for x in issues), "SPLIT_FORMAT")
        atomic_write(f, jsonl([*rows, row]))
        return row

    def echoes(self, data) -> dict:
        """收尾时把最后几场和前情对过的结果，单独存成 echoes.json，底稿一个字不动。再交一次就整份换掉。"""
        self.require_writable()
        self.asks()  # 看完没有、是不是旧底稿，和过旧疑问同一套规矩；也从那里开始算时间
        bad, rows = un.check_echoes(data, self.wins, (self.carry or {}).get("wins", {}))
        if bad:
            raise LedgerError("没收下。" + "；".join(bad), "ECHOES_FORMAT")
        for x in rows:
            for k in ("now", "before"):
                if (p := x.get(k)) and p["win"] in self.wins:
                    x[k] = p | dict(film_ms=round(p["ms"] + self._receipt(p["win"])["origin_ms"]))
        now, since = datetime.datetime.now().astimezone(), load_json(self.dir / self.ASKS[1 if (self.dir / self.ASKS[1]).exists() else 0])["at"]
        r = dict(at=now.isoformat(timespec="seconds"), since=since, minutes=round((now - datetime.datetime.fromisoformat(since)).total_seconds() / 60, 1), counts=dict(Counter(x["result"] for x in rows)), echoes=rows) | (dict(none=data["none"]) if not rows else {})
        dump_json(self.dir / "echoes.json", r)
        return r

    def summary(self, data=None) -> dict:
        """收尾时重写全片总述。不给 data 就理出材料；给了就另存 summary.json，story.json 里原来的总述不动。"""
        if self.legacy:
            raise LedgerError("旧规则的底稿只能查看", "LEGACY_PLAN")
        if self.pending():
            raise LedgerError("还有窗口没看完，全片总述等都看完再写", "WINDOWS_PENDING")
        if data is None:
            return dict(text=recap.material(self.dir), asked=(self.dir / self.ASKS[0]).exists())
        self.require_writable()
        lo, hi = self.plan["range_ms"]
        if bad := recap.check(data, lo, hi):
            raise LedgerError("没收下。" + "；".join(bad), "SUMMARY_FORMAT")
        plain = lambda v: re.sub(r"\{([^{}|]+)\}", r"\1", v) if isinstance(v, str) else [plain(x) for x in v] if isinstance(v, list) else {k: plain(x) for k, x in v.items()} if isinstance(v, dict) else v
        r = dict(schema="oaa-summary/1.0", at=datetime.datetime.now().astimezone().isoformat(timespec="seconds"), was=load_json(self.dir / "story.json")["so_far"], **{k: plain(data[k]) for k in recap.FIELDS if k in data})
        dump_json(self.dir / recap.NAME, r)
        return r

    def _later(self, row) -> None:
        """看完之后理解又有变化（声音、看脸、人工裁决），另记一条，不动各窗当时的记录。"""
        f = self.dir / "understanding_later.jsonl"
        old = read_jsonl(f) if f.exists() else []
        if row not in [{k: v for k, v in x.items() if k != "at"} for x in (old if row["kind"] == "superseded" else old[-1:])]:  # 换下来的旧理解只存一份，中间隔着别的也认得出
            atomic_write(f, jsonl([*old, dict(row, at=datetime.datetime.now().astimezone().isoformat(timespec="seconds"))]))

    def _settle(self, by):
        """归并或称呼的依据变了（声音、看脸、人工裁决）之后重算，并记下哪些称呼因此改变。"""
        f = self.dir / "cast.json"
        old = load_json(f)
        before = self._rows()
        self.rebuild()
        new = load_json(f)
        moves = un.book_diff(old, new)
        affected = un.reassigned(old, new, before, self._rows())
        if moves or affected:
            self._later(dict(kind="revised", by=by, moves=moves, affected=affected))
        return affected

    def decide(self, ids, verdict, reason, by, face=False):
        """人工裁决几个编号是不是同一人。写了几个，两两都算裁过。"""
        self.require_writable()
        cast.decide(self.dir, ids, verdict, reason, by, face)
        return self._settle(f"人工裁决：{by}")

    def rule_name(self, who, name, verdict, reason, by):
        """人工定名，或撤掉一个认错的称呼。"""
        self.require_writable()
        cast.rule_name(self.dir, who, name, verdict, reason, by)
        return self._settle(f"人工定名：{by}")

    def look(self, wid, start_ms, end_ms, why, save=True, ep=None) -> dict:
        """登记一次回看：只能取已经看过的部分，时间是那一窗的局部毫秒。返回这次的编号、原片起止和用量。"""
        if self.legacy:
            raise LedgerError("旧规则的底稿只能查看", "LEGACY_PLAN")
        now, ids = self.next_win(), list(self.wins)
        if ep:  # 回看前面的片子
            if now and not (self.dir / "cards" / f"{now}.json").exists():
                raise LedgerError(f"先出 {now} 的调用卡，再回看前面的片子", "CARD_MISSING")
            org = series.span(self.carry, ep, wid, start_ms, end_ms)[0] - start_ms
            return self._looked(f"{ep}/{wid}", org, start_ms, end_ms, why, save, now)
        if wid not in ids:
            raise LedgerError(f"计划里没有窗口 {wid}", "UNKNOWN_WINDOW")
        if now and ids.index(wid) > ids.index(now) or wid == now and not (self.dir / "cards" / f"{now}.json").exists():
            raise LedgerError(f"{wid} 还没轮到，不能提前看；现在看到 {now}", "LOOK_AHEAD")
        r = self._receipt(wid) if wid != now else None
        m = self.dir / "timeline_map.json"
        w = workplan.bind(self.wins[wid], load_json(m)["slices"][wid] if m.exists() else None)
        org, dur = (r["origin_ms"], r["local_dur_ms"]) if r else (w["media_start_ms"], w["local_dur_ms"])
        if not 0 <= start_ms < end_ms <= dur:
            raise LedgerError(f"{wid} 的局部时间是 0..{dur}，收到 {start_ms}..{end_ms}", "LOOK_RANGE")
        return self._looked(wid, org, start_ms, end_ms, why, save, now)

    def _looked(self, wid, org, start_ms, end_ms, why, save, now) -> dict:
        if not un.bare(why):
            raise LedgerError("请写明为什么回看、想核对什么", "LOOK_NO_REASON")
        f = self.dir / "looks.jsonl"
        old = read_jsonl(f) if f.exists() else []
        row = dict(id=f"L{len(old) + 1}", during=now or "after", win_id=wid, local_ms=[start_ms, end_ms], span_ms=[round(org + start_ms), round(org + end_ms)], why=why,
                   at=datetime.datetime.now().astimezone().isoformat(timespec="seconds"))
        if sealed(self.dir):  # 不记进底稿，编号就不会往后排；带上时间，免得盖掉前面的图
            return row | dict(id=f"{row['id']}-{datetime.datetime.now():%H%M%S%f}")
        if save:
            atomic_write(f, jsonl([*old, row]))
        return row

    def look_use(self) -> dict:
        """全片回看了几次、共多少秒、各在看哪一窗时发生。看当前窗自己的细节不算。"""
        rows = [x for x in self.looks().values() if x["during"] != x["win_id"]]
        return dict(count=len(rows), seconds=round(sum(x["span_ms"][1] - x["span_ms"][0] for x in rows) / 1000, 1), by_window=dict(Counter(x["during"] for x in rows)))

    def allowed(self, times_ms) -> None:
        """给模型取画面之前问一声：这些原片时刻都已经看到了吗。"""
        if not self.legacy and any(t >= self.seen_until() for t in times_ms):
            raise LedgerError(f"要取的画面在当前进度之后；现在看到 {self.next_win()}", "LOOK_AHEAD")

    def _rows(self) -> dict:
        return {e["id"]: e for t in TRACKS for e in read_jsonl(self.dir / "tracks" / f"{t}.jsonl")}

    def _bad_fixes(self, wid, fixes) -> list[str]:
        """修正只能指向前面收下的记录，字段写法与原记录同一套规则。"""
        rows, looked, out = self._rows() if fixes else {}, self.looks(wid), []
        for x in fixes:
            e = rows.get(x["target_id"])
            if e is None:
                out.append(f"修正指向的 {x['target_id']} 不在已收下的记录里；编号见 look 印出的前文")
                continue
            out += [f"修正 {x['target_id']} 的 {f}：{why}" for _, f, why in schema.check_event({k: v for k, v in (e | x["after"]).items() if k not in ("start_ms", "end_ms")}, stored=True)]
            if set(x["after"]) & (schema.PROGRAM | {"track", "start_ms"}):
                out.append(f"修正 {x['target_id']} 不能改编号、轨道和开始时间")
            if "end_ms" in x["after"] and x.get("look") in looked:
                at = self._fix_end(x, looked)
                if e["track"] == "shot" or at is None or not e["start_ms"] < at < e["end_ms"]:
                    out.append(f"修正 {x['target_id']} 的结束时间只能往前收：写回看那一窗的局部毫秒，要晚于这条的开头、早于原来的结尾；镜头的起止不能改")
            if x.get("look") not in looked:
                out.append(f"修正 {x['target_id']} 要写明依据哪次回看（look）；没回看过就不要改前面的记录")
        return out

    def _fix_end(self, x, looked) -> int | None:
        """修正里的结束时间：模型照回看时印出来的写，是那一窗的局部毫秒，换成原片毫秒。"""
        ms, win = x["after"]["end_ms"], looked[x["look"]]["win_id"]
        return round(self._receipt(win)["origin_ms"] + ms) if isinstance(ms, (int, float)) and not isinstance(ms, bool) and win in self.wins else None

    def rebuild(self) -> None:
        """从 parts 与 receipts 重算 tracks、人物册、coverage.jsonl、merge_log.jsonl。"""
        self.require_writable()
        rec = {wid: self._receipt(wid) for wid in self.wins}
        done, parts, people = self._data()
        g = gallery.fold(self._faced(done), self._used())
        events, log, book = align(self.plan, parts, people, cast.evidence(self.dir)["voice"], cast.decisions(self.dir), faces.load(self.dir),
                                  {w: r.get("fixes") or () for w, r in done.items()}, {n: v["result"] for n, v in g["verdicts"].items()})
        dump_json(self.dir / "cast.json", book)
        dump_json(self.dir / "face_book.json", dict(schema="oaa-face-book/1.0", people={book["labels"][i]: fs for i, fs in gallery.of(g, book["alias"]).items()}, claims=g["claims"], rechecked=g["verdicts"], recheck=gallery.pending(g)))
        dump_json(self.dir / "entities.json", dict(schema="oaa-entities/1.0", entities=book["people"]))
        name = lambda x: book["labels"].get(book["alias"].get(x, x), x)
        story, f = un.state(self._stories(done), (self.carry or {}).get("wins", ())), self.dir / self.ASKS[1]
        if f.exists() and len(done) == len(self.wins):
            un.close_after(story, load_json(f)["close"])
        for x in story["open"] + story["closed"]:
            if x.get("who"):
                x["who"] = [name(n) for n in x["who"]]
        summary = un.then(story, name)
        un.retain_history(summary, done)
        dump_json(self.dir / "story.json", dict(schema="oaa-story/1.0", **summary))
        atomic_write(self.dir / "understanding.jsonl", jsonl(r["understanding"] | dict(at=r["at"]) for r in done.values()))
        for t in TRACKS:
            atomic_write(self.dir / "tracks" / f"{t}.jsonl", jsonl(e for e in events if e["track"] == t))
        cov = []
        for wid, w in self.wins.items():
            r = rec[wid]
            base, dur = (r["origin_ms"], r["local_dur_ms"]) if r else (w["media_start_ms"], w["local_dur_ms"])
            glob = lambda spans: [[round(a + base), round(b + base)] for a, b in spans]
            row = dict(id=f"cov_{wid}", win_id=wid, backend=self.plan["channel"], req=[w["assign_start_ms"], w["assign_end_ms"]],
                       media=[w["media_start_ms"], w["media_end_ms"]], **(dict(silent=True) if self.plan.get("silent") else {}), status=r["status"] if r else "todo")
            if r:
                failed = r["status"] == "failed"
                row.update(evidence_level=r["evidence_level"], attempt=r["attempt"], at=r["at"], frames=sum(x["frames"] for x in r["reads"]),
                           pcm_bytes=sum(x["pcm_bytes"] for x in r["reads"]), codes=[i["code"] for i in r["issues"]],
                           **{k: r[k] for k in ("no_audio", "late_audio") if k in r},
                           gaps={k: glob([[0, dur]]) if failed and k in r["need"] else glob(v) for k, v in r["gaps"].items()})
            cov.append(row)
        atomic_write(self.dir / "coverage.jsonl", jsonl(cov))
        atomic_write(self.dir / "merge_log.jsonl", jsonl(log))

    def voice_todo(self) -> bool:
        """有两窗以上的人单独说过话，而声音还没比、或比完又收了新窗。用 --skip 说明过理由的不再催。"""
        if self.plan.get("silent") or not config.on(self.plan, "voice_match"):
            return False
        ev, sayers = cast.evidence(self.dir), {}
        for wid in self.wins:
            r = self._receipt(wid)
            if r and r["status"] == "done":
                rows = read_jsonl(self._part(wid, r))
                if cast.voice_clips(rows):
                    sayers[wid] = r["part_sha256"]
        return len(sayers) > 1 and any(ev["parts"].get(w) != h for w, h in sayers.items())

    def compare(self, src=None, tl=None, python=cast.VOICE_PY, skip=None) -> dict:
        """对已收下的窗口做声音比对，或写明不比的理由；随后重算人物册。"""
        self.require_writable()
        if self.legacy:
            raise LedgerError("旧规则的底稿只能查看", "LEGACY_PLAN")
        done = {w: r["part_sha256"] for w in self.wins if (r := self._receipt(w)) and r["status"] == "done"}
        if self.plan.get("silent"):
            ev = dict(voice=[], skipped="片源没有声音")
        elif not config.on(self.plan, "voice_match"):
            ev = dict(voice=[], skipped="这次任务关掉了声音比对")
        elif skip is None:
            if tl["sha256"] != self.plan["source_sha256"]:
                raise LedgerError("时间表与计划不是同一片源", "SOURCE_MISMATCH")
            rows = [cast.rename(e, lambda x: x if x.startswith("w") else f"{w}-{x}") for w in done for e in read_jsonl(self._part(w))]
            ev = dict(voice=cast.compare_voices(src, tl, rows, python), model=cast.VOICE_MODEL)
        elif EMPTY_TEXT.match(skip):
            raise LedgerError("跳过声音比对要写明理由", "SKIP_NO_REASON")
        else:
            ev = dict(voice=[], skipped=skip)
        dump_json(self.dir / "cast_evidence.json", dict(schema="oaa-cast-evidence/1.0", parts=done, **ev))
        self._settle("声音比对")
        return load_json(self.dir / "cast.json")

    def face_list(self) -> list[dict]:
        """已收下的窗口里，要放在一起比脸的人。"""
        done = {w: r for w in self.wins if (r := self._receipt(w)) and r["status"] == "done"}
        return faces.needed(faces.candidates({w: r.get("people", []) for w, r in done.items()}, self.gallery()["faces"]))  # 前面片子的人不进名单，由各窗登记时认领

    def face_state(self) -> str:
        """not_needed 没有可比的人；off 这次关掉了；todo 还没比，或比完名单又变了；skipped 写过理由不比；ok 比过。"""
        who, got = self.face_list(), faces.load(self.dir)
        if not who:
            return "not_needed"
        if not config.on(self.plan, "face_match") and not gallery.pending(self.gallery()):  # 有人等着重新核对时，还得靠它了结
            return "off"
        return "skipped" if got.get("skipped") else "ok" if got.get("people") == who else "todo"

    def match_faces(self, ans=None, skip=None) -> list[tuple[str, str]]:
        """收下看脸比对的结论，或写明不比的理由；随后重算人物册。返回退回的原因，空列表表示已收下。"""
        self.require_writable()
        if self.legacy:
            raise LedgerError("旧规则的底稿只能查看", "LEGACY_PLAN")
        if skip is None:
            if self.pending():
                raise LedgerError("还有窗口没看完；看脸比对等各窗都交卷后再做", "WINDOWS_PENDING")
            who = self.face_list()
            issues = faces.check(ans, who, faces.looks(self.dir))
            if issues:
                return issues
            got = dict(people=who, **{k: ans.get(k, []) for k in ("groups", "singles", "unsure")})
        elif EMPTY_TEXT.match(skip):
            raise LedgerError("跳过看脸比对要写明理由", "SKIP_NO_REASON")
        elif gallery.pending(self.gallery()):
            raise LedgerError("还有靠停用的脸认出来的人没重新核对，看脸比对不能跳过", "RECHECK_PENDING")
        else:
            got = dict(skipped=skip)
        dump_json(self.dir / faces.NAME, dict(schema="oaa-cast-faces/1.0", **got))
        self._settle("看脸比对")
        return []

    def audit(self) -> dict:
        """收工检查：编号有无重复、归属区间有无缺口、全片镜头是否首尾相接、字段写法是否合规、人物编号是否都登记过。看不清的切镜列在 unsure_cuts，拿不准的说话人统计在 unsure_speakers，供人复看，不算未完成。"""
        ids = [e["id"] for t in TRACKS for e in read_jsonl(self.dir / "tracks" / f"{t}.jsonl")]
        lo, hi = self.plan["range_ms"]
        spans = [(w["assign_start_ms"] - lo, w["assign_end_ms"] - lo) for wid, w in self.wins.items() if (self._receipt(wid) or {}).get("status") == "done"]
        gaps = [[a + lo, b + lo] for a, b in _gaps(spans, hi - lo, 0)]
        shots = read_jsonl(self.dir / "tracks" / "shot.jsonl")
        breaks = shot_breaks(shots, lo, hi) if not gaps and (shots or "video" in self.plan["need"]) else []
        form = schema.check_run(self.dir)
        who, todo, face = {}, False, None
        if not self.legacy:
            book, todo, face = load_json(self.dir / "cast.json"), self.voice_todo(), self.face_state()
            who = dict(people=len(book["people"]), voice_check="no_sound" if self.plan.get("silent") else "off" if not config.on(self.plan, "voice_match") else "todo" if todo else "skipped" if cast.evidence(self.dir).get("skipped") else "ok", face_check=face,
                       doubts=book["doubts"], unverified=book["unverified"], age_groups=dict(Counter(p["age_group"] for p in book["people"] if p.get("age_group"))))
        again = []
        if not self.legacy:
            told = {i for k in ("groups", "singles", "unsure") for x in faces.load(self.dir).get(k, ()) for i in x.get("ids", [x.get("id")])}
            again = [r["node"] for r in gallery.pending(self.gallery()) if r["node"] not in told]
        cuts = {a["anchor_id"] for w in self.wins.values() for a in w["anchors"] if cut_review.is_cut(a)}
        blurry = [d["anchor_id"] for wid in self.wins for d in (self._receipt(wid) or {}).get("anchors", []) if d.get("action") == "unsure" and d["anchor_id"] in cuts]
        todo_wins = self.pending()
        unseen = [] if todo_wins or not self.plan.get("direct") else [f"{wid} {Path(s['file']).name}" for wid, w in self.wins.items() for s in received.state(received.rows(self.dir, wid), w["local_dur_ms"])["owe"]]  # 收尾时画的图没有交卷来拦，在这里查
        return dict(meta=draft_meta.summary(self.dir), components=config.summary(self.plan), windows=len(self.wins), done=len(spans), pending=[p["win_id"] for p in todo_wins], next=todo_wins[0]["win_id"] if todo_wins else None, looks=self.look_use(), events=len(ids),
                    duplicate_ids=len(ids) - len(set(ids)), gaps_ms=gaps, shot_breaks=breaks, format_issues=form, cast=who, recheck=again, owed_audio=self.owed(), late_audio=[w for w in self.wins if "late_audio" in (self._receipt(w) or {})], unsure_cuts=blurry, wrong_names_left=sum("wrong_name" in e for e in self._rows().values()),
                    unsure_speakers={k: v if k != "spots" else len(v) for k, v in unsure.collect(self.dir).items()},
                    **(dict(sound="片源没有声音，没有听音，也没有比对声音") if self.plan.get("silent") else {}),
                    **(dict(sheets_unseen=unseen) if unseen else {}),
                    complete=not unseen and not self.owed() and not gaps and not todo_wins and not breaks and not todo and not again and face != "todo" and (self.legacy or not form) and len(ids) == len(set(ids)))

"""统一入口。在 Harness 目录下运行：python3 -m core.cli <子命令>。备料在本机完成。转写、声音比对等选项会用已安装的本机模型。

退出码：0 通过；1 出错；2 答卷未通过门禁；3 被离线开关拦下。
"""
import contextlib
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .output import layout
from . import cast, config, contact_sheet, cut_anchors, cut_review, draft_meta, ear_check, faces, fill, final, final_check, gallery, gates, leftover, lips, lookup, music_anchors, picture, proof_sheet, recap, received, schema, series, speech_times, spots, stops, tidy, timeline, understanding, unsure, voices, workplan
from .common import HarnessError, LedgerError, OfflineBlocked, add_rows, atomic_write, dump_json, ffmpeg, file_sha, load_json, read_jsonl, sealed


def _emit(obj, out=None):
    if out:
        dump_json(out, obj)
    print(json.dumps(obj, ensure_ascii=False, indent=1))


def _source(args) -> str:
    """--source 直接给文件，或给片源编号加 --registry（local/sources.local.json）。"""
    if args.registry:
        return load_json(args.registry)["sources"][args.source]["path"]
    return args.source


def cmd_probe(a):
    r = timeline.register_source(_source(a), a.id)
    dump_json(a.out, r)
    au, v = r["audio"] or {}, r["video"] or {}
    if not timeline.has_sound(r):
        print("片源没有声音：" + ("声音轨全是零" if r["audio"] else "没有声音轨") + "。后面不用听音，也不用比对声音")
    print(f"{a.id} {r['duration_ms']} ms，节奏 {v.get('cadence')}，音频断口 {au.get('gap_count')} 处共 {au.get('total_gap_ms')} ms")
    for g in au.get("gaps", []):
        print(f"  {g['at_ms']} ms 处 {g['gap_ms']} ms")


def cmd_cuts(a):
    rows = timeline.scan_cuts(_source(a), a.min_score)
    dump_json(a.out, rows)
    print(f"切镜候选 {len(rows)} 处")


def cmd_cutanchors(a):
    r = cut_anchors.run(_source(a), load_json(a.timeline), a.out, a.python)
    print(f"切镜锚点 {len(r['anchors'])} 处须逐条表态，弱提示 {len(r['hints'])} 处仅供参考；各检测器命中 {r['counts']}")


def _anchors(path, sha):
    """锚点文件可以是列表，也可以是 cutanchors、music 的产物；后者只取 anchors，弱提示不进强制清单。"""
    x = load_json(path)
    if isinstance(x, dict):
        if x["source_sha256"] != sha:
            raise HarnessError("锚点与时间表不是同一片源", "SOURCE_MISMATCH")
        x = x["anchors"]
    return x


def _slice(a):
    """--map 可以是 timeline_map.json（配合 --win 选窗），也可以是单个切片映射。"""
    if not a.map:
        return None
    m = load_json(a.map)
    if "slices" not in m:
        return m
    if a.win not in m["slices"]:
        raise HarnessError(f"映射里没有窗口 {a.win}", "UNKNOWN_WINDOW")
    return m["slices"][a.win]


def cmd_sheet(a):
    times = [float(x) for x in a.times.split(",")] if a.times else contact_sheet.spread(*a.range)
    if a.map and (Path(a.map).parent / "workplan.json").exists():  # 看片途中取图：只能取已经看到的部分
        with gates.Ledger(Path(a.map).parent) as g:
            m = _slice(a)
            g.allowed([timeline.to_global(m, t) for t in times] if a.clock == "local" else times)
    r = contact_sheet.make_sheet(_source(a), load_json(a.timeline), times, a.out, a.name, _slice(a), a.clock, a.label, a.cols, a.width,
                                 [float(x) for x in a.crop.split(",")] if a.crop else None, a.max_cells, win_id=a.win)
    _emit(r | (_due(Path(a.map).parent, a.win, a.out, r["sheets"]) if a.map and (Path(a.map).parent / "workplan.json").exists() else {}))
    return 0 if r["obtained"] == r["expected"] else 1


def _due(run, win, out, sheets) -> dict:
    """contact_sheet 画的图，登记成要看的。"""
    with gates.Ledger(run) as g:
        return received.due(g, win, [(Path(out) / s["file"], s["sha256"], s["cells"]) for s in sheets])


def cmd_cutsheet(a):
    """按切镜清单取图：每刀前后各两帧一组，镜头中间均匀补帧一组。只供起步，哪里没看清再用 sheet、look 细看。"""
    src, tl, w, _ = _sheet_job(a)
    if a.step <= 0:
        raise HarnessError("--step 要大于 0", "BAD_ARGUMENT")
    m, card = load_json(Path(a.run) / "timeline_map.json")["slices"][a.win], load_json(Path(a.run) / "cards" / f"{a.win}.json")
    with gates.Ledger(a.run) as g:
        near = gates.other_cuts(g.plan, w, card.get("rejected_cuts", ()))
    end, cuts = w["local_dur_ms"], sorted({x["local_ms"] for x in [*filter(cut_review.is_cut, w["anchors"]), *near]})
    # 切得很快时，前后两帧收在相邻两刀之间，不串到别的镜头里去
    at = []
    for p, c, n in zip([0, *cuts], cuts, [*cuts[1:], end]):
        back, on = min(1, (c - p) / 160), min(1, (n - c) / 160)
        at += [t for t in (round(c - 120 * back), round(c - 40 * back), round(c + 40 * on), round(c + 120 * on)) if 0 <= t < end]
    mid = []
    for s, e in zip([0, *cuts], [*cuts, end]):
        n = max(1, round((e - s) / a.step))
        mid += [round(s + (e - s) * (i + 0.5) / n) for i in range(n)]
    # 只取区间中点会丢掉很短的开场和尾镜。先按实际帧时标找本窗首尾，
    # 再交给原取帧流程去重、记录和检查。末端是开区间，不能取下一窗。
    mid = sorted(set(mid + contact_sheet.window_edges(tl, src, m, end)))
    out, ok, main = {}, True, []
    for what, name, times in (("切点前后各两帧", "cut", at), (f"镜头中间与窗首尾，约每 {a.step} 毫秒一帧", "mid", mid)):
        if times:
            r = contact_sheet.make_sheet(src, tl, times, a.out, f"{a.win}_{name}", m, "local", "local", 4, 380, max_cells=32, win_id=a.win)
            ok = ok and r["obtained"] == r["expected"]
            out[what] = [str(Path(a.out) / s["file"]) for s in r["sheets"]]
            main += [dict(name=s["file"], sha256=s["sha256"], cells=s["cells"]) for s in r["sheets"]]
            if r["missing_ms"] or r["warnings"]:
                out[what + "，注意"] = dict(missing_ms=r["missing_ms"], warnings=r["warnings"])
    if g.plan.get("direct"):
        received.add(a.run, dict(state="drawn", win=a.win, win_ms=g.wins[a.win]["local_dur_ms"], sheets=main))
    _emit(out | dict(then="角标是这一窗的局部时间。只是起步：动作快、没看清的地方，再用 sheet 加密或放大。首尾帧和抽样不保证覆盖所有短镜头。快速切换时按需补看"))
    return 0 if ok else 1


def cmd_longshot(a):
    """逐句选安全帧，另出一张候选拼图供挑选。"""
    src, tl = _source(a), load_json(a.timeline)
    times, warns = contact_sheet.frame_times(tl, src)
    rows = contact_sheet.choose_frames(contact_sheet.load_rows(a.speeches), contact_sheet.load_rows(a.shots), times, a.per, a.margin)
    ask = [(t, f"{r['speech_id']} {contact_sheet.ROLE_TAG[r['picture_role']]}") for r in rows if r["status"] == "ok" for t in r["candidates_ms"]]
    sheet = contact_sheet.make_sheet(src, tl, [t for t, _ in ask], a.out, a.name, cols=a.per if a.per > 1 else 6, width=a.width,
                                     tags=[g for _, g in ask]) if ask else None
    dump_json(Path(a.out) / f"{a.name}.json", dict(schema="oaa-longshot/0.1", source_id=tl["source_id"], source_sha256=tl["sha256"],
                                                   margin_frames=a.margin, rows=rows, sheet=sheet, warnings=warns))
    ok = sum(r["status"] == "ok" for r in rows)
    off = sum(r.get("picture_role", "").startswith("off_screen") for r in rows)
    print(f"{len(rows)} 句：可截 {ok}（其中画外音或反应镜头 {off}），无安全帧 {len(rows) - ok}")


def cmd_music(a):
    tl = load_json(a.timeline)
    if not timeline.has_sound(tl):
        dump_json(a.out, dict(schema="oaa-music-anchors/0.1", source_id=tl["source_id"], source_sha256=tl["sha256"], silent=True, anchors=[], quiet=[dict(start_ms=0, end_ms=tl["duration_ms"])]))
        return print("片源没有声音，不用找配乐")
    r = music_anchors.run(_source(a), load_json(a.timeline), a.cache, a.out, start_ms=a.start_ms, end_ms=a.end_ms, python=a.python,
                          device=a.device, keep_stem=a.keep_stem)
    print(f"配乐锚点 {len(r['anchors'])} 处，其中说话时发生的 {sum(x['speech_active'] for x in r['anchors'])} 处；证据为分离轨，须听辨确认")


def _by_frame(rows, tl, path):
    """检测器只给帧号时按时间表换成毫秒。自己拿帧号除以帧率会漏掉片源画面的起始偏移。"""
    if not any("frame" in r for r in rows if isinstance(r, dict)):
        return rows
    t, _ = contact_sheet.frame_times(tl, path)
    bad = [r["frame"] for r in rows if isinstance(r, dict) and "frame" in r and not 0 <= r["frame"] < len(t)]
    if bad:
        raise HarnessError(f"帧号 {bad[:5]} 不在 0..{len(t) - 1}", "FRAME_RANGE")
    return [dict(r, ms=round(t[r["frame"]])) if isinstance(r, dict) and "frame" in r else r for r in rows]


def cmd_plan(a):
    if not a.output_language:
        from film2doc.config import resolve
        a.output_language = resolve()["language"]

    src = load_json(a.timeline)
    cuts = _by_frame(_anchors(a.cuts, src["sha256"]) if a.cuts else [], src, _source(a))
    anchors = _by_frame([x for f in a.anchors or () for x in _anchors(f, src["sha256"])], src, _source(a))
    spec = workplan.require_channel(a.channel, a.offline_only)
    ix = workplan.byte_index(_source(a)) if spec["media"] == "lossless" else None
    if a.music and load_json(a.music)["source_sha256"] != src["sha256"]:
        raise HarnessError("配乐提示与时间表不是同一片源", "SOURCE_MISMATCH")
    task = config.read(Path(a.config).read_text(encoding="utf-8")) if a.config else {}
    given = {} if not timeline.has_sound(src) else dict(music=bool(a.music))
    want = task.get("components") or {}
    parts = config.fit(config.resolve(dict(music=True) | want if a.music else want), spec["media"] == "wav" and not a.direct, given | dict(cuts=bool(a.cuts or a.anchors)))
    p = workplan.build(src, a.channel, cuts, anchors, a.start_ms, a.end_ms, a.window_ms, a.overlap_ms, a.fps, ix, a.offline_only,
                       speech=stops.speech(a.speech) if a.speech else None, span_ms=tuple(round(x * 1000) for x in a.span) if a.span else stops.SPAN_MS,
                       music=os.path.relpath(Path(a.music).resolve(), Path(a.run).resolve()) if a.music else None, components=parts, direct=a.direct, output_language=getattr(a, "output_language", None))
    workplan.freeze(p, Path(a.run) / "workplan.json")
    draft_meta.stamp(a.run, p["rules"])
    config.archive(a.run, p, draft_meta.core_build(), schema.FORMAT, " ".join(str(task[k]) for k in ("model", "effort") if task.get(k)) or None)
    if spec["media"] == "wav" and not a.direct:
        print("提醒：没写 --direct。看片的对话要自己收图、收声音的（Codex 自己看、自己听），得加上它重新建计划；不加，送图程序不送，漏看漏听也查不出来。由别的 AI 代听的不用加", file=sys.stderr)
    talk = sum(w["boundary"] == "talk" for w in p["windows"])
    print(f"{len(p['windows'])} 窗，计划指纹 {p['plan_sha256'][:12]}" + (f"；{talk} 处只能切在有人说话的地方" if talk else "") + ("" if a.speech else "；没给说话时段（--speech），按固定长度切，可能切断句子") + (f"；没跑的组件：{'、'.join(off)}" if (off := config.not_run(p)) else ""))


def cmd_cut(a):
    """按计划切出媒体文件，并立即回映，结果写进 timeline_map.json。"""
    run, media = Path(a.run), Path(a.media)
    plan, src, path = workplan.load(run / "workplan.json"), load_json(a.timeline), _source(a)
    if src["sha256"] != plan["source_sha256"]:
        raise HarnessError("时间表与计划不是同一片源", "SOURCE_MISMATCH")
    kind = workplan.require_channel(plan["channel"], plan["offline_only"])["media"]
    media.mkdir(parents=True, exist_ok=True)
    old = load_json(run / "timeline_map.json")["slices"] if a.changed else {}
    maps = {w["win_id"]: old[w["win_id"]] for w in plan["windows"] if old.get(w["win_id"], {}).get("file") == w["file"]}
    op = timeline.packets(path) if kind == "lossless" else None
    for w in plan["windows"]:
        if w["win_id"] in maps:
            continue
        f, s, e = media / w["file"], w["media_start_ms"], w["media_end_ms"]
        if kind == "lossless":
            timeline.cut_lossless(path, f, s, e)
            m = timeline.map_lossless(path, f, op)
        elif kind == "proxy":
            timeline.make_proxy(path, f, s, e)
            m = timeline.map_transcoded(path, f, s, src)
        elif plan.get("silent"):
            m = timeline.blank_audio(f, s, e)
        else:
            timeline.cut_audio(path, f, s, e)
            m = timeline.map_transcoded(path, f, s, src)
        size = workplan.check_file(plan, w, f)
        lead = m["origin_ms"] - w["assign_start_ms"]
        if lead > 40 or m["origin_ms"] + m["local_duration_ms"] < w["assign_end_ms"] - 200:
            raise HarnessError(f"{w['win_id']} 切出的媒体没有盖住归属区间", "MEDIA_SHORT")
        maps[w["win_id"]] = m | dict(file=w["file"])
        print(f"{w['win_id']} {size / 1048576:.2f} MiB 起点 {m['origin_ms']} 残差 {m['max_residual_ms']} ms {[x['code'] for x in m['warnings']]}")
    dump_json(run / "timeline_map.json", timeline.timeline_map(src, {w["win_id"]: maps[w["win_id"]] for w in plan["windows"]}))


def cmd_map(a):
    src = _source(a)
    _emit(timeline.map_lossless(src, a.slice) if a.expect_ms is None else
          timeline.map_transcoded(src, a.slice, a.expect_ms, load_json(a.timeline) if a.timeline else None), a.out)


def cmd_extend(a):
    """这一窗没说完：延长到后面的切点，切好新的一段。下一窗从那里接着。"""
    index = workplan.byte_index(_source(a)) if workplan.CHANNELS[workplan.load(Path(a.run) / "workplan.json")["channel"]]["media"] == "lossless" else None
    if not os.environ.get("RELEASED") and not a.media:
        raise HarnessError("请给 --media，写切片所在的目录", "BAD_ARGUMENT")
    with gates.Ledger(a.run) as g:
        old = g.wins[a.win]["assign_end_ms"] if a.win in g.wins else 0
        w = g.extend(a.win, a.why, a.to, index)
    if os.environ.get("RELEASED"):
        _await(a.win, w["file"])  # 后面的材料在派发程序手里，由它切好放出来
    else:
        a.changed = True
        with contextlib.redirect_stdout(sys.stderr):
            cmd_cut(a)
    _emit(dict(win_id=a.win, file=w["file"], added_ms=w["assign_end_ms"] - old, local_dur_ms=w["local_dur_ms"], note="开头没变，写好的内容和时间仍然有效。请重新出这一窗的调用卡，把多出来的部分看完、听完再交"))


def _stops(plan, w):
    """印在卡上的后续切点，只有时刻。"""
    rows = workplan.later(plan, w["win_id"])[:stops.SHOW]
    return dict(rows=[dict(ms=round(s["ms"] - w["media_start_ms"]), kind=s["kind"]) for s in rows],
                note="看到这一窗结尾，话或情节还没完，就用 extend 延长到其中一处，延长几次由你定；已经完整就不用。kind：cut 是没人说话的换镜头处，quiet 是没人说话处，end 是片尾") if rows else None


def _await(win, file=None):
    """派发程序逐窗放出材料，这一窗的文件可能晚到几秒；等到了再发卡。没用派发程序就不等。"""
    f, ask = os.environ.get("RELEASED"), os.environ.get("RELEASE")
    for i in range(600 if f else 0):  # 最多等 5 分钟：下一窗的声音可能正在提前听，等它听完比重听快
        if Path(f).exists() and win in (d := load_json(f))["windows"] and (not file or file in d.get("files", [file])):
            return
        if ask and i % 20 == 0:  # 没有守护进程时，由这条命令放料
            bad = subprocess.run([ask], stdin=subprocess.DEVNULL, capture_output=True, text=True)
            if bad.returncode:
                raise HarnessError(f"放料没成功：{bad.stderr.strip()[-300:]}", "NOT_RELEASED")
        time.sleep(0.5)
    if f:
        raise HarnessError(f"{win} 的材料还没有放出来；稍后再出一次卡，仍不行就停下来写明", "NOT_RELEASED")


def cmd_card(a):
    """出调用卡。只发该看的那一窗：前一窗没收下、人物册和情节没更新，就不发下一窗。"""
    draft_meta.version(a.run)
    plan = workplan.load(Path(a.run) / "workplan.json")
    w = next((w for w in plan["windows"] if w["win_id"] == a.win), None)
    if w is None:
        raise HarnessError(f"计划里没有窗口 {a.win}", "UNKNOWN_WINDOW")
    off = a.offline_only or plan["offline_only"]
    m = Path(a.run) / "timeline_map.json"
    if m.exists():
        w = workplan.bind(w, load_json(m)["slices"][a.win])
    elif workplan.CHANNELS[plan["channel"]]["media"] == "lossless":
        raise HarnessError("无损切片的真实起点要切完才知道，请先运行 cut 再出调用卡", "MAP_REQUIRED")
    with gates.Ledger(a.run) as g:
        if a.zoom and a.win != g.next_win():
            raise LedgerError("局部细看只用于正在看的这一窗；看前面的窗用 look", "WINDOW_ORDER")
        if a.full or a.short:
            g.print_all(a.full)
        known = g.issue(a.win)
    _await(a.win, w["file"])
    if not a.zoom:
        with gates.Ledger(a.run) as g:
            music, before = g.music_on(a.win), g.music_before(a.win)
            quiet = g.quiet(a.win, os.environ.get("MEDIA") and Path(os.environ["MEDIA"]) / w["file"])
    if plan["channel"] == "gemini-antigravity":
        z = dict(start_ms=a.zoom[0], end_ms=a.zoom[1], fps=4, resolution="high", layers=("frames",)) if a.zoom else {}
        card = workplan.call_card(w, offline_only=off, **z)
    else:
        card = workplan.check_request(plan["channel"], w["local_dur_ms"], w["fps"], video="video" in plan["need"], offline_only=off) | dict(
            win_id=w["win_id"], file=w["file"], local_ms=w["planned_reads"][0])
    if lang := plan.get("output_language"):
        card["output_language"] = lang
        card["writing"] = ("Write all original descriptions, character notes, uncertainties and summaries in English. "
                           "Keep dialogue and visible text verbatim. Preserve schema keys, codes and IDs."
                           if lang == "en" else "描述、人物、疑点和总结用中文。对白与画面原字照录，字段、代号和编号不变。")
    hints, shown = {}, {}
    if near := gates.other_cuts(plan, w, load_json(Path(a.run) / "cards" / f"{a.win}.json").get("rejected_cuts", ())):
        hints["other_cuts"] = dict(cuts=near, note="这些切点在两窗重叠处，由 owner 那一窗负责表态。这里看得到、也确实换了镜头，就照抄时间分镜头，不要另报一个相近的切点；看着没换镜头就不分，留给那一窗驳回")
    if a.hints and config.on(plan, "cuts"):
        h = load_json(a.hints)
        if h["source_sha256"] != plan["source_sha256"]:
            raise HarnessError("弱提示与计划不是同一片源", "SOURCE_MISMATCH")
        loc = [(round(x["ms"] - w["media_start_ms"]), x) for x in h["hints"]]
        hints |= dict(hints=[dict(local_ms=t, kind=x["kind"], detectors=x["detectors"]) for t, x in loc if 0 <= t < w["local_dur_ms"]],
                     hints_note="仅供参考，不必逐条表态。histogram 多为遮挡或摇镜；leap 是画面忽然和前后不像：暗处漏掉的切镜常在这里，亮处多半是闪光或动作快。看拼图时顺手对一下，确实换了镜头才分")
        shown = picture.hints(h, w["media_start_ms"], w["local_dur_ms"])
    if a.zoom:
        return _emit(card)
    if plan.get("silent"):
        hints["silent"] = "这部片子没有声音：不用听音，也不用比对声音。speech 和 sound 轨留空，画面里的字幕、字幕卡写进 visual；看到有人在说话，照样在 visual 里写"
    elif quiet:
        hints["quiet"] = "这一窗全程无声（样本全是零），程序核对过，不用听音，reads 里不用写声音，交卷直接认。speech 和 sound 轨没有就留空。和邻窗重叠的那一小截可能有一点声音，归邻窗记"
    if plan.get("direct"):
        hints["direct"] = "图和声音由这个对话自己收。每送一次就数一数，用 received 回报真的看到、听到的；有一张图没回报就交不了卷"
    if off := config.not_run(plan):
        hints["not_run"] = off
    # 看片对话只读本窗时间，原片时间留在备料目录和成稿中。
    hints["clock"] = dict(local_ms=[0, w["local_dur_ms"]],
                          note="按切片起点为 0 的局部毫秒交卷，使用拼图角标或 local_ms。相邻窗口可能看见同一小段。不要填原片时间。")
    hints |= dict(known=known)
    if ways := _stops(plan, w):
        hints["stops"] = ways
    hints |= shown
    if music:
        hints["music_on"] = dict(local_ms=music, note="工具拆出的伴奏轨在这些时段没有静下来，可能有音乐，也可能只是环境声或拆分残留。音乐压低、被人声盖住不等于停了。只是提示，要不要单独重听由你定")
    if before:
        hints["music_before"] = dict(rows=before, note="上一窗末尾还在响的音乐，kind 是上一窗记的：song 歌，music 配乐。这一窗开头听着还是它，就沿用同一个 kind；同一首歌里没人唱的一截，也还算这首歌。真的换了曲子，或听着上一窗记错了，照你听到的写，并在 uncertain_note 或 ext 里说一句")
    if any(map(cut_review.is_cut, w["anchors"])):
        hints["cut_review"] = cut_review.BRIEF
    _emit(card | dict(anchors=w["anchors"], fields=schema.brief(schema.TRACKS)) | hints)


def _seen_sheet(run, wid) -> dict:
    """刚收下的这一窗登记了哪些脸，照登记的位置裁出来拼一张：框偏了当场看得见。画不成不影响交卷。"""
    src, tl, media = (os.environ.get(k) for k in ("SRC", "TL", "MEDIA"))
    if not (src and tl and media):
        return {}
    try:
        with gates.Ledger(run) as g:
            b, last = spots.Book(g), not g.pending()
        rows = [x for x in b.rows if x["win"] == wid and not x["ep"] and x["at"]][:gallery.PAGE]
        if not rows:
            return {}
        t, file = load_json(tl), Path(media) / "seen" / f"seen_{wid}.png"
        got = proof_sheet.draw(src, t, [dict(ms=x["ms"], zoom=x["at"], tag=f"S{k}", name=b.labels[x["who"]]) for k, x in enumerate(rows, 1)], file, 200, min(len(rows), 6))
        add_rows(file.parent / tidy.INDEX, [dict(sheet=file.name, source_id=t["source_id"], spot=x["spot"], source_ms=x["ms"], at=x["at"]) for x in rows])  # 留下取图记录，封存后才清得掉
        return dict(faces=dict(file=str(file), cells={f"S{k}": x["spot"] for k, x in enumerate(rows, 1)}, note="这一窗登记的脸，照你写的位置裁的。看一眼有没有裁偏；主要人物偏了，" + ("后面还有片子要接着看的，收尾写人物小传时在 faces 里写 编号@X,Y,S 重新框" if last else "在下一窗用 facecheck --new 编号@X,Y,S 重新框")))
    except (HarnessError, OSError, KeyError, ValueError, subprocess.SubprocessError) as e:
        return dict(faces=dict(note=f"登记的脸没裁成图，不影响交卷：{str(e)[:120]}"))


def _behind(run, wid, sub) -> dict:
    """新疑问里的人前面有几段没记到，就把位置和回看命令递过去。查不成不影响交卷。"""
    try:
        rows = lookup.behind(run, wid, [x | dict(who=who) for x in (sub.get("story") or {}).get("open") or () if x.get("kind") == "question" and (who := fill.asked(x))])
    except (HarnessError, OSError, KeyError, TypeError, ValueError, AttributeError) as e:
        return dict(look_back=dict(note=f"没查到旧段落，不影响交卷：{type(e).__name__} {str(e)[:100]}"))
    return dict(look_back=dict(rows=rows, note="这几条新疑问里的人，中间有几段没记到，可能是当时漏记了。疑问是和前面对不上的，先回看：从上次记到他的地方看起，再看没记到的几段。没回看过，只写“还没弄清”，不写“片中没交代”。和前面无关的不用管")) if rows else {}


def cmd_submit(a):
    sub, m = load_json(a.file), Path(a.run) / "timeline_map.json"
    maps = load_json(m)["slices"] if m.exists() else {}
    with gates.Ledger(a.run) as g:
        r = g.submit(sub, maps.get(sub.get("win_id")))
        nxt = g.next_win()
    back = _behind(a.run, r["win_id"], sub) if r["status"] == "done" else {}
    _emit({k: r[k] for k in ("win_id", "status", "attempt", "clock", "evidence_level", "issues", "gaps")} | (dict(filled=r["filled"]) if r.get("filled") else {}) | dict(next=nxt, moves=r.get("understanding", {}).get("moves", [])) | back | (_seen_sheet(a.run, r["win_id"]) if r["status"] == "done" else {}))
    return 0 if r["status"] == "done" else 2


def cmd_received(a):
    """回报收到了哪些图、听到声音没有，并说清这一窗还缺什么。都齐了就给出答卷 reads 的写法。"""
    with gates.Ledger(a.run) as g:
        if a.win not in g.wins:
            raise LedgerError(f"计划里没有窗口 {a.win}", "UNKNOWN_WINDOW")
        now = received.confirm(a.run, a.win, a.send, a.got, a.heard)
        dur, need, pcm = g.wins[a.win]["local_dur_ms"], g.plan["need"], g.plan.get("pcm")
        quiet = load_json(Path(a.run) / "cards" / f"{a.win}.json").get("quiet")
    s = received.state(received.rows(a.run, a.win), dur)
    listen = "audio" in need and not quiet
    todo = [why for _, why in received.check(s, gates._gaps(s["sound"], dur, gates.READ_TOL_MS), listen)]
    out = dict(win_id=a.win, this_time=dict(seen=[x["name"] for x in now["sheets"]], missing=now["missing"], heard=now["heard"]), complete=not todo, todo=todo)
    if not todo:
        out["reads"] = [dict(start_ms=0, end_ms=dur, status="completed", purpose="main", modalities=["frames"] + ["audio"] * listen, frame_count=s["frames"],
                             **(dict(audio=dict(start_ms=0, bytes=round(dur * pcm["rate"] * pcm["channels"] * pcm["width"] / 1000))) if listen else {}))]
        out["then"] = "图和声音都回报齐了。答卷的 reads 照抄这一条就够；嘴形图、放大图程序已经记下，不用另写，也不用数格数"
    _emit(out)


def cmd_late(a):
    """补听以后，补交当时没听到声音的那一窗。"""
    sub, m = load_json(a.file), Path(a.run) / "timeline_map.json"
    with gates.Ledger(a.run) as g:
        r, now = g.late(sub, a.impact, load_json(m)["slices"].get(sub.get("win_id")) if m.exists() else None), g.next_win()
        again = now and (Path(a.run) / "cards" / f"{now}.json").exists()
    if r["status"] == "done":
        r["then"] = (f"{now} 的卡已经出过，请重新出一次再交；" if again else "") + "人物、情节要跟着改的，写进眼下这一窗；前面的记录当时就写错了的，回看后写 fixes"
    _emit(r)
    return 0 if r["status"] == "done" else 2


def cmd_cast(a):
    """收齐各窗后比对声音，把同一个人归成一个编号。"""
    if a.skip is None and not (a.source and a.timeline):
        raise HarnessError("请给 --source 与 --timeline，或用 --skip 写明不比的理由", "BAD_ARGUMENT")
    with gates.Ledger(a.run) as g:
        if a.skip is not None and config.on(g.plan, "voice_match") and not g.plan.get("silent") and cast.voice_ready():
            print("提醒：这台电脑装了比嗓音的工具，默认的 Python 里找不到不算没装。不是另有原因，就去掉 --skip、加上 --source 和 --timeline 重跑")
        r = g.compare(None if a.skip is not None else _source(a), load_json(a.timeline) if a.timeline else None, a.python, a.skip)
    _cast_report(r)


def _cast_report(r):
    print(f"登记 {len(r['alias'])} 人次，归成 {len(r['people'])} 人；存疑 {len(r['doubts'])} 对，没有依据可核对的 {len(r['unverified'])} 人")
    if r["voice_ceiling"] is not None and not r["voice_can_merge"]:
        print("  这部片子里不同的人声音也很像，声音只作提示，不会单独并人")
    for p in r["people"]:
        if len(p["ext"]["members"]) > 1:
            print(f"  {r['labels'][p['id']]}：{' = '.join(p['ext']['members'])}（依据 {'、'.join(p['ext']['linked_by'])}，把握 {p['confidence']}）")
    ages = {}
    for p in r["people"]:
        if p.get("age_group"):
            ages.setdefault(p["age_group"], []).append(r["labels"][p["id"]])
    if ages:
        print("  年龄段：" + "；".join(f"{k} {len(v)} 人" for k, v in ages.items()) + "。不同年龄段不互相归并；若只是叫法不同，用 decide --same 并")
    for x in r["other_ages"]:
        print(f"  {x['a']} 与 {x['b']} 是同一人的不同年龄段：{x['why']}")
    for d in r["doubts"]:
        print(f"  存疑 {d['a']} ? {d['b']}：支持 {d['support']}，反对 {d['against']}，声音 {d['score']}")


def _show_reassigned(changes):
    if changes:
        print("请回查下列事件及对应窗口的概述、要紧事和人物旧称。历史原文仍保留。")
        labels = dict(speaker_id="说话人", candidates="候选顺序或成员", participants="参与者", on_screen="画面人物", names="引用称呼")
        for row in changes:
            if row.get("roles"):
                print(row["event"], "，".join(f"{labels[k]} {a} → {b}" for k, (a, b) in row["roles"].items()))
        other = [row for row in changes if not row.get("roles")]
        if other:
            print("以下记录的称呼相同，人物编号有变化，仍需核对是否同一个人。")
            for row in other:
                print(row["event"], row["was"], "→", row["now"])


def _window(*arg):
    """跑看片小脚本 window.py。没有那份脚本、没设好环境的（别家、单独跑底座），返回 None。"""
    f = Path(os.environ["KIT"]) / "window.py" if os.environ.get("KIT") else None
    if not f or not f.is_file() or not os.environ.get("RUN") or not os.environ.get("OBS"):
        return None
    return subprocess.run([sys.executable, str(f), *arg], capture_output=True, text=True)


def _reread_first() -> bool:
    """对话压缩过、还没重读规则，什么命令都先停下：只拦交卷的话，会先凭摘要做上一阵。window.py 自己查过才调底座，不再问。查法在看片小脚本里，没有那份脚本的（别家、单独跑底座）照常放行。"""
    r = None if os.environ.get("GATE_DONE") else _window("gate")
    if r is None or r.returncode in (0, 2):  # 2 是旧版小脚本不认识 gate
        return False
    print(r.stdout, end="")
    if r.returncode not in (4, 5):  # 4 是该重读，5 是查不了、已经写明原因；其余是小脚本自己出错，没查成不当成查过
        print(f"## 停下，没查成该不该重读规则（Error：刚才那条命令没有执行）\n{(r.stderr or r.stdout)[-600:]}\n照上面的报错修好，再跑刚才的命令")
    return True


def cmd_decide(a):
    with gates.Ledger(a.run) as g:
        if g.legacy:
            raise LedgerError("旧规则的底稿只能查看", "LEGACY_PLAN")
        affected = g.decide(a.ids, "same" if a.same else "different", a.reason, a.by, a.same_face)
    _show_reassigned(affected)
    _cast_report(load_json(Path(a.run) / "cast.json"))


def cmd_name(a):
    with gates.Ledger(a.run) as g:
        if g.legacy:
            raise LedgerError("旧规则的底稿只能查看", "LEGACY_PLAN")
        affected = g.rule_name(a.who, a.wrong or a.name, "not_name" if a.wrong else "name", a.reason, a.by)
    _show_reassigned(affected)
    _cast_report(load_json(Path(a.run) / "cast.json"))


def _recorded(rows, book, org) -> list[dict]:
    """当时记下的内容，时间换成那一窗的局部毫秒，编号换成称呼。"""
    keep = ("speaker_id", "text", "participants", "on_screen", *understanding.TEXTS)
    say = lambda v: [book["labels"].get(i, i) for i in v] if isinstance(v, list) else book["labels"].get(v, v)
    return [dict(id=ev["id"], track=ev["track"], local_ms=[round(ev["start_ms"] - org), round(ev["end_ms"] - org)], **{k: say(ev[k]) for k in keep if ev.get(k)}) for ev in sorted(rows, key=lambda ev: ev["start_ms"])]


def _reach(*lists) -> tuple:
    """去掉片子现在读不到的脸。返回各份剩下的，和读不到的是哪几部。"""
    gone = set()
    for ep in sorted({x.get("ep") for xs in lists for x in xs} - {None}):
        try:
            series.film(ep)
        except HarnessError:
            gone.add(ep)
    return *([x for x in xs if x.get("ep") not in gone] for xs in lists), sorted(gone)


def cmd_look(a):
    """回看已经看过的一小段：出拼图、带声音的短片段、单独的音频，并印出当时记下的内容。"""
    src, tl, out = _source(a), load_json(a.timeline), Path(a.out)
    far, gone = series.prev(a.ep) if a.ep else None, None
    if far:
        try:
            far |= series.film(a.ep)
        except HarnessError as err:
            if err.code != "FILM_AWAY":
                raise
            gone = err.detail
    s, e = a.range
    n = contact_sheet.spread(s, e, 1000 / a.fps)
    with gates.Ledger(a.run) as g:
        if tl["sha256"] != g.plan["source_sha256"]:
            raise LedgerError("时间表与计划不是同一片源", "SOURCE_MISMATCH")
        row, book = g.look(a.win, s, e, a.why, save=False, ep=a.ep), load_json(Path(a.run) / "cast.json")
        gap = received.lost(g, a.win)  # 上次同样这一段的图丢了：沿用原编号补画，不另算一次回看
        again = next((r for r in g.looks().values() if (r["win_id"], r["local_ms"], r["during"]) == (row["win_id"], row["local_ms"], row["during"]) and any(n == r["id"] or n.startswith(r["id"] + "_") for n in gap)), None)
        row = again or row
        x, y = row["span_ms"]
        org = x - s
        if gone:  # 看不到画面，就只印当时的记录；没真的回看，不记进回看清单
            before, book = series.recorded(a.ep, x, y)
            return _emit(dict(win_id=a.win, local_ms=[s, e], missing=gone, recorded=_recorded(before, book, org)))
        src, tl = (far["src"], far["tl"]) if far else (src, tl)
        out.mkdir(parents=True, exist_ok=True)
        m = (far["run"] if far else Path(a.run)) / "timeline_map.json"
        sheet = contact_sheet.make_sheet(src, tl, [org + t for t in n], out, row["id"], load_json(m)["slices"][a.win] if m.exists() else None, label="local" if m.exists() else "source",
                                         cols=a.cols, width=a.width, win_id=a.win)
        clip, wav = out / f"{row['id']}.mp4", None
        timeline.make_proxy(src, clip, x, y) if tl.get("video") else None
        if timeline.has_sound(tl):
            wav = out / f"{row['id']}.wav"
            timeline.cut_audio(src, wav, x, y)
        if not again:
            g.look(a.win, s, e, a.why, ep=a.ep)
        if far:
            before, book = series.recorded(a.ep, x, y)
        else:
            before = [ev for ev in g._rows().values() if ev["start_ms"] < y and ev["end_ms"] > x]
        used = sum(r["during"] == row["during"] for r in g.looks().values() if r["win_id"] != r["during"])
        send = received.due(g, a.win, [(out / f["file"], f["sha256"], f["cells"]) for f in sheet["sheets"]])
    note = f"本窗已回看 {used} 次"
    _emit(dict(id=row["id"], win_id=a.win, local_ms=[s, e], files=dict(sheet=[str(out / f["file"]) for f in sheet["sheets"]], clip=str(clip), audio=wav and str(wav)),
               clock=f"拼图角标是 {a.win} 的局部时间；短片段和音频从 0 开始，加 {s} 才是 {a.win} 的局部毫秒",
               recorded=_recorded(before, book, org),
               use=note, then="看完在答卷的 story.looks 写 id、found、changed；" + ("前面的片子已封存，理解变了写进 story.changed" if far else "前面的记录当时就写错了，写进 fixes；后来才知道的不改前面") if row["during"] not in (a.win, "after") else "看的是当前窗的细节，不用另外交代") | send)


def cmd_carry(a):
    """看完一部后，导出要带去下一部的人物、典型脸和情节。"""
    with gates.Ledger(a.run) as g:
        lives = load_json(a.lives) if a.lives and Path(a.lives).exists() else None
        r = series.export(g, a.ep, Path(a.summary).read_text(encoding="utf-8") if a.summary and Path(a.summary).exists() else "", lives)
    dump_json(a.out, r)
    n = sum(bool(p.get("life")) for p in r["people"])
    print(f"带走 {len(r['people'])} 人（{n} 人有小传" + ("" if n else "；一份都没有，下一部的任务卡会全部印详细") + f"）、{len(r['story']['new'])} 条要紧事、{len(r['story']['open'])} 条没解开的，前情 {len(r['previously'])} 部 → {a.out}")


def cmd_recall(a):
    """在人物档案、这部片子已看的窗和前面的片子里按字词查找，只印出处和原文。"""
    if a.keys:
        c = series.load(a.run) or {}
        rows = [x["fact"] for x in c.get("story", {}).get("new", ()) if not a.ep or a.ep in x["fact"]]
        if not a.word:
            return _emit(dict(keys=rows))
        ks = [lookup.key(w) for w in a.word]
        if not any(k in understanding.bare(x) for k in ks for x in rows):  # 一对引号里写了几个词，整句没有就拆开
            ks = [lookup.key(w) for x in a.word for w in x.split()]
        return _emit(dict(keys=[x for x in rows if any(k in understanding.bare(x) for k in ks)], records=lookup.recall(a.run, a.word, a.ep)))  # 要紧事只是摘要，没写到的照样在底稿里
    if not a.word:
        raise HarnessError("写要查的词", "BAD_ARGUMENT")
    _emit(lookup.recall(a.run, a.word, a.ep))


def cmd_who(a):
    """打开一个人的档案：小传、旧称呼、关系、备注、典型脸，和再往下怎么查。"""
    _emit(lookup.who(a.run, a.name, a.ep))


def cmd_lives(a):
    """小传，看片途中和收尾都能写：不给 --file 就列出现状，供决定谁要写、谁可以放下；给了就核对或写入。"""
    with gates.Ledger(a.run) as g:
        if g.legacy:
            raise LedgerError("旧规则的底稿只能查看", "LEGACY_PLAN")
        if a.file:
            return print(g.lives(load_json(a.file)))
        b, f = spots.Book(g), lookup.Files(a.run)
    rows = []
    for p in f.book["people"]:
        r, n = f.row(p), sum(x["who"] == p["id"] for x in b.rows)
        wins = sum(not m.startswith(series.WIN) for m in p["ext"]["members"])
        rows.append((wins, n, f"{r['name']}（{'、'.join([*r['eps'], *(['这部'] if wins else [])])}）" + "，".join(f"{k} {v}" for k, v in dict(这部登记=wins, 露脸=n, 典型脸=len(r['faces']), 备注=len(r['notes'])).items() if v) + (f"；小传：{r['life']}" if r["life"] else "")))
    _emit(dict(people=[x for *_, x in sorted(rows, key=lambda x: (-x[0], -x[1]))], then="决定不了的人用 who 打开档案再看；挑新样子用 facespots 和 castsheet"))


def cmd_asr(a):
    """转写并校正台词时间，写成 clues 能直接用的 whisper.json。"""
    turns = load_json(a.turns)["turns"] if a.turns else []
    raw = speech_times.load_json_loose(a.raw) if a.raw else speech_times.transcribe(_source(a), a.lang)
    r = speech_times.correct(raw, turns)
    dump_json(a.out, r)
    g = r.get("language") or {}
    print(f"{len(r['transcription'])} 句，其中连着重复的 {r['repeated']} 句 → {a.out}" + (f"；语言 {g['main']}（{g['by']}）" + "".join(f"，{o['ms'][0] // 1000}–{o['ms'][1] // 1000} 秒按 {o['lang']}" for o in g.get("other", ())) if g else ""))


def cmd_clues(a):
    """把提前跑好的转写、分人、配乐提示裁到正在看的这一窗，后面的不给。"""
    with gates.Ledger(a.run) as g:
        if a.win != g.next_win() or not (Path(a.run) / "cards" / f"{a.win}.json").exists():
            raise LedgerError(f"工具线索只给正在看的窗（{g.next_win()}），且要先出调用卡", "WINDOW_ORDER")
        m = Path(a.run) / "timeline_map.json"
        w = workplan.bind(g.wins[a.win], load_json(m)["slices"][a.win] if m.exists() else None)
    org, dur, d = w["media_start_ms"], w["local_dur_ms"], Path(a.tools)
    clip = lambda s, e: [round(max(0, s - org)), round(min(dur, max(e, s + 1) - org))]  # 转写偶有起止相同的句子，给 1 毫秒
    hit = lambda s, e: max(e, s + 1) > org and s < org + dur - 1
    lack = {k: f"这次没有 {n}，没查过，不等于没有" for k, n in config.CLUES.items() if not (d / n).exists()}
    off = lack | {k: v for k, v in config.not_run(g.plan).items() if k in config.CLUES}
    read = lambda k, x: load_json(d / config.CLUES[k])[x] if k not in off else []
    asr = []
    for i, row in enumerate(read("asr", "transcription"), 1):
        s, e = row["offsets"]["from"], row["offsets"]["to"]
        if not hit(s, e):
            continue
        shown = speech_times.through(row, org + dur)
        clue = dict(id=f"t{i:03d}", ms=clip(s, e), text=shown["text"].strip())
        if shown.get("clipped"):
            clue["clipped"] = True
        elif hint := ear_check.hint(row):
            clue["odd"] = hint
        asr.append(clue)
    got = dict(asr=asr,
               voices=[dict(ms=clip(t["start_ms"], t["end_ms"]), label=t["speaker"]) for t in read("voices", "turns") if hit(t["start_ms"], t["end_ms"])],
               music=[dict(id=x["anchor_id"], ms=round(x["ms"] - org), direction=x["direction"]) for x in read("music", "anchors") if 0 <= x["ms"] - org < dur])
    _emit(dict(win_id=a.win, note="本机工具的初稿，会有错，仅供参考。时间都是本窗局部毫秒；与你听到、看到的不一致时，以原声和画面为准。",
               **{k: v for k, v in got.items() if k not in off}, **(dict(not_run=off) if off else {})))


def cmd_earcheck(a):
    """拿听音结果和转写比时间；只提醒，不改也不退回。"""
    with gates.Ledger(a.run) as g:
        if not config.on(g.plan, "ear_check"):
            raise HarnessError(config.not_run(g.plan)["ear_check"], "COMPONENT_OFF")
        w = g.wins.get(a.win)
        if w is None or not (Path(a.run) / "cards" / f"{a.win}.json").exists():
            raise LedgerError(f"先出 {a.win} 的调用卡", "CARD_MISSING")
        m = Path(a.run) / "timeline_map.json"
        w = workplan.bind(w, load_json(m)["slices"][a.win] if m.exists() else None)
    f = Path(a.tools) / config.CLUES["asr"]
    if not f.exists():
        raise HarnessError("没有转写，没法对照，不等于时间都对", "ASR_MISSING")
    r = ear_check.check(load_json(a.ear)["speech"], load_json(f)["transcription"], w["media_start_ms"], w["local_dur_ms"])
    _emit(dict(win_id=a.win, **r, note="时间都是本窗局部毫秒。这几句的听音时间和转写差得多，而且都偏向同一边，多半有一边整段错位，也可能是转写错。请重听这一小段，或用 lips 看嘴形，再定时间；怎么定由你判断" if r["off"]
               else f"{r['lines']} 句里有 {r['compared']} 句能对上转写来比，没有发现连着几句偏得多",
               **(dict(extra_note="extra 里的词，听音写了，转写里没有：可能是转写漏了，也可能是听音多写了。拿不准就截短这一小段重听") if "extra" in r else {}),
               **(dict(made_up_note="made_up 里的几句多半是转写凭空编的：听音在那附近没听到人说话，时间也不像真有人在说（整句一闪而过，或几个词拖很久）。没有删，也可能是拖长音的歌词或听音漏了；画面里有人在开口、有字幕，就别当成编的") if "made_up" in r else {})))


def cmd_voices(a):
    """按音色分人：看片时只对一小段临时跑；给 --out 就跑整段，用于开看前备料。"""
    if a.out:
        with tempfile.TemporaryDirectory(prefix="voices-") as d:
            wav = Path(d) / "a.wav"
            ffmpeg("-loglevel", "error", "-i", _source(a), "-map", "0:a:0", "-vn", "-af", timeline.FILL, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav)
            r = voices.split(wav)
        dump_json(a.out, r)
        return print(f"{r['turn_count']} 段，{len(r['speakers'])} 种声音 → {a.out}")
    if not (a.run and a.timeline and a.win and a.range):
        raise HarnessError("对一小段分人要写 --run、--timeline、--win 和 --range 起 止", "BAD_ARGUMENT")
    tl, (s, e) = load_json(a.timeline), a.range
    for i in range(20):  # 几条命令同时来时，等前一条放开运行目录
        try:
            with gates.Ledger(a.run) as g:
                if not config.on(g.plan, "voices_clip"):
                    raise HarnessError(config.not_run(g.plan)["voices_clip"], "COMPONENT_OFF")
                if tl["sha256"] != g.plan["source_sha256"]:
                    raise LedgerError("时间表与计划不是同一片源", "SOURCE_MISMATCH")
                x, y = g.look(a.win, s, e, "分清是谁的声音", save=False)["span_ms"]  # 只借它查有没有越过正在看的地方，不算回看
            break
        except LedgerError as bad:
            if bad.code != "LEDGER_LOCKED" or i == 19:
                raise
            time.sleep(0.5)
    if not timeline.has_sound(tl):
        raise HarnessError("片源没有声音", "NO_AUDIO")
    with tempfile.TemporaryDirectory(prefix="voices-") as d:
        timeline.cut_audio(_source(a), Path(d) / "a.wav", x, y)
        r = voices.split(Path(d) / "a.wav")
    _emit(dict(win_id=a.win, local_ms=[s, e], voices=[dict(ms=[s + t["start_ms"], min(e, s + t["end_ms"])], label=t["speaker"]) for t in r["turns"]],
               note="时间是本窗局部毫秒。标签只在这一段里有用，和别的段、别的窗的标签对不上，也不是人物编号。工具会错，以原声和画面为准"))


def _big(*rows) -> dict:
    """有图会被缩小时提醒一句。"""
    t = next((x for r in rows if (x := contact_sheet.shrunk(r["size"]))), None)
    return dict(note=t.split("。")[0] + "。看不清就少放几格，或单独放大") if t else {}


def cmd_castsheet(a):
    """把典型脸拼成一张图，对照认人。不点名就每人印几张；点了名或挑了露脸位置，就只印这些，可以跨片子。存疑和停用的不印。"""
    if not (a.who or a.spot):
        a.per, a.per_page = a.per or 3, a.per_page or 10**9
    with gates.Ledger(a.run) as g:
        b = spots.Book(g)
    if a.who or a.spot:
        cells = [c for n in dict.fromkeys(map(b.find, a.who)) for c in (lambda x: x[-a.per:] if a.per else x)(b.stored(n))]
        cells = spots.distinct(cells + [b.cell(x) for x in a.spot])
    else:
        cells = []
        for n, fs in sorted(b.faces.items(), key=lambda x: (-max(int(f["win_id"][1:]) for f in x[1]), x[0].split("-")[0], int(x[0].rsplit("-p", 1)[1])))[:a.max_people]:
            ok = b.stored(n)
            cells += ok if len(ok) <= a.per else [ok[0], *ok[-(a.per - 1):]] if a.per > 1 else ok[-1:]
    if not cells:
        raise HarnessError("点名的人没有可用的典型脸；用 facespots 看他有哪些露脸位置，再用 --spot 挑" if a.who else "还没有人登记过可看的画面", "NO_TIMES")
    cells, gone = _reach(cells)
    if not cells:
        raise series.lost(gone)
    _number(cells)
    src, tl, size, files, drawn = _source(a), load_json(a.timeline), a.per_page or SHEET, [], []
    for k in range(0, len(cells), size):
        file = Path(a.out) / (f"{a.name}.png" if len(cells) <= size else f"{a.name}_{k // size + 1}.png")
        drawn.append(proof_sheet.draw(src, tl, cells[k:k + size], file, a.width, a.cols))
        files.append(str(file))
    with gates.Ledger(a.run) as g:
        send = received.due(g, None, [(f, r["sha256"], len(cells[k * size:(k + 1) * size])) for k, (f, r) in enumerate(zip(files, drawn))])
    _emit((dict(file=files[0]) if len(files) == 1 else dict(files=files)) | dict(cells=[dict(tag=c["tag"], name=c["name"], **{k: v for k, v in c["info"].items() if k != "face"}) for c in cells]) | (dict(missing=f"图上少了几张脸：{series.away(gone)}") if gone else {}) | _big(*drawn) | send)


SHEET = 48  # 点名看脸时一张图默认最多几格，多了分页；要多要少用 --per-page


def _number(cells):
    """挑来的露脸位置在图上印 S1、S2…，和典型脸的 F 编号分开。"""
    for k, c in enumerate((c for c in cells if "tag" not in c), 1):
        c["tag"] = f"S{k}"


def cmd_facespots(a):
    """列出记录过的每一处露脸，供挑来比对。不写 --who 只印每人有几处。"""
    with gates.Ledger(a.run) as g:
        b = spots.Book(g)
    note = dict(missing=f"{b.missing} 的材料不在，没列进来") if b.missing else {}
    if not a.who:
        count = {}
        for x in b.rows:
            count.setdefault(x["who"], []).append(x["ep"] or "这部")
        return _emit(dict(people=[f"{b.labels.get(n, n)}（{n}）：{len(v)} 处，" + "、".join(f"{e} {v.count(e)}" for e in dict.fromkeys(v)) for n, v in sorted(count.items(), key=lambda x: -len(x[1]))]) | note)
    _emit(dict(people=[dict(name=b.labels.get(n, n), id=n, spots=[spots.line(x) for x in b.of(n) if not a.ep or x["ep"] in a.ep]) for n in dict.fromkeys(map(b.find, a.who))],
               then="挑好的编号用 --spot 交给 castsheet（随便看）或 facecheck（和新脸比）；时间是那一窗的局部毫秒") | note)


def _sheet_job(a, after=False):
    """存脸比对和看嘴形共用：核对片源，取正在看的这一窗。after：全部看完以后，前面的窗也能取。"""
    src, tl = _source(a), load_json(a.timeline)
    with gates.Ledger(a.run) as g:
        if tl["sha256"] != g.plan["source_sha256"]:
            raise LedgerError("时间表与计划不是同一片源", "SOURCE_MISMATCH")
        w, made = g.current(a.win, after), g.sheets()
    return src, tl, w, made


def _slot(out, kind, n) -> int:
    """占一个还没人用的图号：几条取图命令同时跑，也不会互相盖掉。"""
    Path(out).mkdir(parents=True, exist_ok=True)
    while True:
        try:
            (Path(out) / f"{kind}{n}.png").open("x").close()
            return n
        except FileExistsError:
            n += 1


def _how(g, cells, width, cols) -> dict:
    """看片的对话自己收图时，登记过的图没看到就交不了卷。留下每一格怎么取的，图丢了能按原编号画回来。"""
    return dict(how=dict(cells=[c and {k: c[k] for k in ("ms", "zoom", "ep", "tag", "name", "box") if k in c} for c in cells], width=width, cols=cols)) if g.plan.get("direct") else {}


def cmd_redraw(a):
    """这一窗送过的嘴形图、比脸图丢了、坏了，按原来的记录画回原处，编号不变。画回来仍要送看、回报。"""
    src, tl, w, made = _sheet_job(a, True)
    owe = received.state(received.rows(a.run, a.win), w["local_dur_ms"])["owe"]
    f = next((Path(x["file"]) for x in owe if x["name"] == f"{a.sheet}.png"), None)
    old = made.get(a.sheet)
    if old and old["during"] not in (a.win, "after"):  # 全部看完以后画的，登记在 after 名下；是不是这一窗的，看下面欠没欠
        raise HarnessError(f"{a.sheet} 是看 {old['during']} 时画的，不是 {a.win} 的，不能补进这一窗", "SHEET_WINDOW")
    if f is None or not old or not old.get("how"):
        raise HarnessError(f"{a.sheet} 不是这一窗送过、还没确认看到的嘴形图或比脸图，不用这样补。还缺哪几张，看 received 或退回的说明", "BAD_ARGUMENT")
    h = old["how"]
    f.parent.mkdir(parents=True, exist_ok=True)
    row = proof_sheet.draw(src, tl, [c and dict(c) for c in h["cells"]], f, h["width"], h["cols"])
    with gates.Ledger(a.run) as g:
        g.log_sheet(old | row)
    _emit(dict(sheet=a.sheet, file=str(f), then="画回来了，编号和取的画面都没变。单独送这一张，看到了用 received 回报" + ("。这是原图快照，身份以人物册为准" if old["kind"] == "faces" else "")))


def cmd_facecheck(a):
    """存新脸之前，或重新核对一个人时，把有关的脸拼在一张图上。"""
    src, tl, w, made = _sheet_job(a)
    card = load_json(Path(a.run) / "cards" / f"{a.win}.json")
    with gates.Ledger(a.run) as g:
        book, got, b = load_json(Path(a.run) / "cast.json"), g.gallery(), spots.Book(g)
        people = {f"{x}-{p['id']}": p for x, r in g._data()[0].items() for p in r["people"]}
    tag = book["alias"][understanding.require_name(book, a.who)]
    mine = [f for f in gallery.of(got, book["alias"]).get(tag, ()) if f["status"] in ("active", "doubt") or f["id"] in a.include]
    cells, new = [], None
    if a.new and "-p" in a.new:  # 挑前面登记过的一处
        spot, _, at = a.new.partition("@")
        x = b.by[spot] if b.cell(spot) else None
        if x["who"] != tag:
            raise HarnessError(f"{spot} 登记的是 {b.labels[x['who']]}，不是 {book['labels'][tag]}", "BAD_ARGUMENT")
        if at and not lips.box(at) or not (at or x["at"]):
            raise HarnessError("要重新框脸，或那处没记脸的位置，写成 编号@X,Y,S，例如 w0012-p3.2@0.42,0.3,0.25", "BAD_CELL")
        if x["face"] and not at:
            raise HarnessError(f"{spot} 已存为 {x['face']['id']}；换一处，或在编号后面加 @X,Y,S 重新框脸", "BAD_ARGUMENT")
        new = dict(spot=spot, node=tag if x["ep"] else spot.rsplit(".", 1)[0], win_id=series.WIN if x["ep"] else x["win"], ep=x["ep"], ms=round(x["ms"]), pos=x["pos"], look=x["look"],
                   at=lips.box(at) if at else x["at"])
        cells.append(dict(ms=new["ms"], zoom=new["at"], ep=new["ep"], tag="NEW", name="新脸"))
    elif a.new:
        t = lips.CELL.fullmatch(f"0-{a.new}")
        if not t or not t[3] or not 0 <= int(t[2]) < w["local_dur_ms"]:
            raise HarnessError("--new 写成 局部毫秒@X,Y,S，例如 5200@0.42,0.3,0.25；或写前面某处露脸的编号，例如 w0012-p3.2", "BAD_CELL")
        new = dict(local_ms=int(t[2]), ms=round(w["media_start_ms"] + int(t[2])), at=[float(t[k]) for k in (3, 4, 5)])
        cells.append(dict(ms=new["ms"], zoom=new["at"], tag="NEW", name="新脸"))
    for n in a.also:
        if people.get(n, {}).get("seen"):  # 卡上 recheck 的编号：看他那一窗登记的脸
            cells += [dict(ms=s["ms"], zoom=gallery.zoom(s), tag=n, name=b.labels.get(b.nodes.get(n), n), info=dict(who=n)) for s in people[n]["seen"]]
        elif more := b.stored(b.find(n)):
            cells += more
        else:
            raise HarnessError(f"{n} 没有可用的典型脸；用 facespots 看他有哪些露脸位置，再用 --spot 挑", "NO_TIMES")
    cells += [b.cell(x) for x in a.spot]
    old = [dict(name=b.labels[tag], ms=f["ms"], zoom=gallery.zoom(f), ep=f.get("ep")) for f in mine]
    cells = spots.distinct(old + cells)[len(spots.distinct(old)):]  # 和他自己的旧脸重复的不再印
    if new and new.get("ep"):
        series.film(new["ep"])  # 新脸自己就读不到，直接说明
    mine, cells, gone = _reach(mine, cells)  # 读不到的旧脸不上图，也不用下结论，状态照旧
    _number(cells)
    if gone and not mine and len(cells) < 2 and not new:
        raise series.lost(gone)
    if not (new or a.also or a.spot) or len(mine) + len(cells) < 2 and not gone:
        raise HarnessError("至少要有 2 张脸才能比：给 --new、--also 或 --spot，并确认这个人存过脸", "BAD_ARGUMENT")
    room = max(gallery.PAGE - len(cells), 4)  # 一起比的人多时图放大，不拒绝；旧脸每页至少一行
    first, out, drawn = sum(r["kind"] == "faces" for r in made.values()) + 1, [], []
    for k, part in enumerate([mine[x:x + room] for x in range(0, len(mine), room)] or [[]], first):  # 旧脸多就分页，每页都带上新脸
        k = _slot(a.out, "K", k)
        row = proof_sheet.draw(src, tl, [dict(ms=f["ms"], zoom=gallery.zoom(f), ep=f.get("ep"), tag=f["id"], name=book["labels"][tag]) for f in part] + cells, Path(a.out) / f"K{k}.png", 360, 4)
        drawn.append(row)
        row |= dict(kind="faces", who=tag, faces=[f["id"] for f in part], new=new, also=a.also, spots=a.spot, same=[x for x in a.spot if b.by[x]["who"] == tag and x != (new or {}).get("spot") and b.by[x]["ep"] not in gone])
        with gates.Ledger(a.run) as g:
            g.log_sheet(row | _how(g, [dict(ms=f["ms"], zoom=gallery.zoom(f), ep=f.get("ep"), tag=f["id"], name=book["labels"][tag]) for f in part] + cells, 360, 4))
            send = received.due(g, a.win, [(Path(a.out) / f"K{k}.png", row["sha256"], len(part) + len(cells))])
        out.append(dict(sheet=f"K{k}", file=str(Path(a.out) / f"K{k}.png"), faces=gallery.shown(part) if not a.include else [f["id"] for f in part],
                        **(dict(fill=dict(sheet=f"K{k}", new="", old={f["id"]: "" for f in part}, basis="")) if new else {})))
    _emit(dict(sheets=out, who=book["labels"][tag], new=a.new, also=a.also, others=[dict(tag=c["tag"], name=c["name"], **c["info"]) for c in cells if "info" in c],
               then="逐张看图。" + (f"结论写进 face_checks：每张图一条，图上 {book['labels'][tag]} 的每张旧脸都要判断；others 里的只供对照，不写进 old。照抄 fill 再填空：new 和 old 写 ok、unsure、wrong 等，old 里没有一张 ok，new 就不能写 ok，除非在 proof 写明片中凭什么是他；框坏了重做的那张也要交，new 写 unusable" if new else "卡上有 recheck 的，结论写进 rechecks；只是对照着看的不用交"))
          | (dict(missing=f"{series.away(gone)}。这几部里的旧脸没印在图上，不用给结论" + ("；没有别的依据能确定是他，new 就写 unsure" if new and not mine else "")) if gone else {}) | _big(*drawn) | send)


def cmd_lips(a):
    """把开口的地方加密取帧，看清嘴形再定是谁在说。范围和密度都照模型给的，多了自动分页。收尾时前面哪一窗都能看。"""
    src, tl, w, made = _sheet_job(a, True)
    if a.step is not None and a.step <= 0:
        raise HarnessError("--step 要大于 0", "BAD_ARGUMENT")
    rows = lips.parse(a.at, w["local_dur_ms"], a.step and max(a.step, tl["video"]["nominal_step_ms"]))  # 比原片一帧还密没有意义
    org, first, out, drawn = w["media_start_ms"], sum(r["kind"] == "lips" for r in made.values()) + 1, [], []
    for n, page in enumerate(lips.pages(rows), first):
        n, cells = _slot(a.out, "M", n), []
        for x in page:
            cells += [dict(ms=org + t, zoom=x["zoom"], tag=(f"{x['no']}: " if not k else "") + f"{round(t)}") for k, t in enumerate(x["times"])]
            cells += [None] * (lips.FRAMES - len(x["times"]))
        row = proof_sheet.draw(src, tl, cells, Path(a.out) / f"M{n}.png", a.width, lips.FRAMES)
        drawn.append(row)
        with gates.Ledger(a.run) as g:
            g.log_sheet(row | dict(kind="lips", rows=[dict(ms=x["ms"], zoom=x["zoom"]) for x in page], cells=(n_cells := sum(c is not None for c in cells))) | _how(g, cells, a.width, lips.FRAMES))
            send = received.due(g, a.win, [(Path(a.out) / f"M{n}.png", row["sha256"], n_cells)])
        out.append(dict(sheet=f"M{n}", file=str(Path(a.out) / f"M{n}.png"), rows=[f"第 {x['no']} 段：{round(x['ms'][0])}–{round(x['ms'][1])}" for x in page]))
    _emit(dict(sheets=out, then="逐张看图，每行从左到右看嘴有没有开合，再写 lips。还拿不准，就换一段或用 --step 看得更密，次数不限") | _big(*drawn) | send)


def cmd_remerge(a):
    """拿封存过的各段原稿，按现在的合并规则另出一份四条轨道。原件一个字节都不动。"""
    run, out = Path(a.run).resolve(), Path(a.out).resolve()
    if out == run or run in out.parents:
        raise LedgerError("不能写进原来的底稿目录，另找一个地方", "REMERGE_IN_PLACE")
    if (out / "tracks").exists():
        raise LedgerError(f"{out}/tracks 已经有了，换一个目录", "REMERGE_EXISTS")
    with tempfile.TemporaryDirectory() as t:
        d = Path(t) / "run"
        shutil.copytree(run, d)
        with gates.Ledger(d) as g:
            if g.legacy or g.pending():
                raise LedgerError("要已经看完的、新规则的底稿", "REMERGE_NOT_DONE")
            old, was = g._rows(), g.plan["rules"]
            g.plan = g.plan | dict(rules=workplan.RULES)
            g.rebuild()
            new = g._rows()
        shutil.copytree(d / "tracks", out / "tracks")
        shutil.copyfile(d / "merge_log.jsonl", out / "merge_log.jsonl")
    note = dict(rules=[was, workplan.RULES], source=run.name, changed=[i for i, e in new.items() if i in old and old[i] != e], gone=[i for i in old if i not in new], added=[i for i in new if i not in old],
                long_shots=[i for i, e in new.items() if e["track"] == "shot" and (e.get("ext") or {}).get("parts")])
    dump_json(out / layout(a.run).notes, note)
    _emit({k: len(v) if k in ("changed", "gone", "added") else v for k, v in note.items()} | dict(out=str(out)))


def _to_seal(run, obs) -> dict:
    """要封的底稿和收尾文字，各是什么内容。"""
    files = [f for f in run.rglob("*") if f.is_file() and not any(x.startswith(".") for x in f.relative_to(run).parts)]
    files += [f for f in Path(obs).iterdir() if f.is_file() and f.suffix in (".md", ".json")] if obs and Path(obs).is_dir() else []
    return {str(f): file_sha(f) for f in sorted(files)}


def cmd_asks(a):
    """全部看完、封存之前，单独过一遍还挂着的疑问：不给 --file 就列出来；给了就收下结论。"""
    if a.echoes:
        with gates.Ledger(a.run) as g:
            r = g.echoes(load_json(a.echoes))
        soft = [n for n, x in enumerate(r["echoes"], 1) if x["result"] == "same" and x.get("from") == "inferred"]
        return _emit(dict(saved="echoes.json", counts=r["counts"], **(dict(remind=f"第 {'、'.join(map(str, soft))} 条的依据写的是推断，result 改写 likely") if soft else {}), then="底稿没有改动。要改就整份再交一次"))
    with gates.Ledger(a.run) as g:
        r = g.asks(load_json(a.file) if a.file else None)
    rows = [{k: x[k] for k in ("id", "kind", "what", "why", "who") if k in x} | dict(since=x["win_id"]) for x in r["open"]]
    soft = [x["id"] for x in r["closed"] if a.file and x["result"] in ("confirmed", "answered") and x.get("from") == "inferred"]
    _emit(dict(still_open=rows, closed=len(r["closed"]), **(dict(remind=f"{'、'.join(soft)} 的依据写的是推断，结论改写成“多半是”，result 写 likely") if soft else {}),
               then="没写到的照旧挂着，当作片中没交代。还有要改的再交一次，同一条以后交的为准" if a.file else
               "逐条过：先看 since 之后那几窗自己是怎么写的，答案常在后一段里，只是当时没拿来回答。有结论的写进一个文件，用 asks --file 交，写法和 story.close 一样，win 写依据在哪一窗；只答了一半的，收掉它，没答的那半写进 left，程序另开一条接着挂；片中确实没交代的不用写，照旧挂着；不想追了写 dropped，不写 answered"))


def cmd_split(a):
    """收尾时发现漏拆了一刀：把一条镜头拆成几条，写进修订记录。封存以后不能用。"""
    with gates.Ledger(a.run) as g:
        r = g.split(load_json(a.file))
    _emit(dict(saved="revisions.jsonl", id=r["id"], shots=[[x["start_ms"], x["end_ms"]] for x in (r["after"], *r["ext"]["split"])], then="四轨原稿没有动，读底稿时以修订为准。那一刀前后的 visual 要是也写混了，另写修订"))


def cmd_summary(a):
    """收尾最后一步：重写全片总述。不给 --file 就把材料理好、印怎么写；给了就收下。"""
    with gates.Ledger(a.run) as g:
        r = g.summary(load_json(a.file) if a.file else None)
    if a.file:
        return _emit(dict(saved=recap.NAME, chars=[len(r["was"]), len(r["summary"])], basis=len(r["basis"]), then="原来的总述没有动。要改就整份再交一次"))
    obs = a.obs or os.environ.get("OBS")
    if not obs:
        raise HarnessError("材料放哪里？写 --obs，或设环境变量 OBS", "BAD_ARGUMENT")
    out = Path(obs) / layout(a.run).materials
    atomic_write(out, r["text"])
    print(("" if r["asked"] else "单独一部片，或一季的最后一集：还没单独过旧疑问，先过疑问、对前情，再写总述，没解开的疑问重写时补不回来。季中的集不用过，直接往下写。\n\n") + recap.HOW + f"\n\n材料：{out}（{len(r['text'])} 字）")


def cmd_seal(a):
    """封存：收工检查没通过就不封。分两次：第一次只核对、列出最近改过的文件；内容没再动，第二次才封。
    这样和改字的脚本写在同一条命令里时，前一步报了错也封不进去。程序自己收尾的用 --once。"""
    run, out = Path(a.run), Path(a.out)
    paths = layout(run)
    ready, obs = out / paths.pending, a.obs or os.environ.get("OBS")
    _window("times", "--again")  # 最后一次压缩常在写完评估之后，封之前重出一遍；出不来就留着原来那份
    with gates.Ledger(run) as g:
        if g.legacy:
            raise LedgerError("旧规则的底稿只能查看", "LEGACY_PLAN")
        s = g.audit()
        if not s["complete"]:
            left = {k: s[k] for k in ("pending", "owed_audio", "gaps_ms", "shot_breaks", "format_issues", "recheck", "duplicate_ids", "sheets_unseen") if s.get(k)} | {k: v for k, v in (s["cast"] or {}).items() if k.endswith("_check") and v == "todo"}
            raise LedgerError(f"收工检查没通过，不能封存：{left}。补齐再封；做不到就停下来写明，不要自己生成校验清单", "NOT_COMPLETE")
        now = _to_seal(run, obs)
        if not a.once and (not ready.exists() or load_json(ready) != now):
            dump_json(ready, now)
            # 底稿里别的文件是程序写的，收工检查每次都重写，不列
            late = sorted((f for f in map(Path, now) if f.name == "revisions.jsonl" or run not in f.parents), key=lambda f: -f.stat().st_mtime)[:6]
            print("收工检查通过，还没封存。最近改过的文件：\n" + "\n".join(f"- {f.name}　{time.strftime('%H:%M:%S', time.localtime(f.stat().st_mtime))}　{f.stat().st_size} 字节" for f in late)
                  + "".join(f"\n改过说话人、嗓音却对不上：{x['id']} 改成了 {x['speaker']}，嗓音更像 {x['like'] or '别人'}。再看一次嘴形和前后对话" for x in leftover.voices(run))
                  + "\n先看前面的命令有没有报错，想改的是不是都写进去了。都对，就单独再运行一次 seal；又改了文件，会重新核对一次")
            return 3
        rows = [f"{file_sha(f)}  ./{f.relative_to(run)}" for f in sorted(run.rglob("*")) if f.is_file() and not any(x.startswith(".") for x in f.relative_to(run).parts)]
        atomic_write(out / paths.manifest, "\n".join(rows) + "\n")
        ready.unlink(missing_ok=True)
    print(f"Sealed {len(rows)} files." if paths.language == "en" else f"已封存，{len(rows)} 个文件")


def cmd_revise(a):
    """封存以后发现的错，写进底稿旁边的修订记录；首稿不动。"""
    tips = []
    rows = final.revise(a.run, load_json(a.file), a.who, tips)
    _emit(dict(saved=layout(a.run).corrections, ids=[r["id"] for r in rows], **(dict(check_again=tips) if tips else {}), then="Run final to rebuild the document." if layout(a.run).language == "en" else "recall 马上查得到改后的说法；要文件就运行 final"))


def cmd_related(a):
    """改一处前，先列出还牵连哪些条目。"""
    rows = final.related(a.run, a.word)
    print("\n".join(rows) + f"\n共 {len(rows)} 处。要改哪几条由你定，编号写成一列放进 target_id")


def cmd_checked(a):
    """登记这份底稿核查到什么程度，写在最终稿开头。"""
    _emit(final.set_checked(a.run, a.level, a.report, a.who, a.note or "", a.on))


def cmd_final(a):
    """首稿加修订记录，生成最终稿。"""
    _emit(final.write(a.run, a.out))


def cmd_early(a):
    """最终稿正文里，哪些称呼出现得比登记那一刻早。只列出来，是不是提前透露由看的人判断。"""
    rows = final_check.early(a.run, final.markdown(final.Final(a.run)))
    print("\n".join("｜".join([x["at"], f"{x['named']} 才登记" + ("（这一条结束前）" if x["within"] else ""), x["name"], x["id"], x["column"], "…" + x["text"] + "…"]) for x in rows) + f"\n共 {len(rows)} 处")


def cmd_tidy(a):
    """封存后清掉能重新取图的拼图。"""
    _emit(tidy.run(a.source, a.timeline, a.run, a.media, a.seal, a.obs, a.dry))


def cmd_tidyearly(a):
    """看片途中腾空间：清掉早就交了卷的窗的普通拼图。"""
    _emit(tidy.early(a.source, a.timeline, a.run, a.media, a.obs, a.keep, a.dry))


def cmd_facecard(a):
    """各窗都交卷后，印出看脸比对的名单、规则和交法。"""
    with gates.Ledger(a.run) as g:
        if g.legacy:
            raise LedgerError("旧规则的底稿只能查看", "LEGACY_PLAN")
        if g.pending():
            raise LedgerError("还有窗口没看完；看脸比对等各窗都交卷后再做", "WINDOWS_PENDING")
        who, state = g.face_list(), g.face_state()
    if state == "off":
        print("这次任务关掉了看脸比对，不用做，不生成名单文件")
        return 0
    if not who:
        print("没有可比的人：露过脸的人不足两窗，或都不在同一年龄段。不用比，不生成名单文件")
        return 0
    _emit(faces.card(who), a.out)


def cmd_facesheet(a):
    src, tl = _source(a), load_json(a.timeline)
    with gates.Ledger(a.run) as g:
        if g.legacy:
            raise LedgerError("旧规则的底稿只能查看", "LEGACY_PLAN")
        if tl["sha256"] != g.plan["source_sha256"]:
            raise LedgerError("时间表与计划不是同一片源", "SOURCE_MISMATCH")
        who, used = g.face_list(), {r["name"]: r for r in faces.looks(a.run)}
        old, file = used.get(a.name), Path(a.out) / f"{a.name}.png"
        if old and (old["cells"] != a.cells or file.is_file() and file_sha(file) == old["sha256"]):
            raise LedgerError(f"图名 {a.name} 用过了，换一个。那张图丢了、坏了要补画的，格子照原来的写", "NAME_USED")
        if old:
            file.unlink(missing_ok=True)
        row = faces.sheet(src, tl, who, a.cells, a.out, a.name)
        if not old:
            faces.log(a.run, row)
        send = received.due(g, None, [(Path(a.out) / f"{a.name}.png", row["sha256"], len(row["cells"]))])
    print(f"{Path(a.out) / a.name}.png（第 {list(used).index(a.name) + 1 if old else len(used) + 1} 张）。" + send.get("send", "请打开看"))


def cmd_facematch(a):
    with gates.Ledger(a.run) as g:
        issues = g.match_faces(load_json(a.file) if a.file else None, a.skip)
    if issues:
        _emit(dict(status="failed", issues=[dict(code=c, detail=d) for c, d in issues]))
        return 2
    _cast_report(load_json(Path(a.run) / "cast.json"))


def cmd_unsure(a):
    if not Path(a.source).is_file():
        raise HarnessError(f"找不到素材 {a.source}", "SOURCE_MISSING")
    text = unsure.markdown(a.run, a.source)
    if a.out:
        atomic_write(Path(a.out), text)
    print(text if not a.out else text.splitlines()[2])


def cmd_whose(a):
    """全部窗收下、人物合并完以后，拿不准的句子和各人露脸说的句子比嗓音，给看片的 AI 当线索。底稿不动。"""
    tl = load_json(a.timeline)
    with gates.Ledger(a.run) as g:
        if g.legacy or g.pending():
            raise LedgerError("要全部窗口收下以后再比，免得用上后面的内容", "WHOSE_NOT_DONE")
        if not config.on(g.plan, "voice_match"):
            raise HarnessError("这次任务关掉了声音比对", "COMPONENT_OFF")
        if g.voice_todo():
            raise LedgerError("先跑 cast 把人物合并好，再比嗓音", "CAST_FIRST")
        if (why := cast.evidence(g.dir).get("skipped")) and not (cast.voice_ready(a.python) or cast.voice_ready()):
            return print(f"声音比对已经写明没做（{why}），这一步跟着跳过，接着往下收尾")
        if tl["sha256"] != g.plan["source_sha256"]:
            raise LedgerError("时间表与计划不是同一片源", "SOURCE_MISMATCH")
        book = load_json(g.dir / "cast.json")
        rows = [e for e in g._rows().values() if e["track"] == "speech"]
    ids = {e["id"] for s in unsure.collect(a.run)["spots"] for e in s["lines"]}
    fixed = cast.revised(a.run, book)  # 用修订改过说话人的，照改过的比
    rows = [e | fixed.get(e["id"], {}) for e in rows]
    people = {p["id"] for p in book["people"] if p.get("type") != "group"}
    with voices.alone():
        r = cast.whose(_source(a), tl, rows, ids, people, a.python)
    name = lambda i: book["labels"].get(i, i)
    r["roles"] = [x for x in r["roles"] if x["id"] not in fixed]
    scores = r["scores"]
    for x in r["lines"] + r["doubt"] + r["roles"]:
        x["like"] = [dict(name=name(y["who"]), **y) for y in x["like"]]
        x["candidates"] = [name(i) for i in x.get("candidates") or []]
    r = dict(schema="oaa-voice-guess/1.0", rule=cast.WHOSE, known=[name(i) for i in r["known"]], clear=[x for x in r["lines"] if x["clear"]], near=[x for x in r["lines"] if x["near"]], unclear=[x for x in r["lines"] if not x["clear"] and not x["near"]], short=r["short"], together=r["together"], doubt=[x | dict(speaker=name(x["speaker_id"])) for x in r["doubt"]], roles=r["roles"],
             note="只是线索，程序没有改底稿。改不改看那句话响起时有没有证据，不看他露没露脸：能认就改，有线索就列进 candidates，只是被人提到过不够；全靠后面才认出的，连 candidates 也不写，放进总述。clear 是最像的那位至少 0.5 分（满分 1）、又比第二名高 0.2；是不是他，结合画面和内容由你定，认定的用修订写 speaker_id。"
                  "near 是最像的那位至少 0.5 分、只比第二名高 0.1 到 0.2：只凭当时已有的线索也说得通，就用修订把他写进 candidates，speaker_id 仍写 unknown，不写成是他；说不通就不管。"
                  "unclear 比不出，分数不能当依据。short 太短，together 和别人的话叠着，都比不准，没有给结论。没露过脸说话的人不在 known 里，可能比成别人。"
                  "doubt 是已经写了名字、嗓音却对不上的句子。why 写 like_other 的，明显更像另一个人：至少 0.5 分，比像本人（own）高 0.2 以上；本人没有露脸说话可比的，没有 own，比第二名高 0.2 以上才列。"
                  "why 写 unlike_self 的，和本人不到 0.1 分，真正说话的人可能不在 known 里，like 只供参考。两种都回去看嘴形和前后对话再定，写错了才改；情绪激动、喊叫、换了身份说话也会不像本人，可能没写错。两个人的几句互相对得上，也可能本来就是同一个人。"
                  "收尾改过说话人的，照改过的比：改完仍列在 doubt 里的，多半改反了，再看一次；看过仍这样定，就不用管。"
                  "roles 是只写了身份、嗓音却像某个人的句子，标准和 clear 一样，会认错，喊叫的更容易错：内容也说得通才改")
    with gates.Ledger(a.run):  # 运行目录里的文件都要拿着锁写：别的命令一进来就会清掉没写完的临时文件
        dump_json(a.out or Path(a.run) / "voice_guess.json", r | dict(scores=scores))  # 分数全留着：收尾再改说话人，status 拿它对一遍，不用重跑
    _emit(r)


def cmd_convert(a):
    r = schema.convert_run(a.run, a.out)
    print(f"已转换 {sum(r['counts'].values())} 条到 {Path(a.out).name}，改写 {len(r['changes'])} 类，剩余不合规 {len(r['issues'])} 类；明细见 convert_report.json")
    for x in r["issues"]:
        print(f"  {x['code']} {x['detail']}")
    return 0 if not r["issues"] else 2


def cmd_status(a):
    with gates.Ledger(a.run) as g:
        r = g.audit()
        more = {} if g.legacy or r["pending"] else leftover.collect(a.run)
        _emit(r | (dict(remind=more) if more else {}))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="core.cli", description="视频解析 Harness 底座")
    s = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help, source=False):
        q = s.add_parser(name, help=help)
        q.set_defaults(fn=fn)
        if source:
            q.add_argument("--source", required=True, help="片源文件；配合 --registry 时为片源编号")
            q.add_argument("--registry", help="local/sources.local.json")
        return q

    q = add("probe", cmd_probe, "登记片源，检出时间戳断口", True); q.add_argument("--id", required=True); q.add_argument("--out", required=True)
    q = add("cuts", cmd_cuts, "扫描切镜候选", True); q.add_argument("--out", required=True); q.add_argument("--min-score", type=float, default=10)
    q = add("cutanchors", cmd_cutanchors, "切镜锚点：scdet 与 PySceneDetect 交叉核对并分层", True)
    q.add_argument("--timeline", required=True); q.add_argument("--out", required=True); q.add_argument("--python", default=str(cut_anchors.SCENE_PY))
    q = add("sheet", cmd_sheet, "按准确时间取帧拼图", True)
    q.add_argument("--timeline", required=True); q.add_argument("--out", required=True, help="输出目录"); q.add_argument("--name", required=True)
    g = q.add_mutually_exclusive_group(required=True)
    g.add_argument("--times", help="逗号分隔的毫秒"); g.add_argument("--range", nargs=3, type=float, metavar=("起", "止", "步长"), help="毫秒，左闭右开")
    q.add_argument("--map", help="timeline_map.json 或单个切片映射"); q.add_argument("--win"); q.add_argument("--clock", choices=("source", "local"), default="source")
    q.add_argument("--label", choices=("source", "local", "both"), default="source"); q.add_argument("--cols", type=int, default=6)
    q.add_argument("--width", type=int, default=256); q.add_argument("--crop", help="左,上,宽,高（0–1 比例）"); q.add_argument("--max-cells", type=int, default=60)
    q = add("cutsheet", cmd_cutsheet, "正在看的这一窗，按切镜清单取好切点前后和镜头中间的图", True)
    q.add_argument("--timeline", required=True); q.add_argument("--run", required=True); q.add_argument("--win", required=True); q.add_argument("--out", required=True, help="输出目录")
    q.add_argument("--step", type=int, default=1500, help="镜头中间约每隔多少毫秒补一帧，密了疏了自己改")
    q = add("longshot", cmd_longshot, "为台词长截图选安全帧", True)
    q.add_argument("--timeline", required=True); q.add_argument("--speeches", required=True); q.add_argument("--shots", required=True)
    q.add_argument("--out", required=True, help="输出目录"); q.add_argument("--name", required=True); q.add_argument("--width", type=int, default=230)
    q.add_argument("--per", type=int, default=5, help="每句候选帧数"); q.add_argument("--margin", type=int, default=2, help="离切镜至少几帧")
    q = add("music", cmd_music, "分离伴奏轨，找配乐骤变与静默", True)
    q.add_argument("--timeline", required=True); q.add_argument("--out", required=True); q.add_argument("--cache", required=True)
    q.add_argument("--start-ms", type=int, default=0); q.add_argument("--end-ms", type=int); q.add_argument("--device", choices=("mps", "cpu"), default="mps")
    q.add_argument("--python", default=str(music_anchors.DEMUCS_PY)); q.add_argument("--keep-stem", action="store_true", help="保留伴奏轨 FLAC 供人听辨")
    q = add("plan", cmd_plan, "生成并冻结 workplan.json", True)
    q.add_argument("--output-language", choices=("zh", "en"), help="Language of draft notes and the final document")
    q.add_argument("--timeline", required=True); q.add_argument("--channel", required=True); q.add_argument("--run", required=True)
    q.add_argument("--direct", action="store_true", help="看片的对话自己收图、收声音：每张图、每截声音都要回报收到了，才能交卷")
    q.add_argument("--cuts"); q.add_argument("--anchors", action="append", help="可重复给多份"); q.add_argument("--start-ms", type=int, default=0); q.add_argument("--end-ms", type=int)
    q.add_argument("--config", help="任务配置 .yaml：components 里写和默认不同的组件，model、effort 会记进留档"); q.add_argument("--music", help="music 的产物：伴奏还在响却没写音乐时，交卷会要求重听"); q.add_argument("--window-ms", type=int, help="定死窗长；和 --speech 二选一"); q.add_argument("--overlap-ms", type=int); q.add_argument("--fps", type=float); q.add_argument("--offline-only", action="store_true")
    q.add_argument("--speech", action="append", help="有人说话的时段：分人或转写的结果，可重复。给了就切在没人说话的地方"); q.add_argument("--span", nargs=2, type=float, metavar=("短", "长"), help="先在多少秒之间找收尾处，默认 30 75，不是上限")
    q = add("extend", cmd_extend, "正在看的这一窗没说完，延长到后面的切点", True); q.add_argument("--timeline", required=True); q.add_argument("--run", required=True); q.add_argument("--win", required=True)
    q.add_argument("--why", required=True, help="哪里没完"); q.add_argument("--to", type=int, help="照抄调用卡 stops 里的 ms；不写就到最近的一处"); q.add_argument("--media", default=os.environ.get("MEDIA"))
    q = add("cut", cmd_cut, "按计划切片并回映", True); q.add_argument("--changed", action="store_true", help="只切起止变过的窗"); q.add_argument("--timeline", required=True); q.add_argument("--run", required=True); q.add_argument("--media", required=True)
    q = add("map", cmd_map, "回映单个切片；给 --expect-ms 则按转码件处理", True)
    q.add_argument("--slice", required=True); q.add_argument("--expect-ms", type=float); q.add_argument("--timeline"); q.add_argument("--out")
    q = add("card", cmd_card, "输出某窗的调用卡"); q.add_argument("--run", required=True); q.add_argument("--win", required=True)
    q.add_argument("--zoom", nargs=2, type=int, metavar=("起", "止")); q.add_argument("--offline-only", action="store_true")
    q.add_argument("--hints", help="cutanchors 的产物；把落在本窗的弱提示一并印出")
    g = q.add_mutually_exclusive_group(); g.add_argument("--full", action="store_true", help="从这一窗起，前面片子里的人也全部印详细"); g.add_argument("--short", action="store_true", help="改回只详写用得上的人")
    q = add("submit", cmd_submit, "交卷校验并落盘"); q.add_argument("--run", required=True); q.add_argument("--file", required=True)
    q = add("received", cmd_received, "看片的对话自己收图、收声音时，回报这一次收到了什么"); q.add_argument("--run", required=True); q.add_argument("--win", required=True)
    q.add_argument("--send", type=int, required=True, help="第几次送的，照抄送图程序给的数"); q.add_argument("--got", nargs="*", default=[], metavar="图名", help="真的看到的图，一张张写；没看到的不要写"); q.add_argument("--heard", action="store_true", help="真的听到了这一次的声音")
    q = add("redraw", cmd_redraw, "送过的嘴形图、比脸图丢了、坏了，按原编号画回原处，再单独补送", True); q.add_argument("--timeline", required=True); q.add_argument("--run", required=True); q.add_argument("--win", required=True)
    q.add_argument("--sheet", required=True, help="图名，不带 .png，例如 M4")
    q = add("late", cmd_late, "补听以后，补交当时没听到声音的那一窗"); q.add_argument("--run", required=True); q.add_argument("--file", required=True); q.add_argument("--impact", required=True, help="重看了哪几处、哪些判断改了")
    q = add("cast", cmd_cast, "比对各窗人物的声音，归并编号"); q.add_argument("--run", required=True); q.add_argument("--source"); q.add_argument("--registry")
    q.add_argument("--timeline"); q.add_argument("--python", default=str(cast.VOICE_PY)); q.add_argument("--skip", help="不做声音比对的理由")
    q = add("decide", cmd_decide, "裁决两个编号是不是同一人"); q.add_argument("--run", required=True); q.add_argument("ids", nargs="+", metavar="编号", help="两个；几个编号都是同一人（或两两都不是）时一次写全")
    g = q.add_mutually_exclusive_group(required=True); g.add_argument("--same", action="store_true"); g.add_argument("--different", action="store_true"); g.add_argument("--same-face", action="store_true", help="长得一样，但剧情里身份不同：分开登记，互相连上")
    q.add_argument("--reason", required=True); q.add_argument("--by", required=True)
    q = add("name", cmd_name, "人工定名，或撤掉认错的称呼"); q.add_argument("--run", required=True); q.add_argument("who", help="现在的称呼或编号")
    g = q.add_mutually_exclusive_group(required=True); g.add_argument("--name", help="定成这个称呼"); g.add_argument("--wrong", help="这个称呼是认错的，退回上一个")
    q.add_argument("--reason", required=True); q.add_argument("--by", required=True)
    q = add("look", cmd_look, "回看前面已经看过的一小段，画面和声音都有", True); q.add_argument("--timeline", required=True); q.add_argument("--run", required=True)
    q.add_argument("--win", required=True); q.add_argument("--range", nargs=2, type=int, required=True, metavar=("起", "止"), help="那一窗的局部毫秒"); q.add_argument("--why", required=True, help="为什么回看、想核对什么")
    q.add_argument("--ep", help="回看前面的片子时写它的编号，如 S01E01；--win 就是那一部的窗号"); q.add_argument("--out", required=True, help="输出目录，不要放进 Git"); q.add_argument("--fps", type=float, default=2); q.add_argument("--cols", type=int, default=5); q.add_argument("--width", type=int, default=384)
    q = add("carry", cmd_carry, "导出带去下一部的认识"); q.add_argument("--run", required=True); q.add_argument("--ep", required=True); q.add_argument("--out", required=True); q.add_argument("--summary", help="小结 .md")
    q.add_argument("--lives", help="收尾时写的人物小传 .json；没写到的人沿用以前写的")
    q = add("recall", cmd_recall, "在人物档案、这部片子已看的窗和前面的片子里按字词查出处"); q.add_argument("--run", required=True); q.add_argument("word", nargs="*", help="可以一次给几个，有一个对上就算")
    q.add_argument("--ep", help="只查这一部"); q.add_argument("--keys", action="store_true", help="列前面片子的要紧事；给了词就只列含这个词的")
    q = add("who", cmd_who, "打开一个人的档案；称呼写不准会列出像的几位"); q.add_argument("--run", required=True); q.add_argument("name"); q.add_argument("--ep", help="备注只取这一部的")
    q = add("lives", cmd_lives, "人物小传：列出现状，或核对、写入"); q.add_argument("--run", required=True); q.add_argument("--file", help="写好的 .json")
    q = add("asr", cmd_asr, "转写并校正台词起止时间（本机 Whisper，配合分人结果）", True); q.add_argument("--turns", help="pyannote.json；没有就只用逐词时间，不校正"); q.add_argument("--out", required=True)
    q.add_argument("--lang", help="片中说的语言，如 en、zh；不写就自动识别"); q.add_argument("--raw", help="已有的逐词转写 JSON，给了就不重跑")
    q = add("clues", cmd_clues, "取本窗的转写、分人、配乐提示"); q.add_argument("--run", required=True); q.add_argument("--win", required=True)
    q.add_argument("--tools", required=True, help="放 whisper.json、pyannote.json、music.json 的目录")
    q = add("earcheck", cmd_earcheck, "拿听音结果和转写比时间，连着几句偏得多就提醒"); q.add_argument("--run", required=True); q.add_argument("--win", required=True)
    q.add_argument("--tools", required=True, help="放 whisper.json 的目录"); q.add_argument("--ear", required=True, help="整窗听音结果，要有 speech 列表，时间从窗口开头算")
    q = add("voices", cmd_voices, "对一小段按音色分人；同一时间只跑一个，别的会排队", True); q.add_argument("--timeline"); q.add_argument("--run"); q.add_argument("--win"); q.add_argument("--range", type=int, nargs=2, metavar=("起", "止"), help="那一窗的局部毫秒")
    q.add_argument("--out", help="备料用：跑整段声音，写成 pyannote.json")
    q = add("castsheet", cmd_castsheet, "把人物册拼成认人图", True); q.add_argument("--timeline", required=True); q.add_argument("--run", required=True)
    q.add_argument("--out", required=True); q.add_argument("--per", type=int, help="每人最多几张脸；不点名时默认 3，点名时默认全印"); q.add_argument("--max-people", type=int, default=16); q.add_argument("--cols", type=int, default=6); q.add_argument("--width", type=int, default=260)
    q.add_argument("--who", action="append", default=[], help="只看这个人，可写多次；写称呼或编号，前面片子里的人也行"); q.add_argument("--spot", action="append", default=[], help="加一处露脸位置，可写多次；编号照抄 facespots")
    q.add_argument("--name", default="cast", help="图名"); q.add_argument("--per-page", type=int, help="点名看脸时一张图最多几格，默认 48")
    q = add("facespots", cmd_facespots, "列出记录过的每一处露脸，供挑来比对"); q.add_argument("--run", required=True)
    q.add_argument("--who", action="append", default=[], help="称呼或编号，可写多次；不写就只印每人有几处"); q.add_argument("--ep", action="append", default=[], help="只列这一部的，可写多次")
    q = add("facecheck", cmd_facecheck, "存新脸前，把这个人存过的脸和新脸拼在一张图上比", True); q.add_argument("--timeline", required=True); q.add_argument("--run", required=True); q.add_argument("--win", required=True, help="正在看的窗")
    q.add_argument("--out", required=True); q.add_argument("--who", required=True, help="册子上的称呼"); q.add_argument("--new", help="要存的新脸：当前窗的写 局部毫秒@X,Y,S；前面登记过的写露脸编号，照抄 facespots，要重新框脸再加 @X,Y,S"); q.add_argument("--also", action="append", default=[], help="一起放进来比的别人，可写多次：卡上 recheck 的 who，或任何人的称呼（前面片子里的人也行）"); q.add_argument("--spot", action="append", default=[], help="加一处露脸位置，可写多次；编号照抄 facespots")
    q.add_argument("--include", action="append", default=[], help="把停用的某张脸也放进来，判为 ok 就恢复")
    q = add("lips", cmd_lips, "把开口的地方加密取帧看嘴形；看哪段、多长、多密、几次都由你定", True); q.add_argument("--timeline", required=True); q.add_argument("--run", required=True); q.add_argument("--win", required=True)
    q.add_argument("--out", required=True); q.add_argument("--at", nargs="+", required=True, metavar="起-止@X,Y,S", help="本窗局部毫秒；X,Y,S 是脸的中心和取景宽度，占画面的比例"); q.add_argument("--width", type=int, default=220)
    q.add_argument("--step", type=float, help="每格隔多少毫秒；不写就按长短自动定")
    q.add_argument("--tools", help="已不起作用，只为旧命令还能运行")
    q = add("seal", cmd_seal, "收工检查通过后封存；没通过就拒绝。要运行两次：先核对，再封"); q.add_argument("--run", required=True); q.add_argument("--out", required=True, help="封存目录 $SEAL")
    q.add_argument("--obs", help="观测目录 $OBS，不写就用环境变量 OBS"); q.add_argument("--once", action="store_true", help="程序自己收尾时用：一次封好")
    q = add("remerge", cmd_remerge, "封存过的底稿，按现在的合并规则另出一份四条轨道，原件不动"); q.add_argument("--run", required=True); q.add_argument("--out", required=True, help="新目录，不能在原底稿里面")
    q = add("asks", cmd_asks, "全部看完、封存之前，单独过一遍还挂着的疑问：列出来，或交结论"); q.add_argument("--run", required=True); q.add_argument("--file", help="有了结论的几条，{\"close\": [...]}"); q.add_argument("--echoes", help="最后几场和前情对过的结果，{\"echoes\": [...]}，单独存，不改底稿")
    q = add("split", cmd_split, "收尾时把漏拆了一刀的镜头拆成几条，写进修订记录；封存前才能用"); q.add_argument("--run", required=True)
    q.add_argument("--file", required=True, help='{"id": "镜头编号", "at": 那一窗的局部毫秒, "shots": [{"observation": "前一段"}, {"observation": "后一段", "on_screen": ["称呼"]}], "why": "怎么看出来的"}；几刀就把 at 写成一列')
    q = add("summary", cmd_summary, "收尾最后一步：重写全片总述。先不带 --file 运行，理出材料、印怎么写；写好再交"); q.add_argument("--run", required=True); q.add_argument("--file", help="写好的总述")
    q.add_argument("--obs", help="观测目录 $OBS，材料路径由计划决定；不写就用环境变量 OBS")
    q = add("revise", cmd_revise, "封存以后添修订：写进底稿旁边的修订记录，首稿不动；看片的 AI 不用"); q.add_argument("--run", required=True); q.add_argument("--who", required=True, help="谁改的")
    q.add_argument("--file", required=True, help="一列修订，写法见《怎么写修订》")
    q = add("related", cmd_related, "写修订前，列出一个人或几个字牵连的全部条目；看片的 AI 不用"); q.add_argument("--run", required=True); q.add_argument("word", help="称呼、人物编号，或正文里的几个字")
    q = add("checked", cmd_checked, "登记这份底稿核查到什么程度；看片的 AI 不用"); q.add_argument("--run", required=True); q.add_argument("--level", required=True, choices=final.LEVELS)
    q.add_argument("--report", required=True, help="核查报告，从工程根目录写起，或者从底稿旁边写起"); q.add_argument("--who", required=True, help="谁核查的"); q.add_argument("--note", help="补一句，比如抽了多少条"); q.add_argument("--on", help="哪天核查的，如 2027-01-31；不写就是今天")
    q = add("final", cmd_final, "首稿加修订记录，生成最终稿，随时可以重做；看片的 AI 不用"); q.add_argument("--run", required=True); q.add_argument("--out", help="不写就放在底稿旁边的最终稿目录")
    q = add("early", cmd_early, "列出最终稿正文里比登记那一刻更早出现的称呼，供核查；看片的 AI 不用"); q.add_argument("--run", required=True)
    q = add("tidy", cmd_tidy, "封存后清掉能重新取图的拼图，其他文件不碰", True); q.add_argument("--timeline", required=True); q.add_argument("--run", required=True)
    q.add_argument("--media", required=True, help="切片和拼图所在的目录"); q.add_argument("--seal", required=True, help="封存目录 $SEAL"); q.add_argument("--obs", required=True, help="观测目录 $OBS，清理清单写在这里"); q.add_argument("--dry", action="store_true", help="只列出会删什么，不真删")
    q = add("tidyearly", cmd_tidyearly, "长片没看完、硬盘又紧时，由管空间的人清掉早就交卷的窗的普通拼图；看片的 AI 不要运行", True); q.add_argument("--timeline", required=True)
    q.add_argument("--run", required=True); q.add_argument("--media", required=True); q.add_argument("--obs", required=True, help="观测目录 $OBS，清单写在这里")
    q.add_argument("--keep", type=int, default=3, help="最近交卷的几窗不动"); q.add_argument("--dry", action="store_true", help="只算能腾多少，不真的删")
    q = add("facecard", cmd_facecard, "各窗看完后，印出看脸比对的名单和规则"); q.add_argument("--run", required=True); q.add_argument("--out")
    q = add("facesheet", cmd_facesheet, "看脸比对用的拼图：整幅一张 6 格，放大脸一张 12 格", True); q.add_argument("--timeline", required=True)
    q.add_argument("--run", required=True); q.add_argument("--out", required=True, help="图片目录，不要放进 Git"); q.add_argument("--name", required=True)
    q.add_argument("cells", nargs="+", help="编号[+秒 或 -秒][@X,Y,S]，如 w0001-p1+1.5@0.42,0.5,0.3；只写到 @ 就用登记的脸部位置")
    q = add("facematch", cmd_facematch, "交看脸比对的结论，归并编号"); q.add_argument("--run", required=True)
    g = q.add_mutually_exclusive_group(required=True); g.add_argument("--file"); g.add_argument("--skip", help="不做看脸比对的理由")
    q = add("unsure", cmd_unsure, "列出拿不准是谁说的台词，供人看片判断"); q.add_argument("--run", required=True); q.add_argument("--source", required=True, help="素材文件，路径会写进每一条"); q.add_argument("--out", help="写成 Markdown 文件")
    q = add("whose", cmd_whose, "收尾时，拿不准的句子和各人露脸说的句子比嗓音，只给线索", True); q.add_argument("--run", required=True); q.add_argument("--timeline", required=True)
    q.add_argument("--python", default=str(cast.VOICE_PY)); q.add_argument("--out", help="不写就存成运行目录里的 voice_guess.json")
    q = add("convert", cmd_convert, "旧底稿转成统一写法，写到新目录，原稿不动"); q.add_argument("--run", required=True); q.add_argument("--out", required=True)
    q = add("status", cmd_status, "收工检查"); q.add_argument("--run", required=True)

    a = p.parse_args(argv)
    if _reread_first():
        return 4
    try:
        # 有些步骤在账本以外写文件。先挡住重建计划、重切、重封和误选的输出目录。
        run = getattr(a, "run", None) or (Path(a.map).parent if a.cmd == "sheet" and a.map else None)
        if run and sealed(run):
            inside = any(Path(x).resolve().is_relative_to(Path(run).resolve())
                         for x in (getattr(a, "out", None), getattr(a, "obs", None)) if x)
            if inside or a.cmd in ("plan", "cut", "seal") or (a.cmd == "whose" and not a.out):
                raise LedgerError("底稿已经封存，不能改写。核查结果另存到底稿目录外，纠错请用 revise", "SEALED")
        return a.fn(a) or 0
    except OfflineBlocked as e:
        print(e, file=sys.stderr)
        return 3
    except HarnessError as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

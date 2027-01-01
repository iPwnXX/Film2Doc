"""Prepare a local workspace with the same commands as the manual recipe."""
from __future__ import annotations
import json
from functools import partial
import shlex
import subprocess
import sys
from pathlib import Path

from core.output import LAYOUTS
from .records import millis, tc


def step(*args, english=False):
    proc = subprocess.run([sys.executable, "-m", "core.cli", *map(str, args)], stdout=subprocess.PIPE if english else None, text=True)
    if proc.returncode:
        if english:
            if proc.stdout:
                print(proc.stdout, file=sys.stderr)
            raise ValueError(f"{args[0]} failed. Keep the workspace for diagnosis and retry in a fresh directory.")
        raise ValueError(f"{args[0]} 没有完成。请先处理上面的提示，保留现场，重试时选一个新的 --work 目录。")


def prepare(a):
    en = a.lang == "en"
    run_step = partial(step, english=en)
    paths = LAYOUTS[a.lang]
    src, work = a.source.expanduser().resolve(strict=True), a.work.expanduser().resolve()
    if not src.is_file():
        raise ValueError("Please select a local video file." if en else "请提供本机的影片文件。")
    if work.exists() and any(work.iterdir()):
        raise ValueError(f"{work} is not empty. Resume with status or choose an empty folder." if en else f"{work} 已有内容。续看请先查 status，新任务请换空目录。")
    begin = millis(a.start, a.lang)
    end = millis(a.end, a.lang) if a.end else None
    if end is not None and end <= begin:
        raise ValueError("End time must follow start time." if en else "结束时间必须晚于开始时间。")
    tl, cuts, tools = work / "timeline.json", work / "cut_anchors.json", work / "tools"
    run, obs, seal = work / paths.draft, work / paths.observations, work / paths.seal
    doc = work / paths.folder / paths.document
    media = work / "media"
    for d in (tools, run, obs, media):
        d.mkdir(parents=True, exist_ok=True)
    print("Preparing the timeline locally. No media is sent to an AI." if en else "在本机读片源、建时间表，不发送给在线看片服务。长片会需要一些时间。", flush=True)
    if a.asr:
        print("Local Whisper will transcribe the full file." if en else "本次启用本机 Whisper，转写会读取整个文件的声音。", flush=True)
    run_step("probe", "--source", src, "--id", "S01", "--out", tl)
    meta = json.loads(tl.read_text(encoding="utf-8"))
    if not meta["video"]:
        raise ValueError("No video track found." if en else "没有找到视频轨道，请选择有画面的文件。")
    if begin >= meta["duration_ms"] or end is not None and end > meta["duration_ms"]:
        raise ValueError(f"Time range outside the movie duration ({tc(meta['duration_ms'])})." if en else "片长为 " + tc(meta["duration_ms"]) + "，请调整起止时间。")
    base = ("--source", src, "--timeline", tl)
    extra = ["--output-language", a.lang]
    if end is not None:
        extra += ["--end-ms", end]
    if a.window:
        if not millis(a.window, a.lang):
            raise ValueError("Window size must be positive." if en else "每段时长需要大于零。")
        extra += ["--window-ms", millis(a.window, a.lang)]
    if a.cuts:
        run_step("cutanchors", *base, "--out", cuts)
        extra += ["--cuts", cuts, "--anchors", cuts]
    if a.asr:
        run_step("asr", "--source", src, "--out", tools / "whisper.json")
        extra += ["--speech", tools / "whisper.json"]
    else:
        # A speech timing file is not required for other workflows. Here we
        # know that no transcription was run, so record that explicitly.
        flags = work / "options.yaml"
        flags.write_text("components:\n  asr: off\n", encoding="utf-8")
        extra += ["--config", flags]
    if a.ai == "codex":
        extra.append("--direct")
    channel = "gemini-antigravity" if a.ai == "gemini" else "flash-audio"
    run_step("plan", *base, "--start-ms", begin, "--channel", channel, "--run", run, *extra)
    run_step("cut", *base, "--run", run, "--media", media)
    plan = json.loads((run / "workplan.json").read_text(encoding="utf-8"))
    if en:
        if not a.asr:
            print("No automatic transcription. Window boundaries can split speech.")
        if not a.cuts:
            print("No scene detector. Identify cuts visually.")
        if a.ai != "codex" and channel == "flash-audio":
            print("Audio uses a separate listener. Check the selected service before sending media.")
        if not meta.get("audio") or plan.get("silent"):
            print("No audible track. Record only visual evidence.")
        timeline = json.loads((run / "timeline_map.json").read_text(encoding="utf-8"))
        for window, info in timeline["slices"].items():
            if info.get("warnings"):
                print(window, info["warnings"])
        count = len(plan["windows"])
        print(f"{count} window{'s' if count != 1 else ''}. See {run / 'workplan.json'} for source times. Submit local milliseconds.")
    elif len(plan["windows"]) > 1:
        print(f"计划分 {len(plan['windows'])} 段，前后留有重叠，实际时长可不同。范围见 {run / 'workplan.json'}。")
        print("assign 为负责范围，media 为看片范围，两者均从原片开头算。答卷填每段从零开始的局部毫秒。")
    environment = dict(SRC=src, WORK=work, TL=tl, CUTS=cuts, TOOLS=tools, RUN=run, OBS=obs,
                 SEAL=seal, MEDIA=media, DOC=doc, FILM2DOC_LANG=a.lang)
    with (work / "env.sh").open("x", encoding="utf-8") as f:
        venv = Path(sys.prefix) / "bin/activate"
        if sys.prefix != sys.base_prefix and venv.is_file():
            print(f"source {shlex.quote(str(venv))}", file=f)
        for key, path in environment.items():
            print(f"export {key}={shlex.quote(str(path))}", file=f)
    if en:
        print(f"Prepared locally for {a.ai}. No AI has watched the film. Use the English watching guide.\n"
              f"source {shlex.quote(str(work / 'env.sh'))}\n"
              'python3 -m core.cli status --run "$RUN"')
        print(f"After sealing and running final, open {doc}")
        return
    print(f"本机备料已完成，尚未交给看片对话。搭配 {a.ai}。")
    print(f"在项目根目录读 rules/viewing-guide.md 和 rules/viewing-rules.md，后续每条命令先执行\n"
          f"source {shlex.quote(str(work / 'env.sh'))}\n"
          'python3 -m core.cli status --run "$RUN"')
    print(f"封存并运行 final 后，打开 {doc}")


def capture(a):
    en = a.lang == "en"
    from core import contact_sheet, timeline
    from core.common import file_sha
    from .records import read

    source = a.source.expanduser().resolve(strict=True)
    if bool(a.doc) != bool(a.id):
        raise ValueError("Supply both --doc and --id for record lookup." if en else "按记录取图时，请用 --doc 指定最终稿路径，用 --id 指定记录号。")
    row = None
    if a.doc:
        row = next((r for r in read(a.doc, a.lang)["rows"] if r["id"] == a.id), None)
        if not row:
            raise ValueError("Record not found. Use find to check its ID." if en else "找不到该编号。先用 find 查询有效记录。")
    if not row and a.at is None:
        raise ValueError("Supply --at or both --doc and --id." if en else "请给 --at 原片时间，或给 --doc 和 --id。")
    ms = millis(a.at, a.lang) if a.at is not None else (row["a"] + row["b"]) // 2
    dest = a.out.expanduser()
    if dest.suffix.lower() != ".png":
        raise ValueError("Save the frame with a .png extension." if en else "请将截图保存为 .png。")
    proof = dest.with_suffix(".json")
    if any(p.exists() or p.is_symlink() for p in (dest, proof)):
        raise ValueError(f"Frame or provenance already exists: {dest} / {proof}" if en else f"截图或来源说明已存在，请换一个文件名。{dest} / {proof}")
    if a.timeline:
        tl = json.loads(a.timeline.read_text(encoding="utf-8"))
        if file_sha(source) != tl["sha256"]:
            raise ValueError("Source fingerprint differs from the timeline. Check the edition." if en else "原片指纹与时间表不一致，可能是另一个版本。")
    else:
        tl = timeline.register_source(source, "S01")
    if not tl.get("video") or ms >= tl["video"]["end_ms"] or ms < round(tl["video"]["start_ms"]):
        raise ValueError("No picture at that time. Check the source and timestamp." if en else "该时刻没有画面，请检查片源和原片时间。")
    grab = contact_sheet.grab(source, tl, [ms], width=tl["video"]["width"])
    if not grab["frames"]:
        raise ValueError(f"Could not decode frame: {grab['warnings']}" if en else f"没取到这一帧。{grab['warnings']}")
    frame = grab["frames"][0]
    buf = contact_sheet.png(*grab["size"], frame["rgb"])
    import hashlib
    evidence = dict(source_sha256=tl["sha256"], requested_ms=ms, decoded_ms=frame["ms"],
                    size=grab["size"], image_sha256=hashlib.sha256(buf).hexdigest(),
                    warnings=grab["warnings"], source_checked_against_timeline=bool(a.timeline))
    if row:
        evidence.update(record=row["id"], document_sha256=file_sha(a.doc), line=row["line"],
                        interval_ms=[row["a"], row["b"]], inside_record=row["a"] <= ms < row["b"],
                        decoded_start_inside_record=row["a"] <= frame["ms"] < row["b"])
    dest.parent.mkdir(exist_ok=True, parents=True)
    with dest.open("xb") as f:
        f.write(buf)
    with proof.open("x", encoding="utf-8") as f:
        json.dump(evidence, f, ensure_ascii=False, indent=2)
    if a.lang == "en":
        print(f"{dest}  requested {tc(ms)}, decoded {frame['ms']} ms. Source details in {proof}")
        if evidence.get("inside_record") is False:
            print("Requested time is outside the record.")
        elif evidence.get("decoded_start_inside_record") is False:
            print("This frame starts outside the record. Compare nearby frames.")
        if not a.timeline:
            print("No original timeline provided. Source edition unverified.")
        for warning in grab["warnings"]:
            print(warning)
        return
    print(f"{dest}  请求 {tc(ms)}，实取 {frame['ms']} ms。来源记录 {proof}")
    if evidence.get("inside_record") is False:
        print("请求时刻在关联记录区间之外，请核实是否有意选择了前后画面。")
    elif evidence.get("decoded_start_inside_record") is False:
        print("解码器返回帧的起始时刻在记录区间外。画面可能延续到区间内，请与相邻帧比对。")
    if not a.timeline:
        print("未提供原有时间表，无法核对是否为建档时的片源版本。")
    for w in grab["warnings"]:
        print(w)

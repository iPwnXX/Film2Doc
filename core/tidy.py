"""清理拼图：一部片子封存以后，删掉能按记录重新取图的拼图，腾出硬盘。删了哪些、怎么重画，另记一份清单。

只删 PNG 拼图，而且要同时满足：底稿已封存且没被改过、片源还在并和计划对得上、这张图有取图记录。
对不上的一律留着，写明原因。片段、声音、底稿、典型脸记录、听音结果和日志都不碰。"""
import datetime
from pathlib import Path

from .output import LEGACY_ZH, layout
from .common import HarnessError, add_rows, file_sha, load_json, read_jsonl

INDEX = "index.jsonl"
# Compatibility aliases. New runs use layout(run).
LOG, EARLY = LEGACY_ZH.cleanup, LEGACY_ZH.early_cleanup


def _records(run) -> dict:
    """底稿里登记过的拼图：图名 → 记录。这类记录带整张图的哈希。"""
    return {r["name"]: r for f in ("sheets.jsonl", "face_looks.jsonl") if (run / f).exists() for r in read_jsonl(run / f)}


def sealed(run, seal) -> None:
    f = Path(seal) / layout(run).manifest
    if not f.exists():
        raise HarnessError("这份底稿还没封存，拼图可能还要用，先不清", "NOT_SEALED")
    for line in f.read_text(encoding="utf-8").splitlines():
        want, name = line.split("  ", 1)
        p = Path(run) / name
        if not p.is_file() or file_sha(p) != want:
            raise HarnessError(f"底稿和封存时不一样：{name}。先查明原因，不清", "SEAL_BROKEN")


def plan(run, media, tl) -> tuple[list, list]:
    """分成能删的和要留的。能删的每项带上重画要用的记录。"""
    run, media, book, go, stay = Path(run), Path(media), _records(Path(run)), [], []
    for d in sorted({p.parent for p in media.rglob("*.png")}):
        index = {}
        for r in read_jsonl(d / INDEX) if (d / INDEX).exists() else ():
            index.setdefault(r["sheet"], []).append(r)
        for p in sorted(d.glob("*.png")):
            name, row, cells = str(p.relative_to(media)), book.get(p.stem), index.get(p.name)
            if p.is_symlink() or not p.is_file():
                why = "不是普通文件"
            elif cells:
                why = None if all(c["source_id"] == tl["source_id"] for c in cells) else "取自别的片源，这次没法核对"
                how = dict(index=str((d / INDEX).relative_to(media)))
            elif row:
                why = None if file_sha(p) == row["sha256"] else "和底稿里登记的不是同一张"
                how = dict(record=p.stem)
            else:
                why = "没有取图记录"
            (stay.append(dict(file=name, why=why)) if why else go.append(dict(file=name, bytes=p.stat().st_size, sha256=file_sha(p), **how)))
    return go, stay


def run(source, timeline, run_dir, media, seal, obs, dry=False) -> dict:
    tl = load_json(timeline)
    if tl["sha256"] != load_json(Path(run_dir) / "workplan.json")["source_sha256"]:
        raise HarnessError("时间表与计划不是同一片源", "SOURCE_MISMATCH")
    if not Path(source).is_file() or file_sha(source) != tl["sha256"]:
        raise HarnessError("片源不在，或和登记时不一样，删了就画不回来，不清", "SOURCE_MISMATCH")
    sealed(run_dir, seal)
    go, stay = plan(run_dir, media, tl)
    if go and not dry:  # 先记下来再删，中途断了也查得到
        f, at = Path(obs) / layout(run_dir).cleanup, datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        add_rows(f, [dict(r, at=at) for r in go])
        for r in go:
            (Path(media) / r["file"]).unlink()
    return dict(dry_run=dry, cleared=len(go), mb=round(sum(r["bytes"] for r in go) / 1e6, 1), kept=stay)


def early(source, timeline, run_dir, media, obs, keep=3, dry=False) -> dict:
    """长片还没看完、硬盘又紧时，由管空间的人运行：删掉早就交了卷的窗的普通拼图。看片的 AI 不用管。

    只碰 sheets 里按窗取的图，而且每一格都有取图记录、出图在那一窗交卷之前。最近交卷的 keep 窗不动。
    嘴形图、比脸图、人脸册图、回看图、声音和底稿都不碰。source 要给完整的片子，不是逐窗放出来的那份。"""
    if keep < 1:
        raise HarnessError("至少留最近一窗：刚交卷时还可能回头看一眼", "BAD_ARGUMENT")
    tl, d = load_json(timeline), Path(media) / "sheets"
    if tl["sha256"] != load_json(Path(run_dir) / "workplan.json")["source_sha256"]:
        raise HarnessError("时间表与计划不是同一片源", "SOURCE_MISMATCH")
    done = {r["win_id"]: datetime.datetime.fromisoformat(r["at"]).timestamp() for r in read_jsonl(Path(run_dir) / "coverage.jsonl") if r["status"] == "done"}
    old = dict(sorted(done.items(), key=lambda x: x[1])[:-keep])
    index = {}
    for r in read_jsonl(d / INDEX) if (d / INDEX).exists() else ():
        index.setdefault(r["sheet"], []).append(r)
    go = []
    for p in sorted(d.glob("*.png")):
        cells = index.get(p.name) or [{}]
        wins = {c.get("win_id") for c in cells}
        if p.is_symlink() or len(wins) != 1 or not wins <= set(old) or any(c.get("source_id") != tl["source_id"] for c in cells):
            continue
        if p.stat().st_mtime < old[min(wins)]:
            go.append(dict(file=str(p.relative_to(media)), bytes=p.stat().st_size, sha256=file_sha(p), index=str((d / INDEX).relative_to(media)), cells=cells))
    if go and not dry:
        if not Path(source).is_file() or file_sha(source) != tl["sha256"]:
            raise HarnessError("片源不在，或和登记时不一样，删了就画不回来，不清", "SOURCE_MISMATCH")
        f, at = Path(obs) / layout(run_dir).early_cleanup, datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        add_rows(f, [dict(r, at=at) for r in go])  # 取图记录一起抄下，图删了也照样能重画
        for r in go:
            (Path(media) / r["file"]).unlink()
    return dict(dry_run=dry, cleared=len(go), mb=round(sum(r["bytes"] for r in go) / 1e6, 1), windows=len(old), kept_latest=keep)

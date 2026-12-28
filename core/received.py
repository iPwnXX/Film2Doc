"""看片的对话自己收图、收声音时，记清该看哪几张、送了哪些、它说收到了哪些、还缺哪些。只管计划写了 --direct 的，别的走法一概不查。

一份记录里有四种行：drawn 是取图命令画好的主图，due 是另画的嘴形图、比脸图、放大图、回看图，画出来就算要看，sent 是送图程序在展示之前记的（later 是同一批里还没轮到的），seen 是对话回报真的收到的。
送了不算收到：对话工具一次带回的东西有上限，超了会丢掉图。没回报的一律算没看到，交卷时退回。
认图只认内容指纹，不认文件名：重画过、换了内容，就要重新送、重新看。程序只核对回报，证明不了真的看懂、听清。"""
import datetime
import json
from pathlib import Path

from .common import HarnessError, file_sha, read_jsonl, sealed

FILE = "received.jsonl"


def rows(run, win) -> list[dict]:
    f = Path(run) / FILE
    return [r for r in (read_jsonl(f) if f.exists() else ()) if r["win"] == win]


def add(run, row) -> dict:
    if sealed(run):
        raise HarnessError("底稿已经封存，不再登记送看和回报。只是核对，直接看图就行", "SEALED")
    row = dict(at=datetime.datetime.now().astimezone().isoformat(timespec="seconds")) | row
    with (Path(run) / FILE).open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def state(log, dur) -> dict:
    """这一窗收到哪一步了：该看的主图、送过的图里还缺哪几张，确认听到的是哪几截。log 是这一窗的记录，dur 是现在的窗长。"""
    draws = [r for r in log if r["state"] == "drawn"]
    now, ever = draws[-1] if draws else None, {s["sha256"] for r in draws for s in r["sheets"]}
    want, sound = {s["sha256"]: s["name"] for s in now["sheets"]} if now else {}, []
    extra, size = {}, {}  # 主图以外的，如嘴形图：画了没送的、一批里还没轮到送的，都算要看。同一个位置上的，以最后登记的内容为准
    for r in log:
        if r["state"] == "due":
            extra |= {s["file"]: s for s in r["sheets"]}
            size |= {s["sha256"]: s["cells"] for s in r["sheets"]}
        if r["state"] == "sent":
            extra |= {s["file"]: s for s in [*r["sheets"], *r.get("later", ())] if s["sha256"] not in ever}
        if r["state"] == "sent" and r["sound"] and r["silent"] or r["state"] == "seen" and r["heard"]:
            sound.append([r["start_ms"], r["end_ms"]])
    want |= {s["sha256"]: s["name"] for s in extra.values()}
    got = {s["sha256"] for r in log if r["state"] == "seen" for s in r["sheets"]}
    return dict(owe=[s for s in extra.values() if s["sha256"] not in got], sheets=sorted(n for h, n in want.items() if h in got), missing=sorted(n for h, n in want.items() if h not in got),
                sound=sorted(sound), frames=sum(s["cells"] for s in now["sheets"]) if now else 0, close=sum(size.get(s["sha256"], 0) for s in extra.values() if s["sha256"] in got), main=bool(now), stale=bool(now) and now["win_ms"] != dur)


def home(g, win) -> str:
    """另画的图算在哪一窗：看片途中是正在看的那一窗，全部看完以后是 win；win 不是这部片子的，算最后一窗。"""
    return g.next_win() or (win if win in g.wins else list(g.wins)[-1])


def lost(g, win) -> set[str]:
    """登记过、还没确认看到，文件却丢了或坏了的图名。"""
    wid = home(g, win)
    owe = state(rows(g.dir, wid), g.wins[wid]["local_dur_ms"])["owe"] if g.plan.get("direct") else ()
    return {Path(s["file"]).stem for s in owe if not Path(s["file"]).is_file() or file_sha(s["file"]) != s["sha256"]}


def due(g, win, sheets) -> dict:
    """另画的图登记成要看的，返回该怎么送看的提醒。g 是打开着的底稿。封存以后画的只供核对，不登记。"""
    if not g.plan.get("direct") or not sheets or sealed(g.dir):
        return {}
    now, wid = g.next_win(), home(g, win)
    add(g.dir, dict(state="due", win=wid, sheets=[dict(name=Path(f).name, sha256=h, file=str(Path(f).resolve()), cells=n) for f, h, n in sheets]))
    return dict(send=f"用送图程序送看，win 写 {wid}，看到了用 received 回报；没回报的，{'这一窗交不了卷' if now else '封存不了'}。不要自己直接打开：丢了图，程序不知道")


def confirm(run, win, n, got, heard) -> dict:
    """记下对话说自己收到了什么。只认那一次真送过的。"""
    r = next((r for r in rows(run, win) if r["state"] == "sent" and r["n"] == n), None)
    if r is None:
        raise HarnessError(f"{win} 没有第 {n} 次送出的记录", "NOT_SENT")
    names = {Path(x).name for x in got}
    if odd := sorted(names - {s["name"] for s in r["sheets"]}):
        raise HarnessError(f"第 {n} 次没有送过这几张：{odd}", "NOT_SENT")
    if heard and (not r["sound"] or r["silent"]):
        raise HarnessError(f"第 {n} 次没有送声音，不能写听到了", "NOT_SENT")
    return add(run, dict(state="seen", n=n, win=win, start_ms=r["start_ms"], end_ms=r["end_ms"], heard=bool(heard),
                         sheets=[s for s in r["sheets"] if s["name"] in names], missing=[s["name"] for s in r["sheets"] if s["name"] not in names]))


def check(s, gaps, sound=True) -> list[tuple[str, str]]:
    """交卷时查。s 是 state 的结果，gaps 是没确认听到的几截，sound 为假是这一窗本来就不用听。"""
    out = []
    if not s["main"]:
        out.append(("SHEET_UNSEEN", "这一窗的主图还没有取过。先用 cutsheet 取图，再送，看到了逐张回报"))
    elif s["stale"]:
        out.append(("SHEET_UNSEEN", "这一窗延长过，拼图还是延长以前的。重新用 cutsheet 取图、送看、回报"))
    if s["missing"]:
        out.append(("SHEET_UNSEEN", f"这几张图没有确认看到（重画过的要重新看）：{s['missing']}。单独补送，看到了用 received 回报。嘴形图、比脸图丢了或坏了，先用 redraw 按原编号画回来，不要另画新的"))
    if sound and gaps:
        out.append(("SOUND_UNCONFIRMED", f"这几截声音没有确认听到（局部毫秒）：{gaps}。补送，听到了用 received 回报；反复都听不到，按规则写 no_audio"))
    return out

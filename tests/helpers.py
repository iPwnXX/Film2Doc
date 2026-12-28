"""测试公共件：合成素材、合成答卷、可在任意写入点自杀的工作进程。"""
import copy
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from core import common, gates, workplan  # noqa: E402

REAL = ROOT.parent / "no-internal-data"


def ff(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *map(str, args)], check=True)


def make_source(d: Path, seconds=24) -> Path:
    """持续变化的画面 + 起伏的粉噪声：任何一刻都与别处不同，便于验证对齐。"""
    p = d / "src.mp4"
    ff("-f", "lavfi", "-i", f"gradients=s=320x240:r=25:speed=0.06:seed=3:n=5:d={seconds}",
       "-f", "lavfi", "-i", f"anoisesrc=seed=7:color=pink:amplitude=0.5:r=48000:d={seconds}", "-af", "tremolo=f=0.7:d=0.6",
       "-c:v", "libx264", "-preset", "veryfast", "-g", "50", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", p)
    return p


def make_gappy(d: Path, src: Path) -> Path:
    """两段素材按时间戳拼接，10.0–10.2 秒之间音画皆无 —— 与 S01 断口的成因相同。"""
    p = d / "gappy.mkv"
    enc = ("-c:v", "libx264", "-preset", "veryfast", "-bf", "0", "-c:a", "pcm_s16le")
    ff("-i", src, "-t", 10, *enc, d / "ga.mkv")
    ff("-ss", 10.2, "-i", src, *enc, d / "gb.mkv")
    (d / "list.txt").write_text(f"file '{d / 'ga.mkv'}'\nduration 10.2\nfile '{d / 'gb.mkv'}'\n")
    ff("-f", "concat", "-safe", "0", "-i", d / "list.txt", "-c", "copy", p)
    return p


def fake_source(duration_ms):
    return dict(source_id="T", sha256="0" * 64, duration_ms=duration_ms)


def make_plan(channel="openai-responses", duration_ms=478_000, anchors=(), offset=0, **k):
    ix = None
    if channel == "gemini-antigravity":
        t = list(range(0, duration_ms, 40))
        ix = dict(t=t, cum=list(range(0, 4000 * len(t) + 1, 4000)), keys=t[::50])
    return workplan.build(fake_source(duration_ms), channel, anchors=anchors, index=ix, **k)


MODEL = dict(time_source="model", tol_ms=200)
SPEECH = dict(speaker_id="unknown", speaker_note="合成素材里没有真人", visibility="off", kind="dialogue", **MODEL)


def truth(duration_ms, step=9_300):
    """全片真值事件：首尾相接的镜头 + 互不相同的台词 + 声音。"""
    out, words = [], "alpha bravo cedar delta ember frost grove haven ivory joker kettle lemon mango noble ocean piano quartz raven solar tiger".split()
    for i, a in enumerate(range(0, duration_ms, step)):
        b = min(duration_ms, a + step)
        out.append(dict(track="shot", start_ms=a, end_ms=b, observation=f"镜头{i}", **MODEL))
        w = [words[(i * p + q) % len(words)] for p, q in ((3, 1), (7, 2), (11, 5), (13, 8))]
        out.append(dict(track="speech", start_ms=a + 700, end_ms=min(b, a + 6_100), text=" ".join(w) + f" {i}", **SPEECH))
    return out


def reads_for(plan, win):
    dur = win["local_dur_ms"]
    r = dict(start_ms=0, end_ms=dur, status="completed", modalities=["audio"] + (["frames"] if "video" in plan["need"] else []))
    if plan["receipt"] == "measured":
        k = plan["pcm"]["rate"] * plan["pcm"]["channels"] * plan["pcm"]["width"]
        r["audio"] = dict(start_ms=0, bytes=round(dur * k / 1000))
        if "video" in plan["need"]:
            r["frame_times_ms"] = [i * 1000 / win["fps"] for i in range(win["expect_frames"])]
    else:
        r["frame_count"] = win["expect_frames"]
    return [r]


def good(plan, win, events=None, jitter=0):
    """一份合格答卷：事件取自真值，换成局部毫秒并在窗口边缘截断。"""
    org, dur, ev = win["media_start_ms"], win["local_dur_ms"], []
    for e in truth(plan["range_ms"][1]) if events is None else events:
        a, b = max(0, e["start_ms"] - org), min(dur, e["end_ms"] - org)
        if b - a < 200:
            continue
        ev.append(dict(e, start_ms=min(a + jitter, dur - 1) if a else 0, end_ms=min(b + jitter, dur)))
    for x in win["anchors"]:
        ev.append(dict(track="sound", start_ms=x["local_ms"], end_ms=min(dur, x["local_ms"] + 500), observation="音乐停止", kind="music", loudness="clear", diegetic="unknown", time_source="anchor", tol_ms=100, anchor_ids=[x["anchor_id"]]))
    ev.sort(key=lambda e: e["start_ms"])
    return dict(win_id=win["win_id"], story=dict(so_far="合成素材里只有渐变色块和噪声", no_change="合成素材没有剧情"), plan_sha256=plan["plan_sha256"], status="completed", reads=reads_for(plan, win), events=ev,
                anchors=[dict(anchor_id=x["anchor_id"], action="confirm", before=f"p01 近景，第 {i} 种姿势 {'甲乙丙丁'[i % 4]}", after=f"p02 全景，{'戊己庚辛'[i % 4]}") for i, x in enumerate(win["anchors"])])


def send(g, s, smap=None):
    """像真实流程那样交一窗：轮到它就先出卡再交。"""
    if g.next_win() == s["win_id"]:
        g.issue(s["win_id"])
    s = s | dict(people=[p | dict(face_ref=[]) if p.get("same_as") and "face_ref" not in p else p for p in s.get("people", [])])  # 没说靠脸认的，就当靠声音或台词
    return g.submit(s, smap)


def seal(run, name="./") -> Path:
    """在底稿旁边放一份真的校验清单；name 是文件名前面写什么。"""
    f = Path(run).parent / "03_封存/校验清单.sha256"
    common.atomic_write(f, "".join(f"{common.file_sha(x)}  {name}{x.relative_to(run)}\n" for x in sorted(Path(run).rglob("*")) if x.is_file() and x.name != ".lock"))
    return f


def person(i, **k):
    """一条只有外貌称呼的登记。"""
    return dict(name=f"路人{i}", level="look", type="person") | k


def codes(v, level=None):
    return {i["code"] for i in v["issues"] if level in (None, i["level"])}


# ---------------------------------------------------------------- 断点恢复用的工作进程

def worker(run_dir, kill_at, mode):
    """把待办窗口依次交卷；第 kill_at 次写文件时用 SIGKILL 杀死自己。mode=half 写半截再死，after 改名后立刻死。"""
    real, n = common.atomic_write, 0

    def deadly(path, data):
        nonlocal n
        n += 1
        if n != kill_at:
            return real(path, data)
        if mode == "half":
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            raw = data if isinstance(data, bytes) else data.encode()
            path.with_name(f".{path.name}.tmp").write_bytes(raw[:len(raw) // 2])
        else:
            real(path, data)
        os.kill(os.getpid(), signal.SIGKILL)

    common.atomic_write = gates.atomic_write = deadly
    with gates.Ledger(run_dir) as g:
        for p in g.pending():
            w = g.wins[p["win_id"]]
            send(g, good(g.plan, w))
    print(n)


def spawn(run_dir, kill_at=0, mode="half"):
    return subprocess.run([sys.executable, str(HERE), str(run_dir), str(kill_at), mode], capture_output=True, text=True)


def snapshot(run_dir):
    """可比对的最终产物：四轨原文 + 去掉时刻与尝试次数的覆盖记录。"""
    d = Path(run_dir)
    cov = [{k: v for k, v in json.loads(x).items() if k not in ("at", "attempt")} for x in (d / "coverage.jsonl").read_text().splitlines()]
    return {t: (d / "tracks" / f"{t}.jsonl").read_text() for t in gates.TRACKS}, cov


clone = copy.deepcopy

if __name__ == "__main__":
    worker(sys.argv[1], int(sys.argv[2]), sys.argv[3])

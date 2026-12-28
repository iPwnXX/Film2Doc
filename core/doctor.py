"""看片前先查这台电脑缺什么。只读环境，不安装、不送任何影片内容。

运行：python3 -m core.doctor --ai 用谁看片，写 codex、gemini（Antigravity 里的）或 claude。不写就查 codex 和 gemini，有一家能用就行。
必需的缺了，看片跑不起来，退出码是 1；可选的缺了，只写明少了哪一步。
"""
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROWS = "必需 看片要用 可选".split()


def ask(*cmd, timeout=20) -> str | None:
    """跑一条查版本的命令，拿它的输出；没装、出错或太久没回都返回 None。"""
    try:
        r = subprocess.run([str(c) for c in cmd], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (r.stdout + r.stderr).strip() if r.returncode == 0 else None


def has(python, *modules) -> bool:
    return Path(python).exists() and ask(python, "-I", "-c", "import " + ", ".join(modules), timeout=120) is not None


def codex() -> tuple[bool, str]:
    known = Path("/opt/homebrew/bin/codex")  # 找的先后和听音程序 listen.py 一样
    exe = os.environ.get("OAA_CODEX") or (known if known.exists() else shutil.which("codex"))
    if not exe:
        return False, "没找到 codex 命令"
    login = ask(exe, "login", "status")
    if not login or "using ChatGPT" not in login:
        return False, "找到了，但没有用 ChatGPT 账号登录"
    return True, ask(exe, "--version") or "版本没查到"


def gemini() -> tuple[bool, str]:
    known = Path.home() / ".local/bin/agy"
    exe = shutil.which("agy") or (known if known.exists() else None)
    if not exe:
        return False, "没找到 agy 命令"
    models = ask(exe, "models", timeout=60)  # 只列模型名，不提问、不花额度；没登录列不出来。这一步 agy 自己会联网
    if not models or "gemini" not in models:
        return False, "找到了，但列不出 Gemini 模型：没登录，或这会儿连不上网"
    return True, ask(exe, "--version") or "版本没查到"


LOGIN = "装 Codex 命令行，再运行 codex login，用自己的 ChatGPT 账号登录"
AIS = dict(codex=("Codex", codex, LOGIN),
           gemini=("Gemini（Antigravity）", gemini, "装 Antigravity 命令行，再运行 agy login，用自己的谷歌账号登录"),
           claude=("替 Claude 听声音的 Codex", codex, LOGIN))  # Claude 听不了声音，现在只备好了请 Codex 听的程序


def check(space=None, ai=None) -> list[dict]:
    """ai 是用哪家看片，不写就查 codex 和 gemini。每样东西一行：叫什么、要不要紧、有没有、查到什么、缺了影响哪一步、怎么装。"""
    out = []

    def row(name, need, ok, found, without, fix):
        out.append(dict(name=name, need=need, ok=bool(ok), found=found, without=without, fix=fix))

    row("系统", "必需", sys.platform in ("darwin", "linux"), platform.system(), "Windows 上跑不了，程序用到了它没有的文件锁", "换 Mac 或 Linux")
    row("Python", "必需", sys.version_info >= (3, 12), platform.python_version(), "程序打不开", "装 Python 3.12 或更新的版本")
    try:
        import yaml
        row("PyYAML", "必需", True, yaml.__version__, "", "")
    except ImportError:
        row("PyYAML", "必需", False, "没装", "读不了配置，建不了看片计划", "python3 -m pip install PyYAML")
    for exe in ("ffmpeg", "ffprobe"):
        v = ask(exe, "-version")
        row(exe, "必需", v, v.split()[2] if v else "没找到", "读不了影片，切不了段", "Mac：brew install ffmpeg；Linux：用系统的包管理器装 ffmpeg")
    free = shutil.disk_usage(space or Path.cwd()).free / 1e9
    row("硬盘空间", "必需", free >= 5, f"剩 {free:.0f} GB", "看到一半可能写不下。长片用得更多", "腾出至少 5 GB")

    if any(not x["ok"] for x in out if x["name"] == "PyYAML"):
        return out  # 下面几样要先读得了底座自己的文件
    from . import cast, cut_anchors, music_anchors, speech_times
    row("PySceneDetect", "可选", has(cut_anchors.SCENE_PY, "scenedetect", "cv2", "numpy"), str(cut_anchors.SCENE_PY), "cutanchors 会报错停下。先不装也能看：不运行它，plan 去掉 --cuts 和 --anchors，换镜头由看片的 AI 自己找",
        "python3 -m venv ~/.venvs/scenedetect && ~/.venvs/scenedetect/bin/pip install 'scenedetect==0.7.4' opencv-python-headless numpy")
    whisper = shutil.which("whisper-cli")
    row("Whisper 转写", "可选", whisper and speech_times.MODEL.exists(), "命令" + ("有" if whisper else "没有") + "，模型" + ("有" if speech_times.MODEL.exists() else "没有"),
        "没有本机转写，切窗口可能切断句子，台词时间也没有第二份对照", f"装 whisper.cpp，再把模型 ggml-large-v3-turbo.bin 放到 {speech_times.MODEL.parent}")
    got = {k: AIS[k][1]() for k in ([ai] if ai else ("codex", "gemini"))}
    for k, (ok, found) in got.items():  # 没指定哪家时，有一家能用，另一家就是可选
        spare = not ok and any(o for o, _ in got.values())
        row(AIS[k][0], "可选" if spare else "看片要用", ok, found, "不能用它看片，另一家能用就不要紧" if spare else "没有能看画面、听原声的 AI。只看画面和字幕不算听过", AIS[k][2])
    row("pyannote 声音比对", "可选", cast.voice_ready() and has(cast.VOICE_PY, "pyannote.audio"), str(cast.VOICE_PY), "看完后不能按嗓音核对是不是同一个人，收尾时要写明没比过",
        "单独建一个 Python 环境装 pyannote.audio；模型要先在它的网页上同意使用条件")
    row("Demucs 拆配乐", "可选", has(music_anchors.DEMUCS_PY, "demucs"), str(music_anchors.DEMUCS_PY), "没有配乐变化的提示。默认本来就不开", "单独建一个 Python 环境装 demucs")
    return out


def show(rows) -> str:
    home, lines = str(Path.home()), []
    for need in ROWS:
        lines += [need, *(f"  {'有' if x['ok'] else '缺'}  {x['name']}：{x['found']}" + ("" if x["ok"] else f"\n      影响：{x['without']}\n      办法：{x['fix']}")
                          for x in rows if x["need"] == need)]
    bad = [x["name"] for x in rows if not x["ok"] and x["need"] == "必需"]
    soft = [x["name"] for x in rows if not x["ok"] and x["need"] == "看片要用"]
    lines.append("还不能开始，先补：" + "、".join(bad) if bad else "本机可以备料。向模型交付媒体还缺：" + "、".join(soft) if soft else "基础工具都齐了。可选项缺少时仍能按简易流程建档。收图和听音能力要在对话中实测。")
    return "\n".join(lines).replace(home, "~")


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    ai = argv[argv.index("--ai") + 1:][:1] if "--ai" in argv else [None]
    if not ai or ai[0] not in (None, *AIS):
        print("--ai 后面写 codex、gemini 或 claude")
        return 2
    rows = check(ai=ai[0])
    print(json.dumps(rows, ensure_ascii=False, indent=1).replace(str(Path.home()), "~") if "--json" in argv else show(rows))
    return int(any(not x["ok"] for x in rows if x["need"] == "必需"))


if __name__ == "__main__":
    sys.exit(main())

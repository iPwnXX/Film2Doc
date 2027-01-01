"""Build the licensed example from the same player and record parser as personal projects."""
from pathlib import Path
import hashlib
import shutil

from . import viewer

HERE = Path(__file__).resolve().parent
DOC = HERE / "sprite-fright.md"
VIDEO = "sprite-fright.mp4"
VIDEO_SHA256 = "85af52d5f82976256d5f091aea4cf276a3d8599d14d36bae5d51e43a9acfd076"


PLAYBACK_SHA256 = "327c0edca97596c6e7e64d6fa2a63ae5ccd941ebd18d452922dbc9d0263d2705"


def verified(path, *, original=False):
    with Path(path).open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return digest == VIDEO_SHA256 if original else digest == PLAYBACK_SHA256


def render(doc, page, video=None, lang="zh", *, layout="local"):
    # All links are fixed package paths. No file names from user input enter the template.
    links = {
        "local": ("", Path(doc).name, ""),
        "source": ("", "../film2doc/sprite-fright.md", "../assets/scene.jpg"),
        "home": ("", "demo/final.md", "demo/cover.jpg"),
        "player": ("../", "final.md", "cover.jpg"),
    }
    root, text, poster = links[layout]
    extras = (HERE / "showcase.html").read_text(encoding="utf-8")
    links_html = ''
    if layout != "local":
        links_html = (f'<a data-guide href="{root}workflow.html"><span class="zh">建档过程</span><span class="en">Method</span></a>'
                      f'<a data-guide href="{root}play.html"><span class="zh">上手指南</span><span class="en">Guide</span></a>')
    if layout in ("home", "player"):
        links_html += f'<a href="{root}Film2Doc.zip" download><span class="zh">源码 ↓</span><span class="en">Source ↓</span></a>'
    extras = extras.replace("<!--guide-->", links_html).replace("__RECORD__", text)
    if layout in ("home", "player") and video and verified(video):
        extras = extras.replace('id="showcase"', 'id="showcase" data-packaged')
    viewer.build(doc, page, video, "Sprite Fright", lang, showcase=(extras, poster))


def demo(out, lang="zh", video=None):
    out = Path(out).expanduser().resolve()
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"Choose an empty directory: {out}" if lang == "en" else f"请打开已有 index.html，或用 --out 选空目录。{out}")
    if video is None:
        # A ZIP can be extracted alongside the demo, or inside its Demo folder.
        for path in (Path("demo") / VIDEO, Path("../demo") / VIDEO, Path("../Demo/demo") / VIDEO):
            if path.is_file() and verified(path):
                video = path
                break
    if video is not None:
        video = Path(video).expanduser().resolve(strict=True)
        if not video.is_file():
            raise ValueError("Please select a local video." if lang == "en" else "请选择本机影片文件。")
    out.mkdir(parents=True, exist_ok=True)
    from core.output import LAYOUTS
    doc = out / LAYOUTS[lang].document
    shutil.copyfile(DOC, doc)
    render(doc, out / "index.html", video, lang)
    if lang == "en":
        print("This existing archive has Chinese notes and original dialogue. Choose a matching movie for playback.")
    elif not video:
        print("可直接查阅档案。播放需要同版影片，解压 Film2Doc-Demo.zip 或在回看页选片。"
              " Search is ready. For playback, extract the demo ZIP or choose your local copy.")

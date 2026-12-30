"""Make a single offline file. Only a relative link (never the media bytes) is optional."""
import json
import os
from pathlib import Path
from urllib.parse import quote
from .records import read


def build(doc, out, video=None, title="Film2Doc", lang="zh", *, showcase=None):
    doc, out = Path(doc).expanduser(), Path(out).expanduser()
    if out.suffix.lower() != ".html":
        raise ValueError("Save the player as .html." if lang == "en" else "请用 .html 作为回看页的扩展名。")
    data = read(doc, lang)
    link = ""
    if video:
        video = Path(video).expanduser().resolve(strict=True)
        if not video.is_file():
            raise ValueError("Select a readable local video." if lang == "en" else "需要本机可读的视频文件。")
        link = quote(os.path.relpath(video, out.parent.resolve()).replace(os.sep, "/"), safe="/")
    data.update(title=title, video=link, lang=lang)
    # No HTML from a film or transcript is executable. User strings are JSON
    # escapes here and DOM text nodes in the page, even for </script> in dialogue.
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    base = Path(__file__).parent
    page = (base / "player.html").read_text(encoding="utf-8")
    for filename in ("player.css", "player.js"):
        page = page.replace("/*" + filename + "*/", (base / filename).read_text(encoding="utf-8"))
    if showcase:
        extra, poster = showcase
        page = page.replace("<body>", '<body class="featured">' + extra)
        css = (base / "showcase.css").read_text(encoding="utf-8")
        js = (base / "showcase.js").read_text(encoding="utf-8")
        page = page.replace("</style>", css + "</style>")
        page = page.replace("/*optional-feature*/", js)
        if poster:
            page = page.replace("img-src data:", "img-src 'self' file: data:")
            page = page.replace('<video id="video"', f'<video id="video" poster="{poster}"')
    page = page.replace("__FILM_DATA__", payload)
    out.parent.mkdir(exist_ok=True, parents=True)
    with out.open("x", encoding="utf-8") as f:
        f.write(page)
    if lang == "en":
        print(f"{out} · {len(data['rows'])} records. The page contains the archive text."
              + (" Linked media uses a relative path." if link else " Select your source locally."))
        if data["pending"]:
            print("Some revisions did not apply. Check the document header.")
        return
    print(f"{out}  ·  {len(data['rows'])} 条 / records  {data['stats']}")
    print("此页含稿件内容，请妥善保管。" + ("已写入影片相对路径，移动后可重新选片。" if link else "未写入片源路径。打开后在本机选片。"))
    if data["pending"]:
        print("原稿中有没套上的修订。请先回到稿头核对。")

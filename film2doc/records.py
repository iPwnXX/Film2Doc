"""Read the exported Markdown itself. No database, model or working directory needed."""
from __future__ import annotations
import re
from collections import Counter
from pathlib import Path

TRACKS = {"镜头": "shot", "画面": "visual", "台词": "speech", "声音": "sound"}
TIME = r"\d+:[0-5]\d:[0-5]\d\.\d{3}"
RECORD = re.compile(rf"^- ([^｜]+)｜({TIME})–({TIME})｜([^｜]+)｜(.*)$")
NOTES = re.compile(r"｜(?=【(?:改过 |封存后补的 |后来揭晓[： ]))")


def millis(value: str) -> int:
    """Accept decimal seconds, MM:SS or H:MM:SS.sss."""
    if not re.fullmatch(r"(?:\d+:){0,2}\d+(?:\.\d{1,3})?", value):
        raise ValueError(f"时间 {value!r} 无法识别。请用秒数或 0:01:23.450。")
    whole, _, decimal = value.partition(".")
    n = 0
    for i, part in enumerate(whole.split(":")):
        if i and int(part) >= 60:
            raise ValueError(f"请检查时分秒 {value!r}")
        n = 60 * n + int(part)
    return n * 1000 + int(decimal.ljust(3, "0"))


def tc(ms: int) -> str:
    seconds, sub = divmod(ms, 1000)
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}.{sub:03d}"


def read(path: Path) -> dict:
    text = Path(path).read_text(encoding="utf-8-sig")
    claim = re.search(r"(?m)^- 共 (\d+) 条记录", text)
    rows, sections, warnings, seen, h = [], {}, [], set(), None
    late = False
    for number, line in enumerate(text.splitlines(), 1):
        if line == "# 看完全片才知道的":
            late = True
            continue
        if line.startswith("## "):
            h = line[3:].split("｜")[0]
            continue
        if line.startswith("- 没有听到声音：") or "没看到或没听到的局部毫秒：" in line:
            warnings.append(f"{h} {line[2:]}")
        if line.startswith(("- **核查程度：", "- **引用前请留意：")):
            warnings.append(line.removeprefix("- ").replace("**", ""))
        if late and h and line.startswith("- "):
            sections.setdefault(h, []).append(line[2:])
            continue
        if not (m := RECORD.match(line)):
            continue
        rid, begin, end, kind, rest = m.groups()
        track = TRACKS.get(kind.split(" ", 1)[0])
        a, b = millis(begin), millis(end)
        if not track or rid in seen or b < a:
            raise ValueError(f"第 {number} 行类别、编号或时间异常。请核对原稿。")
        seen.add(rid)
        main, *notes = NOTES.split(rest)
        fields = main.split("｜")
        # Keep the complete line, including uncertainty and changes. The compact
        # view can be shorter than the text if someone wrote a literal divider.
        body = fields[0]
        uncertain = any(f.startswith(("拿不准：是", "拿不准的说明：")) for f in fields[1:])
        rows.append(dict(id=rid, a=a, b=b, k=track, kind=kind, text=body, details=main,
                         note="｜".join(notes), uncertain=uncertain, line=number))
    if not claim or not rows or len(rows) != int(claim[1]):
        expected = claim[1] if claim else "没有写明"
        raise ValueError(f"需要完整的 最终稿.md。稿头记录数 {expected}，读出 {len(rows)} 条，未生成不完整的结果。")
    rows.sort(key=lambda r: (r["a"], r["b"], r["line"]))
    return dict(rows=rows, stats=dict(Counter(r["k"] for r in rows)), sections=sections,
                warnings=warnings, pending="## 没套上的修订" in text.splitlines())


def matches(data, terms, track=None, before=None, all_words=False):
    test = all if all_words else any
    needles = [t.casefold() for t in terms]
    for r in data["rows"]:
        if track and r["k"] != track or before is not None and r["b"] > before:
            continue
        s = (r["id"] + " " + r["kind"] + " " + r["details"]).casefold()
        if not needles or test(t in s for t in needles):
            yield r

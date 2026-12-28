"""收尾时把全片总述重写一遍：程序把要紧事和逐段总述理成一份材料，看片的 AI 读完再写。

边看边写的总述一段段往下压，早先的要紧事会被挤掉。原来的总述留在 story.json，一个字不动；新的另存 summary.json。
"""
import re
from pathlib import Path

from .common import load_json, read_jsonl
from .schema import TRACKS, UNKNOWN, role

NAME = "summary.json"
FIELDS = ("summary", "sound_picture", "basis", "added", "dropped")
SHAPE = '{"summary": "全片总述", "sound_picture": "声音和画面怎么一起讲故事，没有就留空", "basis": [{"what": "总述或声画那句里的哪件事", "ms": [记录里的毫秒]}], "added": ["原来的总述没有、这次补上的"], "dropped": ["原来的总述有、这次略掉的，和理由"]}'
HOW = f"""现在只做一件事：把全片的总述重写一遍。原来的总述是边看边往下压的，可能丢了早先的要紧事，也可能堆得太长。

先把材料从头到尾读一遍，一页读不完就接着读，不要凭印象写。材料里有原来的总述、看片时标的要紧事（带时间）、解开和没解开的疑问、中途改过的判断、和前情对过的结果，还有逐段总述。拿不准时，去 $RUN/tracks 查镜头、画面、台词、声音四份逐条记录，或用 recall 搜。

怎么写：
1. 逐段总述是当时写的，看错的也留着。下面附了“后来改过”的，以改后的为准；后面几段可能还带着同样的错。
2. 写给没看过这部片的人。读完要知道：发生了什么，前后因果怎么接上，结局和开头有什么关系。
3. 先定哪些事少了它后面就讲不通，这些一定要在。其余的该略就略，不要写成流水账。长短由内容定。
4. 后面的内容让前面有了新的意思，就在总述里接上。
5. 记录里写“多半”“推断”“看不出”的，照样保留把握，不要写成确定的事。没认出是谁说的，不要写成某种身份的人。记录里没有的不要写，也不要用你对这部片的印象去补。
6. 另写一两句：这部片的声音和画面是怎么一起讲故事的。要有记录里的具体地方作依据。看不出有什么特别的配合，就留空，不要硬写。
7. 称呼用记录里最后定下的。
8. basis 照总述的顺序写，每句都附上记录里的时间。时间是原片毫秒，材料和 tracks 里的数字直接抄，不用换算。

写成一个文件，用 summary --file 交：
{SHAPE}
原来的总述不会动，新的另存一份。要改就整份再交一次。"""


def _sentences(text) -> list[str]:
    return [s.strip() for s in re.findall(r"[^。！？!?\n]+[。！？!?]*[”」』]*", str(text or "")) if s.strip()]


PLAIN = dict(observation="", text="原话", speaker_id="说话人", candidates="可能是", speaker_note="说话人备注", uncertain_note="拿不准的说明", scene="场景", tone="语气", lyrics="歌词")


def later(d, book) -> dict[str, list[str]]:
    """看完以后用修订改过的，按那条记录所在的窗排好。只照抄原来写什么、改成什么、为什么，不判断概述受没受影响。"""
    f, out = d / "revisions.jsonl", {}
    if not f.exists():
        return out
    rows = {e["id"]: e for t in TRACKS if (d / f"tracks/{t}.jsonl").exists() for e in read_jsonl(d / f"tracks/{t}.jsonl")}
    name = lambda v: "、".join(map(name, v)) if isinstance(v, list) else book.get("labels", {}).get(book.get("alias", {}).get(v, v), v)
    for r in read_jsonl(f):
        e = rows.get(r.get("target_id"))
        if not e or r.get("adopt") is False:
            continue
        new = r.get("after") or {}
        old = e | dict(speaker_id=f"[{role(e)}]") if role(e) else e
        quote = lambda v: "不知道" if v == UNKNOWN else f"“{name(v)}”" if v else "空着"
        say = [f"{PLAIN[k]}{'：' if PLAIN[k] else ''}原来{quote(old.get(k))}，改成{quote(new[k])}" for k in PLAIN if k in new and new[k] != e.get(k)]
        if r["op"] != "edit":
            say = [f"“{e.get('observation') or e.get('text')}”这条" + ("撤掉了" if r["op"] == "retract" else "并进了另一条")]
        elif n := len((r.get("ext") or {}).get("split") or ()):
            say.append(f"这个镜头拆成 {n + 1} 个")
        if say:  # 只改了时间、依据这类的，和总述无关
            out.setdefault(e["win_id"], []).append(f"  - 后来改过（{round(e['start_ms'])}）：{'；'.join(say)}。理由：{r.get('reason')}")
    return out


def material(run_dir) -> str:
    """总述一段段改写，大半和上一段相同，长片全印有几十万字。每句只在头一次出现的那一段印，一句不丢。"""
    d = Path(run_dir)
    s, seen, parts = load_json(d / "story.json"), set(), []
    book = load_json(d / "cast.json") if (d / "cast.json").exists() else {}
    fixed = later(d, book)
    at = lambda x: f"（{round(x['ms'])}）" if isinstance(x.get("ms"), (int, float)) else ""
    for r in read_jsonl(d / "understanding.jsonl"):
        new = [x for x in dict.fromkeys(_sentences(r.get("so_far"))) if x not in seen]
        seen.update(new)
        if new or r["win_id"] in fixed:
            parts.append(f"- {r['win_id']}（{r['span_ms'][0]}–{r['span_ms'][1]}）{''.join(new) or '（没有新写的句子）'}")
            parts += fixed.get(r["win_id"], ())
    closed = [f"- {x['what']} → {x['closed'].get('now') or ''}（{x['closed'].get('result')}）{at(x['closed'])}" for x in s.get("closed") or ()]
    echo = load_json(d / "echoes.json").get("echoes", []) if (d / "echoes.json").exists() else []
    spot = lambda p: f"{p['what']}（{p['film_ms'] if 'film_ms' in p else p['win']}）"
    say = {
        "原来的总述": [s.get("so_far") or ""],
        "要紧事": [f"- {x['fact']}{at(x)}" for x in s.get("keys") or ()],
        "解开的疑问": closed,
        "没解开的疑问": [f"- {x['what']}：{x.get('why') or ''}" for x in s.get("open") or ()],
        "中途改过的判断": [f"- 原来：{x.get('was')} → 现在：{x.get('now')}{at(x)}" for x in s.get("changed") or ()],
        "和前情对过的": [f"- {spot(x['now'])} ← {spot(x['before'])}：{x.get('link')}（{x['result']}）" for x in echo if x["result"] in ("same", "likely") and x.get("before")],
        "改过的称呼": [f"- {'、'.join(p['former'])} → {p['name']}" for p in book.get("people", ()) if p.get("former")],
        "逐段总述（每句只印头一次出现的那一段；后来被挤掉的也都在）": parts,
    }
    return "括号里的数字是原片毫秒。\n\n" + "\n\n".join(f"## {k}\n" + "\n".join(v) for k, v in say.items() if v) + "\n"


def check(data, lo, hi) -> list[str]:
    """只查格式和时间在不在片子里，写了什么不管。"""
    if not isinstance(data, dict):
        return [f"写成 {SHAPE}"]
    text, bad = lambda v: isinstance(v, str) and bool(v.strip()), []
    if extra := sorted(set(data) - set(FIELDS)):
        bad.append(f"多了认不出的字段 {extra}")
    if not text(data.get("summary")):
        bad.append("summary 是空的")
    if not isinstance(data.get("sound_picture"), str):
        bad.append("sound_picture 写一两句话；没有特别的配合就写空字符串")
    for k in ("added", "dropped"):
        if not isinstance(data.get(k, []), list) or not all(map(text, data.get(k, []))):
            bad.append(f"{k} 写成一串句子，没有就写 []")
    rows = data.get("basis")
    if not isinstance(rows, list) or not rows:
        bad.append("basis 要写：总述每句依据记录里的哪些时间")
    for n, x in enumerate(rows if isinstance(rows, list) else (), 1):
        ms = x.get("ms") if isinstance(x, dict) else None
        if not isinstance(x, dict) or not text(x.get("what")) or not isinstance(ms, list) or not ms:
            bad.append(f"basis 第 {n} 条要写 what 和 ms（一串原片毫秒）")
        elif wrong := [t for t in ms if isinstance(t, bool) or not isinstance(t, (int, float)) or not lo <= t <= hi]:
            bad.append(f"basis 第 {n} 条的时间 {wrong} 不在这部片 {lo}–{hi} 毫秒里")
    return bad

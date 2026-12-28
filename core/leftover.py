"""收尾时容易忘的三件事：片尾名单抄了却没回头对名字；合并人物以后，正文里还留着合并前的称呼；改了说话人以后，没再和嗓音对一遍。

只列出来，不改字，也不影响能不能封存。片尾没有名单、没有合并过人物的，什么都不印。
"""
import re
from pathlib import Path

from . import cast
from .common import load_json, read_jsonl

TAIL = 0.85  # 片尾名单只在最后这一截里找
CREDIT = re.compile(r"directed by|produced by|producers?\b|written by|edited by|music by|starring|\bcast\b|cinematograph|photography|screenplay|special thanks|导演|導演|编剧|編劇|制片|製片|监制|監製|主演|演员表|演員表|摄影|攝影|剪辑|剪輯|鸣谢|鳴謝|監督|出演|감독|출연|réalis|\bregie\b|direcci[oó]n", re.I)
NAME = re.compile("名字|人名")
TRACKS = ("shot", "speech", "visual", "sound")


def voices(run_dir) -> list[dict]:
    """用修订改过说话人的句子，拿比嗓音时留下的分数再对一遍，列出对不上的。没比过嗓音、太短没有分数的，不列。"""
    d = Path(run_dir)
    f = d / "voice_guess.json"
    scores = (load_json(f).get("scores") or {}) if f.exists() else {}
    if not scores or not (d / "cast.json").exists():
        return []
    book = load_json(d / "cast.json")
    new, out, name = cast.revised(d, book), [], lambda i: book["labels"].get(i, i)
    for e in read_jsonl(d / "tracks/speech.jsonl"):
        if e["id"] in new and new[e["id"]]["speaker_id"] in book["labels"] and (x := cast.unlike(e | new[e["id"]], scores.get(e["id"]) or [])):
            out.append(dict(id=x["id"], ms=x["ms"], text=x["text"], speaker=name(x["speaker_id"]), own=x["own"], like="、".join(f"{name(y['who'])} {y['score']}" for y in x["like"][:2])))
    return out


def collect(run_dir) -> dict:
    d = Path(run_dir)
    rows = [e for t in TRACKS if (d / f"tracks/{t}.jsonl").exists() for e in read_jsonl(d / f"tracks/{t}.jsonl")]
    a, b = load_json(d / "workplan.json")["range_ms"]
    out = {}
    roll = [e for e in rows if e["track"] == "visual" and e.get("kind") == "on_screen_text" and e["start_ms"] >= a + (b - a) * TAIL and CREDIT.search(e.get("text") or "")]
    if roll:
        vague = [dict(id=e["id"], ms=e["start_ms"], text=e.get("text"), note=n) for e in rows if e["track"] == "speech" and NAME.search(n := " ".join(str(e[k]) for k in ("uncertain_note", "speaker_note") if e.get(k)))]
        out["credits"] = dict(rows=[e["id"] for e in roll], unsure_names=vague,
                              do="片尾名单已经抄了，回头对一遍前面没听准的名字（unsure_names 是程序按备注找的，可能不全），还有只听到小名、没弄清是谁的。当时就说到、只是没听准的，用修订改准，写明依据是片尾名单；当时还不知道是谁的，前面不动，写进总述；只是名字像、没有别的依据，写“多半是”；角色名是称谓、职业、形容或绰号，又和片中交代的、演出来的对得上，也写“多半是”；片中没人叫过的名字留作疑问，不靠排除法认人，只有名单自己写明按出场顺序的，可以照通用规则写“多半是”；对不上就不动")
    if again := voices(d):
        out["voices"] = dict(rows=again, do="这几句收尾时改过说话人，改完和嗓音对不上，可能改反了。再看一次嘴形和前后对话；看过仍这样定，就不用管。那时观众还认不出他的，改回去，写进总述")
    book = load_json(d / "cast.json") if (d / "cast.json").exists() else {}
    who = {p["id"]: p for p in book.get("people", ())}
    old = {}
    for e in rows:
        for i, n in (e.get("names") or {}).items():
            p = who.get(i)
            # 看片途中自己改的称呼记在 former 里，前面的句子本来就该保留当时的叫法，不提
            if p and n not in (p["name"], book.get("labels", {}).get(i), *(p.get("former") or ())):
                old.setdefault((i, n), []).append(e["id"])
    if old:
        f = d / "story.json"
        so_far = str(load_json(f).get("so_far") or "") if f.exists() else ""
        out["old_names"] = dict(rows=[dict(old=n, now=who[i]["name"], events=ids, in_story=so_far.count(n)) for (i, n), ids in old.items()],
                                do="这些人收尾时合并了，正文里还是合并前的称呼，in_story 是情节总述里出现几次。程序不改字，编号都已经对上；小结和小传里用现在的称呼，正文里当时的叫法不动")
    return out

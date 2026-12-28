"""拿不准是谁说的台词：统计占比，并列成一份带时间点的短清单，交给人看片判断。

答卷里怎么标由 schema.py 规定，这里只读四轨、人物表和修订记录，不改底稿。
按已采纳的说话人修订统计。仍写 unknown 或 multi 的不当成已认人，写了身份的另计。已按说话人修订过的，不再列出来重复询问。
"""
from pathlib import Path

from . import draft_meta
from .common import load_json, read_jsonl
from .schema import MULTI, NOBODY, role

NEAR_MS = 3_000            # 前后相隔不到这么久的，算同一处，一起看
WORTH_MS, WORTH_N = 2_000, 3  # 说话满 2 秒或满 3 句才列给人看，再短的多半不影响理解，只报总数
LAZY = dict(lines=5, share=0.5)  # 一窗里至少 5 句、过半拿不准：可能真是群戏，也可能没细看


def _read(d, name):
    f = Path(d) / name
    return read_jsonl(f) if f.exists() else []


def collect(run_dir) -> dict:
    """返回占比、待看条目、可能需要重看的窗口。歌声不计。"""
    d = Path(run_dir)
    draft_meta.version(d)  # 不认识的版本在这里就报错
    talk = [e for e in _read(d, "tracks/speech.jsonl") if e.get("kind") != "song"]
    changes = {}
    for rev in _read(d, "revisions.jsonl"):
        after = rev.get("after") or {}
        if rev.get("op") == "edit" and rev.get("adopt") is not False and "speaker_id" in after:
            fields = changes.setdefault(rev["target_id"], {})
            fields.update({k: after[k] for k in ("speaker_id", "ext") if k in after})
    talk = [e | changes[e["id"]] if e["id"] in changes else e for e in talk]
    settled = {e["id"] for e in talk if e["id"] in changes and e.get("speaker_id") not in NOBODY}
    unsure = [e for e in talk if e.get("speaker_id") in NOBODY and not role(e)]
    open_ = [e for e in unsure if e["id"] not in changes]  # 已复核的仍计入不确定比例，但不再问
    ms = lambda rows: sum(e["end_ms"] - e["start_ms"] for e in rows)
    spots = []
    for e in sorted(open_, key=lambda e: e["start_ms"]):
        if spots and e["start_ms"] - spots[-1]["end_ms"] <= NEAR_MS:
            spots[-1]["lines"].append(e)
            spots[-1]["end_ms"] = max(spots[-1]["end_ms"], e["end_ms"])
        else:
            spots.append(dict(start_ms=e["start_ms"], end_ms=e["end_ms"], lines=[e]))
    for s in spots:
        s["worth"] = ms(s["lines"]) >= WORTH_MS or len(s["lines"]) >= WORTH_N
    recheck = []
    for w in sorted({e.get("win_id") for e in open_} - {None}):
        mine, bad = ([e for e in rows if e.get("win_id") == w] for rows in (talk, open_))
        if len(mine) >= LAZY["lines"] and len(bad) > len(mine) * LAZY["share"]:
            recheck.append(w)
    return dict(lines=len(unsure), of=len(talk), roles=sum(bool(role(e)) for e in talk), share=round(ms(unsure) / ms(talk), 4) if ms(talk) else 0.0, settled=len(settled), spots=spots, recheck=recheck)


def tc(ms) -> str:
    s = int(ms // 1000)
    return (f"{s // 3600}:" if s >= 3600 else "") + f"{s // 60 % 60:02d}:{s % 60:02d}.{int(ms % 1000) // 100}"


def clean(x) -> str:
    return str(x or "").replace("\n", "；").strip()


def items(run_dir) -> tuple[list[dict], int]:
    """值得看的条目，和略过的处数。很短的不列。"""
    r, f = collect(run_dir), Path(run_dir) / "entities.json"
    who = {p.get("id"): p for p in load_json(f)["entities"]} if r["spots"] and f.exists() else {}

    def name(x):
        p = who.get(x, {})
        look = clean(p.get("name") or (p.get("names_heard") or [""])[0] or p.get("appearance") or p.get("voice"))[:30]
        return f"{x}（{look}）" if look else x
    out = []
    for s in (s for s in r["spots"] if s["worth"]):
        uniq = lambda xs: "；".join(dict.fromkeys(x for x in xs if x))
        some = uniq(name(x) for e in s["lines"] for x in e.get("candidates") or ())
        many = all(e["speaker_id"] == MULTI for e in s["lines"])
        out.append(dict(start_ms=s["start_ms"], end_ms=s["end_ms"], ask="同时说话的是哪几个人？分不清也可以，回一句“不用追”" if many else "这句是谁说的？看不出来也可以，回一句“不用追”",
                        text=[f"{clean(e['text'])}（{e['id']}）" for e in s["lines"]], why=uniq(clean(e.get("speaker_note")) for e in s["lines"]) + (f"。可能是：{some}" if some else "")))
    return out, len(r["spots"]) - len(out)


def render(rows, source, notes=()) -> str:
    """给人看的清单：每条自带素材完整路径、起止时间和要判断的事，按片中先后排列。"""
    out = ["# 请你看一下", "", (f"共 {len(rows)} 处。" if rows else "没有需要你看的地方。") + "".join(notes)]
    for i, r in enumerate(sorted(rows, key=lambda r: r["start_ms"]), 1):
        out += ["", f"## {i}. {tc(r['start_ms'])}–{tc(r['end_ms'])}", "", f"- **要你判断**：{r['ask']}", f"- **素材**：`{Path(source).absolute()}`",
                "- **台词**：" + " / ".join(r["text"]), f"- **为什么问你**：{r['why']}"]
    return "\n".join(out) + "\n"


def markdown(run_dir, source) -> str:
    rows, short = items(run_dir)
    again = collect(run_dir)["recheck"]
    return render(rows, source, [f"另有 {short} 处很短，已略过。"] * bool(short) + [f"这些窗口过半台词拿不准，先由执行者查明原因，不必你看：{'、'.join(again)}。"] * bool(again))

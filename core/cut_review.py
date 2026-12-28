"""切镜核实：清单上的切镜候选不许只点头，要写出切点前后各看到什么，再下结论。

规则文字随调用卡印给模型，门禁按同一份规则退回；整批套话只提醒，不退回。它能拦下没写依据的，拦不住编得像样的描述；
模型有没有真看，要另用混入假切点的测试来抽查。
"""
import re
from collections import Counter

EDGE_MS = 20  # 离成组的起止这么近，就是两头那一刀
ACTIONS = ("confirm", "reject", "unsure", "merge")
BRIEF = dict(
    is_cut="切点前后换了一个镜头：机位、景别或场景换成了另一个，包括硬切、叠化、淡入淡出、划变。",
    not_cut="仍是同一个镜头里的变化：人物挥手或快速动作、前景遮挡、摇镜、推拉、变焦、闪光或明暗突变、画面上叠字。",
    answer=dict(before="切点前最近一帧看到什么：谁或什么、景别、位置", after="切点后最近一帧看到什么，写法同上",
                action="confirm 是切镜 | reject 不是切镜 | unsure 看不清 | merge 与另一条是同一刀（写 into，不用写前后画面）",
                reason="reject 写是什么动静造成误报；unsure 写为什么看不清"),
    rules=["按实际看到的写，不要照着结论倒推",
           "confirm 必须有一条镜头事件在这一刀开始或结束，并在 anchor_ids 里引用它；reject 的不许有镜头引用",
           "快到逐刀写没有意义的一串切换，可以用 quick_cuts 成组写，做法见通用规则第三节"])
_EMPTY = re.compile(r"(已?(确认|核实|查看|检查)|是?切镜|切换|镜头|画面|场景|前|后|一?帧|有|无|没有|不同|相同|变化|变了|正常|同上|略|cut|yes|no|ok|none|null|n/?a|confirm(ed)?)*", re.I)


def is_cut(anchor: dict) -> bool:
    return bool(re.search(r"(^|_)cut(_|$)", str(anchor.get("kind") or "")))


def groups(anchors, events) -> list[tuple[dict, list[dict]]]:
    """成组写的快切：[(那条 shot, 夹在中间的清单切点)]。两头的切点不算在里面，仍要逐条表态。"""
    return [(e, sorted((a for a in anchors if is_cut(a) and e["start_ms"] + EDGE_MS < a["local_ms"] < e["end_ms"] - EDGE_MS), key=lambda a: a["local_ms"]))
            for e in events if isinstance(e, dict) and e.get("track") == "shot" and e.get("quick_cuts") is not None]


def grouped(anchors, answers, events) -> list[dict]:
    """替成组里没单独表态的切点补上处置，底稿里查得到每一处归在哪一组。"""
    said = {d.get("anchor_id") for d in answers}
    return [dict(anchor_id=a["anchor_id"], action="grouped", reason=f"快切成组 {e['start_ms']}–{e['end_ms']}") for e, inside in groups(anchors, events) for a in inside if a["anchor_id"] not in said]


def _norm(text, aid) -> str:
    """去掉锚点号、独立数字和标点再比较，免得只换个编号就算不同；p01 这类人物编号保留。"""
    return re.sub(r"[\W_]+", "", re.sub(r"(?<![A-Za-z\d])\d+", "", str(text or "").replace(str(aid), ""))).lower()


def _vague(text) -> bool:
    return bool(_EMPTY.fullmatch(text))


def check(anchors, answers, events) -> list[tuple[str, str]]:
    """anchors 是本窗清单，answers 是模型的逐条处置。返回 [(错误码, 说明)]，同类合并成一条。"""
    todo, bad, said = {a["anchor_id"] for a in anchors if is_cut(a)}, {}, {}
    cited = {x for e in events if isinstance(e, dict) and e.get("track") == "shot" for x in e.get("anchor_ids") or ()}
    group = groups(anchors, events)
    inner = {a["anchor_id"] for _, inside in group for a in inside}
    for d in answers:
        aid, act = d.get("anchor_id"), d.get("action")
        if aid not in todo or act not in ACTIONS or act == "merge":
            continue
        a, b, why = (_norm(d.get(k), aid) for k in ("before", "after", "reason"))
        if _vague(a) or _vague(b):
            bad.setdefault("CUT_NO_EVIDENCE", []).append(aid)
        elif act == "confirm" and a == b:
            bad.setdefault("CUT_SAME_FRAME", []).append(aid)
        else:
            said[aid] = (act, a, b, why)
        if act == "unsure" and _vague(why):
            bad.setdefault("ANCHOR_NO_REASON", []).append(aid)
        if (act == "confirm" and aid not in cited | inner) or (act == "reject" and aid in cited):
            bad.setdefault("CUT_CONFLICT", []).append(aid)
    # 正反打会让同一对画面隔一刀重现，最多占约一半；达到三条且占三分之二以上才算套话
    top, n = Counter(said.values()).most_common(1)[0] if said else (None, 0)
    if n >= 3 and n * 3 >= len(said) * 2:
        bad["CUT_BOILERPLATE"] = [k for k, v in said.items() if v == top]
    text = dict(CUT_NO_EVIDENCE="没写清切点前后各看到什么（before、after）；请回看画面后重写，只写“已确认”不算",
                CUT_SAME_FRAME="前后画面写成一样却说是切镜；请写出换了什么，没换就改成 reject",
                ANCHOR_NO_REASON="写了 unsure 却没说为什么看不清",
                CUT_CONFLICT="结论与镜头事件对不上：confirm 要有镜头引用它，reject 不能有镜头引用它",
                CUT_BOILERPLATE="多条写得几乎一样；画面本来就像可以不改，否则请回看后写出各自的画面")
    return [(c, f"{text[c]}（{len(ids)} 条：{ids[:10]}）") for c, ids in bad.items()] + [x for e, inside in group for x in _group(e, inside, answers, events)]


def _group(e, inside, answers, events) -> list[tuple[str, str]]:
    a, b, n = e["start_ms"], e["end_ms"], e["quick_cuts"]
    where, off = f"快切成组 {a}–{b}：", {d.get("anchor_id") for d in answers if d.get("action") in ("reject", "merge")}
    real = [x for x in inside if x["anchor_id"] not in off]
    out = []
    if n < 2:
        out.append(("QUICK_COUNT", where + "quick_cuts 写这一串共约几刀，至少两刀；只是一个镜头就不要写这一栏"))
    if not any(x.get("track") == "visual" and x["start_ms"] < b and x["end_ms"] > a for x in events) and _vague(_norm(e.get("uncertain_note"), "")):
        out.append(("QUICK_EMPTY", where + "里面看清了哪些画面，各写一条 visual；一个都看不清，就在 uncertain_note 写明为什么"))
    at = [a, *(x["local_ms"] for x in real), b]
    long = sorted(((y - x, x) for x, y in zip(at, at[1:])), reverse=True)[:3]
    out.append(("QUICK_LOOK", where + f"盖住清单里 {len(real)} 处，你写的是约 {n:g} 刀。里面停得最久的是 " + "、".join(f"{x:.0f}–{x + d:.0f}" for d, x in long) + "；要是看得清又要紧，单独写出来"))
    return out

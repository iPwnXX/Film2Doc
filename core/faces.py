"""看脸对人：各窗都看完后，让 AI 把同一年龄段的人放在一起比脸，结论交给人物册归并。

这里不做人脸识别，只做三件事：发任务单（要比哪些人、按什么规则比）、把画面拼成一张图、查交回来的结论。
像不像由看图的 AI 判断；程序查两件事：每人的脸有没有放大取过图，有没有违反硬规矩。
图有没有真的打开、看得仔不仔细，程序不查。
规则出自《人脸对齐-精简规则版》实验，并按实验里露出的毛病收紧：最没把握的那位也得有把握，否则留在 unsure。
"""
import json
import re
from itertools import combinations
from pathlib import Path

from .cast import _key, _win, age
from .common import HarnessError, atomic_write, jsonl, load_json, read_jsonl, sealed
from .proof_sheet import draw

NAME, LOOKS = "cast_faces.json", "face_looks.jsonl"
CELL = re.compile(r"(w\d+-p\d+)([+-]\d+(?:\.\d+)?)?(?:@(?:([\d.]+),([\d.]+),([\d.]+))?)?")
WIDE, ZOOM = (480, 6, 3), (300, 12, 4)  # 整幅画面与放大脸：每格宽、每张最多几格、每行几格

RULES = [
    "判断名单里哪些编号是同一个人。只比同一年龄段；不要猜测或写出真人姓名。同一个窗里的不同编号已经确定是不同的人。",
    "只用 facesheet 取画面，再用看图工具打开。不要写或调用任何人脸识别、图像相似度程序。",
    "第一步看全景：每人所在的整幅画面看一遍，按 pos 认准是谁。图上的黄框是登记时写的脸部位置，可能框偏：先看框里是不是他，偏了就照画面估一个 X,Y,S 再放大。同一时刻的几个人只取一格。",
    "第二步放大脸：每人至少放大一次，拼成 12 格一张。边看边记两三处不容易变的脸部特征：眉眼、鼻形、耳朵、下巴、发际线、痣。衣服和背景只当辅助。",
    "第三步先分组，然后只重看有疑问的人：侧脸、低头、太小、模糊、背对镜头的，长得像别组的，只靠衣服或背景才归进去的。前后挪几秒找清楚的正脸，找几轮、看几张由你定；没有新疑问的人不必重看。",
    "第四步每组合看一张：把一组人放大的脸拼在一张图里，确认特征对得上，找出最没把握的一位。一张放不下就分几张，相邻两张至少有一人重复。落单的人和最像他的那位也要合看；一个像的都没有，就和同一年龄段的人放在一起看过后写 closest: none。几个小组、几对人可以拼在同一张里。",
    "登记时已经按剧情分成两个人、只是长得一样的（如双胞胎、一人演两角），还有同一个人的两份同时在画面里的（如穿越、分身），不要归成一组：各写进 singles，why_not 写剧情里凭什么分开。",
    "拿不准就放进 unsure，不要硬归：认错两个人比漏对更严重。最没把握的那位如果不能肯定，就把他移出这一组。只有衣服、背景、座位相同，不够判同一人。",
]
ANSWER = dict(
    groups=[dict(ids=["w0001-p1", "w0003-p2"], sheets=["合看图的名字"], match="对得上的脸部特征", weakest="最没把握的是谁、为什么仍能肯定", sure=True)],
    singles=[dict(id="…", closest="同一年龄段里、别的窗中最像的一位；一个像的都没有就写 none，不要硬挑", sheets=["与 closest 合看的图；写 none 时，写他和别人放在一起看过的图"], why_not="不是同一人的脸部依据")],
    unsure=[dict(id="…", maybe="可能是谁，可不写", why="为什么拿不准")])


def candidates(people: dict[str, list[dict]], book=()) -> list[dict]:
    """露过脸的登记。people：窗口 → 人物登记，seen 已换成原片毫秒。book 是各人存过的典型脸：优先用没有疑问的，存疑和停用的不用。"""
    out = []
    for w, ps in people.items():
        for p in ps:
            if p["type"] != "person" or not p.get("seen"):
                continue
            n = f"{w}-{p['id']}"
            mine = [f for f in book if f["node"] == n]
            bad = {f["ms"] for f in mine if f["status"] in ("doubt", "removed")}
            good = [f for f in mine if f["status"] in ("active", "retired")] or [s for s in p["seen"] if s["ms"] not in bad] or p["seen"]
            more = [dict(shift_s=round((f["ms"] - good[0]["ms"]) / 1000, 2), look=f.get("look")) for f in good[1:] if f.get("look")]
            out.append(dict(id=n, at_ms=round(good[0]["ms"]), pos=good[0]["pos"], face_at=good[0].get("at"), more=more or None, age_group=age(p), appearance=p.get("appearance")))
    return [{k: v for k, v in x.items() if v is not None} for x in sorted(out, key=lambda x: _key(x["id"]))]


def comparable(a: dict, b: dict) -> bool:
    """不在同一窗，年龄段也不冲突，才有得比。"""
    x, y = a.get("age_group"), b.get("age_group")
    return _win(a["id"]) != _win(b["id"]) and not (x and y and x != y)


def needed(who) -> list[dict]:
    """名单里至少有一位可比对象的人；一个也没有就不用比。"""
    return [a for a in who if any(comparable(a, b) for b in who)]


def card(who) -> dict:
    return dict(task="face_match", people=who, rules=RULES, answer=ANSWER,
                cells="facesheet 每格写 编号[+秒 或 -秒][@X,Y,S]：X、Y 是放大中心（0 到 1），S 是取景宽度占画面宽度的比例。"
                      "例 w0001-p1+1.5@0.42,0.5,0.3。名单里的 face_at 是登记时写的脸部位置，整幅画面上会框出来，框得准才直接用，偏了就按画面改；more 是他换过外貌时的其他典型脸，写上 shift_s 就能取。只写到 @（如 w0001-p1@）就照登记的位置放大，不用抄。不写 @ 就是整幅画面，一张最多 6 格；放大脸一张最多 12 格")


# ---------------------------------------------------------------- 取图

def parse(cells, known, face=None) -> list[dict]:
    """face：编号 → 登记的脸部位置。只写到 @ 的，或一次点了 6 个以上又全没写位置的，都照登记的位置放大。"""
    out, face = [], face or {}
    many = len(cells) > WIDE[1] and all("@" not in c for c in cells)
    for c in cells:
        m = CELL.fullmatch(c)
        if not m or m[1] not in known:
            raise HarnessError(f"看不懂这一格，或名单里没有这个人：{c}", "BAD_CELL")
        zoom = [float(m[k]) for k in (3, 4, 5)] if m[3] else None
        if not zoom and (many or c.endswith("@")):
            if not face.get(m[1]):
                raise HarnessError(f"{c} 没有登记过脸在哪，先取整幅看，再写 @X,Y,S", "BAD_CELL")
            zoom = [float(x) for x in face[m[1]]]
        if zoom and not (0 <= zoom[0] <= 1 and 0 <= zoom[1] <= 1 and 0.02 <= zoom[2] <= 1):
            raise HarnessError(f"放大中心须在 0 到 1 之间，取景宽度须在 0.02 到 1 之间：{c}", "BAD_CELL")
        out.append(dict(cell=c, id=m[1], shift=m[2] or "", zoom=zoom))
    return out


def sheet(src, tl, who, cells, out_dir, name) -> dict:
    """把几格画面拼成一张图，每格印编号。返回要记进 face_looks.jsonl 的一行。"""
    if not re.fullmatch(r"[\w-]+", name):
        raise HarnessError("图名只能用字母、数字、下划线和短横", "BAD_NAME")
    at = {p["id"]: p["at_ms"] for p in who}
    face = {p["id"]: p.get("face_at") for p in who}
    ask = parse(cells, at, face)
    width, most, cols = WIDE if any(not x["zoom"] for x in ask) else ZOOM
    if not 0 < len(ask) <= most:
        raise HarnessError(f"这类图一张 1 到 {most} 格，请分成几张", "TOO_MANY_CELLS")
    file = Path(out_dir) / f"{name}.png"
    if file.exists():
        raise HarnessError(f"图名 {name} 用过了，换一个", "NAME_USED")
    row = draw(src, tl, [dict(box=None if x["shift"] else face[x["id"]], ms=at[x["id"]] + float(x["shift"] or 0) * 1000, zoom=x["zoom"], tag=x["id"] + x["shift"]) for x in ask], file, width, cols)
    return row | dict(cells=[x["cell"] for x in ask], zoomed=sorted({x["id"] for x in ask if x["zoom"]}, key=_key))


def looks(run_dir) -> list[dict]:
    f = Path(run_dir) / LOOKS
    return read_jsonl(f) if f.exists() else []


def log(run_dir, row) -> None:
    if sealed(run_dir):
        return
    old = looks(run_dir)
    if any(r["name"] == row["name"] for r in old):  # 同名图换了内容，结论里写的图名就对不上
        raise HarnessError(f"图名 {row['name']} 用过了，换一个", "NAME_USED")
    atomic_write(Path(run_dir) / LOOKS, jsonl([*old, row]))


# ---------------------------------------------------------------- 查结论

def check(ans, who, seen) -> list[tuple[str, str]]:
    """结论合不合规矩。who 是任务单上的名单，seen 是取图记录。"""
    out, book = [], {p["id"]: p for p in who}
    bad = lambda code, detail: out.append((code, detail))
    thin = lambda x: not re.sub(r"[\W_]+", "", x if isinstance(x, str) else "")  # 只查有没有写
    kinds = ("groups", "singles", "unsure")
    if not isinstance(ans, dict) or any(not isinstance(ans.get(k, []), list) or any(not isinstance(x, dict) for x in ans.get(k, [])) for k in kinds):
        return [("FACE_MALFORMED", "结论应含 groups、singles、unsure 三个列表，每项是对象")]
    groups, singles, unsure = (ans.get(k, []) for k in kinds)
    if any(not isinstance(g.get("ids"), list) or not all(isinstance(i, str) for i in g["ids"]) for g in groups) or any(not isinstance(x.get("id"), str) for x in singles + unsure):
        return [("FACE_MALFORMED", "groups 每项要有 ids 列表，singles 和 unsure 每项要有 id")]
    pics = {r["name"]: set(r["zoomed"]) for r in seen}
    said = [i for g in groups for i in g["ids"]] + [x["id"] for x in singles + unsure]
    if x := sorted({i for i in said if said.count(i) > 1}):
        bad("FACE_TWICE", f"{x} 出现了不止一次；每人三处合计只写一次")
    if x := sorted(set(book) - set(said)):
        bad("FACE_LEFT_OUT", f"{x} 没有结论；拿不准就写进 unsure")
    if x := sorted(set(said) - set(book)):
        bad("FACE_UNKNOWN", f"名单里没有 {x}")
    if x := sorted(set(book) - set().union(*pics.values())):
        bad("FACE_NOT_LOOKED", f"{x} 没有放大看过脸")

    def together(ids, names, what):
        """这几个人有没有真的拼在一起看过：分几张时，张与张之间要靠重复的人接上。"""
        names = names if isinstance(names, list) else []
        lost = [n for n in names if not isinstance(n, str) or n not in pics]
        if lost:
            # 交卷用生成时的名称，输入者常直接抄文件名。
            found = [n[:-4] for n in lost if isinstance(n, str) and n.lower().endswith(".png") and n[:-4] in pics]
            hint = f"这里填名称，例如 sheets: {json.dumps([found[0]], ensure_ascii=False)}" if found else (
                f"已登记的名称：{sorted(pics)}，请核对实际看过的图" if pics else "请先用 facesheet 取图并查看")
            return bad("FACE_NO_SHEET", f"{what} 写的名称 {lost} 没有登记。{hint}")
        met, rest = set(), [pics[n] & set(ids) for n in names]
        while part := next((s for s in rest if s and (not met or s & met)), None):
            rest.remove(part)
            met |= part
        if met != set(ids):
            bad("FACE_NO_SHEET", f"{what} 没有放大合看过：缺 {sorted(set(ids) - met)}")

    for g in groups:
        ids = [i for i in dict.fromkeys(g["ids"]) if i in book]
        what = f"{ids} 这一组"
        if len(g["ids"]) < 2:
            bad("FACE_GROUP", f"{what}不足两人；落单的写进 singles")
        if any(_win(a) == _win(b) for a, b in combinations(ids, 2)):
            bad("FACE_SAME_WINDOW", f"{what}里有同一窗的两个编号，他们已确定是不同的人")
        if len({book[i].get("age_group") for i in ids} - {None}) > 1:
            bad("FACE_AGE_MIXED", f"{what}跨了年龄段；只在同一年龄段里比")
        if thin(g.get("match")) or thin(g.get("weakest")):
            bad("FACE_NO_REASON", f"{what}要在 match 写脸部依据，在 weakest 写最没把握的是谁")
        if g.get("sure") is not True:
            bad("FACE_NOT_SURE", f"{what}没有写 sure: true；把不能肯定的人移到 unsure，不要硬归")
        together(ids, g.get("sheets"), what)
    for x in singles:
        i, near = x["id"], x.get("closest")
        if i not in book:
            continue
        peers = [p for p in who if comparable(book[i], p)]
        if near == "none" and peers:  # 一个像的都没有：不用硬挑，但要真和同一年龄段的人放在一起看过
            names = [n for n in x.get("sheets") or () if isinstance(n, str) and n in pics] if isinstance(x.get("sheets"), list) else []
            if not any(i in pics[n] and pics[n] & {p["id"] for p in peers} for n in names):
                bad("FACE_NO_SHEET", f"{i} 写了没有像的，要在 sheets 给出他和别的窗里同一年龄段的人放在一起放大看过的图")
            if thin(x.get("why_not")):
                bad("FACE_NO_REASON", f"{i} 要在 why_not 写和这些人脸上哪里不同")
        elif near in (None, "none") and not peers:
            pass
        elif near is None:
            bad("FACE_NO_CLOSEST", f"{i} 落单，closest 要写最像的一位；一个像的都没有就写 none")
        elif near is not None and (not isinstance(near, str) or near not in {p["id"] for p in peers}):
            bad("FACE_UNKNOWN", f"{i} 的 closest 应是别的窗里同一年龄段的人，收到 {near!r}")
        elif near is not None:
            together([i, near], x.get("sheets"), f"{i} 与 {near}")
            if thin(x.get("why_not")):
                bad("FACE_NO_REASON", f"{i} 要在 why_not 写不是同一人的脸部依据")
    for x in unsure:
        i, may = x["id"], x.get("maybe")
        if thin(x.get("why")):
            bad("FACE_NO_REASON", f"{i} 要在 why 写为什么拿不准")
        if may is not None and i in book and (not isinstance(may, str) or may not in book or not comparable(book[i], book[may])):
            bad("FACE_UNKNOWN", f"{i} 的 maybe 应是别的窗里同一年龄段的人，收到 {may!r}")
    return out


def load(run_dir) -> dict:
    """已收下的结论；没比过返回空。"""
    f = Path(run_dir) / NAME
    return load_json(f) if f.exists() else {}

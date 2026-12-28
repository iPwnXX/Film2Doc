"""接着前面的片子看（连续剧的一集也算一部片子）：把看完一部片子后的认识带进下一部，并允许回看前面的片子。

一部片子一个运行目录，仍按原来的规矩逐窗看。前面片子的认识写成 carry.json，放进这一部的运行目录：
- 人物、关系、备注、典型脸，和没解开的疑问，当作虚拟的 w0000 窗参与归并。模型认出老人物时照常写 same_as。
- 小传（life）是看片的模型写的几句话，写了的人在任务卡上印详细；没写的只印称呼和在哪出现过，要看就用 who 查档案。
  看完时写的随 carry.json 带走；看到一半写的记在 lives.jsonl，只增不改，单看一部片也能用。
- previously 是前面每部的小结，印在调用卡上。
- wins 是前面的片子每一窗的起点和时长，回看时换算时间用。
前面片子的时间表和底稿放在环境变量 PREV 指的目录里：PREV/片子编号/timeline.json、run/。编号写成什么样都行（S01E01、V01……），和前情里登记的一致就认。
片子本身不必在那里：旁边放 clip.mp4，或放 clip.json 写明片子在哪（{"path": …}），可以在外接硬盘上。读不到片子，只是暂时不能看它的画面，底稿照查。
这里只搬运模型写过的原文，不改写、不概括。
"""
import os
import re
from pathlib import Path

from . import gallery, lips, understanding as un
from .common import HarnessError, load_json, read_jsonl

WIN = "w0000"
NAME = "carry.json"
LIVES = "lives.jsonl"  # 看片途中写的小传


def load(run_dir) -> dict | None:
    f = Path(run_dir) / NAME
    return load_json(f) if f.exists() else None


def prev(ep) -> dict:
    """前面某一部的时间表和底稿。片子读不读得到另看 film。"""
    ep, home = str(ep), Path(os.environ.get("PREV", "没有设置"))
    d = home / ep
    if ep in ("", ".", "..") or Path(ep).name != ep or not (d / "timeline.json").exists():  # 编号只当文件夹名用，不能指到别处去
        have = sorted(f.parent.name for f in home.glob("*/timeline.json"))
        raise HarnessError(f"没有片子编号 {ep} 的材料，只能回看已经看完的片子。" + (f"现有的编号：{'、'.join(have)}，照抄" if have else "前面片子的材料一部都没找到，先看环境变量 PREV 设对没有") + "。这和硬盘插没插没有关系", "UNKNOWN_EPISODE")
    return dict(dir=d, tl=load_json(d / "timeline.json"), run=d / "run")


def film(ep) -> dict:
    """前面某一部的片子和时间表，看画面用。每次现找：片子中途搬走、硬盘拔了又插上，都能跟着变。"""
    p = prev(ep)
    src = locate(p["dir"], p["tl"].get("size_bytes"))
    if not src:
        raise HarnessError(away([ep]), "FILM_AWAY")
    return dict(src=str(src), tl=p["tl"])


def locate(d, size=None) -> Path | None:
    """顺着 clip.json 找片子。它写的位置上没有，就看那个位置旁边有没有另一份 clip.json。大小和登记的不同，说明没复制完整，不用。"""
    f, seen = Path(d) / "clip.mp4", set()
    while f not in seen:
        seen.add(f)
        try:
            if f.is_file() and (size is None or f.stat().st_size == size):
                return f
            f = Path(load_json(f.with_name("clip.json"))["path"])
        except (OSError, ValueError, KeyError, TypeError, HarnessError):
            return None
    return None


def away(eps) -> str:
    """为什么看不到画面：编号对不上、材料没带进来，和片子本身读不到，分开说。"""
    out, far = [], []
    for ep in eps:
        try:
            prev(ep)
            far.append(ep)
        except HarnessError as e:
            out.append(e.detail)
    return "；".join([*out, *([_away(far)] if far else [])])


def lost(eps) -> HarnessError:
    """一张都看不到时报的错。有一部是片子读不到，就算片子的事；全是编号或材料对不上，另用一个代号。"""
    text = away(eps)
    return HarnessError(text, "FILM_AWAY" if "现在读不到" in text else "UNKNOWN_EPISODE")


def _away(eps) -> str:
    return f"{'、'.join(eps)} 的片子现在读不到，可能是外接硬盘没插上，或文件没复制完整，暂时不能回看画面。可以查底稿：recall 查字词，who 查人物。不用等，接着往下看；插上后就能看"


def _last(text) -> str:
    """逐窗累计的外貌、声音，只带最近一次的说法。"""
    return re.sub(r"^w\d{4}：", "", str(text or "").split("\n")[-1])


def members(carry, book) -> dict[str, list[dict]]:
    """现在的人物编号 → 前面的片子带来的登记。"""
    out = {}
    for p in (carry or {}).get("people", ()):
        n = f"{WIN}-{p['id']}"
        out.setdefault(book["alias"].get(n, n), []).append(p)
    return out


def episodes(old) -> list[str]:
    return sorted({e for p in old for e in p.get("eps", ())})


def own_lives(run_dir) -> list[dict]:
    f = Path(run_dir) / LIVES
    return read_jsonl(f) if f.exists() else []


def lives_now(carry, book, own=()) -> dict[str, dict]:
    """每人现在的小传 → {编号: {text, at}}。at 是写到哪一窗为止。途中新写的顶替这个人以前的；后来才并成一人的，几份都留。"""
    got = [({f"{WIN}-{p['id']}"}, p["life"]["text"], WIN) for p in (carry or {}).get("people", ()) if p.get("life")]
    for x in own:
        got = [g for g in got if not g[0] & set(x["members"])]
        if x.get("text"):
            got.append((set(x["members"]), x["text"], x["after"]))
    out = {}
    for nodes, text, at in got:
        if n := next((book["alias"][m] for m in sorted(nodes) if m in book["alias"]), None):
            o = out.get(n)
            out[n] = dict(text=f"{o['text']}\n{text}", at=min(o["at"], at)) if o else dict(text=text, at=at)
    return out


def read_lives(data, book, spots) -> tuple[dict, dict, set]:
    """收尾时写的小传和补存的典型脸 → {编号: 小传或 None（放下）}、{编号: [露脸]}、换掉的脸 {(编号, 集, 毫秒)}。写错的一次列全。"""
    if not isinstance(data, dict) or set(data) - {"people", "faces"} or not all(isinstance(data.get(k, []), list) and all(isinstance(x, dict) for x in data.get(k, [])) for k in ("people", "faces")):
        raise HarnessError("小传文件写成 {\"people\": [{\"who\": 称呼, \"text\": 小传}], \"faces\": [{\"who\": 称呼, \"spot\": 露脸编号, \"look\": 外貌, \"why\": 依据}]}；放下某人写 \"drop\": true", "LIFE_FORMAT")
    ids, lives, faces, gone, bad = {v: k for k, v in book["labels"].items()}, {}, {}, set(), []
    for x in data.get("people", ()):
        n = ids.get(x.get("who"))
        if not n:
            bad.append(f"小传里的“{x.get('who')}”不在人物册里，称呼照抄册子")
        elif n in lives:
            bad.append(f"“{x['who']}”写了两份小传")
        elif not x.get("drop") and not un.bare(x.get("text")):
            bad.append(f"“{x['who']}”的小传是空的；不用再带就写 drop: true")
        else:
            lives[n] = None if x.get("drop") else x["text"].strip()
    for x in data.get("faces", ()):
        spot, _, at = str(x.get("spot") or "").partition("@")  # 登记时框偏了的，编号后面加 @X,Y,S 重新框
        n, s = ids.get(x.get("who")), spots.by.get(spot)
        new = lips.box(at) if "@" in str(x.get("spot")) else s and s["at"]
        if not n or not s or s["who"] != n:
            bad.append(f"“{x.get('who')}”没有 {x.get('spot')} 这处露脸；编号照抄 facespots")
        elif "@" in x["spot"] and not new:
            bad.append(f"{x['spot']} 的位置看不懂；重新框脸写成 编号@X,Y,S，例如 w0012-p3.2@0.42,0.3,0.25，X、Y 在 0 到 1 之间，S 在 0.02 到 1 之间")
        elif not new or not un.bare(x.get("look")) or not un.bare(x.get("why")):
            bad.append(f"{x['spot']} 要存成典型脸，须有脸的坐标，并写 look（这时的外貌）和 why（和旧脸比过，凭什么是他）" + ("" if new else "；这一处没记坐标，在编号后面加 @X,Y,S 框上，或换一处"))
        elif x.get("replace") and not (r := next((f for f in spots.faces.get(n, ()) if f["id"] == x["replace"]), None)):
            bad.append(f"“{x['who']}”没有 {x['replace']} 这张典型脸，replace 照抄 who 里印的 F 编号")
        else:
            if x.get("replace"):
                gone.add((n, r.get("ep"), r["ms"]))
            if at and (f := s["face"]):  # 这一处按偏了的框存过，新框顶替它，不用另写 replace
                gone.add((n, f.get("ep"), f["ms"]))
            faces.setdefault(n, []).append(dict(ms=round(s["ms"]), pos=s["pos"], at=new, look=x["look"], why=x["why"], keep=True, ep=s["ep"]))
    if bad:
        raise HarnessError("；".join(bad), "LIFE_BAD")
    return lives, faces, gone


def add_lives(carry, book, spots, data, ep) -> None:
    """第一窗出卡之前，给已经带来的认识补写小传和典型脸。直接改 carry。"""
    lives, faces, gone = read_lives(data, book, spots)
    for n, ps in members(carry, book).items():
        if n in lives:
            for p in ps:
                p.pop("life", None)
            if lives[n]:
                ps[0]["life"] = dict(text=lives[n], ep=ep)
        for p in ps:
            if any(i == n for i, *_ in gone):
                p["seen"] = [s for s in p.get("seen", ()) if (n, s.get("ep"), round(s["ms"])) not in gone]
        for s in faces.get(n, ()):
            _keep(ps[0].setdefault("seen", []), s)


def _keep(seen, s):
    if not any(x["ms"] == s["ms"] and x.get("ep") == s["ep"] for x in seen):
        seen.append(s)


def export(g, ep, summary, data=None) -> dict:
    """看完一部之后导出。g 是已经收齐的 Ledger。data 是收尾时写的小传和补存的典型脸；没写到的人沿用上一部的小传。"""
    if g.pending():
        raise HarnessError("还有窗口没看完，不能带去下一部", "WINDOWS_PENDING")
    old, book, story = g.carry or {}, load_json(g.dir / "cast.json"), load_json(g.dir / "story.json")
    pics, rows = g.gallery(), g._rows().values()
    faces = gallery.of(pics, book["alias"])
    count, before = {}, {f"{WIN}-{p['id']}": p for p in old.get("people", ())}
    for e in rows:
        for i in {e.get("speaker_id"), *(e.get("participants") or ()), *(e.get("on_screen") or ())}:
            count[i] = count.get(i, 0) + 1
    was = lambda p: next((before[m] for m in p["ext"]["members"] if m in before), {})
    total = {p["id"]: count.get(p["id"], 0) + was(p).get("count", 0) for p in book["people"]}
    keep = sorted(book["people"], key=lambda p: (p["type"] == "group" and p.get("level") == "look", -total[p["id"]]))  # 人、要紧事、备注都全部带走；没名没姓的人群排最后
    ids, people = {p["id"]: f"p{n}" for n, p in enumerate(keep, 1)}, []
    past, now = members(old, book), lives_now(old, book, own_lives(g.dir))
    from . import spots  # 避免循环引用
    lives, more, gone = read_lives(data, book, spots.Book(g)) if data else ({}, {}, set())
    for p in keep:
        o, here = was(p), any(not m.startswith(WIN) for m in p["ext"]["members"])
        q = dict(id=ids[p["id"]], name=p.get("name") or book["labels"][p["id"]], level=p.get("level") or "look", type=p["type"], sure=p.get("sure") or "high", count=total[p["id"]],
                 sid=o.get("sid") or f"{ep}/{p['id']}", eps=[*o.get("eps", ()), *([ep] if here else [])])
        q |= {k: p[k] for k in ("names_heard", "former", "age_group") if p.get(k)}
        q |= {k: _last(p[k]) for k in ("appearance", "voice", "note") if p.get(k)}
        tag = lambda x: x | (dict(win=f"{ep}/{x.get('win') or x.get('win_id')}") if "/" not in str(x.get("win") or "") and (x.get("win") or x.get("win_id")) not in (None, WIN) else {})
        q["notes"] = [{k: v for k, v in tag(x).items() if k != "win_id"} for x in p.get("notes") or ()]
        q["maybe"] = p.get("maybe") or []
        q["relations"] = [{k: v for k, v in dict(r, to=ids[r["to"]]).items() if k != "win_id"} for r in p.get("relations") or () if r["to"] in ids]
        q["seen"] = [dict(id=f["id"], ms=f["ms"], pos=f["pos"], at=f.get("at"), look=f.get("look"), keep=True, ep=f.get("ep") or ep, **(dict(why=f["why"]) if f.get("why") else {})) for f in faces.get(p["id"], ()) if f["status"] == "active" and (p["id"], f.get("ep"), f["ms"]) not in gone]
        for s in more.get(p["id"], ()):
            _keep(q["seen"], s | dict(ep=s["ep"] or ep))
        q["life"] = (lives[p["id"]] and dict(text=lives[p["id"]], ep=ep)) if p["id"] in lives else (dict(text=t["text"], ep=ep if t["at"] != WIN else max(x["life"]["ep"] for x in past[p["id"]] if x.get("life"))) if (t := now.get(p["id"])) else None)
        people.append({k: v for k, v in q.items() if v not in (None, [], "")})
    named = {v: k for k, v in book["labels"].items() if k in ids}
    mark = lambda x: x["fact"] if x["win_id"] == WIN else f"（{ep}）{x['fact']}"
    wins = {}
    for w in g.wins:
        r = g._receipt(w)
        wins[w] = [r["origin_ms"], r["local_dur_ms"]]
    return dict(schema="oaa-carry/1.0", after=ep, faces_used=pics["used"], previously=[*old.get("previously", ()), dict(ep=ep, summary=summary.strip() or story["so_far"])], wins=old.get("wins", {}) | {ep: wins}, people=people,
                story=dict(so_far=story["so_far"], new=[dict(fact=mark(x), key=True) for x in story["keys"]],
                           open=[dict(kind=x["kind"], what=x["what"], why=x["why"], **(dict(who=w) if (w := [ids[named[n]] for n in x.get("who") or () if n in named]) else {})) for x in story["open"]]))


def span(carry, ep, wid, start_ms, end_ms) -> tuple[float, float]:
    """前面某部某窗的局部毫秒 → 那一部的原片毫秒。"""
    got = ((carry or {}).get("wins", {}).get(ep) or {}).get(wid)
    if not got:
        raise HarnessError(f"没有看过 {ep} 的 {wid}", "LOOK_AHEAD")
    if not 0 <= start_ms < end_ms <= got[1]:
        raise HarnessError(f"{ep} {wid} 的局部时间是 0..{got[1]}，收到 {start_ms}..{end_ms}", "LOOK_RANGE")
    return got[0] + start_ms, got[0] + end_ms


def recorded(ep, a, b) -> list[dict]:
    """那一部当时记下的内容。"""
    d = prev(ep)["run"]
    return [e for t in ("shot", "speech", "visual", "sound") for e in read_jsonl(d / "tracks" / f"{t}.jsonl") if e["start_ms"] < b and e["end_ms"] > a], load_json(d / "cast.json")

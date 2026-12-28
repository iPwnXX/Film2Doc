"""典型脸册：每个人按时间存几张脸，外貌明显变了（剪了头发、化了妆）才加新的，供后面认人时对照。

- 第一次露脸自动存一张；以后要加，先用 facecheck 把这个人已存的脸和新脸拼在一张图上比过。
- 比的时候新脸旧脸都要判断。新旧不像，不代表旧脸错：可能新脸才是错的，也可能只是换了发型。拿不准就标存疑，暂不用来认人。
- 说旧脸存错，要有另外的依据：至少两张别的脸互相对得上（其中至少一张是旧的），或片中有明确的画面、台词。
- 停用不是删除：记录和原因都留着，以后再比一次、判断为 ok 就恢复。
- 裁歪、太糊的脸不是认错人：存一张清楚的，用 replace 写明换掉哪张。换下来的只是不再印，不用重新核对谁。新脸没存成，旧的就不动。
- 新脸可以取自当前窗，也可以挑前面登记过的一处露脸。后一种只在当前窗的比对结论里记一笔，前面收下的底稿不改。
- 停用一张脸之后，之前写明靠这张脸认出来的人，要在下一窗逐个重新核对。
脸的编号跟着这张脸走，带到下一部片子也不变，停用的号不再给别人用：登记时写的依据里会提到编号，重排就指到别人了。
脸册每次从全部回执重算，只含已经收下的窗口。像不像由看图的模型判断，程序只查规矩。
"""
import re

from .schema import EVIDENCE

PAGE = 12  # 一张比对图放几张脸，多了自动分页；存几张不限
STATUS = dict(ok="active", unsure="doubt", wrong="removed")
SPOT = dict(only=0.5, center=0.5, left=0.25, right=0.75)

# 一张新脸的记号：当前窗的写局部毫秒，前面登记过的写露脸编号
key = lambda s: (s["who"], s["new"].get("spot") or s["new"]["local_ms"])
bare = lambda x: re.sub(r"[\W_]+", "", str(x or "")).lower()


def zoom(face) -> list[float]:
    """取图范围。登记时没写脸在哪，就按左中右估一块大的。"""
    a = face.get("at")
    return a if isinstance(a, list) and len(a) == 3 else [SPOT.get(face.get("pos"), 0.5), 0.4, 0.5]


def fold(windows, used=0) -> dict:
    """windows：按先后排好的 [(窗口, 人物登记, 存脸比对, 重新核对)]，时间已换成原片毫秒。used 是前面的片子用到第几号。返回 faces、claims、verdicts，和用到第几号 used。"""
    faces, by, home, claims, verdicts = [], {}, {}, {}, {}
    n = max([used, *(int(s["id"][1:]) for _, people, *_ in windows for p in people for s in p.get("seen") or () if s.get("id"))])
    for wid, people, checks, again in windows:
        new, swap, picks = {}, {}, {}
        for c in checks or ():
            if c["new"] == "unusable":
                continue
            if c.get("new_ms") is not None:
                x = c.get("new_pick")
                k = c["who"], x["spot"] if x else round(c["new_ms"])
                if x and c["new"] != "wrong":
                    picks[k] = c
                new[k] = c
                if c.get("replace") and c["new"] == "ok":
                    swap.setdefault(k, []).append(c)  # 分几张图比时，每张图都可以写
            for i, v in (c.get("old") or {}).items():
                if i in by and by[i]["status"] != "retired" and by[i]["status"] != STATUS[v]:
                    by[i]["log"].append(dict(win_id=wid, was=by[i]["status"], now=STATUS[v], why=c.get("basis"), sheet=c["sheet"]))
                    by[i]["status"] = STATUS[v]

        def swapped(k, f):
            for x in swap.get(k, ()):
                r = by.get(x["replace"])
                if r and r["status"] in ("active", "doubt"):
                    r["log"].append(dict(win_id=wid, was=r["status"], now="retired", why=f"换成 {f['id']}：{x.get('basis')}", sheet=x["sheet"]))
                    r["status"] = "retired"

        for p in people:
            node = f"{wid}-{p['id']}"
            home[node] = home.get(p.get("same_as"), node)
            root = home[node]
            if p.get("face_ref"):
                claims[node] = dict(node=node, same_as=p["same_as"], win_id=wid, refs=p["face_ref"])
            if p["type"] != "person" or not p.get("seen"):
                continue
            keep = [s for s in p["seen"] if s.get("keep")]
            if not keep and not any(home[f["node"]] == root for f in faces):
                keep = p["seen"][:1]
            for s in keep:
                c = new.get((p.get("same_as"), round(s["ms"])))
                if c and c["new"] == "wrong":
                    continue
                n += not s.get("id")
                f = dict(id=s.get("id") or f"F{n}", node=node, win_id=wid, ms=round(s["ms"]), pos=s["pos"], at=s.get("at"), look=s.get("look"), **(dict(ep=s["ep"]) if s.get("ep") else {}), status=STATUS[c["new"]] if c else "active",
                         why=c.get("basis") if c else s.get("why") or "第一次露脸", sheet=c["sheet"] if c else None, log=[])
                faces.append(f)
                by[f["id"]] = f
                swapped((p.get("same_as"), round(s["ms"])), f)
        for k, c in picks.items():  # 挑前面登记过的一处存成典型脸
            x, n = c["new_pick"], n + 1
            home.setdefault(x["node"], x["node"])
            f = dict(id=f"F{n}", node=x["node"], win_id=x["win_id"], ms=round(c["new_ms"]), pos=x["pos"], at=x["at"], look=x["look"], **(dict(ep=x["ep"]) if x.get("ep") else {}), status=STATUS[c["new"]], why=c.get("basis"), sheet=c["sheet"], log=[])
            faces.append(f)
            by[f["id"]] = f
            swapped(k, f)
        for r in again or ():
            verdicts[r["who"]] = dict(result=r["result"], win_id=wid, why=r["why"], sheet=r.get("sheet"), covers=[i for i in claims.get(r["who"], {}).get("refs", ()) if by.get(i, {}).get("status") == "removed"])
    return dict(faces=faces, claims=list(claims.values()), verdicts=verdicts, used=n)


def pending(g) -> list[dict]:
    """靠一张后来停用的脸认出来、还没重新核对的人。"""
    gone = {f["id"] for f in g["faces"] if f["status"] == "removed"}
    out = []
    for c in g["claims"]:
        bad = [i for i in c["refs"] if i in gone]
        if set(bad) - set(g["verdicts"].get(c["node"], {}).get("covers", ())):
            out.append(dict(c, removed=bad))
    return out


def of(g, alias) -> dict:
    """人物编号 → 他的脸，按时间排。"""
    out = {}
    for f in sorted(g["faces"], key=lambda f: (f["win_id"] if f.get("ep") else "w1", f.get("ep") or "", f["ms"])):
        out.setdefault(alias.get(f["node"], f["node"]), []).append(f)
    return out


def check(sub, card, sheets) -> list[tuple[str, str]]:
    """sub 是换好编号的答卷，card 是发卡时的底稿，sheets 是这一窗做过的比对图（图名 → 记录）。"""
    out, book = [], card.get("faces", {})
    bad = lambda code, detail: out.append((code, detail))
    who = {i: n for n, i in card.get("names", {}).items()}
    done, rows, match = {}, {}, {}
    for c in sub.get("face_checks") or ():  # 脸多时分成几张图比，对得上的张数要合起来算
        s = sheets.get(c["sheet"]) or {}
        if s.get("new") and c["new"] != "unusable":
            k = key(s)
            match[k] = match.get(k, 0) + sum(v == "ok" for v in (c.get("old") or {}).values())
    for c in sub.get("face_checks") or ():
        s = sheets.get(c["sheet"])
        if not s or s.get("kind") != "faces":
            bad("FACE_NO_SHEET", f"face_checks 写的图 {c['sheet']} 不是这一窗做的比对图")
            continue
        if c["sheet"] in rows:
            bad("FACE_TWICE", f"{c['sheet']} 写了两次结论")
        rows[c["sheet"]] = c
        if c["new"] == "unusable":  # 图取坏了，不作数
            continue
        old, name = c.get("old") or {}, who.get(s["who"], s["who"])
        if s.get("new"):
            k = key(s)
            if k in done and done[k]["new"] != c["new"]:
                bad("FACE_SPLIT", f"同一张新脸在 {done[k]['sheet']} 和 {c['sheet']} 上的判断不一样；两张图合起来看，new 写成一致")
            done[k] = c
        if set(old) != set(s["faces"]):
            bad("FACE_LEFT_OUT", f"{c['sheet']} 的 old 要正好写这几张：{s['faces']}"
                + (f"；漏了 {x}，拿不准写 unsure" if (x := sorted(set(s["faces"]) - set(old))) else "") + (f"；{x} 不在这张图上，去掉" if (x := sorted(set(old) - set(s["faces"]))) else ""))
        if not bare(c.get("basis")):
            bad("FACE_NO_REASON", f"{c['sheet']} 要在 basis 写对得上或对不上的脸部特征，不能只写衣服和背景")
        p = c.get("proof")
        proof = isinstance(p, dict) and p.get("from") in EVIDENCE["from"] and bare(p.get("what")) and isinstance(p.get("ms"), (int, float))
        good = match[key(s)] if s.get("new") else sum(v == "ok" for v in old.values())
        if "wrong" in old.values() and not proof and not (good and good + (c["new"] == "ok" and bool(s.get("new"))) >= 2):
            bad("FACE_DROP_NO_BASIS", f"{name} 的旧脸说存错了，依据不够：新旧不像，也可能是新脸错了，或只是换了发型。要有两张别的脸互相对得上（至少一张是旧的），或在 proof 写片中明确的画面或台词；否则改成 unsure")
        if s.get("new") and c["new"] == "ok" and s["faces"] and not good and not proof and not s.get("same"):
            bad("FACE_NEW_UNPROVEN", f"{name} 的新脸和旧脸没有一张对得上，凭什么是他？说不清就把 new 写成 unsure；旧脸裁歪了没法比，就加 --spot 放进他别处的露脸一起比")
        r = c.get("replace")
        if r is not None and r not in s["faces"]:
            bad("FACE_UNKNOWN", f"{c['sheet']} 的 replace 应是图上的旧脸，收到 {r!r}")
        elif r is not None and not (c["new"] == "ok" and s.get("new") and (s["new"].get("spot") or any(p.get("same_as") == s["who"] and any(x.get("keep") and abs(x["ms"] - s["new"]["local_ms"]) <= 1 for x in p.get("seen") or ()) for p in sub["people"]))):
            bad("FACE_NOT_REPLACED", f"{r} 没有换掉：新脸要判为 ok 才会换；取自当前窗的，还要在 people 里那一处写 keep: true")
    left = sorted(set(n for n, s in sheets.items() if s.get("kind") == "faces" and not s.get("also") and (s.get("new") or not s.get("spots"))) - set(rows))
    if left:
        bad("FACE_UNREPORTED", f"比过的图 {left} 要在 face_checks 写结论；图取坏了就把 new 写成 unusable")

    for p in sub["people"]:
        tag, seen = p.get("same_as"), p.get("seen") or ()
        have = [f for f in book.get(tag, ()) if f["status"] in ("active", "doubt")]
        me, keep = p.get("name"), [s for s in seen if s.get("keep")]
        for s in seen:
            a = s.get("at")
            if a is not None and not (len(a) == 3 and 0 <= a[0] <= 1 and 0 <= a[1] <= 1 and 0.02 <= a[2] <= 1):
                bad("PERSON_SEEN", f"“{me}”的 seen.at 应为 [脸中心 X, 脸中心 Y, 取景宽度]，都是 0 到 1 的比例")
        if keep and p.get("type") != "person":
            bad("FACE_UNKNOWN", f"“{me}”没露过脸，不能存脸")
        for s in keep:
            if not bare(s.get("look")) or not s.get("at"):
                bad("FACE_NO_LOOK", f"“{me}”要存的脸须写 at（脸在哪）和 look（这时的外貌，如 短发、没化妆）")
            if not have:
                continue
            c = next((c for (w, ms), c in done.items() if w == tag and not isinstance(ms, str) and abs(ms - s["ms"]) <= 1), None)
            if c is None:
                bad("FACE_NOT_COMPARED", f"“{me}”已经存过脸，再存 {s['ms']} 毫秒这张之前，要用 facecheck 和旧脸放在一张图上比过")
            elif c["new"] == "wrong":
                bad("FACE_KEEP_WRONG", f"“{me}”{s['ms']} 毫秒这张判断为不是他，就不要 keep")
            gone = {x.get("replace") for x in sub.get("face_checks") or ()}
            if any(bare(f.get("look")) == bare(s.get("look")) for f in have if f["id"] not in gone):
                bad("FACE_NO_CHANGE", f"“{me}”已有同样外貌（{s.get('look')}）的脸。外貌没有明显变化就不必再存；觉得有用可以留着")
        ok = [f["id"] for f in have if f["status"] == "active"]
        if tag is not None and seen and ok and "face_ref" not in p:
            bad("FACE_REF", f"“{me}”认作册子里的人，要写 face_ref：对照了他的哪几张脸 {ok}；不是靠脸认的就写 []")
        if x := sorted(set(p.get("face_ref") or ()) - set(ok)):
            bad("FACE_REF", f"“{me}”的 face_ref 写了 {x}，不是他现在可用的脸；存疑和停用的不能用来认人")

    todo, said = {r["node"]: r for r in card.get("recheck", ())}, {}
    for r in sub.get("rechecks") or ():
        s = sheets.get(r.get("sheet"))
        said[r["who"]] = r
        if r["who"] not in todo:
            bad("RECHECK_UNKNOWN", f"rechecks 里的 {r['who']} 不在调用卡的待核对清单里")
        elif not s or r["who"] not in (s.get("also") or ()):
            bad("FACE_NO_SHEET", f"重新核对 {r['who']} 要先用 facecheck --also {r['who']} 把他和现在可用的脸拼在一起看")
        if not bare(r["why"]):
            bad("FACE_NO_REASON", f"重新核对 {r['who']} 要在 why 写依据")
    if x := sorted(set(todo) - set(said)):
        bad("RECHECK_MISSING", f"{x} 是靠后来停用的脸认出来的，要在 rechecks 重新核对，拿不准写 unsure")
    return out


def stored(sub, sheets) -> list[dict]:
    """收下时把图上的信息补进结论，之后不用再翻取图记录。"""
    out = []
    for c in sub.get("face_checks") or ():
        s = sheets[c["sheet"]]
        x = s.get("new") or {}
        out.append(dict(c, who=s["who"], new_ms=x.get("ms"), **(dict(new_pick={k: x.get(k) for k in ("spot", "node", "win_id", "ep", "pos", "at", "look")}) if x.get("spot") else {})))
    return out


def shown(faces) -> list[str]:
    """印在调用卡上的脸：编号、外貌、什么时候。停用的不印。"""
    return [f"{f['id']} {f.get('look') or '初次露脸'}（{f.get('ep') or f['win_id']}）" + ("（存疑，不能用来认人）" if f["status"] == "doubt" else "") for f in faces if f["status"] in ("active", "doubt")]

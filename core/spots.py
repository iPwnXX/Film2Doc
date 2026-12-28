"""露脸位置清单：看过的每一窗里，登记过的每一处露脸（哪一部、哪一窗、第几毫秒、脸在哪）。只记位置，要看时到片源里现取。

位置编号形如 w0012-p3.2（第 12 窗登记的第 3 个人的第 2 处露脸），前面片子的加片子编号：S01E02/w0012-p3.2。
只含已收下的窗口，所以不会看到后面。挑哪几处、挑多少，都由看图的模型定，程序不排序、不推荐。
"""
from . import gallery, series
from .common import HarnessError, load_json


class Book:
    """这部片子和前面片子的人，以及每人所有的露脸位置。g 是打开着的 Ledger。"""

    def __init__(self, g):
        self.book = load_json(g.dir / "cast.json")
        self.labels, self.alias = dict(self.book["labels"]), self.book["alias"]
        self.faces, self.rows, self.missing = gallery.of(g.gallery(), self.alias), [], []
        self.nodes, sid, same = dict(self.alias), {}, {}
        for p in (g.carry or {}).get("people", ()):
            if p.get("sid"):
                sid[p["sid"]] = self.alias.get(n := f"{series.WIN}-{p['id']}", n)

        def follow(x):
            while x in same:
                x = same[x]
            return x

        past = []
        for ep, wins in (g.carry or {}).get("wins", {}).items():
            try:
                run = series.prev(ep)["run"]
            except HarnessError:
                self.missing.append(ep)
                continue
            old, before = load_json(run / "cast.json"), {f"{series.WIN}-{p['id']}": p.get("sid") for p in (series.load(run) or {}).get("people", ())}
            of = {}
            for p in old["people"]:  # 和 series.export 同一套编法：有旧编号的沿用第一个，没有的用“片子编号/编号”
                was = [follow(before[m]) for m in p["ext"]["members"] if before.get(m)]
                of[p["id"]] = key = was[0] if was else f"{ep}/{p['id']}"
                same.update({x: key for x in was if x != key})
            for f in sorted((run / "receipts").glob("w*.json")):
                r = load_json(f)
                if r["status"] == "done" and f.stem in wins:
                    past += [(of.get(old["alias"].get(n, n)), old["labels"].get(old["alias"].get(n, n), n), x) for n, x in _seen(r, f.stem, wins[f.stem][0], ep)]
        for key, name, x in past:
            who = sid.get(follow(key)) or key
            who = follow(who) if who == key else who
            self.nodes[x["spot"].rsplit(".", 1)[0]] = who
            if who not in self.book["labels"]:  # 没带进这一部的人，用最近一部里的称呼
                self.labels[who] = name
            self.rows.append(dict(x, who=who))
        for w, r in g._data()[0].items():
            self.rows += [dict(x, who=self.alias.get(n, n)) for n, x in _seen(r, w, r["origin_ms"])]
        stored = {(i, f.get("ep"), f["ms"]): f for i, fs in self.faces.items() for f in fs}
        for x in self.rows:
            x["face"] = stored.get((x["who"], x["ep"], round(x["ms"])))
        self.by = {x["spot"]: x for x in self.rows}

    def find(self, x) -> str:
        """称呼或编号 → 人。这部片子人物册里的称呼优先。"""
        for d in (self.book["labels"], self.labels):
            got = [k for k, v in d.items() if v == x and (k in self.faces or any(r["who"] == k for r in self.rows))]
            if len(got) > 1:
                raise HarnessError(f"有 {len(got)} 个人都叫 {x}，请改写编号：{got}", "AMBIGUOUS_PERSON")
            if got:
                return got[0]
        if x in self.nodes or x in self.labels:
            return self.nodes.get(x, x)
        raise HarnessError(f"没有 {x} 露脸的记录" + (f"；{self.missing} 的材料不在，没查到那里" if self.missing else ""), "UNKNOWN_PERSON")

    def of(self, who) -> list[dict]:
        return [x for x in self.rows if x["who"] == who]

    def cell(self, spot) -> dict:
        """一处露脸 → 拼图的一格。"""
        x = self.by.get(spot)
        if not x:
            raise HarnessError(f"没有 {spot} 这处露脸；编号照抄 facespots 列出来的", "UNKNOWN_SPOT")
        return dict(ms=x["ms"], zoom=gallery.zoom(x), ep=x["ep"], name=self.labels[x["who"]], info=dict(spot=spot, look=x["look"]))

    def stored(self, who, status=("active",)) -> list[dict]:
        """这个人存过的典型脸 → 拼图的格。"""
        return [dict(ms=f["ms"], zoom=gallery.zoom(f), ep=f.get("ep"), name=self.labels.get(who, who), tag=f["id"], info=dict(face=f["id"], look=f.get("look"), win_id=f.get("ep") or f["win_id"])) for f in self.faces.get(who, ()) if f["status"] in status]


def _seen(r, wid, origin, ep=None):
    for p in r.get("people", ()):
        if p["type"] == "person":
            for k, s in enumerate(p.get("seen") or (), 1):
                n = f"{wid}-{p['id']}"
                yield n, dict(spot=(f"{ep}/" if ep else "") + f"{n}.{k}", ep=ep, win=wid, ms=s["ms"], local_ms=round(s["ms"] - origin), pos=s.get("pos"), at=s.get("at"), look=s.get("look"))


def distinct(cells) -> list[dict]:
    """同一个人在同一部片子同一刻、同一块地方只留一格。"""
    out = {}
    for c in cells:
        out.setdefault((c["name"], c.get("ep"), round(c["ms"]), tuple(c["zoom"])), c)
    return list(out.values())


def line(x) -> str:
    """清单里的一行。"""
    f = x["face"]
    return "  ".join(str(v) for v in (x["spot"], f"{x['local_ms']}ms", x["pos"], x["look"], f"已存为 {f['id']}" + dict(doubt="（存疑）", removed="（停用）", retired="（已换掉）").get(f["status"], "") if f else None, None if x["at"] else "没记脸的位置，只能按左中右估") if v)

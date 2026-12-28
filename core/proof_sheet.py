"""拼图：把几格画面拼成一张，每格印上标记。取过哪些图由程序自己记，不用模型证明看过（第 17 版规则起去掉了图上的验证码）。"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import caption, contact_sheet as cs
from .common import HarnessError, atomic_write, sha


def _fit(rgb, size, box) -> bytes:
    """补黑边到统一尺寸。"""
    (w, h), (bw, bh) = size, box
    left, top = (bw - w) // 2 * 3, (bh - h) // 2
    rows = [(bytes(left) + rgb[y * w * 3:(y + 1) * w * 3]).ljust(bw * 3, b"\0") for y in range(h)]
    blank = bytes(bw * 3)
    return b"".join([blank] * top + rows + [blank] * (bh - h - top))


def _frame(rgb, size, at) -> bytes:
    """在整幅画面上框出登记的脸，at 是 [X, Y, S]。框偏了一眼就看得出来。"""
    w, h = size
    half = max(at[2] * w / 2, 4)
    x0, x1 = (min(max(round(at[0] * w + d), 0), w - 1) for d in (-half, half))
    y0, y1 = (min(max(round(at[1] * h + d), 0), h - 1) for d in (-half, half))
    out = bytearray(rgb)
    for t in (0, 1):
        for y in {min(y0 + t, y1), max(y1 - t, y0)}:
            out[(y * w + x0) * 3:(y * w + x1 + 1) * 3] = cs.INK * (x1 - x0 + 1)
        for x in {min(x0 + t, x1), max(x1 - t, x0)}:
            for y in range(y0, y1 + 1):
                out[(y * w + x) * 3:(y * w + x) * 3 + 3] = cs.INK
    return bytes(out)


def draw(src, tl, cells, file, width, cols) -> dict:
    """按格取图拼成一张。cells 每项给 ms（原片毫秒）、zoom（[X, Y, S] 或空）、tag，可选 name（印在脸上方的称呼）、box（整幅画面上要框出的脸）；None 是空格，用来补齐一行。返回图名和图的哈希。"""
    from . import series  # 避免循环引用
    home = {None: dict(src=src, tl=tl)}
    for e in {x.get("ep") for x in cells if x} - {None}:  # 前面片子的脸，到那一部的片源里取
        home[e] = series.film(e)
    for h in home.values():
        h.update(times=cs.frame_times(h["tl"], h["src"])[0], ratio=cs._aspect(h["src"]))

    def one(x):
        if x is None:
            return None
        crop, h = None, home[x.get("ep")]
        if x["zoom"]:  # 取方形，贴边时往里挪，不越界
            cx, cy, w = x["zoom"]
            t = min(1, w * h["ratio"])
            crop = (min(max(cx - w / 2, 0), 1 - w), min(max(cy - t / 2, 0), 1 - t), w, t)
        g = cs.grab(h["src"], h["tl"], [x["ms"]], width, crop, h["times"])
        if g["obtained"] != 1:
            raise HarnessError(f"取不到这一格：{x['tag']}", "NO_FRAMES")
        rgb = g["frames"][0]["rgb"]
        return _frame(rgb, g["size"], x["box"]) if x.get("box") and not x["zoom"] else rgb, g["size"]

    with ThreadPoolExecutor(4) as ex:
        got = list(ex.map(one, cells))
    box = (width, max(g[1][1] for g in got if g))
    pics = [_fit(*g, box) if g else bytes(width * box[1] * 3) for g in got]
    if any(x and x.get("name") for x in cells):  # 称呼印成一条，接在画面上方
        bars = [caption.strip(x.get("name") if x else "", width) for x in cells]
        if all(bars):
            pics, box = [b + p for b, p in zip(bars, pics)], (width, box[1] + caption.HEIGHT)
    w, h, rgb = cs.compose([(p, [x["tag"] if x else ""]) for p, x in zip(pics, cells)], box, cols)
    data = cs.png(w, h, rgb)
    file = Path(file)
    atomic_write(file, data)
    return dict(name=file.stem, sha256=sha(data), size=[w, h])

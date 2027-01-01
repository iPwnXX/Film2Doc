"""Codex 对话自己听原声时，把一窗的声音和拼图备好，由同目录的 receive.js 交给对话。

只在本机读文件，不调用模型、不联网，不需要放开权限。检查和 listen.py 用同一套：没有本窗调用卡、超出本窗、格式不对都拒绝。
  info  这一段有多长、多大、指纹，和要一起看的拼图
  part  第几截声音的编码。太长一次传不完，分截传，receive.js 接起来
  note  展示之前记一笔“送了”，返回这是第几次。这不算收到：收到没有，由对话用 core.cli received 逐张回报
"""
import argparse, base64, json, os, sys
from pathlib import Path
sys.dont_write_bytecode = True  # 装在只读位置也能跑
sys.path.insert(0, str(Path(__file__).resolve().parent))
import listen

CHUNK = 960_000  # 一截的字数，4 的倍数，单独也能解码
MOST = 3_000_000  # 一次最多这么多字节的声音，16 kHz 约 90 秒，24 kHz 约 60 秒。实测过的最长是 54 秒


def load(a):
    raw, rate = listen.get_audio(a)
    listen.require(len(raw) <= MOST, f"这一段有 {len(raw)} 字节，一次最多 {MOST}；用 --start 和 --end 分段听，前后留一点重叠")
    return raw, rate, listen.as_wav(raw, rate)


def lines(f):
    return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []


def sealed(run):
    """和 core/common.py 的同名函数一个判断：旁边目录里的校验清单列着这份底稿的计划或回执，而且全部对得上。"""
    for f in (p for name in ("checksums.sha256", "校验清单.sha256") for p in run.parent.glob("*/" + name)):
        rows = [x.split(maxsplit=1) for x in f.read_text(encoding="utf-8", errors="replace").splitlines()]
        want = {x[1].strip().removeprefix("*").removeprefix("./").removeprefix(run.name + "/"): x[0] for x in rows if len(x) == 2}
        mine = [n for n in want if n == "workplan.json" or n.startswith("receipts/")]
        if mine and all((run / n).is_file() and listen.digest((run / n).read_bytes()) == want[n] for n in mine):
            return True
    return False


def sheet(name, p):
    listen.require(p.is_file() and p.suffix == ".png", f"没有这张拼图：{name}")
    return dict(name=p.name, sha256=listen.digest(p.read_bytes()))


def info(a):
    listen.require(a.mode != "pictures" or a.sheet, "只送图时要写 sheets")
    d = dict(win=a.win, start_ms=a.start, end_ms=a.end, sound=a.mode != "pictures", silent=False)
    if d["sound"]:
        raw, rate, wav = load(a)
        text = 4 * -(-len(wav) // 3)
        d |= dict(start_ms=a.start, end_ms=a.end, rate=rate, wav_bytes=len(wav), wav_sha256=listen.digest(wav), base64_length=text, parts=-(-text // CHUNK), silent=listen.empty(a, raw, rate))
    elif a.run:
        listen.require((a.run / "cards" / f"{a.win}.json").is_file(), "没有本窗调用卡，拒绝提前读取")
    made = {(r["name"] + ".png", r["sha256"]) for r in lines(a.run / "sheets.jsonl") if r["during"] in (a.win, "after")} if a.run else set()  # 嘴形图、比脸图不带窗号，看底稿里登记的是哪一窗；after 是全部看完以后画的
    made |= {(s["name"], s["sha256"]) for r in lines(a.run / "received.jsonl") if r["state"] == "due" and r["win"] == a.win for s in r["sheets"]} if a.run else set()  # 取图命令登记给这一窗的放大图、回看图，名字随意
    sheets = []
    for s in a.sheet:
        p = Path(s).resolve()
        x = sheet(s, p)
        listen.require(not a.win or p.name.startswith(a.win + "_") or (x["name"], x["sha256"]) in made, f"这张拼图不是 {a.win} 的：{p.name}")
        sheets.append(x | dict(file=str(p)))
    listen.require(len({x["name"] for x in sheets}) == len(sheets), "一次里有两张图同名，回报时分不清；分开送")
    k = len(sheets) if a.most is None else a.most
    return d | dict(sheets=sheets[:k], later=sheets[k:])  # later 是这一批里还没轮到送的


def part(a):
    text = base64.b64encode(load(a)[2]).decode()
    i = a.n * CHUNK
    listen.require(0 <= i < len(text), "没有这一截")
    return text[i:i + CHUNK]


def note(a):
    d = info(a)
    listen.require(not d["sound"] or a.sha256 == d["wav_sha256"], "声音文件在送的途中变了，这次不算，重新送")
    f = a.run / "received.jsonl" if a.run else Path(a.obs) / "direct-ear/sent.jsonl"
    f.parent.mkdir(parents=True, exist_ok=True)
    n = sum(r["state"] == "sent" for r in lines(f)) + 1  # 同一份记录里还有别的行
    with f.open("a", encoding="utf-8") as out:
        out.write(json.dumps(dict(at=listen.now(), state="sent", n=n, **d), ensure_ascii=False) + "\n")
    return str(n)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("op", choices=("info", "part", "note"))
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--run", type=Path); src.add_argument("--wav", type=Path)
    p.add_argument("--media", help="切片目录，配合 --run"); p.add_argument("--win")
    p.add_argument("--start", type=int, help="局部毫秒，不写就从头"); p.add_argument("--end", type=int, help="局部毫秒，不写就到这一窗末尾")
    p.add_argument("--sheet", action="append", default=[], help="这一批要看的拼图，可写多次")
    p.add_argument("--most", type=int, help="这次先送前几张，其余登记成还没送")
    p.add_argument("--n", type=int, default=0); p.add_argument("--obs"); p.add_argument("--sha256"); p.add_argument("--mode", default="both", choices=("both", "sound", "pictures"))
    a = p.parse_args(argv)
    try:
        if a.media:
            os.environ["MEDIA"] = a.media
        if a.run:
            listen.require(os.environ.get("MEDIA"), "请用 --media 写切片目录")
            plan = json.loads((a.run / "workplan.json").read_text())
            listen.require(plan.get("direct"), "建计划时没写 --direct，收没收到就没有人查。加上它，换个目录重新建计划")
            listen.require(not sealed(a.run.resolve()), "底稿已经封存，再送会改动它。核对时直接看图；要听声音，用 --wav 和 --obs")
            w = next((w for w in plan["windows"] if w["win_id"] == a.win), None)
            listen.require(w, f"计划里没有窗口 {a.win}")
            a.start = 0 if a.start is None else a.start
            a.end = w["local_dur_ms"] if a.end is None else a.end
        listen.require(a.op != "note" or a.run or a.obs, "独立的声音要写 --obs")
        r = dict(info=info, part=part, note=note)[a.op](a)
    except (ValueError, OSError, KeyError) as e:
        sys.exit(f"没有备好：{e}")
    print(r if isinstance(r, str) else json.dumps(r, ensure_ascii=False))


if __name__ == "__main__":
    main()

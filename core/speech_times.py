"""台词时间：本机 Whisper 转写，取逐词时间，再用分人工具（pyannote）的开口、停口时刻校正起止。

Whisper 自带的句子时间只准到秒，常早半秒到一秒多。这里改用它的逐词对齐（DTW）定起点，并丢掉它在没人说话处反复念叨的循环句。
校正只在 700 毫秒以内吸附，离得远就保留原值，不硬凑。实测见 README“台词时间”一节。
语言不写就自动识别：全片每 30 秒认一次，不只看开头；夹着的别种语言，那几段另用那种语言转写。
输出仍是 whisper.json 的写法（offsets.from / to），读它的程序不用改；没校正前的时间留在 raw_ms。
"""
import re
import subprocess
import tempfile
from pathlib import Path

from .common import HarnessError, ffmpeg

MODEL = Path.home() / ".local/share/whisper.cpp/models/ggml-large-v3-turbo.bin"
SNAP_MS, LOOP = 700, 3  # 吸附范围；同一句连着出现几次算循环
PAUSE_MS, GAP_MS = 400, 1500  # 同一人停口多久、两词隔多久就断句
CHUNK_MS, WEAK, SURE = 30_000, 0.5, 0.8  # 每次拿多长去认语言（Whisper 一次就看这么长）；把握低于 WEAK 的多半没人说话，不算数；和主要语言不同的，要到 SURE 才换
SOLID = "\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff"  # 词与词之间不写空格的文字：中文、日文、泰文、老挝文、缅文、高棉文


def languages(x, model=MODEL, exe="whisper-cli") -> list[dict]:
    """每 30 秒认一次语言：[{ms: [起, 止], lang, p}]。没人说话的地方也会报一个，把握很低。"""
    with tempfile.TemporaryDirectory(prefix="lang-") as d:
        ffmpeg("-loglevel", "error", "-i", x, "-f", "segment", "-segment_time", str(CHUNK_MS // 1000), "-c", "copy", Path(d) / "%05d.wav")
        fs = sorted(Path(d).glob("*.wav"))
        out = []
        for k in range(0, len(fs), 200):  # 一次多给几个文件，模型只加载一次
            some = fs[k:k + 200]
            r = subprocess.run([exe, "-m", str(model), *(v for f in some for v in ("-f", str(f))), "-l", "auto", "-dl"], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace")
            got = re.findall(r"auto-detected language: (\w+) \(p = ([\d.]+)\)", r.stderr + r.stdout)
            if r.returncode or len(got) != len(some):
                raise HarnessError(f"没认全语言：{len(some)} 段只认出 {len(got)} 段；可以用 --lang 直接写语言", "LANG_FAILED")
            out += got
    return [dict(ms=[n * CHUNK_MS, (n + 1) * CHUNK_MS], lang=g, p=round(float(p), 3)) for n, (g, p) in enumerate(out)]


def choose(rows) -> tuple[str, list[dict]]:
    """全片主要是哪种语言（按把握累加），和有把握是别种语言的几段（挨着的并成一段）。"""
    score = {}
    for r in [r for r in rows if r["p"] >= WEAK] or rows:
        score[r["lang"]] = score.get(r["lang"], 0) + r["p"]
    main, other = max(score, key=score.get), []
    for r in rows:
        if r["lang"] == main or r["p"] < SURE:
            continue
        if other and other[-1]["lang"] == r["lang"] and other[-1]["ms"][1] == r["ms"][0]:
            other[-1]["ms"][1] = r["ms"][1]
        else:
            other.append(dict(ms=list(r["ms"]), lang=r["lang"]))
    return main, other


def patch(raw, part, a, b) -> None:
    """用另一种语言转写的一段 part，换掉 raw 里 a 到 b 毫秒的内容。"""
    move = lambda o: {k: v + a for k, v in o.items()}
    new = [dict(s, offsets=move(s["offsets"]), tokens=[dict(t, offsets=move(t["offsets"]), t_dtw=t["t_dtw"] + a // 10 if t.get("t_dtw", -1) >= 0 else -1) for t in s.get("tokens", [])]) for s in part["transcription"]]
    keep = [s for s in raw["transcription"] if not a <= (s["offsets"]["from"] + s["offsets"]["to"]) / 2 < b]
    raw["transcription"] = sorted(keep + new, key=lambda s: s["offsets"]["from"])


def transcribe(wav, lang=None, model=MODEL, exe="whisper-cli") -> dict:
    """跑一遍转写，返回带逐词时间的原始结果。lang 不写就自动识别；用了哪种语言记在 language 里。"""
    if not Path(model).exists():
        raise HarnessError("缺少 Whisper 权重；本工具不会自动下载", "WEIGHTS_MISSING")
    with tempfile.TemporaryDirectory(prefix="asr-") as d:
        x = Path(d) / "a.wav"
        ffmpeg("-loglevel", "error", "-i", wav, "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", x)


        def run(f, g):
            o = Path(d) / "o.json"
            o.unlink(missing_ok=True)
            r = subprocess.run([exe, "-m", str(model), "-f", str(f), "-l", g, "-ojf", "-of", str(Path(d) / "o"), "-dtw", "large.v3.turbo", "-nfa", "-mc", "0", "-sns"],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace")
            if r.returncode or not o.exists():
                raise HarnessError("转写失败：" + r.stderr[-300:], "ASR_FAILED")
            return load_json_loose(o)

        main, other, rows = lang, [], None if lang else languages(x, model, exe)
        if rows:
            main, other = choose(rows)
        got = run(x, main or "auto")
        for o in other:
            (a, b), part = o["ms"], Path(d) / "part.wav"
            ffmpeg("-loglevel", "error", "-ss", f"{a / 1000}", "-t", f"{(b - a) / 1000}", "-i", x, "-c:a", "pcm_s16le", part)
            patch(got, run(part, o["lang"]), a, b)
            part.unlink()
    got["language"] = dict(main=main or "auto", by="配置" if lang else "自动识别", **(dict(other=other) if other else {}), **(dict(heard=rows) if rows else {}))
    return got


def load_json_loose(p):
    """逐词输出常把一个汉字拆成几截坏字节。原样留着，拼回去再认，见 whole。"""
    import json
    return json.loads(Path(p).read_text(encoding="utf-8", errors="surrogateescape"))


def whole(s) -> str:
    """拼好的坏字节认回原来的字；真的坏了才换成替换字符。"""
    return s.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def join(texts) -> str:
    """把词连成一句：中日文等不加空格，其余加。"""
    out = ""
    for t in texts:
        out += ("" if not out or re.search(f"[{SOLID}]$", out) and re.match(f"[{SOLID}]", t) else " ") + t
    return out


def through(row, limit):
    """窗尾跨句时只展示有逐词时间支持的前缀，不把后文和原始 token 放进派发副本。"""
    words = row.get("words") or []
    end = row["offsets"]["to"]
    prefix = []
    for word in words:
        if not isinstance(word, dict) or not isinstance(word.get("text"), str):
            break
        start, stop = word.get("start_ms"), word.get("end_ms")
        if not isinstance(start, (int, float)) or not isinstance(stop, (int, float)) or start >= limit or stop > limit:
            break
        prefix.append(word)
    if end <= limit and len(prefix) == len(words):
        return row
    return dict(offsets={"from": row["offsets"]["from"], "to": min(end, limit)},
                words=prefix, text=join(w["text"] for w in prefix) + "…", clipped=True)


def words(seg) -> list[dict]:
    """一句里的词：起点取逐词对齐，终点取该词自带的结束。中日文等不写空格，转写给的每一小截算一个词。"""
    out, half = [], False
    for t in seg.get("tokens", []):
        s = t["text"]
        if s.startswith("[_") or not re.search(r"[\w\udc80-\udcff]", s):
            continue
        cut, half = half, whole(out[-1]["text"] + s if half else s).endswith("\ufffd")  # 上一截是半个字，就接在它后面
        at = t["t_dtw"] * 10 if t.get("t_dtw", -1) >= 0 else t["offsets"]["from"]
        if not out or not cut and (s.startswith(" ") or re.match(f"[{SOLID}\udc80-\udcff]", s)):
            out.append(dict(start_ms=at, end_ms=max(at, t["offsets"]["to"]), text=s.strip()))
        else:
            out[-1].update(end_ms=max(out[-1]["end_ms"], t["offsets"]["to"]), text=out[-1]["text"] + s)
    return [w | dict(text=x) for w in out if re.search(r"\w", x := whole(w["text"]))]


def _near(x, marks):
    m = min(marks, key=lambda t: abs(t - x), default=None)
    return round(m) if m is not None and abs(m - x) <= SNAP_MS else round(x)


def loops(rows) -> set[int]:
    """同一句连着出现 LOOP 次以上，第二句起的序号。可能是转写卡住了，也可能片中真的在重复或倒回重放，所以只标不删。"""
    norm = lambda r: re.sub(r"[\W_]+", "", r["text"]).lower()
    more, i = set(), 0
    while i < len(rows):
        j = i
        while j + 1 < len(rows) and norm(rows[j + 1]) == norm(rows[i]):
            j += 1
        if j - i + 1 >= LOOP:
            more |= set(range(i + 1, j + 1))
        i = j + 1
    return more


def split(w, turns) -> list[list]:
    """转写常把几个人的话连成一句。中间停得久，或分人结果显示换了人、停过口，就断开。"""
    def turn(x):
        pick = lambda slack: max((t for t in turns if t["start_ms"] - slack <= x <= t["end_ms"] + slack), key=lambda t: t["start_ms"], default=None)
        return pick(0) or pick(200)
    out = [w[:1]]
    for a, b in zip(w, w[1:]):
        x, y = turn(a["start_ms"]), turn(b["start_ms"])
        new = x and y and x is not y and y["start_ms"] > x["start_ms"] and (x.get("speaker") != y.get("speaker") or y["start_ms"] - x["end_ms"] >= PAUSE_MS)
        if new or b["start_ms"] - a["end_ms"] >= GAP_MS:
            out.append([])
        out[-1].append(b)
    return out


def correct(asr, turns) -> dict:
    """校正整份转写。turns 是分人结果 [{start_ms, end_ms, speaker}]。"""
    a, b = [t["start_ms"] for t in turns], [t["end_ms"] for t in turns]
    rows, more = [], loops(asr["transcription"])
    for i, s in enumerate(asr["transcription"]):
        w = words(s)
        if not w:
            continue
        parts = split(w, turns)
        for p in parts:
            x, y = _near(p[0]["start_ms"], a), _near(p[-1]["end_ms"], b)
            x, y = (x, y) if y - x >= 80 else (round(p[0]["start_ms"]), round(max(p[-1]["end_ms"], p[0]["start_ms"] + 80)))
            rows.append(dict(offsets={"from": x, "to": y}, text=whole(s["text"]) if len(parts) == 1 else " " + join(k["text"] for k in p), raw_ms=[s["offsets"]["from"], s["offsets"]["to"]], words=p) | (dict(again=True) if i in more else {}))
    return dict(schema="oaa-asr/1.0", timing="whisper-dtw+pyannote" if turns else "whisper-dtw", repeated=len(more), **({"language": asr["language"]} if asr.get("language") else {}), transcription=rows)

"""拿听音模型报的台词时间，和转写的逐词时间比。连着几句都往同一边偏很多，就提醒看片的模型去核对。

只提醒：不改时间，不退回，也不判断是哪一边错。差零点几秒不提。
起因：一次听音里连续 6 句整体晚了 1.4 到 1.8 秒，它自己都标着有把握。
也标出多半是转写凭空编的句子，见 made_up；同样只提醒，不删。
"""
import difflib
import re

MORE = 5  # 听音里连着多少个不同的词在转写里找不到，才提醒
OFF_MS, RUN = 1000, 3  # 差到多少毫秒才算偏；连着几句才提醒
SHORT_MS, SLOW_MS, APART_MS = 150, 2500, 1500  # 整句短过这么多，或平均一个词拖这么久，时间就不像真有人在说；前后隔开多少才算单独一处
LONG_MS, KEEP_MS = 8000, 2500  # 一句拖到这么长、字又这么少，算可疑；可疑的句子两头各留多少仍当有人说话
SIDE_MS = 3000  # 转写多取窗口两边这么多，窗边的句子才对得上
TOKEN = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]|[^\W_\u3040-\u30ff\u3400-\u9fff]+(?:['’][^\W_\u3040-\u30ff\u3400-\u9fff]+)*")  # 中日文按字，其他按词


def tokens(text) -> list[str]:
    return [x.replace("’", "'") for x in TOKEN.findall(text.lower())]


def shifts(speech, words) -> dict[int, int]:
    """{第几句: 听音的起点比转写晚多少毫秒}。句首的词对得上、且至少连着两个词一样，才比。"""
    ear = [(w, i if n == 0 else None) for i, s in enumerate(speech) for n, w in enumerate(tokens(s["text"]))]
    asr = [(t, w["start_ms"] if n == 0 else None) for w in words for n, t in enumerate(tokens(w["text"]))]  # 一个词拆成几个字的，只有头一个字知道时间
    out = {}
    for b in difflib.SequenceMatcher(None, [x[0] for x in ear], [x[0] for x in asr], False).get_matching_blocks():
        for k in range(b.size if b.size > 1 else 0):
            i, t = ear[b.a + k][1], asr[b.b + k][1]
            if i is not None and t is not None:
                out[i] = round(speech[i]["start_ms"] - t)
    return out


def extra(speech, words) -> list[dict]:
    """听音多写出来的词：连着一串在转写里都没有。只有零星几个词不同的不提，反复同一个词的（哼唱、喊叫）也不提。"""
    ear = [(t, i) for i, s in enumerate(speech) for t in tokens(s["text"].replace("[unclear]", " "))]
    hit = {b.a + k for b in difflib.SequenceMatcher(None, [x[0] for x in ear], [t for w in words for t in tokens(w["text"])], False).get_matching_blocks() for k in range(b.size)}
    out, run = [], []
    for k in range(len(ear) + 1):
        if k < len(ear) and k not in hit:
            run.append(ear[k])
            continue
        if len({t for t, _ in run}) >= MORE:
            ids = [i for _, i in run]
            out.append(dict(local_ms=[speech[ids[0]]["start_ms"], speech[ids[-1]]["end_ms"]], words=" ".join(t for t, _ in run), lines=[speech[i]["text"] for i in dict.fromkeys(ids)]))
        run = []
    return out


def odd(r) -> str | None:
    """字数和时长明显对不上的一句：几个词拖了很久，多半是转写在没人说话时编的。只看转写自己，不用听音。返回给人看的说明，没问题返回 None。"""
    ms, n = r["offsets"]["to"] - r["offsets"]["from"], len(tokens(r["text"]))
    if n and ms >= LONG_MS and ms / n >= SLOW_MS:
        return f"可疑：{n} 个词拖了 {ms / 1000:.0f} 秒，多半是没人说话时编出来的，也可能只有开头或结尾一小下是真的"


def hint(r) -> str | None:
    """印在转写旁边的提醒：时长可疑的，和连着重复的。"""
    return odd(r) or ("和前一句一样，连着重复：可能是转写卡住了，也可能片中真的说了几遍" if r.get("again") else None)


def made_up(speech, asr, org, dur) -> list[dict]:
    """多半是转写凭空编的句子：听音在那附近没听到人说话，时间又不像真有人在说，两样都占才算。

    转写在没人说话的地方常编出客套话。只看听音不行，听音会漏掉整段对白；只看时间也不行，真的短应声也很短。
    挨着的几句里只要有一句正常，就都不提：真话常被拆出零碎的一截。
    """
    def bad(r):
        s, e, starts = r["offsets"]["from"], r["offsets"]["to"], [w["start_ms"] for w in r.get("words", ())]
        n = len(tokens(r["text"]))
        return bool(n and starts and (min(s, *starts) >= org + APART_MS or org <= 0) and max(starts) <= org + dur - APART_MS  # 贴着窗边的不提：隔壁窗的人声，这次听音听不到
                    and (e - s <= SHORT_MS or (e - s) / n >= SLOW_MS)
                    and not any(x["end_ms"] + org > s - APART_MS and x["start_ms"] + org < e + APART_MS for x in speech))
    groups, end = [], None
    for i, r in enumerate(asr, 1):
        if "offsets" not in r:
            continue
        if end is None or r["offsets"]["from"] - end >= APART_MS:
            groups.append([])
        groups[-1].append((i, r))
        end = max(end or 0, r["offsets"]["to"])
    return [dict(id=f"t{i:03d}", local_ms=[r["offsets"]["from"] - org, r["offsets"]["to"] - org], text=r["text"].strip()) for g in groups if all(bad(r) for _, r in g) for i, r in g]


def runs(got) -> list[list[int]]:
    """连着偏向同一边的句子。中间比不了的句子跳过，不打断；对得上的一句就打断。"""
    out, cur = [], []
    for i in sorted(got):
        side = 0 if abs(got[i]) < OFF_MS else 1 if got[i] > 0 else -1
        if cur and side != (1 if got[cur[-1]] > 0 else -1):
            out, cur = [*out, cur], []
        if side:
            cur.append(i)
    return [x for x in [*out, cur] if len(x) >= RUN]


def check(speech, asr, org, dur) -> dict:
    """speech 的时间从 org（原片毫秒）算起，长 dur；asr 是整份转写。"""
    near = [dict(start_ms=w["start_ms"] - org, text=w["text"]) for r in asr for w in r.get("words", ()) if -SIDE_MS <= w["start_ms"] - org <= dur + SIDE_MS]
    got, off = shifts(speech, near), []
    for ids in runs(got):
        ds = sorted(got[i] for i in ids)
        off.append(dict(local_ms=[speech[ids[0]]["start_ms"], max(speech[i]["end_ms"] for i in ids)], side="听音比转写晚" if ds[0] > 0 else "听音比转写早", by_ms=[min(map(abs, ds)), max(map(abs, ds))],
                        lines=[dict(ear_ms=speech[i]["start_ms"], asr_ms=speech[i]["start_ms"] - got[i], text=speech[i]["text"]) for i in ids]))
    return dict(lines=len(speech), compared=len(got), off=off, **(dict(extra=more) if (more := extra(speech, near)) and near else {}),
                **(dict(made_up=odd) if (odd := made_up(speech, asr, org, dur)) else {}))

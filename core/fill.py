"""收卷前先补格式：程序本来就知道的，不退回去让模型再填一遍。

只动格式，不动模型写的句子、判断和依据。补了什么列在回执的 filled 里，原始答卷照旧原样存档。
每一条都来自真实退回过的答卷。加新的之前先问：这是程序确实知道的，还是在替模型下判断？后者不许放进来。
"""
import copy
import re

from . import schema

RANK = {k: i for i, k in enumerate(schema.LEVELS)}
CUT_MS, NEAR_MS = 45, 100  # 镜头起止和切点差这么近算同一刀；自称取自锚点却没写是哪个，在这么近之内找
TOL_MS = dict(anchor=100, model=300)  # 没写误差时的默认值，取自前六集最常写的数
WHO = ("speaker_id", "candidates", "participants", "on_screen")


# 选项写成了中文，而且只对得上一个词的，直接换。一个中文词可能对上两个的不收：如“画外音”，既可能是人在画外说话，也可能是只给观众听的旁白；“没有”“其他”也不收
SAME = dict(
    vocals=dict(男声="male", 男="male", 女声="female", 女="female", 男女都有="both", 男女声="both", 男女声都有="both"),
    loudness=dict(清楚="clear", 较弱="weak", 几乎听不见="barely"),
    song_sure=dict(确定="sure"), lyrics_heard=dict(清楚="clear", 听清了="clear", 部分听清="partly", 没听清="unclear", 听不清="unclear"),
    lips={"在动": "moving", "闭着": "closed", "闭着嘴": "closed", "看不清": "unclear"},
    kind=dict(音乐="music", 配乐="music", 歌曲="song", 环境声="ambience", 音效="effect", 对白="dialogue", 旁白="narration", 动作="action", 画面文字="on_screen_text"),
    level=dict(外貌="look", 身份="role", 名字="name"),
    result=dict(已确认="confirmed", 确认="confirmed", 很可能="likely", 推翻="overturned", 被推翻="overturned"),
    about=dict(关系="relation", 身份="identity", 经历="past"))
SAME["from"] = SAME["evidence"] = dict(看到="seen", 听到="heard", 推断="inferred")
UNSURE = ("不确定", "不知道", "未知", "分不清")


def _plain(v, rule, key=""):
    """选项填的是中文，换成这一栏收的词。返回（换好的, 换了几处）。只碰选项栏，写句子的栏不动。"""
    if isinstance(rule, tuple) and isinstance(v, str) and v not in rule:
        w = SAME.get(key, {}).get(v.strip()) or next((x for x in (schema.UNKNOWN, "unsure") if v.strip() in UNSURE and x in rule), None)
        return (w, 1) if w in rule else (v, 0)
    if isinstance(rule, list) and isinstance(v, list):
        got = [_plain(x, rule[0], key) for x in v]
        return [x for x, _ in got], sum(n for _, n in got)
    if isinstance(rule, dict) and isinstance(v, dict):
        got = {k: _plain(x, rule.get(k), k) for k, x in v.items()}
        return {k: x for k, (x, _) in got.items()}, sum(n for _, n in got.values())
    return v, 0


def asked(x) -> list[str]:
    """一条疑问问的是谁：写了 who 就照它；没写，就是问题里用花括号标出来的人。"""
    if x.get("who"):
        return list(x["who"]) if isinstance(x["who"], (list, tuple)) else [x["who"]]
    return list(dict.fromkeys(n.strip() for n in re.findall(r"\{([^{}|]+)\}", str(x.get("what") or ""))))


def _bare(x):
    """整格就是 {称呼} 时去掉花括号；句子里的不动。"""
    m = re.fullmatch(r"\{([^{}|]+)\}", x.strip()) if isinstance(x, str) else None
    return m[1].strip() if m else [_bare(v) for v in x] if isinstance(x, list) else x


def _unsure(row, rules):
    """“不确定”各栏用的词不同：只认 unknown 的写了 unsure，或反过来，换成这一栏认的那个。"""
    n = 0
    for k, v in row.items():
        r = rules.get(k)
        w = dict(unknown="unsure", unsure="unknown").get(v) if isinstance(v, str) else None
        if isinstance(r, tuple) and w in r and v not in r:
            row[k], n = w, n + 1
    return n


def _listed(row, rules):
    """该写成列表的写成了一个词，就包成列表。"""
    out = [k for k, v in row.items() if isinstance(rules.get(k), list) and not isinstance(rules[k][0], dict) and isinstance(v, str) and v.strip()]
    row.update({k: [row[k]] for k in out})
    for k, v in row.items():  # 脚本把一个词拆成了一个个字母
        if isinstance(rules.get(k), list) and isinstance(rules[k][0], tuple) and isinstance(v, list) and all(isinstance(x, str) and len(x) == 1 for x in v) and "".join(v) in rules[k][0]:
            row[k] = ["".join(v)]
            out.append(k)
    return out


def answer(sub: dict, card: dict, cuts=()) -> tuple[dict, list[str]]:
    """返回（补好的答卷, 补了什么）。cuts 是本窗看得到的切点 [(局部毫秒, 编号)]，含归相邻窗负责的。写法乱到认不出的原样放过，由后面的检查去说。"""
    out, did = copy.deepcopy(sub), {}
    note = lambda what, n=1: did.__setitem__(what, did.get(what, 0) + n)
    rows = lambda k: [x for x in out.get(k) or () if isinstance(x, dict)] if isinstance(out.get(k), list) else []
    for k in ("read_code", "lip_codes"):  # 旧写法，已经不用
        out.pop(k, None)
    for x in rows("face_checks") + rows("rechecks"):
        x.pop("code", None)
    for key, rule in dict(people=schema.PERSON, face_checks=schema.FACE_CHECK, rechecks=schema.RECHECK, fixes=schema.FIX).items():
        for i, x in enumerate(out.get(key) if isinstance(out.get(key), list) else ()):
            out[key][i], n = _plain(x, rule)
            if n:
                note("选项里的中文换成对应的词", n)
    for i, x in enumerate(out.get("events") if isinstance(out.get("events"), list) else ()):
        if isinstance(x, dict) and x.get("track") in schema.TRACKS:
            out["events"][i], n = _plain(x, schema.COMMON | schema.FIELDS[x["track"]])
            if n:
                note("选项里的中文换成对应的词", n)
    out["story"], n = _plain(out.get("story"), schema.STORY)
    if n:
        note("选项里的中文换成对应的词", n)
    if out["story"] is None:
        out.pop("story")
    _people(rows("people"), card, note)
    _since(rows("people"), rows("events"), card, out.get("win_id"), note)
    gone = {d.get("anchor_id") for d in rows("anchors") if d.get("action") == "reject"}
    for e in rows("events"):
        if schema.take_role(e, card.get("names", {})):
            note("方括号里的身份另存一栏，说话人仍记 unknown")
        _event(e, [c for c in cuts if c[1] not in gone], note)
    story = out.get("story")
    for x in (story.get("open") if isinstance(story, dict) and isinstance(story.get("open"), list) else ()):
        if isinstance(x, dict) and "who" in x and x["who"] != (v := _bare([x["who"]] if isinstance(x["who"], str) else x["who"])):
            x["who"] = v
            note("去掉称呼外面多余的花括号")
        if isinstance(x, dict) and not x.get("who") and (v := asked(x)):
            x["who"] = v
            note("疑问没写问的是谁，按句子里花括号标出的人记")
    return out, [f"{k}（{n} 处）" for k, n in did.items()]


def _people(people, card, note):
    names, info, ages = card.get("names", {}), card.get("info", {}), card.get("ages", {})
    for p in people:
        for k in ("name", "same_as", "closest", "before", "other_age_of"):
            if isinstance(p.get(k), str) and _bare(p[k]) != p[k]:
                p[k] = _bare(p[k])
                note("去掉称呼外面多余的花括号")
        if _listed(p, schema.PERSON):
            note("单个值包成列表")
        same = p.get("same_as")
        i = names.get(same, same) if isinstance(same, str) else None
        old = info.get(i)
        if not old:
            continue
        shown = next((n for n, x in names.items() if x == i), None)
        if not p.get("name") and old.get("name"):
            p["name"] = shown or old["name"]
            note("册子里的人，沿用册子的称呼")
        if not p.get("type") and old.get("type") and (old["type"] == "person" or not p.get("seen")):  # 以前只听到声音、只当一群人记的，这次露了脸，该算什么由看片的定
            p["type"] = old["type"]
            note("册子里的人，沿用册子的类型")
        if p.get("name") in (old.get("name"), shown):
            if RANK.get(p.get("level"), -1) < RANK.get(old.get("level"), -1):
                p["level"] = old["level"]
                note("称呼没变，沿用册子的级别")
        if p.get("before") is not None and p["before"] in (old.get("name"), shown, same):
            p.pop("before")
            note("before 和册子上的称呼一样，不用另写")
        if not str(p.get("age_group") or "").strip() and ages.get(i):
            p["age_group"] = ages[i]
            note("册子里的人，沿用册子的年龄段")


def _since(people, events, card, mine, note):
    """新称呼有依据、没写从什么时候起叫：从最早的依据算起。写了的不动；写早了、之前该叫什么，仍由后面的检查去说。"""
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)
    names, info = card.get("names", {}), card.get("info", {})
    talk = [e for e in events if e.get("track") == "speech" and num(e.get("start_ms")) and num(e.get("end_ms"))]
    for p in people:
        same = p.get("same_as")
        old = info.get(names.get(same, same), {}) if isinstance(same, str) else {}
        if p.get("since") is not None or p.get("level") not in ("role", "name") or old and (p.get("name"), p["level"]) == (old.get("name"), old.get("level")):
            continue
        at = [x for x in p.get("basis") or () if isinstance(x, dict) and num(x.get("ms"))]
        if at:  # 名字在一句话中间说出来，从这句开头算起；依据在前面的窗里，这一窗一开头就能这样叫
            p["since"] = min(0 if x.get("win", mine) != mine else min([e["start_ms"] for e in talk if e["start_ms"] <= x["ms"] <= e["end_ms"]], default=x["ms"]) for x in at)
            note("新称呼没写从何时起，从最早的依据算起")


def _event(e, cuts, note):
    t = e.get("track")
    if t not in schema.TRACKS:
        return
    for k in WHO:
        if k in e and _bare(e[k]) != e[k]:
            e[k] = _bare(e[k])
            note("去掉称呼外面多余的花括号")
    if _listed(e, schema.COMMON | schema.FIELDS[t]):
        note("单个值包成列表")
    if n := _unsure(e, schema.COMMON | schema.FIELDS[t]):
        note("“不确定”换成这一栏认的写法", n)
    if e.get("speaker_id") not in (None, *schema.NOBODY) and e.get("candidates") == [e["speaker_id"]]:
        e.pop("candidates")
        note("已经写定是谁，去掉只写了他自己的候选")
    edges = [e[k] for k in ("start_ms", "end_ms") if isinstance(e.get(k), (int, float)) and not isinstance(e.get(k), bool)]
    near = lambda gap: list(dict.fromkeys(a for x in edges for ms, a in cuts if abs(ms - x) <= gap))
    if not e.get("anchor_ids"):
        ids = near(CUT_MS) if t == "shot" else []
        if not ids and e.get("time_source") == "anchor":
            ids = near(NEAR_MS)
            if not ids:
                e["time_source"] = "model"
                note("附近没有切点，时间来源改记为自己估的")
        if ids:
            e["anchor_ids"] = ids
            note("起止正好在切点上，写上切点编号")
    if "time_source" not in e:
        e["time_source"] = "anchor" if e.get("anchor_ids") else "model"
        note("补上时间来源")
    if "tol_ms" not in e:
        e["tol_ms"] = TOL_MS.get(e["time_source"], TOL_MS["model"])
        note("补上默认的时间误差")

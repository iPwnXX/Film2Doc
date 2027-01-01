"""底稿字段的唯一规则：四轨事件、人物表、修订记录各有哪些字段、能填什么值。

门禁、收工检查、调用卡和旧底稿转换都读这里，不在别处另写一份。规则之外的字段一律退回；
实验自己要留的东西放进 ext，读底稿的程序不依赖它。
"""
import json
import re
from collections import Counter
from pathlib import Path

from .common import HarnessError, atomic_write, dump_json, jsonl, load_json, read_jsonl

FORMAT = 9  # 底稿格式版本，写进每份底稿的 meta.json。增删改字段都要加 1，并在 format-version.md 和 draft_meta.HISTORY 各记一笔
WRITABLE = 4  # 这一版格式起的底稿可以接着写：5 只多一种依据，6 只去掉验证码、多几个可选值，旧内容照样合规。以后改动会让旧内容不合规时，把它提到新版本
VERSION = f"oaa-event/{FORMAT}"
TRACKS = ("shot", "speech", "visual", "sound")
UNKNOWN, MULTI = "unknown", "multi"
NOBODY = (UNKNOWN, MULTI)  # speaker_id 的两个特殊值：拿不准是谁、几个人同时说拆不开。都不是人物编号
PROGRAM = {"id", "win_id", "merged_ids", "overlap_unconfirmed", "names", "names_now", "wrong_name"}  # 只由程序写，答卷里不许出现

# 每个字段：类型，或允许值的元组；[x] 表示列表
COMMON = dict(track=TRACKS, start_ms=float, end_ms=float, time_source=("anchor", "model"), tol_ms=float, anchor_ids=[str], observation=str,
              evidence=[("seen", "heard", "asr", "acoustic", "separated", "subtitle", "inferred")], uncertain=bool, uncertain_note=str, ext=dict)
LOUDNESS = ("clear", "weak", "barely", "unsure")  # 清楚、较弱、几乎听不见、不确定：普通人看片时听不听得到
# 是不是在唱，和歌词听没听清，是两回事，分开标
SONG = dict(loudness=LOUDNESS, song_sure=("sure", "unsure"), lyrics_heard=("clear", "partly", "unclear", "none"))
FIELDS = dict(
    shot=dict(on_screen=[str], shot_size=str, camera=str, scene=str, transition_in=str, cut_note=str, quick_cuts=float),
    speech=dict(speaker_id=str, candidates=[str], speaker_note=str, kind=("dialogue", "narration", "song"), text=str, tone=str, visibility=("on", "off", "partial", UNKNOWN), lips=("moving", "closed", "unclear"), language=str, **SONG),
    visual=dict(kind=("action", "on_screen_text", UNKNOWN), text=str, participants=[str]),
    sound=dict(kind=("music", "song", "ambience", "effect", "voice_nonverbal", UNKNOWN), diegetic=("diegetic", "non_diegetic", UNKNOWN),
               vocals=("male", "female", "both", UNKNOWN), lyrics=str, mood=str, style=str, **SONG))
REQUIRED = dict(shot=("observation",), speech=("speaker_id", "kind", "text"), visual=("observation", "kind"), sound=("observation", "kind", "diegetic", "loudness"))
ALWAYS = ("time_source", "tol_ms")  # 轨道与起止时间由门禁另查

LEVELS = ("look", "role", "name")  # 称呼有多明确：外貌、身份、名字
SURE = ("high", "medium")
# 一条依据：什么时候、看到还是听到、具体是什么。win 只在依据来自前面的窗时写
EVIDENCE = {"ms": float, "from": ("seen", "heard", "text"), "what": str, "win": str}
GUESSED = EVIDENCE | {"from": (*EVIDENCE["from"], "inferred")}  # 备注、关系和情节可以靠推断，照实写；称呼升级的依据不行
IDENTITY = dict(name=str, level=LEVELS, sure=SURE)
# 人物备注：新知道的关系、身份、经历，写不写由模型定
NOTE = dict(text=str, about=("relation", "identity", "trait", "past", "other"), **GUESSED)
RELATION = {"to": str, "is": str, "wrong": bool, **GUESSED}
# 每窗看完后交代的理解。写法见 understanding.py
STORY = dict(so_far=str, new=[dict(fact=str, key=bool, **GUESSED)], open=[dict(kind=("guess", "question"), what=str, why=str, who=[str])],
             close=[dict(id=str, result=("confirmed", "likely", "overturned", "answered", "dropped"), now=str, **GUESSED)], changed=[dict(was=str, now=str, rows=[str], **GUESSED)],
             looks=[dict(id=str, found=str, changed=bool)], no_change=str)
FIX = dict(target_id=str, after=dict, reason=str, look=str)  # 回看后改前面某条记录

# 人物露脸的一处。at 是脸的中心和取景宽度（占画面的比例）；keep 表示存成典型脸，look 写这时的外貌
SEEN = dict(ms=float, pos=("only", "left", "center", "right"), at=[float], keep=bool, look=str)
FACE = ("ok", "wrong", "unsure")
# 存新脸前把新旧脸放在一张图上比过的结论；停用过一张脸之后，对靠它认出的人重新核对的结论。规矩见 gallery.py
FACE_CHECK = dict(sheet=str, new=(*FACE, "unusable"), old=dict, basis=str, proof=EVIDENCE, replace=str)
RECHECK = dict(who=str, result=("same", "different", "unsure"), sheet=str, why=str)

ENTITY = dict(id=str, type=("person", "voice", "group"), **IDENTITY, former=[str], notes=[dict], maybe=[dict], relations=[dict], age_group=str, other_ages=[str], appearance=str, voice=str, names_heard=[str], confidence=("high", "medium", "low"), note=str, ext=dict)
# 答卷 people 里的一项：本窗见到或听到的一个人。登记规矩见 cast.py
PERSON = dict(id=str, type=("person", "voice", "group"), **IDENTITY, since=float, before=str, notes=[NOTE], present=bool, basis=[EVIDENCE], maybe=[dict(name=str, **GUESSED)], wrong_names=[dict(name=str, **EVIDENCE)], relations=[RELATION],
              age_group=str, other_age_of=str, other_age_why=str, appearance=str, voice=str, names_heard=[str], seen=[SEEN], same_as=str, face_ref=[str], closest=str, why=str, note=str, ext=dict)
REVISION = dict(id=str, target_id=str, op=("edit", "merge", "retract"), before=dict, after=dict, into=str, adopt=bool, reason=str, producer=str, at=str, ext=dict)


def _fits(v, rule) -> bool:
    if isinstance(rule, list):
        return isinstance(v, list) and all(_fits(x, rule[0]) for x in v)
    if isinstance(rule, dict):
        return isinstance(v, dict) and all(k in rule and _fits(x, rule[k]) for k, x in v.items())
    if isinstance(rule, tuple):
        return isinstance(v, str) and v in rule
    if rule is float:
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    return isinstance(v, rule)


def _where(v, rule, at="") -> list[tuple[str, object, str]]:
    """错在哪一格：返回 [(位置, 写成了什么, 该怎么写)]。列表里第几项、哪个字段都说清楚，免得把整项当成写错了。"""
    if isinstance(rule, list) and isinstance(v, list):
        return [r for i, x in enumerate(v, 1) for r in _where(x, rule[0], f"{at} 第 {i} 项")]
    if isinstance(rule, dict) and isinstance(v, dict):
        return [r for k, x in v.items() for r in ([(f"{at} 的 {k}", x, f"没有这个字段，能写的是 {'、'.join(rule)}")] if k not in rule else _where(x, rule[k], f"{at} 的 {k}"))]
    return [] if _fits(v, rule) else [(at, v, f"应为 {_say(rule)}；不知道就不写" + ("或写 unknown" if isinstance(rule, tuple) and UNKNOWN in rule else ""))]


def _say(rule) -> str:
    if isinstance(rule, list):
        return f"列表，每项为 {_say(rule[0])}"
    if isinstance(rule, dict):
        return "{" + ", ".join(f"{k}: {_say(r)}" for k, r in rule.items()) + "}"
    return " | ".join(rule) if isinstance(rule, tuple) else {float: "数字", str: "文字", bool: "true | false", dict: "对象"}[rule]


def _check(row, rules, need, skip=()) -> list[tuple[str, str, str]]:
    out = []
    for k, v in row.items():
        if k in skip:
            continue
        if k not in rules:
            out.append(("FIELD_UNKNOWN", k, "规则里没有这个字段；实验自留内容请放进 ext"))
        elif not _fits(v, rules[k]):
            out += [("FIELD_VALUE", k + p, f"写成了 {str(x)[:40]!r}，{why}") for p, x, why in _where(v, rules[k])[:3]]
    return out + [("FIELD_MISSING", k, f"必填，应为 {_say(rules[k])}") for k in need if k not in row]


ROLE = re.compile(r"\s*[\[【](.*\w.*)[\]】]\s*", re.S)


def take_role(e, names=()) -> bool:
    """说话人写成 [身份]：知道他是干什么的，不知道是谁。身份存进 ext.role，speaker_id 仍记 unknown，不算登记了一个人。册子里的称呼不能这样写，原样留着，交卷时会被指出来。"""
    m = ROLE.fullmatch(e["speaker_id"]) if e.get("track") == "speech" and isinstance(e.get("speaker_id"), str) else None
    if not m or m[1].strip() in names or not isinstance(e.get("ext", {}), dict):
        return False
    e.update(speaker_id=UNKNOWN, ext=(e.get("ext") or {}) | dict(role=m[1].strip()))
    if not str(e.get("speaker_note") or "").strip():
        e["speaker_note"] = f"身份按内容判断：{m[1].strip()}"
    return True


def role(e) -> str | None:
    """这一句写的身份；没写，或后来认出是谁了，就是 None。"""
    return (e.get("ext") or {}).get("role") if e.get("speaker_id") == UNKNOWN and isinstance(e.get("ext"), dict) else None


def _check_speaker(e) -> list[tuple[str, str, str]]:
    """拿不准可以标，但要交代清楚；说话人就在画面里的，不能推说不知道。"""
    who, some = e.get("speaker_id"), e.get("candidates")
    if who not in NOBODY:
        return [("SPEAKER_MIXED", "candidates", "已经写定是谁，就不要再列候选；真拿不准，speaker_id 改写 unknown")] if some else []
    out = []
    if not any(c.isalnum() for c in str(e.get("speaker_note") or "")) and not (who == MULTI and isinstance(some, list) and len(set(map(str, some))) > 1):
        out.append(("SPEAKER_NO_REASON", "speaker_note", f"speaker_id 写了 {who}，须写明原因，例如“全程画外，两个女声相近，前后没有称呼”" + ("；知道是哪几个人，就写进 candidates，不用另写原因" if who == MULTI else "")))
    if who == UNKNOWN and "visibility" not in e:
        out.append(("FIELD_MISSING", "visibility", "标 unknown 前先看说话人在不在画面里：off | partial | unknown"))
    if who == UNKNOWN and e.get("visibility") == "on" and e.get("lips") != "unclear":
        out.append(("SPEAKER_IN_PICTURE", "speaker_id", "说话人就在画面里，请在 people 登记并写他的称呼；不知道名字就用外貌称呼。加密看过嘴形仍分不清是谁开口，就写 lips: unclear"))
    if who == MULTI and isinstance(some, list) and len(set(map(str, some))) == 1:
        out.append(("FIELD_VALUE", "candidates", "multi 是几个人同时说，候选只有一个时请直接写他，或改写 unknown"))
    return out


def check_event(e: dict, stored=False) -> list[tuple[str, str, str]]:
    """返回 [(错误码, 字段, 说明)]。stored=True 用于已落盘的事件，允许程序写的字段。"""
    t = e["track"]
    out = _check(e, COMMON | FIELDS[t], (*ALWAYS, *REQUIRED[t]), {"track", "start_ms", "end_ms"} | (PROGRAM if stored else set()))
    if e.get("time_source") == "anchor" and not e.get("anchor_ids"):
        out.append(("FIELD_MISSING", "anchor_ids", "时间自称取自锚点，就要写明是哪个；没有锚点请写 time_source: model"))
    if t == "speech" and isinstance(e.get("kind"), str) and e["kind"] not in FIELDS[t]["kind"]:
        out = [(c, k, w + "。电视、广播、电话里的人说话也写 dialogue；只说给观众听的旁白才写 narration" if k == "kind" else w) for c, k, w in out]
    if t == "speech" and not str(e.get("speaker_id", "x")).strip():
        out.append(("FIELD_VALUE", "speaker_id", "不能留空，不知道写 unknown"))
    if t == "speech":
        out += _check_speaker(e)
    if t == "visual" and e.get("kind") == "on_screen_text" and "text" not in e:
        out.append(("FIELD_MISSING", "text", "画面文字要把原文写进 text"))
    if t in ("speech", "sound") and e.get("kind") == "song":
        out += [("FIELD_MISSING", k, w) for k, w in (("loudness", "歌声要写多强多弱：clear | weak | barely | unsure"), ("song_sure", "有多大把握是在唱，不是说话或别的声音：sure | unsure"),
                                                    ("lyrics_heard", "歌词听没听清：clear | partly | unclear | none（没有词）")) if k not in e and (t, k) != ("sound", "loudness")]
    if t == "sound" and e.get("kind") == "song":  # 情绪和风格是加分项，不写不退回
        out += [("FIELD_MISSING", k, w) for k, w in (("vocals", "歌曲要写男声女声：male | female | both | unknown"), ("lyrics", "歌曲只写歌词大意，不抄原句；听不清写 unknown，没有词写“无词哼唱”")) if not str(e.get(k) or "").strip()]
    return out


QUOTED = re.compile(r'“[^”]*”|「[^」]*」|"[^"]*"')
CLOCK = re.compile(r"(?<![\d.])\d+(?:\.\d+)?(?: ?(?:到|至|和|[-–—~～]) ?\d+(?:\.\d+)?)? ?(?:毫?秒|ms\b)(?!长|钟|内|的|/)")
SPAN = re.compile(r"(?:持续|长达|历时|时长|误差|每|隔|停顿?|静|共|早|晚|差|慢|快|短|长|不到|了|过|开始后)(?:大?约|近|将近|有)? ?$")  # 说的是多长，或已写明从哪算起
SHOWN = re.compile("倒计时|倒数|读秒|计时|限时|字幕|写着|写的|显示|屏幕上|台词|说还")  # 画面里、台词里本来就有的秒数


def clocked(events) -> list[str]:
    """描述里写了“第几秒”的句子。读的人分不清从哪算起：本段、本条还是片子开头。只提醒，不改字；引号里的、画面和台词里本来就有的、说多长时间的不算。"""
    said = [p.strip() for e in events if isinstance(e, dict) for k in ("observation", "scene", "camera", "tone", "uncertain_note", "speaker_note", "style", "mood") for p in re.split("[。；;\n]", QUOTED.sub("", str(e.get(k) or "")))]
    near = lambda p, m: re.split("[，,]", p[:m.start()])[-1] + re.split("[，,]", p[m.start():])[0]  # 只看挨着的那半句
    return list(dict.fromkeys(p for p in said if any(not SPAN.search(p[:m.start()]) and not SHOWN.search(near(p, m)) for m in CLOCK.finditer(p))))


def short_called(events) -> list[str]:
    """写明了有谁在场，描述里却没出现他登记的称呼的镜头和画面。

    零星几条是正常的（只拍到手、用“他”接着说）；一半以上都这样，多半是对话压缩后忘了称呼，才列出来。"""
    rows, bare = 0, []
    for e in events:
        if not isinstance(e, dict) or e.get("track") not in ("shot", "visual") or e.get("kind") == "on_screen_text":
            continue
        who, said = e.get("on_screen" if e["track"] == "shot" else "participants"), str(e.get("observation") or "")
        if isinstance(who, list) and who:
            rows += 1
            if "{" not in said and not any(str(x) in said for x in who):
                bare.append(said)
    return bare if len(bare) >= 5 and len(bare) * 2 >= rows else []


REPLAY = re.compile("回放|重放")
PAST = re.compile("回放|重放|录像|录音|播放|投影|屏幕|视频|回忆|记忆")


def replayed(events) -> list[str]:
    """画面写着是回放，同一刻看得见人说的台词却没写来源的。单看台词会当成眼下说的。"""
    rows = [e for e in events if isinstance(e, dict) and all(isinstance(e.get(k), (int, float)) for k in ("start_ms", "end_ms"))]
    past = [(e["start_ms"], e["end_ms"]) for e in rows if e.get("track") in ("shot", "visual") and REPLAY.search(str(e.get("observation")))]
    said = lambda e: PAST.search(json.dumps({k: v for k, v in e.items() if k != "text"}, ensure_ascii=False, default=str))
    return [f"{e['start_ms']:g} “{str(e.get('text'))[:20]}”" for e in rows if e.get("track") == "speech" and e.get("visibility") in ("on", "partial")
            and any((min(e["end_ms"], b) - max(e["start_ms"], a)) * 2 >= max(e["end_ms"] - e["start_ms"], 1) for a, b in past) and not said(e)]


REPLAY_TIP = "这几句台词所在的画面写着是回放，台词里没写。是回放里说的，就在 speaker_note 写一句“回放：哪一次”；是眼下的人说的，不用管"
CALL_TIP = "这一窗的描述多半没写登记的称呼。对话压缩过的话，先看一眼卡上的人物；每条头一次提到谁就写全 {称呼}，后面可以用“他”，以后搜得到，也不会认错人"
CLOCK_TIP = "描述里写了第几秒，读的人分不清从哪算起。那一刻值得记，就从那一刻另起一条，时间写进 start_ms，程序会换成片子时间；不值得，就写成“开始后约 N 秒”，从这一条的开头算"


def check_events(rows, stored=False) -> list[dict]:
    """同一种错误合并成一条，免得一个写法错了刷出上百条。"""
    seen = {}
    for i, e in enumerate(rows):
        if isinstance(e, dict) and e.get("track") in TRACKS:
            for code, field, why in check_event(e, stored):
                seen.setdefault((code, e["track"], field), [why, []])[1].append(e.get("id", i))
    return [dict(code=c, track=t, field=f, count=len(at), detail=f"{t}.{f}：{why}（{len(at)} 条，例如 {at[:3]}）") for (c, t, f), (why, at) in seen.items()]


def check_people(rows) -> list[dict]:
    """答卷里人物登记的字段写法。"""
    return [dict(code=c, detail=f"people.{f}：{why}（{r.get('id')}）") for r in rows for c, f, why in _check(r, PERSON, ("id", "type", "name", "level"))]


def check_faces(sub) -> list[dict]:
    """存脸比对与重新核对的字段写法。"""
    out = []
    for key, rules, need in (("face_checks", FACE_CHECK, ("sheet", "new")), ("rechecks", RECHECK, ("who", "result", "why"))):
        rows = sub.get(key) or []
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            out.append(dict(code="FIELD_VALUE", detail=f"{key} 应为列表，每项是对象"))
            continue
        out += [dict(code=c, detail=f"{key}.{f}：{why}（{r.get('sheet')}）") for r in rows for c, f, why in _check(r, rules, need)]
        out += [dict(code="FIELD_VALUE", detail=f"{key}.old：每张旧脸写 {_say(FACE)}（{r.get('sheet')}）") for r in rows if isinstance(r.get("old"), dict) and not all(v in FACE for v in r["old"].values())]
    return out


def check_story(s, fixes=()) -> list[dict]:
    """情节理解与修正的字段写法。"""
    out = [dict(code=c, detail=f"story.{f}：{why}") for c, f, why in _check(s, STORY, ())] if isinstance(s, dict) else []
    for x in fixes:
        out += [dict(code=c, detail=f"fixes.{f}：{why}（{x.get('target_id')}）") for c, f, why in _check(x, FIX, ("target_id", "after", "reason"))]
    return out


def check_entities(doc, events=()) -> list[dict]:
    """人物表自身合规，且事件里引用的编号都登记过。"""
    out, ids = [], []
    bad = lambda code, detail: out.append(dict(code=code, detail=detail))
    rows = doc.get("entities") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        bad("ENTITY_FORMAT", "entities 应为列表，每人一项")
        rows = []
    for r in rows:
        if not isinstance(r, dict):
            bad("ENTITY_FORMAT", f"人物应为对象，收到 {str(r)[:40]!r}")
            continue
        for code, f, why in _check(r, ENTITY, ("id", "type")):
            bad(code, f"entities.{f}：{why}（{r.get('id')}）")
        ids.append(r.get("id"))
    dup = sorted({str(i) for i, n in Counter(map(str, ids)).items() if n > 1})
    if dup:
        bad("ENTITY_DUPLICATE", f"人物编号重复：{dup}")
    used = {x for e in events for x in (e.get("speaker_id"), *(e.get("candidates") or ()), *(e.get("participants") or ()), *(e.get("on_screen") or ())) if x and x not in NOBODY}
    if used - set(ids):
        bad("ENTITY_UNREGISTERED", f"这些编号没有登记在人物表里：{sorted(used - set(ids))}")
    return out


def check_revisions(rows, ids=None) -> list[dict]:
    out = []
    for r in rows:
        op = r.get("op")
        need = ("id", "target_id", "op", "reason", *({"edit": ("after",), "merge": ("into",)}.get(op, ())))
        out += [dict(code=c, detail=f"revisions.{f}：{why}（{r.get('id')}）") for c, f, why in _check(r, REVISION, need)]
        more = (r.get("ext") or {}).get("split") if isinstance(r.get("ext"), dict) else None
        if more is not None:  # 一条镜头拆成几条：第一段写在 after，其余写在这里，首尾相接
            parts = [r.get("after"), *(more if isinstance(more, list) else [None])]
            ok = len(parts) > 1 and all(isinstance(x, dict) and x.get("observation") and all(isinstance(x.get(k), (int, float)) for k in ("start_ms", "end_ms")) and x["start_ms"] < x["end_ms"] for x in parts)
            if not ok or any(a["end_ms"] != b["start_ms"] for a, b in zip(parts, parts[1:])):
                out.append(dict(code="REVISION_SPLIT", detail=f"修订 {r.get('id')} 拆镜头：每段要有起止和 observation，前一段的结束就是后一段的开始；用 split 命令写，不要手写"))
        if ids is not None:
            out += [dict(code="REVISION_TARGET", detail=f"修订 {r.get('id')} 指向不存在的事件 {r[k]}") for k in ("target_id", "into") if k in r and r[k] not in ids]
    return out


def check_run(run_dir) -> list[dict]:
    """整个底稿目录的写法检查：四轨、人物表、修订记录。只读。"""
    d = Path(run_dir)
    rows = [e for t in TRACKS if (d / "tracks" / f"{t}.jsonl").exists() for e in read_jsonl(d / "tracks" / f"{t}.jsonl")]
    f = d / "entities.json"
    out = check_events(rows, stored=True) + check_entities(load_json(f) if f.exists() else dict(entities=[]), rows)
    f = d / "revisions.jsonl"
    return out + (check_revisions(read_jsonl(f), {e["id"] for e in rows}) if f.exists() else [])


def brief(tracks=TRACKS) -> dict:
    """给模型看的字段说明，随调用卡印出。"""
    song = lambda t, k: t == "sound" and k in ("vocals", "lyrics", "song_sure", "lyrics_heard") or t == "speech" and k in ("loudness", "song_sure", "lyrics_heard")
    line = lambda t: {k: ("必填；" if k in (*REQUIRED[t], "start_ms", "end_ms") else "kind 写 song 时必填；" if song(t, k) else "") + _say(r) for k, r in (COMMON | FIELDS[t]).items() if k != "track"}
    people = {k: ("必填；" if k in ("name", "level", "type") else "") + _say(r) for k, r in PERSON.items() if k != "id"}
    return dict(version=VERSION, tracks={t: line(t) for t in tracks}, people=people, face_checks=_say([FACE_CHECK]), rechecks=_say([RECHECK]), story={k: ("必填；" if k == "so_far" else "") + _say(r) for k, r in STORY.items()}, fixes=_say([FIX]),
                notes=["谁在说话、看嘴、字幕、歌曲、声音强弱怎么写，见通用规则第四节；这里只列那里没有的", "不确定的字段不写或写 unknown，不要留空；规则外的内容放进 ext",
                       "sound.diegetic：diegetic 是片中人也听得到的声音，如收音机、现场乐队、脚步声，描述里带一句声音从哪来；non_diegetic 是只给观众听的，如渲染气氛的配乐；分不清写 unknown",
                       "speech.kind 只有三种：dialogue 是片中人说的话，电视、广播、电话里的也算；narration 是只说给观众听的旁白，片中人对着镜头说的不算，仍写 dialogue；song 是唱",
                       "speaker_id 认不出是谁时，按把握写：unknown 加 candidates → [身份]，如 [港口广播员] → [背景声音]"])


# ---------------------------------------------------------------- 旧底稿转换（只改写法，不改时间、文字和归属）

_RENAME = dict(speech=dict(speaker_visibility="visibility", delivery="tone"), visual=dict(category="kind"))
_VALUE = {("speech", "kind"): dict(singing="song"), ("sound", "diegetic"): {True: "diegetic", False: "non_diegetic", None: UNKNOWN}}


def convert_event(e: dict, note=lambda what: None) -> dict:
    """第二波三组写法 → 统一写法。规则里没有的字段移进 ext；自称有锚点却没写是哪个的，改记为 model。"""
    t = e["track"]
    e = {k: v for k, v in e.items() if k not in ("source_id", "run_id")}  # 整份底稿相同，run.json 里已有
    if "anchor_id" in e:
        a = e.pop("anchor_id")
        if a and a not in e.get("anchor_ids", []):
            e["anchor_ids"] = [a, *e.get("anchor_ids", [])]
        note(f"{t}.anchor_id → anchor_ids")
    if t == "speech" and "kind" not in e and e.get("delivery") in FIELDS["speech"]["kind"]:
        e["kind"] = e.pop("delivery")
        note("speech.delivery → kind")
    elif t == "speech" and e.get("delivery") == "voiceover_narration" and e.get("kind") == "dialogue":
        e["kind"] = "narration"
        note("speech.kind: dialogue → narration（原 delivery 写明是旁白）")
    if "singing" in e and e["singing"] == (e.get("kind") == "song"):
        e.pop("singing")
        note("speech.singing 与 kind 重复，去掉")
    for old, new in _RENAME.get(t, {}).items():
        if old in e and new not in e:
            e[new] = e.pop(old)
            note(f"{t}.{old} → {new}")
    for (tr, k), m in _VALUE.items():
        if tr == t and k in e and not isinstance(e[k], (list, dict)) and e[k] in m:
            note(f"{t}.{k}: {e[k]!r} → {m[e[k]]}")
            e[k] = m[e[k]]
    if t == "speech" and e.get("speaker_id") in NOBODY and "speaker_note" not in e:
        e["speaker_note"] = "原稿没写原因"
        e.setdefault("visibility", UNKNOWN)
        note("speech.speaker_note 原稿没写，注明没写")
    if t == "sound" and "loudness" not in e or t == "speech" and e.get("kind") == "song" and "song_sure" not in e:
        e.setdefault("loudness", "unsure")
        note(f"{t}.loudness 原稿没写，补 unsure")
    if t in ("speech", "sound") and e.get("kind") == "song" and "song_sure" not in e:
        e |= dict(song_sure="unsure", lyrics_heard="unclear")
        note(f"{t}.song_sure、lyrics_heard 原稿没写，按不确定补")
    for k in REQUIRED[t]:
        if k not in e and UNKNOWN in (FIELDS[t].get(k) or ()):
            e[k] = UNKNOWN
            note(f"{t}.{k} 原稿没写，补 unknown")
    if e.get("time_source") == "anchor" and not e.get("anchor_ids"):
        e["time_source"] = "model"
        note(f"{t}.time_source: anchor → model（原稿没写锚点）")
    extra = {k: e.pop(k) for k in [k for k in e if k not in COMMON | FIELDS[t] and k not in PROGRAM]}
    for k in extra:
        note(f"{t}.{k} → ext")
    return e | (dict(ext=e.get("ext", {}) | extra) if extra else {})


def convert_entities(doc: dict) -> dict:
    rows, out = doc["entities"], []
    if isinstance(rows, dict):  # 编号当键、每窗一段描述
        rows = [dict(id=k, type="person", note="\n".join(f"{x['win_id']}：{x['description']}" for x in v), sources=v) for k, v in rows.items()]
    kinds = dict(non_diegetic_vocal="voice")
    for r in rows:
        r = {k: v for k, v in r.items() if v is not None}
        r = dict(id=r.pop("entity_id", None) or r.pop("id", None), type=kinds.get(r.get("type"), r.get("type", "person"))) | {k: v for k, v in r.items() if k not in ("id", "type")}
        extra = {k: r.pop(k) for k in [k for k in r if k not in ENTITY]}
        out.append(r | (dict(ext=extra) if extra else {}))
    extra = {k: v for k, v in doc.items() if k not in ("schema", "entities")}
    return dict(schema="oaa-entities/1.0", entities=out, **(dict(ext=extra) if extra else {}))


def convert_revision(r: dict, n: int) -> dict:
    if "op" in r:
        return r
    r = dict(r)
    out = dict(id=f"rev{n:04d}", target_id=r.pop("target_id", None) or r.pop("id"), op="merge" if r.get("action") == "merge" else "edit")
    r.pop("id", None), r.pop("action", None), r.pop("schema", None)
    if "new_start_ms" in r:
        out.update(before={k: r.pop(f"old_{k}") for k in ("start_ms", "end_ms")}, after={k: r.pop(f"new_{k}") for k in ("start_ms", "end_ms")})
    elif "start_ms" in r:
        out.update(after={k: r.pop(k) for k in ("start_ms", "end_ms")})
        out["before"] = {k: out["after"][k] - r[f"delta_{k}"] for k in out["after"] if f"delta_{k}" in r}
    if "tool" in r:
        out["producer"] = r.pop("tool")
    out.update({k: r.pop(k) for k in [k for k in r if k in REVISION]})
    out.setdefault("reason", r.get("type") or UNKNOWN)
    return out | (dict(ext=r) if r else {})


def convert_run(src, out) -> dict:
    """把旧底稿转成统一写法，写到另一个目录。原目录只读不改；返回并保存转换报告。"""
    from . import draft_meta
    src, out = Path(src).resolve(), Path(out).resolve()
    was = draft_meta.version(src)
    if (was or 1) >= WRITABLE:
        raise HarnessError(f"第 {was} 版底稿可以直接用，不用转换", "CONVERT_NOT_NEEDED")
    if out == src or src in out.parents or out in src.parents:
        raise HarnessError("输出目录不能与原底稿目录重合或互相包含", "CONVERT_IN_PLACE")
    if out.exists() and any(out.iterdir()):
        raise HarnessError("输出目录已有内容，请换一个空目录", "CONVERT_NOT_EMPTY")
    meta = load_json(src / "run.json") if (src / "run.json").exists() else {}
    final = meta.get("delivery") if isinstance(meta.get("delivery"), list) else [f"tracks/{t}.jsonl" for t in TRACKS]
    log, counts, rows = Counter(), {}, []
    for t in TRACKS:
        f = next((src / x for x in final if Path(x).stem == t), src / "tracks" / f"{t}.jsonl")
        got = [convert_event(e, lambda w: log.update([w])) for e in read_jsonl(f)]
        counts[t] = len(got)
        rows += got
        atomic_write(out / "tracks" / f"{t}.jsonl", jsonl(got))
    if (src / "entities.json").exists():
        dump_json(out / "entities.json", convert_entities(load_json(src / "entities.json")))
    if (src / "revisions.jsonl").exists():
        old = read_jsonl(src / "revisions.jsonl")
        # 交付版已经改过的修订，被并掉的事件不在四轨里，不能再指过去
        ids, revs = {e["id"] for e in rows}, [convert_revision(r, i) for i, r in enumerate(old, 1)]
        live = [r for r in revs if r["target_id"] in ids and r.get("into", r["target_id"]) in ids and "delivery" not in meta]
        atomic_write(out / "revisions.jsonl", jsonl(live))
        if len(live) < len(revs):
            atomic_write(out / "applied_revisions.jsonl", jsonl(r for r in revs if r not in live))
    report = dict(schema="oaa-convert/1.0", version=VERSION, run_id=meta.get("run_id"), tracks_from=[str(x) for x in final], counts=counts,
                  changes=dict(sorted(log.items())), issues=check_run(out))
    draft_meta.stamp(out, converted_from=was or 1)
    dump_json(out / "convert_report.json", report)
    return report

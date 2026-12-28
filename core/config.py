"""组件开关：这一版底座有哪些组件、默认开还是关，写在 components.yaml；任务只写和默认不同的。

开工时合成一份完整的，封进 workplan.json（程序读），另写一份 config.yaml（留档给人看）。
以前的计划里没有 components，按全部打开算，留档那一栏写“没有记录”。
"""
import json
from pathlib import Path

from .common import HarnessError, atomic_write, canonical, sha

FILE, NAME = Path(__file__).with_name("components.yaml"), "config.yaml"
# 底座版本 → 组件和默认值的指纹。第 15 版及以前没有开关，全部都跑
HISTORY = {16: "8d7f5f8ee225d382", 17: "8d7f5f8ee225d382", 18: "e188622a51ae6007", 19: "e188622a51ae6007", 20: "e188622a51ae6007", 21: "e188622a51ae6007", 22: "e188622a51ae6007", 23: "e188622a51ae6007", 24: "e188622a51ae6007", 25: "e188622a51ae6007", 26: "e188622a51ae6007", 27: "e188622a51ae6007", 28: "e188622a51ae6007", 29: "e188622a51ae6007", 30: "e188622a51ae6007", 31: "e188622a51ae6007"}

CLUES = dict(asr="whisper.json", voices="pyannote.json", music="music.json")  # 组件 → 它给看片模型的线索文件


def read(text) -> dict:
    try:
        import yaml
    except ImportError:
        raise HarnessError("读 YAML 配置要用 PyYAML，请先装上：python3 -m pip install --user pyyaml", "YAML_MISSING")
    try:
        return yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        raise HarnessError(f"配置不是合格的 YAML：{e}", "BAD_CONFIG")


def defaults(text=None) -> dict:
    return read(FILE.read_text(encoding="utf-8") if text is None else text)


def fingerprint(d) -> str:
    return sha(canonical({k: [c["default"], c["model"]] for k, c in d["components"].items()}))[:16]


def resolve(want=None, text=None) -> dict:
    """默认值加上任务写的，得出每个组件这次用不用。text 是别的版本的 components.yaml。"""
    base, want = defaults(text), want or {}
    known = base["components"]
    if not isinstance(want, dict) or (bad := [k for k in want if k not in known]):
        raise HarnessError(f"components 要写成“组件: on 或 off”" if not isinstance(want, dict) else f"第 {base['version']} 版底座没有组件 {bad}；有的是 {list(known)}", "BAD_CONFIG")
    out = {}
    for k, c in known.items():
        w = want.get(k, {})
        w = dict(use=w) if isinstance(w, bool) else w
        if not isinstance(w, dict) or set(w) - {"use", "model"} or not isinstance(w.get("use", True), bool):
            raise HarnessError(f"{k} 只能写 on 或 off" + ("，或 {use: on, model: 名字}" if c["model"] is None else ""), "BAD_CONFIG")
        if "model" in w and c["model"] not in (None, w["model"]):
            raise HarnessError(f"{k} 的模型在这一版里固定是 {c['model']}，任务里换不了", "BAD_CONFIG")
        out[k] = dict(name=c["name"], use=w.get("use", c["default"]), default=c["default"], model=w.get("model", c["model"]), not_run=c["not_run"])
    return out


def fit(parts, delegated, given) -> dict:
    """按这次计划的实际情况修正，免得留档写着开、其实没有。

    delegated 是声音要不要别的模型代听；given 是 {组件: 有没有拿到它的结果}。"""
    out = {k: dict(c) for k, c in parts.items()}
    if not delegated:
        if not out["ear"]["use"]:
            raise HarnessError("这个渠道由看片的模型自己听，没有代听可关", "BAD_CONFIG")
        out["ear"]["model"] = "看片的模型自己听"
    for k, ok in given.items():
        if out[k]["use"] and not ok:
            out[k].update(use=False, why="开着，但建计划时没有给它的结果")
        elif ok and not out[k]["use"]:
            raise HarnessError(f"{k} 关着，却给了它的结果；要用就在任务配置里写 {k}: on", "BAD_CONFIG")
    if delegated and out["ear_check"]["use"] and not (out["ear"]["use"] and out["asr"]["use"]):
        out["ear_check"].update(use=False, why="代听或转写关着，没有两份时间可比")
    elif not delegated and out["ear_check"]["use"]:
        out["ear_check"].update(use=False, why="看片的模型自己听，没有另一份听音结果可比")
    return out


def on(plan, k, missing=True) -> bool:
    """missing：建计划时还没有这个组件的，算开还是算关。"""
    return plan.get("components", {}).get(k, {}).get("use", missing)


def not_run(plan) -> dict:
    """没跑的组件和该怎么理解，印在调用卡和声音初稿上。"""
    return {k: f"{c['name']}：{c['not_run']}" for k, c in plan.get("components", {}).items() if not c["use"] and c["not_run"]}


def changed(plan) -> list[str]:
    return [k for k, c in plan.get("components", {}).items() if c["use"] != c["default"]]


def summary(plan) -> dict | str:
    """status 里的一栏。"""
    c = plan.get("components")
    return dict(base=plan["rules"], on=[k for k in c if c[k]["use"]], off=[k for k in c if not c[k]["use"]], changed=changed(plan)) if c else "没有记录：第 16 版以前的计划，那时没有开关"


def archive(run_dir, plan, build, draft_format, watcher=None) -> None:
    """写 config.yaml。只作记录：程序读的是 workplan.json，那里改不了。"""
    word, js, cs = lambda b: "on" if b else "off", lambda x: json.dumps(x, ensure_ascii=False), plan["components"]
    diff = [f"#   {k}（{cs[k]['name']}）：{word(cs[k]['use'])}，默认 {word(cs[k]['default'])}" + (f"。{cs[k]['why']}" if "why" in cs[k] else "") for k in changed(plan)]
    rows = ["# 这次任务实际用的配置，开工时由程序写好，用来留档。改这里不起作用；要改请改任务配置，重新开工。",
            *(["# 和默认不同的：", *diff] if diff else ["# 组件都用默认值。"]), "",
            "base:", f"  version: {plan['rules']}   # 底座版本", f"  draft_format: {draft_format}   # 底稿格式版本", f"  commit: {js(build['commit'])}",
            *(["  modified: true   # 底座有没提交的改动"] if build["modified"] else []), "",
            f"watcher: {js(watcher)}   # 看片的模型", f"channel: {js(plan['channel'])}", f"changed: {js(changed(plan))}   # 和默认不同的组件", "", "components:"]
    for k, c in cs.items():
        rows += [f"  {k}:   # {c['name']}", f"    use: {word(c['use'])}", f"    model: {js(c['model'])}"]
    atomic_write(Path(run_dir) / NAME, "\n".join(rows) + "\n")

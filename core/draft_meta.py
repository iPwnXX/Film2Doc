"""底稿的版本标识：每个运行目录一份 meta.json，由程序写，不靠模型填。

读底稿前先认版本：没有 meta.json 的按第 1 版；比现在旧的只读，要用就转换后另存；不认识的直接报错。
格式每次增删改字段都要升版本，办法见 format-version.md；忘了升，tests/test_draft_meta.py 会拦下。
"""
import datetime
import json
import subprocess
from functools import lru_cache
from pathlib import Path

from . import schema, workplan
from .common import HarnessError, dump_json, file_sha, load_json, sha

NAME, SCHEMA, BUILD = "meta.json", "oaa-draft", "BUILD.json"
# 版本 → 当时字段规则的指纹。第 1 版是各组自定的写法，没有统一规则，也就没有指纹
HISTORY = {1: None, 2: "8ebbdfe0c033acbe", 3: "48fdbeb7ba83d337", 4: "4f2b81a6c6de7287", 5: "58419e01010f685c", 6: "8250c8379a894c34", 7: "d653e29a5bbf85e4", 8: "6c58904d80983503", 9: "aa55f2a4f9bf71a5"}


def fingerprint() -> str:
    """现行字段规则的指纹：字段名、类型、可选值、必填项，任何一处变了它就变。"""
    rules = [schema.COMMON, schema.FIELDS, schema.REQUIRED, schema.ALWAYS, schema.ENTITY, schema.PERSON, schema.REVISION, schema.STORY, schema.FIX, schema.FACE_CHECK, schema.RECHECK, sorted(schema.PROGRAM), schema.NOBODY]
    return sha(json.dumps(rules, sort_keys=True, ensure_ascii=False, default=lambda t: t.__name__).encode())[:16]


def content(here) -> str:
    """底座目录里程序和配置的内容指纹。缓存和 BUILD.json 自己不算。"""
    fs = sorted(p for p in Path(here).iterdir() if p.is_file() and p.suffix in (".py", ".yaml", ".md"))
    return sha("\n".join(f"{p.name} {file_sha(p)}" for p in fs).encode())


@lru_cache(maxsize=1)
def core_build() -> dict:
    """底座代码的提交号；有没提交的改动就标 modified。

    导出的发行包不在 Git 里，读打包时写进去的 BUILD.json，内容和打包时不一样了就标 modified。两样都没有才写 unknown。
    """
    here = Path(__file__).resolve().parent
    if (here / BUILD).exists():
        b = load_json(here / BUILD)
        return dict(commit=b["commit"], modified=b["modified"] or b["content"] != content(here))

    def git(*a):
        r = subprocess.run(["git", "-C", str(here), *a], stdin=subprocess.DEVNULL, capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else None
    try:
        commit, dirty = git("log", "-1", "--format=%H", "--", "."), git("status", "--porcelain", "--", ".")
    except OSError:
        commit = dirty = None
    return dict(commit=commit or "unknown", modified=bool(dirty) if commit else None)


def read(run_dir) -> dict | None:
    f = Path(run_dir) / NAME
    return load_json(f) if f.exists() else None


def version(run_dir) -> int | None:
    """这份底稿是第几版。空目录返回 None；版本号不认识就报错，不硬读。"""
    d, m = Path(run_dir), read(run_dir)
    if m is None:
        return 1 if any((d / x).exists() for x in ("tracks", "receipts", "parts")) else None
    v = m.get("format_version") if isinstance(m, dict) else None
    if isinstance(v, bool) or v not in HISTORY:
        raise HarnessError(f"底稿格式版本 {v!r} 不认识，本程序只认 1 到 {schema.FORMAT}；请换用更新的底座", "DRAFT_VERSION")
    return v


def stamp(run_dir, rules=None, converted_from=None) -> None:
    """给新底稿写上版本；中途换了底座代码，在 built_with 里添一笔。旧版底稿一律不碰。"""
    if converted_from is None and (version(run_dir) or schema.FORMAT) < schema.WRITABLE:
        return
    old, now = read(run_dir), datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    m = old or dict(schema=SCHEMA, format_version=schema.FORMAT, rules_version=rules, created_at=now, built_with=[],
                    **(dict(converted_from=converted_from) if converted_from else {}))
    last = m["built_with"][-1] if m["built_with"] else {}
    if {k: last.get(k) for k in core_build()} != core_build():
        m = m | dict(built_with=[*m["built_with"], core_build() | dict(since=now)])
    if m != old:
        dump_json(Path(run_dir) / NAME, m)


def upgrade(run_dir) -> None:
    """旧格式的底稿收下新窗时，把版本改成现在的，并记一笔原来是第几版。只打开、只查看不会改。"""
    was = version(run_dir)
    if was is not None and schema.WRITABLE <= was < schema.FORMAT:
        m = read(run_dir)
        now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        dump_json(Path(run_dir) / NAME, m | dict(format_version=schema.FORMAT, upgraded=[*m.get("upgraded", ()), {"from": was, "at": now}]))


def summary(run_dir) -> dict:
    """status 里的一栏。"""
    m = read(run_dir) or {}
    return dict(format_version=version(run_dir), latest=schema.FORMAT, rules_version=m.get("rules_version"), created_at=m.get("created_at"), built_with=m.get("built_with", []))


def check_rules(plan) -> bool:
    """计划的规则是不是旧到只能看；比本程序还新就报错。"""
    r = plan.get("rules", 1)
    if r > workplan.RULES:
        raise HarnessError(f"计划的规则版本 {r} 比本程序的 {workplan.RULES} 还新；请换用更新的底座", "DRAFT_VERSION")
    return r < workplan.WRITABLE

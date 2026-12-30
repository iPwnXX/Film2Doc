"""One preference per OS user, shared across checkouts and virtual environments."""
import json
import os
from pathlib import Path

from core.common import alone, dump_json
from core.output import LAYOUTS


def path():
    root = os.environ.get("XDG_CONFIG_HOME")
    base = Path(root) if root and Path(root).is_absolute() else Path.home() / ".config"
    return base / "film2doc" / "config.json"


def system_language():
    for key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        if value := os.environ.get(key):
            language = value.lower().split(".")[0].replace("-", "_").split("_")[0]
            if language not in ("c", "posix"):
                return "zh" if language == "zh" else "en"
    return "en"


def resolve(*, language=None, detected=None):
    """An explicit preference stays put until reset. Detection never reads film content."""
    p = path()
    with alone(p):
        old = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        if not isinstance(old, dict):
            raise ValueError(f"Expected a JSON object in {p}")
        data = old.copy()
        if language == "auto":
            data.update(language=system_language(), mode="auto")
        elif language is not None:
            data.update(language=language, mode="manual")
        elif not data or data.get("mode") == "auto":
            data.update(language=detected or data.get("language") or system_language(), mode="auto")
        elif "mode" not in data:
            data["mode"] = "manual"
        if data.get("language") not in tuple(LAYOUTS) or data.get("mode") not in ("auto", "manual"):
            raise ValueError(f"Invalid language or mode in {p}. Use film2doc config --lang en, zh or auto.")
        if data != old:
            dump_json(p, data)
    return data


def show(args):
    data = resolve(language=args.lang, detected=args.detected)
    print(json.dumps(dict(data, path=str(path())), ensure_ascii=False, indent=2))

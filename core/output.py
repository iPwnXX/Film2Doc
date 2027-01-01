"""Output paths belong to the frozen plan. Old plans always use the original layout."""
from dataclasses import dataclass, replace
from pathlib import Path

from .common import load_json


@dataclass(frozen=True)
class Layout:
    language: str
    draft: str
    observations: str
    seal: str
    folder: str
    document: str
    corrections: str
    verification: str
    manifest: str
    pending: str
    profiles: str
    recap: str
    materials: str
    cleanup: str
    early_cleanup: str
    notes: str


LEGACY_ZH = Layout("zh", "01_底稿", "02_观测", "03_封存", "04_最终稿", "最终稿.md",
            "修订记录.jsonl", "核查程度.json", "校验清单.sha256", "待封存.json",
            "人物小传.json", "本集小结.md", "写卷/总述材料.md", "拼图清理.jsonl", "拼图提前清理.jsonl", "说明.json")
EN = Layout("en", "01_draft", "02_observations", "03_seal", "04_final", "final.md",
            "corrections.jsonl", "verification.json", "checksums.sha256", "pending.json",
            "character_profiles.json", "recap.md", "notes/summary.md", "cleanup.jsonl", "early_cleanup.jsonl", "notes.json")
ZH = replace(EN, language="zh")
MANIFESTS = (EN.manifest, LEGACY_ZH.manifest)
LAYOUTS = {layout.language: layout for layout in (EN, ZH)}


def layout(run):
    path = Path(run) / "workplan.json"
    plan = load_json(path) if path.is_file() else {}
    language = plan.get("output_language", "zh")
    # Both pre-language and localized Chinese plans predate the shared paths.
    if language == "zh" and "output_layout" not in plan:
        return LEGACY_ZH
    return LAYOUTS[language]


# Display aliases only. Corrections keep the original keys used by the ledger.
ITEM_NAMES = {"事实": "fact", "要紧事": "key-fact", "备注": "note", "外貌": "appearance",
              "声音": "voice", "关系": "relation", "猜测": "guess", "小传": "profile",
              "收尾小传": "final-profile", "当时的理解": "understanding"}


def item_id(value, *, internal=False):
    import re
    if not isinstance(value, str):
        return value
    if m := re.fullmatch(r"(w\d+)-(改|fix)(\d+)", value):
        return m[1] + ("-改" if internal else "-fix") + m[3]
    if not (m := re.fullmatch(r"([^#]+)#([^0-9#]+?)(x?\d+)?", value)):
        return value
    names = {v: k for k, v in ITEM_NAMES.items()} if internal else ITEM_NAMES
    return m[1] + "#" + names.get(m[2], m[2]) + (m[3] or "")

"""Checklist (``data/checklist.json``): items, condition vocabulary, phrases, actions, templates.

Nothing about conditions is hard-coded elsewhere: safe / hazard conditions, phrases,
negators and action texts all come from this file (SPEC §3, §11).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REQUIRED_KEYS: tuple[str, ...] = (
    "version", "issue_types", "items", "phrases", "partial_phrases", "negators_en", "negators_zh", "doubt_phrases",
    "actions", "findings",
)


class ChecklistError(ValueError):
    """checklist.json is missing keys or is inconsistent."""


@dataclass(frozen=True, eq=False)
class Checklist:
    """Read-only accessor over the checklist JSON document."""

    data: dict[str, Any] = field(repr=False)
    path: str = ""

    # ---- metadata
    @property
    def version(self) -> str:
        return str(self.data.get("version", ""))

    @property
    def jurisdiction_note(self) -> str:
        return str(self.data.get("jurisdiction_note", ""))

    # ---- issue types
    def issue_types(self) -> list[str]:
        """Known issue types, in file order."""
        return list(self.data["issue_types"])

    def issue_type_info(self, issue_type: str) -> dict[str, Any]:
        return dict(self.data["issue_types"].get(issue_type, {}))

    def checklist_id_for(self, issue_type: str) -> str:
        return str(self.issue_type_info(issue_type).get("checklist_id", ""))

    def label(self, issue_type: str) -> str:
        return str(self.issue_type_info(issue_type).get("label", issue_type.replace("_", " ").title()))

    def safe_conditions(self, issue_type: str) -> list[str]:
        return list(self.issue_type_info(issue_type).get("safe", []))

    def hazard_conditions(self, issue_type: str) -> list[str]:
        return list(self.issue_type_info(issue_type).get("hazard", []))

    def vocabulary(self, issue_type: str) -> list[str]:
        return list(self.issue_type_info(issue_type).get("vocabulary", []))

    def polarity(self, issue_type: str, condition: str) -> str:
        """'safe', 'hazard' or '' for a condition of an issue type."""
        if condition in self.safe_conditions(issue_type):
            return "safe"
        if condition in self.hazard_conditions(issue_type):
            return "hazard"
        return ""

    # ---- items, actions, templates
    def item_ids(self) -> list[str]:
        return list(self.data["items"])

    def item(self, checklist_id: str) -> dict[str, Any]:
        """Checklist item dict (title, requirement, sources …); {} if unknown."""
        return dict(self.data["items"].get(checklist_id, {}))

    def short_ref(self, checklist_id: str) -> str:
        return str(self.item(checklist_id).get("short_ref", ""))

    def action_text(self, action_code: str) -> str:
        return str(self.data["actions"].get(action_code, ""))

    def finding_template(self, key: str) -> str:
        return str(self.data["findings"].get(key, ""))

    # ---- phrases
    def phrases(self, issue_type: str) -> dict[str, list[str]]:
        """{condition: [phrases]} for one issue type (only that type is ever scanned)."""
        return {c: list(p) for c, p in self.data["phrases"].get(issue_type, {}).items()}

    @property
    def partial_phrases(self) -> list[str]:
        return list(self.data["partial_phrases"])

    @property
    def negators(self) -> list[str]:
        """English negators (``negators_en``)."""
        return list(self.data["negators_en"])

    @property
    def negators_zh(self) -> list[str]:
        """Chinese negators (``negators_zh``, rule v1.1)."""
        return list(self.data.get("negators_zh", []))

    def override_hazard_phrases(self, issue_type: str) -> list[str]:
        """Inadequate cover materials that make a record a Hazard whatever else it says (rule v1.2)."""
        return list((self.data.get("override_hazard_phrases") or {}).get(issue_type, []))

    def override_exceptions(self, issue_type: str) -> list[str]:
        """Texts that contain an override word in an unrelated sense ('steel fabric', 'permit paper')."""
        return list(((self.data.get("override_scope") or {}).get("exceptions") or {}).get(issue_type, []))

    def override_context(self, lang: str) -> list[str]:
        """Cover-context words ('en' / 'zh') that put an override phrase in scope."""
        return list(((self.data.get("override_scope") or {}).get("cover_context") or {}).get(lang, []))

    def safe_filler(self, key: str) -> Any:
        """Raw ``safe_filler`` entry: 'common' / an issue type ({'en': [...], 'zh': [...]}) or 'punctuation' (string)."""
        value = (self.data.get("safe_filler") or {}).get(key)
        return value if value is not None else ("" if key == "punctuation" else {})

    def filler_words(self, issue_type: str, lang: str) -> list[str]:
        """Positive-confirmation filler (SPEC §14.2): ``common`` plus the issue type's own list ('en' or 'zh')."""
        sf = self.data.get("safe_filler") or {}
        return list((sf.get("common") or {}).get(lang, [])) + list((sf.get(issue_type) or {}).get(lang, []))

    def filler_phrases(self, issue_type: str) -> list[str]:
        """Multi-word fillers (``safe_filler_phrases``): common plus the issue type's own phrases."""
        sp = self.data.get("safe_filler_phrases") or {}
        return list(sp.get("common", [])) + list(sp.get(issue_type, []))

    @property
    def filler_punctuation(self) -> str:
        return str((self.data.get("safe_filler") or {}).get("punctuation", ""))

    def instruction_form(self) -> dict[str, list[str]]:
        """{'verbs', 'objects', 'adverbs'}: safe cues used as an instruction ('clear the corridor', SPEC §14.2)."""
        data = self.data.get("instruction_form") or {}
        return {k: list(data.get(k, [])) for k in ("verbs", "objects", "adverbs")}

    @property
    def override_hazard_note(self) -> str:
        return str(self.data.get("override_hazard_note", ""))

    def priority_levels(self) -> dict[str, dict[str, str]]:
        """{level: {label, response, colour}} for P1–P4 and '-' (rule v1.2)."""
        return {k: dict(v) for k, v in (self.data.get("priority") or {}).get("levels", {}).items()}

    def priority_info(self) -> dict[str, Any]:
        """The whole ``priority`` section (threshold, levels, rules, ranking, note)."""
        return dict(self.data.get("priority") or {})

    @property
    def doubt_phrases(self) -> list[str]:
        """Doubt markers that downgrade an otherwise safe statement (rule v1.1)."""
        return list(self.data.get("doubt_phrases", []))


def _validate(data: dict[str, Any], path: str) -> None:
    missing = [k for k in REQUIRED_KEYS if k not in data]
    if missing:
        raise ChecklistError(f"{path}: missing key(s) {', '.join(missing)}")
    for itype, info in data["issue_types"].items():
        for key in ("checklist_id", "safe", "hazard", "vocabulary"):
            if key not in info:
                raise ChecklistError(f"{path}: issue type {itype!r} lacks {key!r}")
        if info["checklist_id"] not in data["items"]:
            raise ChecklistError(f"{path}: issue type {itype!r} refers to unknown item {info['checklist_id']!r}")
        if set(info["safe"]) & set(info["hazard"]):
            raise ChecklistError(f"{path}: issue type {itype!r} has a condition that is both safe and hazard")
        for cond in data["phrases"].get(itype, {}):
            if cond not in info["safe"] and cond not in info["hazard"]:
                raise ChecklistError(f"{path}: phrases for {itype!r} use unknown condition {cond!r}")


def load_checklist(path: str | os.PathLike) -> Checklist:
    """Load and validate ``checklist.json``.

    Raises:
        ChecklistError: missing keys or inconsistent issue types / phrases.
    """
    p = Path(path)
    with open(p, encoding="utf-8") as fh:
        data = json.load(fh)
    _validate(data, str(p))
    return Checklist(data=data, path=str(p))

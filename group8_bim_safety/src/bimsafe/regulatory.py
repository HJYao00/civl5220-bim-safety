"""Regulatory traceability matrix (SPEC §13.4), generated from checklist.json only.

Each row links a rule of the checker to the recorded condition, the resulting status and priority,
the regulatory clause(s), the requirement text, the action and the source URL. Shown in the app's
Regulations tab, in the PDF (compact) and written to docs/REGULATORY_MATRIX.md.
"""
from __future__ import annotations

from typing import Any

from .checklist import Checklist
from .models import STATUS_HAZARD, STATUS_SAFE, STATUS_VERIFY

COLUMNS: tuple[str, ...] = ("rule", "item", "condition", "examples", "status", "priority", "clause", "requirement",
                            "action", "source_url")
DATA_RULE = "Data quality (bimsafe)"


def _first_sentence(text: str) -> str:
    head = (text or "").split(". ")[0].strip()
    return head if head.endswith(".") else head + "."


def _examples(phrases: list[str], n: int = 4) -> str:
    english = [p for p in phrases if p.isascii()][:n]
    chinese = [p for p in phrases if not p.isascii()][:2]
    return ", ".join(f"'{p}'" for p in english + chinese)


def _row(rule: str, item_id: str, condition: str, examples: str, status: str, priority: str, checklist: Checklist,
         action: str, clause: str | None = None) -> dict[str, str]:
    item = checklist.item(item_id) if item_id else {}
    sources = item.get("sources", [])
    return {
        "rule": rule, "item": item_id or "-", "condition": condition, "examples": examples, "status": status,
        "priority": priority, "clause": clause if clause is not None else (item.get("short_ref") or DATA_RULE),
        "requirement": _first_sentence(item.get("requirement", "")) if item else
        "The record must identify a registry location, the right issue type and a valid, current time.",
        "action": f"{action}: {checklist.action_text(action)}",
        "source_url": "; ".join(dict.fromkeys(s.get("url", "") for s in sources if s.get("url"))) or "-",
    }


def regulatory_matrix(checklist: Checklist) -> list[dict[str, str]]:
    """Matrix rows: per checklist item (safe / hazard / inadequate cover / partial / conflicting / uncertain /
    unknown) followed by the record-level data-quality rules."""
    thr = checklist.priority_info().get("fall_height_threshold_m", 2.0)
    hazard_action = {"floor_opening": "install_protection", "access_route": "clear_route"}
    hazard_priority = {"floor_opening": f"P1 (fall >= {thr:g} m or unknown) / P2 (< {thr:g} m)",
                       "access_route": "P2 (ranked by rooms served)"}
    rows: list[dict[str, str]] = []
    for itype in checklist.issue_types():
        cid = checklist.checklist_id_for(itype)
        label = checklist.label(itype)
        phrases = checklist.phrases(itype)
        safe = checklist.safe_conditions(itype)
        hazard = checklist.hazard_conditions(itype)
        rows.append(_row(f"{cid}.S", cid, f"{label}: {' or '.join(safe)} (explicit, un-negated, unqualified)",
                         _examples([p for c in safe for p in phrases.get(c, [])]), STATUS_SAFE, "-", checklist, "none"))
        rows.append(_row(f"{cid}.H", cid, f"{label}: {' / '.join(hazard)}, or a negated safe phrase",
                         _examples([p for c in hazard for p in phrases.get(c, [])]), STATUS_HAZARD,
                         hazard_priority.get(itype, "P1"), checklist, hazard_action.get(itype, "verify_on_site")))
        overrides = checklist.override_hazard_phrases(itype)
        if overrides:
            rows.append(_row(f"{cid}.M", cid, f"{label}: cover of non-structural material (in cover context, "
                                              "not negated)", _examples(overrides),
                             STATUS_HAZARD, hazard_priority.get(itype, "P1"), checklist,
                             hazard_action.get(itype, "verify_on_site")))
        for suffix, cond, examples in (
                ("P", "partial, loose, unsecured, unmarked or narrowed", _examples(checklist.partial_phrases)),
                ("C", "safe and hazard descriptions in one record",
                 "'clear but pallets stored'" if itype == "access_route" else "'covered, cover removed'"),
                ("U", "safe phrase with a doubt marker or a non-filler word in the condition or the note"
                      + (", an instruction ('clear the corridor')" if itype == "access_route" else "")
                      + ", or only negated hazard words",
                 _examples(checklist.doubt_phrases) + ", 'no pallets'"),
                ("N", "missing or not recognised", "'', 'unknown'")):
            rows.append(_row(f"{cid}.{suffix}", cid, f"{label}: {cond}", examples, STATUS_VERIFY, "P3", checklist,
                             "verify_on_site"))
    for rule, cond, priority, action in (
            ("REC.LOC", "location ID missing or not in the 6/F registry", "P4", "confirm_location"),
            ("REC.TYPE", "issue type contradicts the registry", "P4", "correct_record"),
            ("REC.TIME", "timestamp unreadable or later than the report time", "P4", "correct_record"),
            ("REC.AGE", "record older than the maximum age", "P3", "re_inspect")):
        rows.append(_row(rule, "", f"Record: {cond}", "-", STATUS_VERIFY, priority, checklist, action, DATA_RULE))
    return rows


def _md(text: Any) -> str:
    return str(text).replace("|", "/").replace("\n", " ")


def render_markdown(checklist: Checklist) -> str:
    """docs/REGULATORY_MATRIX.md content."""
    rows = regulatory_matrix(checklist)
    lines = ["# Regulatory traceability matrix", "",
             "_Generated from `data/checklist.json` by `python scripts/write_regulatory_matrix.py`; do not edit by "
             "hand._", "", f"Checklist version: {checklist.version}", "", checklist.jurisdiction_note, "",
             "## Rule → condition → status → clause → requirement → action", "",
             "| Rule | Item | Recorded condition (examples) | Status | Priority | Clause | Requirement | Action |",
             "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['rule']} | {r['item']} | {_md(r['condition'])} ({_md(r['examples'])}) | {r['status']} | "
                     f"{_md(r['priority'])} | {_md(r['clause'])} | {_md(r['requirement'])} | {_md(r['action'])} |")
    lines += ["", "## Sources", ""]
    for cid in checklist.item_ids():
        item = checklist.item(cid)
        lines += [f"### {cid} — {item.get('title', '')}", "", f"*Requirement:* {item.get('requirement', '')}", "",
                  f"*Decision rule:* {item.get('decision_rule', '')}", ""]
        lines += [f"- **{s.get('ref')}** — {s.get('title')}; {s.get('section')}. <{s.get('url')}>"
                  for s in item.get("sources", [])]
        lines.append("")
    if checklist.override_hazard_note:
        lines += ["### Inadequate cover materials", "", checklist.override_hazard_note, ""]
    info = checklist.priority_info()
    lines += ["## Priority levels", "", "| Level | Label | Response | Rule | Why |", "|---|---|---|---|---|"]
    levels = info.get("levels", {})
    for rule in info.get("rules", []):
        lv = levels.get(rule["level"], {})
        lines.append(f"| {rule['level']} | {lv.get('label', '')} | {_md(lv.get('response', ''))} | {_md(rule['when'])} | "
                     f"{_md(rule['why'])} |")
    lines += ["", f"Ranking: {info.get('ranking', '')}", "", info.get("note", ""), ""]
    return "\n".join(lines)

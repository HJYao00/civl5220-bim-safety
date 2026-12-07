"""Deterministic narrative, findings table and action list, built only from tool results.

Used by the offline planner (its final answer) and by the agent as the guardrail fallback.
Sentences never quote free text from records or checklist; every inspection or location ID is
followed by its exact status label (and priority), so they are guardrail-clean by construction
(whitelist per ID, SPEC §14.4).
"""
from __future__ import annotations

from typing import Any, Iterable

from ..models import STATUS_HAZARD, STATUS_SAFE, STATUS_VERIFY, worst_status

ACTION_LABEL: dict[str, str] = {
    "none": "no action needed", "install_protection": "install protection (cover or guard-rails)",
    "clear_route": "remove the obstruction", "verify_on_site": "verify on site", "confirm_location": "confirm the location",
    "correct_record": "correct the record", "re_inspect": "re-inspect",
}
TABLE_COLUMNS: tuple[str, ...] = ("Inspection", "Location", "GlobalId", "Status", "Priority", "Checklist", "Action",
                                  "Current")
ACTION_COLUMNS: tuple[str, ...] = ("Rank", "Priority", "Inspection", "Location", "GlobalId", "Action", "Response")


def _where(f: dict[str, Any], with_id: bool = True) -> str:
    """' at O2, Floor Opening B (…), GlobalId …' (location ID optional); '' when no location."""
    loc, name, gid = f.get("location_id") or "", f.get("location_name") or "", f.get("element_id") or ""
    parts = [p for p in ((loc if with_id else ""), name, (f"GlobalId {gid}" if gid else "")) if p]
    return f" at {', '.join(parts)}" if parts else ""


def current_location_status(findings: list[dict[str, Any]]) -> dict[str, str]:
    """Worst current status per matched location, from findings alone."""
    grouped: dict[str, list[str]] = {}
    for f in findings:
        if f.get("location_matched", True) and f.get("location_id") and f.get("is_current", True):
            grouped.setdefault(f["location_id"], []).append(f["status"])
    return {k: worst_status(v) for k, v in sorted(grouped.items())}


def finding_sentence(f: dict[str, Any], location_status: dict[str, str] | None = None) -> str:
    """One sentence: inspection ID, exact status, location, GlobalId, condition or reason, action.

    A Safe sentence names the location ID only when that location is currently Safe, so a
    superseded Safe record is never read as "the location is safe".
    """
    status = f.get("status", "")
    level = f.get("priority") if f.get("priority") not in (None, "", "-") else ""
    prio = f" ({(level + ' ' + f.get('priority_label', '')).strip()})" if level else ""
    if status == STATUS_HAZARD:
        head = f"{f['inspection_id']} is a Hazard{prio}{_where(f)}: condition {f.get('normalized_condition') or 'hazard'}"
    elif status == STATUS_SAFE:
        loc_ok = f.get("is_current", True) and (location_status is None
                                                 or location_status.get(f.get("location_id", "")) == STATUS_SAFE)
        head = f"{f['inspection_id']} is Safe{_where(f, with_id=loc_ok)}: condition {f.get('normalized_condition')}"
    else:
        head = (f"{f['inspection_id']} is Verification Required{prio}{_where(f)}: reason "
                f"{f.get('reason_code', '') or 'UNKNOWN'}")
    action = ACTION_LABEL.get(f.get("action_code", ""), f.get("action_code", ""))
    tail = (f"; superseded by {f['superseded_by']}"
            if not f.get("is_current", True) and f.get("superseded_by") else "")
    return f"{head}; action: {action}{tail}."


def status_phrase(status: str) -> str:
    """'a Hazard' / 'Safe' / 'Verification Required' (exact label for a sentence)."""
    return "a Hazard" if status == STATUS_HAZARD else status


def _status_counts(findings: list[dict[str, Any]]) -> str:
    counts = {s: sum(1 for f in findings if f.get("status") == s) for s in (STATUS_SAFE, STATUS_HAZARD, STATUS_VERIFY)}
    return ", ".join(f"{n} {s}" for s, n in counts.items())


def ordered(findings: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """By priority rank (1 first), then unranked: Hazard, Verification Required, Safe (stable)."""
    severity = {STATUS_HAZARD: 0, STATUS_VERIFY: 1, STATUS_SAFE: 2}
    return sorted(findings, key=lambda f: (not f.get("rank"), f.get("rank") or 0, severity.get(f.get("status", ""), 1)))


def overview(findings: list[dict[str, Any]], location_status: dict[str, str] | None = None, as_of: str = "",
             status_filter: str = "", scope: str = "") -> list[str]:
    """Sentences summarising a full check (current findings only, superseded ones counted)."""
    current = [f for f in findings if f.get("is_current", True)]
    when = f" as of {as_of}" if as_of else ""
    scope_txt = f" {scope}" if scope else ""
    lines = [f"Checked {len(findings)}{scope_txt} inspection records{when} with the deterministic rules: "
             f"{_status_counts(findings)}; {len(current)} records are current."]
    if location_status:
        lines.append("Current status by location: " + "; ".join(f"{k} {v}" for k, v in location_status.items()) + ".")
    shown = [f for f in current if not status_filter or f.get("status") == status_filter]
    top = min((f for f in current if f.get("rank")), key=lambda f: f["rank"], default=None)
    if top is not None:
        lines.append(f"Most urgent: {top['inspection_id']} is {status_phrase(top['status'])} "
                     f"({top['priority']} {top.get('priority_label', '')}).")
    if status_filter and not shown:
        among = f" among the{scope_txt} records" if scope_txt else ""
        lines.append(f"There are no current {status_filter} records{among}.")
    lines += [finding_sentence(f, location_status) for f in ordered(shown)]
    superseded = len(findings) - len(current)
    if superseded:
        lines.append(f"{superseded} earlier records are superseded by later records for the same location "
                     "and appear in the table only.")
    return lines


def fallback_narrative(findings: list[dict[str, Any]]) -> str:
    """Template narrative from findings alone (used when the LLM narrative fails the guardrail)."""
    if not findings:
        return ("No inspection findings were returned by the tools; see the tool-call trace for the data "
                "that was retrieved.")
    loc_status = current_location_status(findings)
    lines = overview(findings, loc_status) if len(findings) > 1 else [finding_sentence(findings[0], loc_status)]
    lines.append("Statuses come from the deterministic rule engine; a competent person reviews every report.")
    return " ".join(lines)


def _cell(value: Any) -> str:
    return str(value if value not in (None, "") else "-").replace("|", "/").replace("\n", " ")


def findings_table(findings: list[dict[str, Any]]) -> str:
    """Markdown table (inspection, location, GlobalId, status, checklist, action, current)."""
    if not findings:
        return "_No findings were returned by the check tools._"
    head = "| " + " | ".join(TABLE_COLUMNS) + " |\n|" + "---|" * len(TABLE_COLUMNS)
    rows = [
        "| " + " | ".join(_cell(v) for v in (
            f.get("inspection_id"), f.get("location_id"), f.get("element_id"), f.get("status"), f.get("priority"),
            f.get("checklist_id"), f.get("action_code"),
            "yes" if f.get("is_current", True) else f"no (by {f.get('superseded_by') or '-'})")) + " |"
        for f in findings
    ]
    return head + "\n" + "\n".join(rows)


def actions_block(findings: list[dict[str, Any]], responses: dict[str, str] | None = None) -> str:
    """Markdown table of the current non-Safe findings sorted by rank, with the checklist action text."""
    rows = [f for f in ordered(findings) if f.get("is_current", True) and f.get("status") != STATUS_SAFE]
    if not rows:
        return ""
    head = "| " + " | ".join(ACTION_COLUMNS) + " |\n|" + "---|" * len(ACTION_COLUMNS)
    body = ["| " + " | ".join(_cell(v) for v in (
        f.get("rank") or "-", f"{f.get('priority', '')} {f.get('priority_label', '')}".strip(), f["inspection_id"],
        f.get("location_id"), f.get("element_id"), f"{f['action_code']}: {f.get('suggested_action', '')}",
        (responses or {}).get(f.get("priority", ""), ""))) + " |" for f in rows]
    return head + "\n" + "\n".join(body)


def parse_table(markdown: str) -> dict[str, dict[str, str]]:
    """Parse :func:`findings_table` rows back to ``{inspection_id: {column: value}}`` (evaluation)."""
    out: dict[str, dict[str, str]] = {}
    for line in markdown.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == len(TABLE_COLUMNS) and cells[0] not in ("Inspection", "---") and not set(cells[0]) <= {"-"}:
            out[cells[0]] = dict(zip(TABLE_COLUMNS, cells))
    return out

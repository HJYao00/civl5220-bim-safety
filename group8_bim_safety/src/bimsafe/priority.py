"""Deterministic priority model (SPEC §13.1; levels, threshold and ranking rule in checklist.json → ``priority``).

* P1 Immediate — Hazard at a floor opening with a fall of >= 2 m (or an unknown fall height: fail-safe);
* P2 Urgent    — Hazard at an access route, or at an opening with a fall below 2 m;
* P3 Verify    — Verification Required because the condition is unknown / partial / conflicting /
  uncertain, or the record is stale;
* P4 Record    — Verification Required because the record cannot be linked or dated;
* "-"          — Safe.

Ranking (1 = most urgent) covers current non-Safe findings: level, then floor openings before access
routes, then higher BIM consequence (fall height; rooms served), then the older record first. The
LLM never sets or changes a priority.
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from . import bimctx
from .checklist import Checklist
from .models import (
    REASON_CONFLICTING_CONDITION, REASON_FUTURE_TIMESTAMP, REASON_INVALID_TIMESTAMP, REASON_MISSING_LOCATION,
    REASON_PARTIAL_CONDITION, REASON_STALE_RECORD, REASON_TYPE_MISMATCH, REASON_UNCERTAIN_CONDITION,
    REASON_UNKNOWN_CONDITION, REASON_UNMATCHED_LOCATION, STATUS_HAZARD, STATUS_SAFE, Finding,
)

P1, P2, P3, P4, NONE = "P1", "P2", "P3", "P4", "-"
LEVEL_ORDER: dict[str, int] = {P1: 1, P2: 2, P3: 3, P4: 4, NONE: 9}
P3_REASONS = frozenset({REASON_UNKNOWN_CONDITION, REASON_PARTIAL_CONDITION, REASON_CONFLICTING_CONDITION,
                        REASON_UNCERTAIN_CONDITION, REASON_STALE_RECORD})
P4_REASONS = frozenset({REASON_MISSING_LOCATION, REASON_UNMATCHED_LOCATION, REASON_TYPE_MISMATCH,
                        REASON_INVALID_TIMESTAMP, REASON_FUTURE_TIMESTAMP})
ISSUE_ORDER = {"floor_opening": 0, "access_route": 1}
P4_TEXT = {
    REASON_MISSING_LOCATION: "no location ID, so it cannot be linked to the BIM model",
    REASON_UNMATCHED_LOCATION: "the location ID is not in the 6/F registry",
    REASON_TYPE_MISMATCH: "the issue type contradicts the registry",
    REASON_INVALID_TIMESTAMP: "the timestamp cannot be read",
    REASON_FUTURE_TIMESTAMP: "the timestamp is later than the report time",
}
DEFAULT_THRESHOLD_M = 2.0


def threshold_m(checklist: Checklist) -> float:
    return float(checklist.priority_info().get("fall_height_threshold_m", DEFAULT_THRESHOLD_M))


def fall_height(entry: dict | None) -> float | None:
    """Fall height in metres, or None (unknown) for missing, non-numeric, bool, non-finite or <= 0 values."""
    value = (entry or {}).get("fall_height_m")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and value > 0 else None


def priority_level(status: str, reason: str, issue_type: str, fall_m: float | None, threshold: float) -> str:
    """The level for one finding (pure function of status, reason, issue type and fall height)."""
    if status == STATUS_SAFE:
        return NONE
    if status == STATUS_HAZARD:
        if issue_type == "access_route":
            return P2
        if issue_type == "floor_opening" and fall_m is not None and fall_m < threshold:
            return P2
        return P1  # opening with >= 2 m or unknown fall height (fail-safe); unknown issue type too
    return P4 if reason in P4_REASONS else P3


def _first_ref(checklist: Checklist, checklist_id: str) -> str:
    sources = checklist.item(checklist_id).get("sources", []) if checklist_id else []
    return sources[0].get("ref", "") if sources else ""


def _size(entry: dict | None) -> str:
    size = (entry or {}).get("size_mm") or {}
    return f"{size['x']} x {size['y']} mm " if size.get("x") and size.get("y") else ""


def _a(word: str) -> str:
    """'an 800 x 600 mm' / 'a 600 x 600 mm' / 'an opening'."""
    return "an" if word[:1].lower() in "aeio" or word[:2] in ("8 ", "80", "11", "18") or word[:1] == "8" else "a"


def _corridor(entry: dict | None, location_id: str) -> str:
    entry = entry or {}
    name = entry.get("long_name") or location_id or "Access route"
    area = entry.get("area_m2")
    return f"{name} ({area:.1f} m2)" if isinstance(area, (int, float)) else name


def _corridor_numbers(entry: dict | None) -> str:
    entry = entry or {}
    parts = []
    if entry.get("rooms_served") is not None:
        parts.append(f"serves {len(entry['rooms_served'])} rooms")
    stair = entry.get("nearest_stair") or {}
    if isinstance(stair.get("distance_m"), (int, float)):
        parts.append(f"nearest stair {stair['distance_m']:.1f} m")
    return "; ".join(parts)


def priority_reason(level: str, f: Finding, entry: dict | None, checklist: Checklist, override: bool = False) -> str:
    """One sentence explaining the level with the BIM numbers (fall height, size, rooms served, stair, area)."""
    thr = threshold_m(checklist)
    ref = _first_ref(checklist, f.checklist_id or checklist.checklist_id_for(f.issue_type))
    fall = fall_height(entry)
    below = (entry or {}).get("storey_below")
    if level == NONE:
        return f"Recorded condition satisfies {f.checklist_id}." if f.checklist_id else "Recorded condition is safe."
    if level == P4:
        return f"Record problem ({f.reason_code}): {P4_TEXT.get(f.reason_code, 'the record is not usable')}."
    if f.issue_type == "floor_opening":
        what = "Inadequately covered" if override else "Uncovered"
        if level in (P1, P2) and fall is None:
            return f"{what} {_size(entry)}opening; fall height not in the BIM context, treated as >= {thr:g} m " \
                   f"(fail-safe, {ref})."
        if level in (P1, P2):
            to = f" to {below}" if below else ""
            cmp = f">= {thr:g} m, {ref}" if fall >= thr else f"< {thr:g} m threshold of {ref}"
            return f"{what} {_size(entry)}opening with a {fall:.1f} m fall{to} ({cmp})."
        what = f"{_size(entry)}opening"
        risk = f"possible {fall:.1f} m fall through {_a(what)} {what}" if fall is not None else \
            f"possible fall through {_a(what)} {what}"
        return f"Condition not confirmed ({f.reason_code}); {risk}."
    numbers = _corridor_numbers(entry)
    if level == P2:
        tail = f"; {numbers}" if numbers else "; BIM context not available"
        return f"{_corridor(entry, f.location_id)} obstructed{tail} ({ref})."
    return f"Condition not confirmed ({f.reason_code}) at {_corridor(entry, f.location_id)}" + \
        (f"; {numbers}" if numbers else "") + "."


def assign(f: Finding, ctx: dict | None, checklist: Checklist, override: bool = False) -> Finding:
    """Set ``priority``, ``priority_label`` and ``priority_reason`` on a finding (returns it)."""
    entry = bimctx.location_context(ctx, f.location_id) if f.location_matched else None
    level = priority_level(f.status, f.reason_code, f.issue_type, fall_height(entry), threshold_m(checklist))
    f.priority = level
    f.priority_label = checklist.priority_levels().get(level, {}).get("label", "")
    f.priority_reason = priority_reason(level, f, entry, checklist, override)
    return f


def _consequence(f: Finding, ctx: dict | None) -> float:
    entry = bimctx.location_context(ctx, f.location_id) if f.location_matched else None
    if f.issue_type == "floor_opening":
        fall = fall_height(entry)
        return math.inf if fall is None else fall  # unknown fall height ranks first (fail-safe)
    if f.issue_type == "access_route":
        return float(len((entry or {}).get("rooms_served") or []))
    return 0.0


def _parse_iso(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if text and "T" in text else None
    except ValueError:
        return None


def rank_key(f: Finding, ctx: dict | None, index: int) -> tuple:
    """Sort key implementing checklist.json ``priority.ranking``."""
    ts = _parse_iso(f.timestamp)
    return (LEVEL_ORDER.get(f.priority, 9), ISSUE_ORDER.get(f.issue_type, 2), -_consequence(f, ctx),
            ts is None, ts or datetime.max, index)


def rank_findings(findings: list[Finding], ctx: dict | None) -> None:
    """Set ``rank`` 1..n on current non-Safe findings (0 for Safe and superseded ones), in place."""
    for f in findings:
        f.rank = 0
    ranked = sorted(((i, f) for i, f in enumerate(findings) if f.is_current and f.priority != NONE),
                    key=lambda p: rank_key(p[1], ctx, p[0]))
    for n, (_, f) in enumerate(ranked, start=1):
        f.rank = n


def action_list(findings: list[Any], checklist: Checklist) -> list[dict[str, Any]]:
    """Current non-Safe findings sorted by rank, with the response text of their level (dicts)."""
    rows = [f.to_dict() if isinstance(f, Finding) else dict(f) for f in findings]
    levels = checklist.priority_levels()
    ranked = sorted((r for r in rows if r.get("rank")), key=lambda r: r["rank"])
    return [{**r, "response": levels.get(r["priority"], {}).get("response", "")} for r in ranked]

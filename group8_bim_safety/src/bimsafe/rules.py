"""Deterministic safety rules — the only place where a status is decided (SPEC §5).

Order of checks for one record:

1. missing location id            -> Verification Required / MISSING_LOCATION
2. location not in the registry   -> Verification Required / UNMATCHED_LOCATION
3. issue type contradicts registry-> Verification Required / TYPE_MISMATCH
4. unreadable timestamp           -> Verification Required / INVALID_TIMESTAMP
5. timestamp after as-of (+5 min) -> Verification Required / FUTURE_TIMESTAMP
6. record older than max age      -> Verification Required / STALE_RECORD
7. condition: hazard -> Hazard; explicit unqualified safe statement -> Safe;
   partial / conflicting / uncertain / unknown -> Verification Required

The future check uses the as-of time, or the current local time when no as-of time is
given (rule v1.1), so a mistyped year can never supersede a real record.
Fail-safe asymmetry: every path except an explicit, un-negated, unqualified safe statement
(exact, synonym or keyword match, never the LLM) ends in Hazard or Verification Required.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from . import bimctx
from .checklist import Checklist
from .config import FUTURE_TOLERANCE
from .models import (
    ACTION_CONFIRM_LOCATION, ACTION_CORRECT_RECORD, ACTION_NONE, ACTION_RE_INSPECT, ACTION_VERIFY_ON_SITE,
    REASON_CONFLICTING_CONDITION, REASON_FUTURE_TIMESTAMP, REASON_INVALID_TIMESTAMP, REASON_MISSING_LOCATION,
    REASON_OK, REASON_PARTIAL_CONDITION, REASON_STALE_RECORD, REASON_TYPE_MISMATCH, REASON_UNCERTAIN_CONDITION,
    REASON_UNKNOWN_CONDITION, REASON_UNMATCHED_LOCATION, STATUS_HAZARD, STATUS_SAFE, STATUS_VERIFY, Finding,
    InspectionRecord, Location,
)
from .normalize import METHOD_EXACT, METHOD_KEYWORD, METHOD_SYNONYM, LLMInterpreter, NormalizationResult, \
    excerpt, normalize_condition
from .priority import assign as assign_priority
from .registry import lookup_location

#: Action for a Hazard, per issue type (the checklist's action texts are looked up by code).
HAZARD_ACTION: dict[str, str] = {"floor_opening": "install_protection", "access_route": "clear_route"}
#: Action for every non-OK reason code.
REASON_ACTION: dict[str, str] = {
    REASON_MISSING_LOCATION: ACTION_CONFIRM_LOCATION, REASON_UNMATCHED_LOCATION: ACTION_CONFIRM_LOCATION,
    REASON_TYPE_MISMATCH: ACTION_CORRECT_RECORD, REASON_INVALID_TIMESTAMP: ACTION_CORRECT_RECORD,
    REASON_FUTURE_TIMESTAMP: ACTION_CORRECT_RECORD, REASON_STALE_RECORD: ACTION_RE_INSPECT,
    REASON_UNKNOWN_CONDITION: ACTION_VERIFY_ON_SITE, REASON_PARTIAL_CONDITION: ACTION_VERIFY_ON_SITE,
    REASON_CONFLICTING_CONDITION: ACTION_VERIFY_ON_SITE, REASON_UNCERTAIN_CONDITION: ACTION_VERIFY_ON_SITE,
}
#: Reason codes for which no checklist item applies (issue type not resolved).
NO_CHECKLIST_REASONS = frozenset({REASON_MISSING_LOCATION, REASON_UNMATCHED_LOCATION, REASON_TYPE_MISMATCH})
#: Only these normalisation methods may ever support a Safe status.
SAFE_METHODS = frozenset({METHOD_EXACT, METHOD_SYNONYM, METHOD_KEYWORD})


class _Blank(dict):
    """format_map helper: unknown template keys render as ''."""

    def __missing__(self, key: str) -> str:
        return ""


def display_time(dt: datetime | None) -> str:
    """'2026-11-21 18:00' (seconds only when non-zero); '' for None."""
    if dt is None:
        return ""
    return dt.strftime("%Y-%m-%d %H:%M:%S" if dt.second else "%Y-%m-%d %H:%M")


def iso_time(dt: datetime | None) -> str:
    return dt.isoformat(timespec="seconds") if dt else ""


def _hours(value: float) -> str:
    return f"{value:g}"


def decide_status(norm: NormalizationResult, issue_type: str, checklist: Checklist) -> tuple[str, str]:
    """(status, reason_code) from a normalisation result — the core safety decision."""
    polarity = checklist.polarity(issue_type, norm.condition)
    if polarity == "hazard":
        return STATUS_HAZARD, REASON_OK
    if polarity == "safe" and norm.method in SAFE_METHODS and not (norm.partial or norm.conflicting or norm.uncertain):
        return STATUS_SAFE, REASON_OK
    if norm.partial:
        return STATUS_VERIFY, REASON_PARTIAL_CONDITION
    if norm.conflicting:
        return STATUS_VERIFY, REASON_CONFLICTING_CONDITION
    if norm.uncertain:
        return STATUS_VERIFY, REASON_UNCERTAIN_CONDITION
    return STATUS_VERIFY, REASON_UNKNOWN_CONDITION


def action_for(status: str, reason_code: str, issue_type: str) -> str:
    """Action code for a decided status / reason."""
    if reason_code != REASON_OK:
        return REASON_ACTION.get(reason_code, ACTION_VERIFY_ON_SITE)
    if status == STATUS_SAFE:
        return ACTION_NONE
    return HAZARD_ACTION.get(issue_type, ACTION_VERIFY_ON_SITE)


def local_now() -> datetime:
    """Current naive local time (the reference when no as-of time is given)."""
    return datetime.now().replace(microsecond=0)


def time_check(ts: datetime, as_of: datetime | None, max_age_hours: float | None,
               now: datetime | None = None) -> str:
    """REASON_FUTURE_TIMESTAMP, REASON_STALE_RECORD or ''.

    The reference time is ``as_of`` or, when it is None, the current local time (rule v1.1).
    """
    ref = as_of if as_of is not None else (now or local_now())
    if ts > ref + FUTURE_TOLERANCE:
        return REASON_FUTURE_TIMESTAMP
    if max_age_hours and ref - ts > timedelta(hours=float(max_age_hours)):
        return REASON_STALE_RECORD
    return ""


def check_record(record: InspectionRecord, registry: dict[str, Location], checklist: Checklist,
                 ctx: dict | None = None, as_of: datetime | None = None, max_age_hours: float | None = None,
                 llm_interpreter: LLMInterpreter | None = None) -> Finding:
    """Check one inspection record and return its Finding (statuses are decided only here)."""
    raw_loc = (record.location_id or "").strip()
    stated_type = record.issue_type if record.issue_type in checklist.issue_types() else ""
    if not raw_loc:
        return _finding(record, checklist, REASON_MISSING_LOCATION, "", None, stated_type, ctx, as_of, max_age_hours)
    loc = lookup_location(registry, raw_loc)
    if loc is None:
        return _finding(record, checklist, REASON_UNMATCHED_LOCATION, raw_loc, None, stated_type, ctx, as_of,
                        max_age_hours)
    if record.issue_type and record.issue_type != loc.issue_type:
        return _finding(record, checklist, REASON_TYPE_MISMATCH, loc.location_id, loc, loc.issue_type, ctx, as_of,
                        max_age_hours, normalize=False)
    if record.timestamp is None:
        return _finding(record, checklist, REASON_INVALID_TIMESTAMP, loc.location_id, loc, loc.issue_type, ctx,
                        as_of, max_age_hours)
    reason = time_check(record.timestamp, as_of, max_age_hours)
    if reason:
        return _finding(record, checklist, reason, loc.location_id, loc, loc.issue_type, ctx, as_of, max_age_hours)
    norm = normalize_condition(loc.issue_type, record.observed_condition, record.note, checklist, llm_interpreter)
    status, reason = decide_status(norm, loc.issue_type, checklist)
    return _finding(record, checklist, reason, loc.location_id, loc, loc.issue_type, ctx, as_of, max_age_hours,
                    norm=norm, status=status)


def _finding(record: InspectionRecord, checklist: Checklist, reason: str, location_id: str, loc: Location | None,
             issue_type: str, ctx: dict | None, as_of: datetime | None, max_age_hours: float | None,
             norm: NormalizationResult | None = None, status: str = STATUS_VERIFY, normalize: bool = True
             ) -> Finding:
    """Assemble a Finding. For pre-condition failures the condition is normalised for information only."""
    if norm is None and normalize and issue_type:
        norm = normalize_condition(issue_type, record.observed_condition, record.note, checklist)
    checklist_id = "" if reason in NO_CHECKLIST_REASONS else checklist.checklist_id_for(issue_type)
    action = action_for(status, reason, issue_type)
    condition = norm.condition if norm else ""
    override = bool(norm and norm.override)
    if reason != REASON_OK:
        template_key = reason
    else:
        template_key = f"{issue_type}:inadequate_cover" if override else f"{issue_type}:{condition}"
    values = _Blank(
        location_id=location_id, location_name=loc.name if loc else "", inspection_id=record.inspection_id,
        record_issue_type=record.issue_type, registry_issue_type=loc.issue_type if loc else "",
        timestamp=display_time(record.timestamp) or record.timestamp_raw, as_of=display_time(as_of),
        max_age_hours=_hours(max_age_hours) if max_age_hours else "", condition=condition,
        evidence=(excerpt(norm.evidence) if norm.unconfirmed and norm.evidence else excerpt(norm.scanned_text))
        if norm else "",
    )
    finding = Finding(
        inspection_id=record.inspection_id, location_id=location_id,
        timestamp=iso_time(record.timestamp) or record.timestamp_raw, issue_type=issue_type,
        observed_condition=record.observed_condition, note=record.note,
        normalized_condition=condition, normalization_method=norm.method if norm else "none",
        status=status, reason_code=reason,
        finding=checklist.finding_template(template_key).format_map(values),
        checklist_id=checklist_id, checklist_ref=checklist.short_ref(checklist_id) if checklist_id else "",
        action_code=action, suggested_action=checklist.action_text(action), priority="",
        floor=loc.floor if loc else "", element_id=loc.element_id if loc else "",
        element_type=loc.element_type if loc else "", location_name=loc.name if loc else "",
        bim_context=bimctx.context_summary(ctx, loc.location_id) if loc else "",
        location_matched=loc is not None,
    )
    return assign_priority(finding, ctx, checklist, override=override)

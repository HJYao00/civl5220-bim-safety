"""Core data model shared by every module (SPEC §2).

Everything that crosses a module boundary (PDF, BCF, agent tools, evaluation) uses the
plain dict produced by :meth:`Finding.to_dict`.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from typing import Any

STATUS_SAFE = "Safe"
STATUS_HAZARD = "Hazard"
STATUS_VERIFY = "Verification Required"
STATUSES: tuple[str, ...] = (STATUS_SAFE, STATUS_HAZARD, STATUS_VERIFY)
#: Label used in location summaries for a registry location without any record.
STATUS_NO_RECORD = "No record"

#: Severity used when several current findings exist for one location (worst wins).
STATUS_SEVERITY: dict[str, int] = {STATUS_SAFE: 0, STATUS_VERIFY: 1, STATUS_HAZARD: 2}
#: Priority levels (SPEC §13.1): P1 Immediate, P2 Urgent, P3 Verify, P4 Record, "-" none (Safe).
PRIORITY_LEVELS: tuple[str, ...] = ("P1", "P2", "P3", "P4", "-")

REASON_OK = "OK"
REASON_MISSING_LOCATION = "MISSING_LOCATION"
REASON_UNMATCHED_LOCATION = "UNMATCHED_LOCATION"
REASON_TYPE_MISMATCH = "TYPE_MISMATCH"
REASON_INVALID_TIMESTAMP = "INVALID_TIMESTAMP"
REASON_FUTURE_TIMESTAMP = "FUTURE_TIMESTAMP"
REASON_STALE_RECORD = "STALE_RECORD"
REASON_UNKNOWN_CONDITION = "UNKNOWN_CONDITION"
REASON_PARTIAL_CONDITION = "PARTIAL_CONDITION"
REASON_CONFLICTING_CONDITION = "CONFLICTING_CONDITION"
REASON_UNCERTAIN_CONDITION = "UNCERTAIN_CONDITION"  # rule v1.1: negated / qualified / doubtful statement
REASON_CODES: tuple[str, ...] = (
    REASON_OK, REASON_MISSING_LOCATION, REASON_UNMATCHED_LOCATION, REASON_TYPE_MISMATCH,
    REASON_INVALID_TIMESTAMP, REASON_FUTURE_TIMESTAMP, REASON_STALE_RECORD,
    REASON_UNKNOWN_CONDITION, REASON_PARTIAL_CONDITION, REASON_CONFLICTING_CONDITION, REASON_UNCERTAIN_CONDITION,
)
#: Reasons whose record may supersede an earlier record of the same location (rule v1.1, §12.6).
SUPERSEDING_REASONS: frozenset[str] = frozenset({
    REASON_OK, REASON_UNKNOWN_CONDITION, REASON_PARTIAL_CONDITION, REASON_CONFLICTING_CONDITION,
    REASON_UNCERTAIN_CONDITION,
})

ACTION_NONE = "none"
ACTION_INSTALL_PROTECTION = "install_protection"
ACTION_CLEAR_ROUTE = "clear_route"
ACTION_VERIFY_ON_SITE = "verify_on_site"
ACTION_CONFIRM_LOCATION = "confirm_location"
ACTION_CORRECT_RECORD = "correct_record"
ACTION_RE_INSPECT = "re_inspect"
ACTION_CODES: tuple[str, ...] = (
    ACTION_NONE, ACTION_INSTALL_PROTECTION, ACTION_CLEAR_ROUTE, ACTION_VERIFY_ON_SITE,
    ACTION_CONFIRM_LOCATION, ACTION_CORRECT_RECORD, ACTION_RE_INSPECT,
)

ISSUE_FLOOR_OPENING = "floor_opening"
ISSUE_ACCESS_ROUTE = "access_route"


@dataclass
class InspectionRecord:
    """One row of an inspection CSV, as read (values trimmed only where noted)."""

    inspection_id: str
    location_id: str  # raw cell value (may contain spaces / lower case)
    timestamp_raw: str
    timestamp: datetime | None  # naive Hong Kong local time, None if unparseable
    issue_type: str  # normalised issue type, "" if absent
    observed_condition: str
    note: str
    row_number: int  # line number in the CSV file (header = line 1)


@dataclass(frozen=True)
class Location:
    """One row of the IFC-derived BIM location registry (``bim_locations.csv``)."""

    location_id: str
    floor: str
    element_id: str  # IFC GlobalId
    element_type: str
    name: str
    issue_type: str
    source: str


@dataclass
class Finding:
    """Result of checking one inspection record (SPEC §2 and §11)."""

    inspection_id: str
    location_id: str  # canonical registry id when matched, raw stripped input otherwise
    timestamp: str  # ISO 8601, or the raw text if unparseable
    issue_type: str
    observed_condition: str
    note: str
    normalized_condition: str
    normalization_method: str
    status: str
    reason_code: str
    finding: str
    checklist_id: str
    checklist_ref: str
    action_code: str
    suggested_action: str
    priority: str  # P1 | P2 | P3 | P4 | "-" (see bimsafe.priority)
    priority_label: str = ""  # Immediate | Urgent | Verify | Record | None
    priority_reason: str = ""  # one sentence with the BIM numbers behind the level
    rank: int = 0  # 1 = most urgent current finding; 0 = Safe or superseded
    floor: str = ""
    element_id: str = ""
    element_type: str = ""
    location_name: str = ""
    bim_context: str = ""
    is_current: bool = True
    superseded_by: str = ""
    location_matched: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Plain JSON-serialisable dict with exactly the dataclass fields (in order)."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Finding":
        """Rebuild a Finding from :meth:`to_dict` output (unknown keys are ignored)."""
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})


FINDING_FIELDS: tuple[str, ...] = tuple(f.name for f in fields(Finding))


def worst_status(statuses: list[str]) -> str:
    """Most severe status of a non-empty list (Hazard > Verification Required > Safe)."""
    return max(statuses, key=lambda s: STATUS_SEVERITY.get(s, 1))

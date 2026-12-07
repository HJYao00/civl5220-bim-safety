"""Run the rules over a batch of records: supersession, summaries, JSON (SPEC §5).

Supersession (rule v1.1, SPEC §12.6): for each registry location, only records whose own
reason is OK or a condition reason (UNKNOWN / PARTIAL / CONFLICTING / UNCERTAIN) take part:
the latest of them is current and earlier ones are superseded by it. Records with a location,
type or time problem (MISSING / UNMATCHED_LOCATION, TYPE_MISMATCH, INVALID / FUTURE_TIMESTAMP,
STALE_RECORD) never supersede anything and stay as separate current findings, so a broken
record can never hide a Hazard. The location status is the most severe status among its
current findings (Hazard > Verification Required > Safe).
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import __version__
from .checklist import Checklist
from .models import (
    PRIORITY_LEVELS, STATUS_NO_RECORD, STATUSES, SUPERSEDING_REASONS, Finding, InspectionRecord, Location, worst_status,
)
from .normalize import LLMInterpreter
from .priority import action_list, rank_findings
from .report.csv_export import findings_to_csv
from .rules import check_record, iso_time

__all__ = ["InspectionRun", "run_inspection", "action_list", "apply_supersession", "summarize", "location_statuses",
           "run_to_json", "run_to_dict", "findings_to_csv"]


@dataclass
class InspectionRun:
    """Result of :func:`run_inspection`."""

    findings: list[Finding]
    summary: dict[str, Any]
    location_status: dict[str, str]
    as_of: datetime | None
    inputs: dict[str, Any] = field(default_factory=dict)

    def finding(self, inspection_id: str) -> Finding | None:
        """The finding for an inspection id (exact, then case-insensitive), or None."""
        hit = next((f for f in self.findings if f.inspection_id == inspection_id), None)
        if hit is None:
            key = inspection_id.strip().upper()
            hit = next((f for f in self.findings if f.inspection_id.upper() == key), None)
        return hit

    def current_findings(self) -> list[Finding]:
        return [f for f in self.findings if f.is_current]

    def ranked(self) -> list[Finding]:
        """Current non-Safe findings in rank order (the priority action list)."""
        return sorted((f for f in self.findings if f.rank), key=lambda f: f.rank)


def _orderable(finding: Finding, record: InspectionRecord) -> bool:
    return record.timestamp is not None and finding.reason_code in SUPERSEDING_REASONS


def apply_supersession(findings: list[Finding], records: list[InspectionRecord]) -> None:
    """Mark earlier findings of each matched location as superseded (in place)."""
    by_loc: dict[str, list[tuple[Finding, InspectionRecord]]] = {}
    for f, r in zip(findings, records):
        if f.location_matched and _orderable(f, r):
            by_loc.setdefault(f.location_id, []).append((f, r))
    for group in by_loc.values():
        latest = max(r.timestamp for _, r in group)
        newest = [f for f, r in group if r.timestamp == latest]
        for f, r in group:
            if r.timestamp < latest:
                f.is_current = False
                f.superseded_by = newest[-1].inspection_id


def location_statuses(findings: list[Finding], registry: dict[str, Location]) -> dict[str, str]:
    """{location_id: worst current status} for every registry location ("No record" if none)."""
    out: dict[str, str] = {}
    for loc_id in registry:
        current = [f.status for f in findings if f.location_matched and f.location_id == loc_id and f.is_current]
        out[loc_id] = worst_status(current) if current else STATUS_NO_RECORD
    return out


def _count(statuses: list[str]) -> dict[str, int]:
    c = Counter(statuses)
    return {s: c.get(s, 0) for s in STATUSES}


def summarize(findings: list[Finding], location_status: dict[str, str]) -> dict[str, Any]:
    """Counts of all findings and of current findings by status, plus reasons and locations."""
    current = [f for f in findings if f.is_current]
    return {
        "total": len(findings),
        "by_status": _count([f.status for f in findings]),
        "current_total": len(current),
        "current_by_status": _count([f.status for f in current]),
        "superseded": len(findings) - len(current),
        "by_reason": dict(sorted(Counter(f.reason_code for f in findings).items())),
        "current_by_priority": {p: sum(1 for f in current if f.priority == p) for p in PRIORITY_LEVELS},
        "locations_by_status": dict(sorted(Counter(location_status.values()).items())),
    }


def run_inspection(records: list[InspectionRecord], registry: dict[str, Location], checklist: Checklist,
                   ctx: dict | None = None, as_of: datetime | None = None, max_age_hours: float | None = None,
                   llm_interpreter: LLMInterpreter | None = None) -> InspectionRun:
    """Check every record (file order), apply supersession and summarise."""
    findings = [check_record(r, registry, checklist, ctx=ctx, as_of=as_of, max_age_hours=max_age_hours,
                             llm_interpreter=llm_interpreter) for r in records]
    apply_supersession(findings, records)
    rank_findings(findings, ctx)
    status = location_statuses(findings, registry)
    inputs = {
        "records": len(records), "registry_locations": len(registry), "checklist_version": checklist.version,
        "as_of": iso_time(as_of), "max_age_hours": max_age_hours, "llm_interpretation": llm_interpreter is not None,
        "bim_context": bool(ctx), "decision_mode": "deterministic rules", "bimsafe_version": __version__,
    }
    return InspectionRun(findings=findings, summary=summarize(findings, status), location_status=status,
                         as_of=as_of, inputs=inputs)


def run_to_dict(run: InspectionRun) -> dict[str, Any]:
    """JSON-ready dict of a run."""
    return {"as_of": iso_time(run.as_of), "inputs": run.inputs, "summary": run.summary,
            "location_status": run.location_status, "findings": [f.to_dict() for f in run.findings]}


def run_to_json(run: InspectionRun, indent: int = 2) -> str:
    """Deterministic JSON (sorted keys, UTF-8 text) of a run."""
    return json.dumps(run_to_dict(run), indent=indent, sort_keys=True, ensure_ascii=False)

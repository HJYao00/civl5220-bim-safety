"""Finding / record data model (SPEC §2, §11)."""
from __future__ import annotations

import json

from bimsafe.models import (FINDING_FIELDS, STATUS_HAZARD, STATUS_SAFE, STATUS_VERIFY, STATUSES, Finding,
                            worst_status)

SPEC_KEYS = ["inspection_id", "location_id", "timestamp", "issue_type", "observed_condition", "note",
             "normalized_condition", "normalization_method", "status", "reason_code", "finding", "checklist_id",
             "checklist_ref", "action_code", "suggested_action", "priority", "priority_label", "priority_reason", "rank",
             "floor", "element_id", "element_type",
             "location_name", "bim_context", "is_current", "superseded_by", "location_matched"]


def _finding(**kw) -> Finding:
    base = dict(inspection_id="T01", location_id="O1", timestamp="2026-11-20T09:00:00", issue_type="floor_opening",
                observed_condition="covered", note="", normalized_condition="covered", normalization_method="exact",
                status=STATUS_SAFE, reason_code="OK", finding="ok", checklist_id="FO-01", checklist_ref="ref",
                action_code="none", suggested_action="none", priority="-")
    base.update(kw)
    return Finding(**base)


def test_status_labels_are_exact():
    assert STATUSES == ("Safe", "Hazard", "Verification Required")


def test_to_dict_has_exactly_the_spec_keys_in_order():
    d = _finding().to_dict()
    assert list(d) == SPEC_KEYS == list(FINDING_FIELDS)
    assert d["location_matched"] is False and d["is_current"] is True
    json.dumps(d)  # JSON-serialisable


def test_from_dict_round_trip_ignores_unknown_keys():
    f = _finding(location_matched=True, superseded_by="T09", is_current=False)
    again = Finding.from_dict({**f.to_dict(), "extra": 1})
    assert again == f


def test_worst_status_prefers_hazard_then_verification():
    assert worst_status([STATUS_SAFE, STATUS_VERIFY]) == STATUS_VERIFY
    assert worst_status([STATUS_SAFE, STATUS_HAZARD, STATUS_VERIFY]) == STATUS_HAZARD
    assert worst_status([STATUS_SAFE]) == STATUS_SAFE

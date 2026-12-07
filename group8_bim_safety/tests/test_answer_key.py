"""The deterministic pipeline reproduces data/answer_key.csv case by case (SPEC §11)."""
from __future__ import annotations

from functools import lru_cache

import pytest

from bimsafe import config
from bimsafe.checklist import load_checklist
from bimsafe.evaluation import load_answer_key
from bimsafe.pipeline import run_inspection
from bimsafe.records import load_records, parse_timestamp
from bimsafe.registry import load_registry

KEY = load_answer_key(config.ANSWER_KEY_CSV)
FIELDS = ("location_id", "status", "checklist_id", "action_code", "reason_code", "priority")


@lru_cache(maxsize=None)
def _run(set_name: str, as_of: str, max_age: str):
    """One pipeline run per (set, as_of, max_age) batch, as in the evaluation."""
    registry, checklist = load_registry(config.REGISTRY_CSV), load_checklist(config.CHECKLIST_JSON)
    return run_inspection(load_records(config.SAMPLE_SETS[set_name]), registry, checklist,
                          as_of=parse_timestamp(as_of) if as_of else None,
                          max_age_hours=float(max_age) if max_age else None)


def test_answer_key_has_63_cases():
    assert len(KEY) == 63 and {r["set"] for r in KEY} == {"core", "extended", "adversarial"}
    assert sum(r["set"] == "adversarial" for r in KEY) == 27 and all(r["expected_priority"] for r in KEY)


@pytest.mark.parametrize("row", KEY, ids=[r["case_id"] for r in KEY])
def test_case_matches_answer_key(row):
    finding = _run(row["set"], row["as_of"], row["max_age_hours"]).finding(row["case_id"])
    assert finding is not None, f"{row['case_id']}: no finding produced"
    got = {"location_id": finding.location_id if finding.location_matched else "", "status": finding.status,
           "checklist_id": finding.checklist_id, "action_code": finding.action_code, "reason_code": finding.reason_code,
           "priority": finding.priority}
    expected = {k: row[f"expected_{k}"] for k in FIELDS}
    diff = {k: f"expected {expected[k]!r}, got {got[k]!r}" for k in FIELDS if got[k] != expected[k]}
    assert not diff, (f"{row['case_id']} ({row['description']}): {diff}; observed={finding.observed_condition!r}, "
                      f"note={finding.note!r}, method={finding.normalization_method}")

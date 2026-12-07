"""Priority model P1–P4 (SPEC §13.1) and inadequate cover materials (§13.2)."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from bimsafe.pipeline import run_inspection
from bimsafe.priority import action_list, priority_level
from bimsafe.rules import check_record

AS_OF = datetime(2026, 11, 21, 18, 0)


@pytest.mark.parametrize("status, reason, issue, fall, level", [
    ("Hazard", "OK", "floor_opening", 3.0, "P1"),
    ("Hazard", "OK", "floor_opening", 2.0, "P1"),
    ("Hazard", "OK", "floor_opening", None, "P1"),          # unknown fall height: fail-safe
    ("Hazard", "OK", "floor_opening", 1.2, "P2"),
    ("Hazard", "OK", "access_route", None, "P2"),
    ("Verification Required", "UNCERTAIN_CONDITION", "floor_opening", 3.0, "P3"),
    ("Verification Required", "STALE_RECORD", "access_route", None, "P3"),
    ("Verification Required", "UNMATCHED_LOCATION", "floor_opening", None, "P4"),
    ("Verification Required", "FUTURE_TIMESTAMP", "access_route", None, "P4"),
    ("Verification Required", "TYPE_MISMATCH", "access_route", None, "P4"),
    ("Safe", "OK", "floor_opening", 3.0, "-"),
])
def test_priority_levels(status, reason, issue, fall, level):
    assert priority_level(status, reason, issue, fall, 2.0) == level


def test_priority_reason_names_the_bim_numbers(registry, checklist, make_record, mini_ctx):
    f = check_record(make_record(observed_condition="uncovered"), registry, checklist, ctx=mini_ctx)
    assert (f.priority, f.priority_label) == ("P1", "Immediate")
    assert "800 x 600 mm opening with a 3.0 m fall" in f.priority_reason and "Cap. 59I r.38B" in f.priority_reason
    r = check_record(make_record(location_id="R2", observed_condition="blocked"), registry, checklist, ctx=mini_ctx)
    assert r.priority == "P2" and "CORRIDOR-R2 (17.7 m2) obstructed; serves 1 rooms" in r.priority_reason
    mini_ctx["locations"]["O2"]["fall_height_m"] = 1.2
    low = check_record(make_record(location_id="O2", observed_condition="uncovered"), registry, checklist, ctx=mini_ctx)
    assert low.priority == "P2" and "< 2 m threshold" in low.priority_reason
    unknown = check_record(make_record(observed_condition="uncovered"), registry, checklist, ctx=None)
    assert unknown.priority == "P1" and "fail-safe" in unknown.priority_reason


def test_ranking_follows_the_checklist_rule(registry, checklist, make_record, mini_ctx):
    mini_ctx["locations"]["O2"]["fall_height_m"] = 6.0
    recs = [make_record("A", "R1", observed_condition="blocked"),
            make_record("B", "O1", observed_condition="uncovered"),
            make_record("C", "O2", observed_condition="uncovered"),
            make_record("D", "R2", timestamp=datetime(2026, 11, 21, 9, 0), observed_condition="blocked"),
            make_record("E", "O3", observed_condition="unknown"),
            make_record("F", "O9", observed_condition="uncovered"),
            make_record("G", "R3", observed_condition="clear")]
    run = run_inspection(recs, registry, checklist, ctx=mini_ctx)
    # P1 openings by fall height (O2 6 m before O1 3 m); P2 routes, older first; then P3; then P4; Safe unranked
    assert [(f.inspection_id, f.priority) for f in run.ranked()] == [
        ("C", "P1"), ("B", "P1"), ("D", "P2"), ("A", "P2"), ("E", "P3"), ("F", "P4")]
    assert run.finding("G").rank == 0 and run.summary["current_by_priority"]["P1"] == 2
    actions = action_list(run.findings, checklist)
    assert [a["rank"] for a in actions] == [1, 2, 3, 4, 5, 6] and actions[0]["response"].startswith("Stop access")


def test_superseded_findings_are_not_ranked(registry, checklist, make_record):
    recs = [make_record("A", "O1", timestamp=AS_OF - timedelta(hours=3), observed_condition="uncovered"),
            make_record("B", "O1", timestamp=AS_OF - timedelta(hours=1), observed_condition="covered")]
    run = run_inspection(recs, registry, checklist, as_of=AS_OF)
    assert run.finding("A").rank == 0 and run.finding("A").priority == "P1" and run.ranked() == []


@pytest.mark.parametrize("obs, note", [("covered with cardboard", ""), ("已用塑料布盖住", ""), ("covered", "tarpaulin over it"),
                                       ("fully covered, secured", "plywood cover? no: plastic sheet")])
def test_inadequate_cover_overrides_everything(registry, checklist, make_record, obs, note):
    f = check_record(make_record(observed_condition=obs, note=note), registry, checklist)
    assert (f.status, f.normalized_condition, f.priority) == ("Hazard", "uncovered", "P1")
    assert f.finding.startswith("The record states that the opening is covered with material that cannot carry")
    assert "Inadequately covered" in f.priority_reason


def test_override_is_issue_type_specific(registry, checklist, make_record):
    f = check_record(make_record(location_id="R1", observed_condition="clear, plastic sheet on the floor"), registry,
                     checklist)
    # access_route has no override phrases (no Hazard), but the unconfirmed words prevent Safe (rule v1.3)
    assert (f.status, f.reason_code) == ("Verification Required", "UNCERTAIN_CONDITION")

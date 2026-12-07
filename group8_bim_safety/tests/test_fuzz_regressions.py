"""Regression tests from the independent review's fuzzing (B1, M1, M2, M3): none of these may be Safe."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from bimsafe.models import STATUS_SAFE
from bimsafe.pipeline import run_inspection
from bimsafe.records import parse_timestamp
from bimsafe.rules import check_record

B1 = ["un-covered", "UN-COVERED", "un covered", "un​covered", "un­covered", "not fully covered",
      "covered? no", "covered: no", "covered = false", "已覆盖？否", "not yet properly covered", "not any longer covered",
      "不是已覆盖", "covered - NO", "Covered (N)", "no longer covered", "isn't covered", "cover not in place",
      "ｎｏｔ ｃｏｖｅｒｅｄ", "covered but cover removed", "covered, not secured", "未完全覆盖", "盖板已移走", "并未覆盖",
      "没有被覆盖", "未被覆盖", "没有完全覆盖", "盖板不完好", "覆盖了吗？没有", "应已覆盖", "昨天已覆盖，今天敞开",
      "guarded? no", "not guarded", "no longer guarded", "guardrails not erected", "cover in place? no",
      "plywood cover missing", "was covered yesterday, now open", "discovered open"]
B1_ROUTE = ["not clear of materials", "no longer free of obstruction", "clear? no", "畅通吗？否", "未畅通", "并非畅通",
            "通道没有畅通", "未完全畅通", "不太畅通", "通道无法畅通", "并非无障碍物", "not free of materials", "clear: no",
            "isn't clear", "no longer clear", "not entirely clear", "not completely unobstructed", "不是无杂物",
            "通道畅通？不", "clear​? no", "Ｃｌｅａｒ？　ｎｏ", "nothing stored? wrong, pallets", "not unobstructed",
            "isn't it blocked?", "corridor was clear earlier but now blocked"]
M1 = ["should be covered", "to be covered tomorrow", "not sure if covered", "don't know if covered",
      "cannot confirm it is covered", "covered?", "needs to be covered", "will be covered", "probably covered",
      "assumed covered", "unsure whether covered", "guardrail erected but toe-board missing",
      "fenced off previously, now removed", "guard-rail to be erected", "should be fenced off", "hardly covered",
      "must be covered", "allegedly covered"]
M1_ROUTE = ["clear (to be confirmed)", "reported clear by subcontractor, not checked", "clear except for a ladder",
            "clear width only 300 mm", "clear apart from scaffold boards", "clear but a generator is parked in the middle",
            "should be clear", "clear - not verified", "clear of materials except a scissor lift across it", "clear?"]
M2 = [("O1", "not open"), ("O1", "not exposed"), ("O1", "never open"), ("O1", "not unprotected"), ("R1", "no pallets"),
      ("R1", "no debris"), ("R1", "not stacked"), ("R1", "no rubbish"), ("R1", "materials not stored"),
      ("R1", "not stored properly; gas cylinders lying across"), ("O1", "no barrier removed"), ("O1", "not damaged cover")]
NOTES = ["Inspection covered all of 6/F; the opening could not be accessed", "Is it covered? Unknown - access denied.",
         "Refuse room locked; only the covered walkway outside was seen.",
         "All clear signal given after the fire drill; corridor itself not inspected.",
         "Inspector to confirm whether the riser is covered.",
         "Clear instructions given to the foreman to remove the pallets."]
NEGS = ["no", "not", "never", "isn't", "wasn't", "no longer", "not fully", "not properly", "not yet", "not completely",
        "not entirely", "hardly", "barely", "scarcely", "cannot confirm", "not sure if", "unsure if", "failed to be",
        "should be", "must be", "to be", "will be", "was", "previously", "supposedly", "allegedly", "maybe", "possibly"]
POSTS = ["? no", ": no", " - no", " (no)", "? NO.", " = false", ": N", " -- not really", ", not", " not", " no", "?"]
SAFE_WORDS = {"O1": ["covered", "guarded", "fully covered", "cover in place", "fenced off", "barricaded", "已覆盖", "已盖好",
                     "已围蔽", "盖板完好"],
              "R1": ["clear", "unobstructed", "free of materials", "clear of materials", "nothing stored", "畅通", "无杂物",
                     "已清理", "无障碍物"]}


def _status(registry, checklist, make_record, loc, obs, note="", **kw):
    return check_record(make_record(location_id=loc, observed_condition=obs, note=note), registry, checklist, **kw).status


@pytest.mark.parametrize("loc, text", [("O1", t) for t in B1 + M1] + [("R1", t) for t in B1_ROUTE + M1_ROUTE] + M2)
def test_review_cases_are_never_safe(registry, checklist, make_record, loc, text):
    assert _status(registry, checklist, make_record, loc, text) != STATUS_SAFE, f"{text!r} at {loc} was Safe"


@pytest.mark.parametrize("note", NOTES)
@pytest.mark.parametrize("loc", ["O1", "R1"])
def test_note_only_records_are_never_safe(registry, checklist, make_record, loc, note):
    assert _status(registry, checklist, make_record, loc, "", note) != STATUS_SAFE


def test_generated_negation_and_postfix_templates(registry, checklist, make_record):
    """The reviewer's generator: negator/hedge before, or negation/question after, every safe phrase."""
    bad = []
    for loc, words in SAFE_WORDS.items():
        for w in words:
            texts = [f"{n} {w}" for n in NEGS] + [f"{n.upper()} {w.upper()}" for n in NEGS] \
                + [f"{n}​ {w}" for n in NEGS] + [f"{w}{p}" for p in POSTS]
            bad += [(loc, t) for t in texts if _status(registry, checklist, make_record, loc, t) == STATUS_SAFE]
    assert not bad, bad[:20]


@pytest.mark.parametrize("obs", ["​", "­", "﻿", "​‍"])
def test_invisible_only_condition_does_not_fall_back_to_a_safe_note(registry, checklist, make_record, obs):
    assert _status(registry, checklist, make_record, "O1", obs, "covered") != STATUS_SAFE


@pytest.mark.parametrize("loc, text", [("O1", "COVERED"), ("O1", "ＣＯＶＥＲＥＤ"), ("R1", "CLEAR"), ("R1", "通道畅通，无堆放"),
                                       ("O1", "covered with plywood, marked HOLE"), ("R1", "no obstruction")])
def test_plain_safe_statements_stay_safe(registry, checklist, make_record, loc, text):
    assert _status(registry, checklist, make_record, loc, text) == STATUS_SAFE


def test_future_dated_records_never_supersede_a_hazard(registry, checklist, make_record):
    """M3: typo year / day-first date with no as-of time."""
    day_first = (datetime.now() + timedelta(days=30)).strftime("%d/%m/%Y %H:%M")  # e.g. 11/12/2026 08:00
    for ts in (day_first, "2062-11-19 09:00"):
        recs = [make_record("A", "O1", timestamp=datetime(2026, 11, 20, 9, 0), observed_condition="uncovered"),
                make_record("B", "O1", timestamp=parse_timestamp(ts), timestamp_raw=ts, observed_condition="covered")]
        run = run_inspection(recs, registry, checklist)
        a, b = run.findings
        assert a.is_current and b.reason_code == "FUTURE_TIMESTAMP" and run.location_status["O1"] == "Hazard", ts

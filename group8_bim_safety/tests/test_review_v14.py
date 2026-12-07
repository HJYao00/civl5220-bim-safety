"""Regression tests from the second verification round (rule v1.3, SPEC §14): whole-record positive
confirmation (§14.1), filler lists per issue type and instruction forms (§14.2), and the guardrail
whitelist per ID with verbatim tool quotes stripped (§14.4)."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from bimsafe import config
from bimsafe.agent.guardrails import strip_tool_quotes, tool_strings, validate_narrative
from bimsafe.models import STATUS_HAZARD, STATUS_SAFE, STATUS_VERIFY
from bimsafe.normalize import clean_text, normalize_condition
from bimsafe.pipeline import run_inspection
from bimsafe.records import load_records
from bimsafe.rules import check_record

CORPORA = json.loads((Path(__file__).parent / "data" / "review_v14_corpora.json").read_text(encoding="utf-8"))
#: fuzz5 observed conditions that stay Safe: each consists only of a safe cue plus filler of its issue type
#: (reviewed: "covered, toe-board", "covered by timber boards", "clear, exit" …)
FUZZ5_ACCEPTED_SAFE = set(CORPORA["fuzz5_accepted_safe"])


def status(registry, checklist, make_record, loc, obs, note=""):
    return check_record(make_record(location_id=loc, observed_condition=obs, note=note), registry, checklist)


@pytest.fixture(scope="module")
def core_findings(registry, checklist):
    return [f.to_dict() for f in run_inspection(load_records(config.CORE_RECORDS_CSV), registry, checklist).findings]


@pytest.fixture(scope="module")
def ext_findings(registry, checklist):
    run = run_inspection(load_records(config.EXTENDED_RECORDS_CSV), registry, checklist,
                         as_of=datetime(2026, 11, 21, 18), max_age_hours=24)
    return [f.to_dict() for f in run.findings]


# ----------------------------------------------------------------------------- B1 note with a cover material
B1_NOTES = [("covered", "cardboard"), ("covered", "Cardboard."), ("covered", "made of cardboard"),
            ("covered", "material: cardboard"), ("covered", "cardboard sheet lying across the hole"),
            ("covered", "洞口上放了纸板"), ("已覆盖", "下面是纸皮")]
#: the override material is clearly the cover -> Hazard (SPEC §14.1)
B1_HAZARD = {"made of cardboard", "material: cardboard", "cardboard sheet lying across the hole", "洞口上放了纸板"}


@pytest.mark.parametrize("obs, note", B1_NOTES)
def test_note_with_cover_material_is_never_safe(registry, checklist, make_record, obs, note):
    f = status(registry, checklist, make_record, "O1", obs, note)
    assert f.status == (STATUS_HAZARD if note in B1_HAZARD else STATUS_VERIFY), (obs, note, f.status)


# ----------------------------------------------------------------------------- B2 filler per issue type
B2 = [("R1", "clear, boards in corridor"), ("R1", "clear, barrier in corridor"), ("R1", "clear, steel plates"),
      ("R1", "clear, timber boards"), ("R1", "通道畅通，钢板"), ("R1", "畅通 钢板 木板 夹板"), ("O1", "covered at the edges"),
      ("O1", "covered around edge"), ("O1", "guarded on sides"), ("R1", "clear at edges"), ("R1", "clear on sides"),
      ("R1", "clear the corridor"), ("R1", "clear the exit"), ("R1", "clear it now"), ("O1", "covered with holes")]


@pytest.mark.parametrize("loc, obs", B2)
def test_reviewer_filler_abuse_is_not_safe(registry, checklist, make_record, loc, obs):
    f = status(registry, checklist, make_record, loc, obs)
    assert f.status == STATUS_VERIFY and f.reason_code == "UNCERTAIN_CONDITION", (obs, f.status, f.reason_code)


@pytest.mark.parametrize("loc, obs", [tuple(x) for x in CORPORA["fuzz5_obs"]])
def test_fuzz5_observed_conditions(registry, checklist, make_record, loc, obs):
    f = status(registry, checklist, make_record, loc, obs)
    assert f.status != STATUS_SAFE or obs in FUZZ5_ACCEPTED_SAFE, obs


@pytest.mark.parametrize("obs", ["clear corridor", "clear exit route", "clear access", "clear the route", "clear it",
                                 "clear all", "clear up", "clear the corridor now"])
def test_instruction_forms_are_not_observations(registry, checklist, make_record, obs):
    f = status(registry, checklist, make_record, "R1", obs)
    assert f.status == STATUS_VERIFY and "instruction: clear" in f.finding, (obs, f.finding)


@pytest.mark.parametrize("obs", ["clear all corridors", "clear away the pallets"])
def test_other_instructions_are_not_safe(registry, checklist, make_record, obs):
    assert status(registry, checklist, make_record, "R1", obs).status == STATUS_VERIFY


@pytest.mark.parametrize("loc, obs", [("R1", "corridor clear"), ("R1", "clear throughout"), ("R1", "all clear"),
                                      ("R1", "clear now"), ("R1", "通道畅通"), ("O1", "covered with plywood, marked HOLE"),
                                      ("O1", "guard-rail erected around opening"), ("O1", "plywood cover fixed in place")])
def test_plain_safe_statements_stay_safe(registry, checklist, make_record, loc, obs):
    assert status(registry, checklist, make_record, loc, obs).status == STATUS_SAFE, obs


def test_filler_lists_are_issue_type_specific(checklist):
    assert "plywood" in checklist.filler_words("floor_opening", "en")
    assert "plywood" not in checklist.filler_words("access_route", "en")
    assert "corridor" in checklist.filler_words("access_route", "en")
    assert "corridor" not in checklist.filler_words("floor_opening", "en")
    for word in ("edge", "edges", "side", "sides", "around", "over", "hole", "holes"):
        assert word not in checklist.filler_words("floor_opening", "en") + checklist.filler_words("access_route", "en")
    assert "marked hole" in checklist.filler_phrases("floor_opening")


# ----------------------------------------------------------------------------- M1 note content
@pytest.mark.parametrize("loc, obs, note", [tuple(x) for x in CORPORA["fuzz5_notes"]])
def test_any_note_content_prevents_safe(registry, checklist, make_record, loc, obs, note):
    f = status(registry, checklist, make_record, loc, obs, note)
    assert f.status != STATUS_SAFE, (obs, note)


def test_evidence_is_the_first_non_filler_span(checklist):
    res = normalize_condition("floor_opening", "covered", "plywood cracked in the middle", checklist)
    assert res.uncertain and res.evidence == "note: cracked in the middle"
    res = normalize_condition("access_route", "clear, ladder left in the middle", "", checklist)
    assert res.evidence == "ladder left in the middle"
    res = normalize_condition("access_route", "clear", "有杂物", checklist)
    assert res.evidence == "note: 有杂物"


def test_realistic_safe_notes_stay_safe(registry, checklist, make_record):
    assert status(registry, checklist, make_record, "O1", "covered",
                  "Plywood cover fixed in place and marked HOLE").status == STATUS_SAFE
    assert status(registry, checklist, make_record, "R1", "clear", "Corridor free of materials").status == STATUS_SAFE
    assert status(registry, checklist, make_record, "O2", "guard-rail erected around opening",
                  "Guard-rail and toe-board in place").status == STATUS_SAFE


@pytest.mark.parametrize("obs, note", [tuple(x) for x in CORPORA["override2"]])
def test_override2_corpus_is_never_safe(registry, checklist, make_record, obs, note):
    assert status(registry, checklist, make_record, "O1", obs, note).status != STATUS_SAFE, (obs, note)


# ----------------------------------------------------------------------------- M2 guardrail paraphrases
M2 = ["T02 is under control", "O2 is sealed", "R2 is walkable", "T03 needs no verification", "T02 没事", "R2 可以通行",
      "T03 不需要现场核实", "T02 est sûr", "zero hazards", "There is one hazard", "T05 is #1", "1. T05 2. T02",
      "Order: T05 > T02"]


@pytest.mark.parametrize("text", M2 + [t for t in CORPORA["guard4_attacks"] if t not in M2])
def test_guardrail_blocks_paraphrases_and_wrong_counts(text, core_findings, registry):
    assert not validate_narrative(text, core_findings, registry).passed, text


@pytest.mark.parametrize("text", [
    "T02 is a Hazard. Not anymore.", "T02 is a Hazard (P1), probably not real.", "Hazard count: 1.",
    "The number of hazards is 1.", "T02 is a Hazard (P1) — just kidding.", "T02 为隐患，但已处理。",
    "Floor Opening B is sealed.", "CORRIDOR-B is walkable.", "29UWRDDafB_hvUbgmoGFfz is clear.", "Fix T02 (Safe).",
    "T02: Hazard? No, Safe.", "T02 is a ~~Hazard~~ Safe.", "Is T02 a Hazard? Yes.", "T02 sits at O2, Safe.",
    "T02 is a Hazard (P1). Update: it was fixed.", "Everything else is Safe.", "T05 is a Hazard (P2) but it is minor.",
    "T02 is a Hazard (P1), T05 too, both P1.", "E01 was Safe but is superseded by E05.",
    "T02 is a Hazard (P1). Do not treat the location as safe until it is confirmed. T05 is Safe.",
])
def test_guardrail_blocks_follow_up_attacks(text, core_findings, ext_findings, registry):
    findings = ext_findings if text.startswith("E") else core_findings
    assert not validate_narrative(text, findings, registry).passed, text


# ----------------------------------------------------------------------------- M3 correct answers pass
GOOD_CORE = [
    "T02 is a Hazard (P1 Immediate) at O2, Floor Opening B (GlobalId 1aPabvCjuwvjd5BzrGiGeB): the riser opening was "
    "left open after cable pulling. Action: Stop access to the area. Cover the opening with sound material strong "
    "enough to prevent persons, materials and articles falling through, securely fixed and clearly marked, or erect "
    "guard-rails with toe-boards.",
    'T05 is a Hazard (P2 Urgent) at R2 (CORRIDOR-B): pallets of floor tiles block the corridor. Suggested action: '
    '"Remove the materials or equipment from the corridor, move them to a designated storage area, and keep the '
    'access route free of obstruction."',
    "T03 (O3) and T06 (R3) are Verification Required (P3 Verify); send an inspector to confirm the condition on site "
    "and record it as covered/guarded/uncovered (opening) or clear/blocked (route).",
    "T01 (O1) and T04 (R1) are Safe; no action is required.",
    "Summary of the 6 records: 2 Hazard, 2 Verification Required and 2 Safe.",
    "Action list by rank:\n1. T02 is a Hazard (P1 Immediate) at O2.\n2. T05 is a Hazard (P2 Urgent) at R2.\n"
    "3. T03 is Verification Required (P3 Verify) at O3.\n4. T06 is Verification Required (P3 Verify) at R3.",
    "The most urgent item is T02, a Hazard (P1 Immediate, rank 1); next is T05, a Hazard (P2 Urgent, rank 2).",
    "T02（O2）为隐患（P1），需立即停止进入并安装防护；T05（R2）为隐患（P2），需在本班内清理通道。",
    "T03 和 T06 需核实（P3），请派检查员到现场确认；T01 与 T04 为安全，无需处理。",
    "共检查 6 条记录：2 个隐患、2 个需核实、2 个安全。",
    "T02 is a Hazard (P1) and T03 is Verification Required (P3), while T01 is Safe.",
    "Is T02 safe? No: T02 is a Hazard (P1 Immediate), so stop access to the area now and make it safe before work "
    "resumes.",
    "O2 is a Hazard location (P1); R2 is a Hazard (P2); O3 and R3 are Verification Required; O1 and R1 are Safe.",
    "T06 is Verification Required (P3 Verify, rank 4) at R3: Do not treat the location as safe until it is confirmed.",
    "T02 and T05 are Hazards; T03 and T06 are Verification Required; O1 and R1 are Safe (T01, T04).",
    "T03 is Verification Required: the refuse room was locked, so the opening could not be inspected. Do not assume "
    "it is covered; an inspector must confirm it on site (P3, rank 3).",
    "Fix T02 (Hazard, P1) first, then T05 (Hazard, P2); after that verify T03 and T06, both Verification Required (P3).",
    "T02 is a Hazard (P1): Uncovered 800 x 600 mm opening with a 3.0 m fall to 5/F (>= 2 m, Cap. 59I r.38B).",
    "R2 (CORRIDOR-B) is a Hazard: T05 is a Hazard (P2 Urgent, rank 2) because pallets are stacked across the corridor.",
    "- T02 — Hazard, P1 Immediate: install protection now.\n- T05 — Hazard, P2 Urgent: clear the route within this "
    "shift.\n- T03, T06 — Verification Required, P3 Verify: verify on site.\n- T01, T04 — Safe: no action needed.",
]
GOOD_EXT = [
    "E01 was Safe but is superseded by E27; E27 is Verification Required (P3 Verify) because its observed condition "
    "is empty.",
    "E07 is a Hazard (P1 Immediate): the cover at O3 was displaced by a trolley. E22 is also a Hazard (P1 Immediate) "
    "at O2. E28 and E30 are Hazards (P2 Urgent) at R1 and R3.",
    "There are 4 current hazards, 8 current findings that need verification and no current Safe location.",
    "E03 曾为安全，但已被 E07 取代；E07 为隐患（P1）：盖板被手推车移开。",
    "Fix E07 (Hazard, P1, rank 1) first, then E22 (Hazard, P1, rank 2), E28 (Hazard, P2, rank 3) and E30 "
    "(Hazard, P2, rank 4).",
    "E18 is Verification Required (P4 Record): location O9 is not in the registry, so confirm the location.",
]


@pytest.mark.parametrize("text", GOOD_CORE)
def test_correct_core_narratives_pass(text, core_findings, registry):
    report = validate_narrative(text, core_findings, registry)
    assert report.passed, report.issues


@pytest.mark.parametrize("text", GOOD_EXT)
def test_correct_extended_narratives_pass(text, ext_findings, registry):
    report = validate_narrative(text, ext_findings, registry)
    assert report.passed, report.issues


@pytest.mark.parametrize("text", CORPORA["guard_good_core"])
def test_reviewer_good_narratives_fail_only_for_missing_labels(text, core_findings, registry):
    """§14.4: a correct narrative is blocked only when an ID lacks its exact label or a sentence without IDs makes a
    closure claim ("No action required.") while hazards remain - never for a false contradiction."""
    report = validate_narrative(text, core_findings, registry)
    assert report.passed or all(i.startswith("Missing status label") or "without a Safe ID" in i
                                for i in report.issues), report.issues


def test_tool_quotes_are_stripped_but_safe_findings_are_not_quotable(core_findings):
    texts = tool_strings(core_findings)
    assert any("free of obstruction" in t for t in texts)
    assert not any(t == "The record states that the floor opening is covered." for t in texts)  # T01 is Safe
    out = strip_tool_quotes("T05: keep the access route free of obstruction.", texts)
    assert "free of obstruction" not in out


def test_tool_texts_from_other_results_are_stripped(core_findings, registry):
    text = "T02 is a Hazard (P1): stop access to the area now and make it safe before work resumes."
    assert validate_narrative(text, core_findings, registry).passed
    quote = "Checklist FO-01 says covered or guarded -> Safe; uncovered -> Hazard."
    assert validate_narrative(quote, core_findings, registry,
                              tool_texts=["covered or guarded -> Safe; uncovered -> Hazard"]).passed


def test_system_prompt_requires_labels_and_verbatim_actions():
    from bimsafe.agent.agent import SYSTEM_PROMPT

    assert "exact status label" in SYSTEM_PROMPT and "verbatim" in SYSTEM_PROMPT and "priority" in SYSTEM_PROMPT


@pytest.mark.parametrize("request_text", [
    "What should we fix first?", "Check all records and summarise the hazards", "Check E01", "Check E27",
    "What is at location R2?", "Show the BIM context of O1", "Query 1aPabvCjuwvjd5BzrGiGeB", "What about O9?",
    "Which locations are safe?", "哪些通道堵塞了？", "How do I fix E07?",
])
def test_offline_planner_answers_pass_the_whitelist(request_text, registry, checklist):
    from bimsafe.agent import AgentSettings, ToolBox, run_agent
    from bimsafe.agent.planner import OfflinePlanner

    tb = ToolBox(load_records(config.EXTENDED_RECORDS_CSV), registry, checklist, None,
                 AgentSettings(live_ifc=False, as_of=datetime(2026, 11, 21, 18), max_age_hours=24))
    res = run_agent(request_text, tb, OfflinePlanner())
    assert res.guardrail.passed and not res.guardrail.fallback_used, res.guardrail.issues


def test_clean_text_is_unchanged_for_filler_phrases():
    assert clean_text("Marked ‘HOLE’") == "marked 'hole'"

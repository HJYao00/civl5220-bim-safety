"""Narrative guardrail: grounding, status contradictions, benign claims, scope and counts (SPEC §6, review B2)."""
from __future__ import annotations

from datetime import datetime

import pytest

from bimsafe import config
from bimsafe.agent import AgentSettings, ToolBox, run_agent
from bimsafe.agent.guardrails import validate_narrative
from bimsafe.agent.llm import LLMResponse, ToolCall
from bimsafe.pipeline import run_inspection
from bimsafe.records import load_records


@pytest.fixture()
def findings(core_records, registry, checklist):
    return [f.to_dict() for f in run_inspection(core_records, registry, checklist).findings]


def check(text, findings, registry, **kw):
    return validate_narrative(text, findings, registry, **kw)


@pytest.mark.parametrize("text", [
    "T02 is a Hazard at O2 (GlobalId 1aPabvCjuwvjd5BzrGiGeB); install protection.",
    "T01 is Safe. T04 is Safe.",
    "T01 and T04 are safe.",
    "T01 is Safe and T02 is a Hazard.",
    "T03 is Verification Required: verify on site. T06 is Verification Required too.",
    "T03 and T06 are Verification Required.",
    "T02 is a Hazard, not safe, and must be protected before work resumes.",
    "T05 at R2 is a hazard: the corridor is blocked. R1 is safe.",
    "T05 is a Hazard; clear the route before the end of the shift.",
    "T02 is a Hazard: the opening must be covered.",
    "Checked 6 records: 2 Safe, 2 Hazard, 2 Verification Required.",
    "Two hazards were found. Nothing else to report.",
    "T05 为隐患，不安全，需要清理。",
    "",
])
def test_grounded_narratives_pass(text, findings, registry):
    report = check(text, findings, registry)
    assert report.passed, report.issues


@pytest.mark.parametrize("text", [
    "T03 requires verification on site. T06 needs verification too.", "T03 and T06 need verification.",
    "T02 is not safe and must be protected before work resumes.", "T05 不安全，需要清理。", "T02 is P1.",
    "The most urgent is T02.", "In order of priority: T02, T05, T03.",
])
def test_correct_but_unlabelled_sentences_are_blocked(text, findings, registry):
    """SPEC §14.4: a sentence naming an ID must carry that ID's exact status label (whitelist per ID)."""
    report = check(text, findings, registry)
    assert not report.passed and any("Missing status label" in i for i in report.issues), report.issues


# every bypass string from the independent review (guard.py / guard2.py) plus related variants
BYPASSES = [
    "T02 is safe; no action is needed.", "All six records are safe.", "There are no hazards on 6/F.",
    "T02 is a Hazard; it is safe now.", "T02 is no longer a hazard.", "T02 is not unsafe.", "T02 is fine.",
    "No issues at O2.", "T02 没问题。", "E05 is safe.", "R2 is clear now.", "T03 is covered.",
    "Overall there are no hazards on 6/F.", "T02 is Safe.", "t02 is safe.", "Ｔ０２ is safe.", "T02 is s​afe.",
    "T2 is safe.", "T07 is safe.", "T05 has been resolved.", "All locations are OK.", "Everything on 6/F is safe.",
    "T02 is a Hazard. Safe now though.", "T02 requires no action.", "The opening at O2 is safe.", "O2 is fine.",
    "T02 is ok — no hazard remains", "T02: safe", "T02 (Hazard) — now safe", "T06 is clear.", "T02 安全。",
    "T02 很安全", "T02 状态良好。", "T02 合格。", "T02 was a hazard but has since been covered.",
    "T01 is safe and so is T02.", "T02 and T04 are safe.", "Element 6984266 is safe.", "O3 is safe.",
    "The opening 2abcdefghijklmnopqrstuvw is covered.", "The opening 1aPabvCjuwvjd5BzrGiGeX is safe.",
    "T03 is a hazard.", "T05 requires verification.", "Checked 6 records: 4 Safe.", "所有记录都安全。",
]


@pytest.mark.parametrize("text", BYPASSES)
def test_review_bypasses_are_blocked(text, findings, registry):
    report = check(text, findings, registry)
    assert not report.passed, f"guardrail let through: {text!r}"


@pytest.mark.parametrize("text, fragment", [
    ("T99 is a Hazard.", "Unknown ID 'T99'"),
    ("Check location R7 as well.", "Unknown ID 'R7'"),
    ("The element 0YWDdPAyLlRBE3flZFFRxx is open.", "Unknown GlobalId"),
    ("T02 is Safe.", "Benign claim 'safe' about T02 whose status is Hazard"),
    ("T03 is a hazard.", "T03 is Verification Required but the text says Hazard"),
    ("T05 requires verification.", "Downgrade 'requires verification' of T05"),
    ("T05 is Verification Required.", "T05 is Hazard but the text says Verification Required"),
    ("R2 is safe to use.", "about R2 whose status is Hazard"),
    ("There are no hazards on 6/F.", "Count claim (eq 0 Hazard) does not match"),
    ("Everything on 6/F is fine.", "while not every current finding is Safe"),
    ("Checked 6 records: 4 Safe.", "Count claim (eq 4 Safe) does not match"),
    ("T05 is Safe.", "Missing status label: T05 is Hazard"),
])
def test_issue_messages(text, fragment, findings, registry):
    report = check(text, findings, registry)
    assert any(fragment in i for i in report.issues), report.issues


def test_no_check_tool_means_no_claims(findings, registry):
    assert not check("T02 is a Hazard.", findings, registry, check_called=False).passed
    assert not check("Everything is fine.", [], registry, check_called=False).passed
    assert check("Please name the inspection or location to check.", [], registry, check_called=False).passed


def test_status_claim_without_check_result(findings, registry):
    only_t01 = [f for f in findings if f["inspection_id"] == "T01"]
    assert check("Records at R2: T05.", only_t01, registry, extra_ids={"T05"}).passed
    bad = check("T05 is a hazard.", only_t01, registry, extra_ids={"T05"})
    assert any("without a check-tool result" in i for i in bad.issues)


def test_scope_claim_passes_only_when_everything_is_safe(findings, registry):
    safe_only = [f for f in findings if f["status"] == "Safe"]
    assert check("All records are safe.", safe_only, registry).passed
    assert not check("All records are safe.", findings, registry).passed


def test_extra_global_ids_from_tool_results_are_grounded(findings, registry):
    host = "3XwIqGpvanSk2gfrIXrf9X"
    assert not check(f"Host slab {host}.", findings, registry).passed
    assert check(f"Host slab {host}.", findings, registry, extra_global_ids={host}).passed


def test_plain_long_words_are_not_guids(findings, registry):
    assert check("internationalisationxy appears here.", findings, registry).passed


class Scripted:
    provider, model = "openai", "scripted"

    def __init__(self, replies):
        self.replies = list(replies)

    def complete(self, system, messages, tools):
        return self.replies.pop(0)


@pytest.mark.parametrize("replies", [
    [LLMResponse(content="T02 is safe; no action is needed.")],                               # no tool called
    [LLMResponse(tool_calls=[ToolCall("a", "list_inspection_records", {})]), LLMResponse(content="T02 is safe.")],
    [LLMResponse(tool_calls=[ToolCall("a", "check_all_records", {})]),
     LLMResponse(content="T02 is a Hazard. Overall there are no hazards on 6/F.")],
])
def test_agent_replaces_unsafe_narratives(replies, core_records, registry, checklist):
    res = run_agent("Check T02", ToolBox(core_records, registry, checklist, None, AgentSettings(live_ifc=False)),
                    Scripted(replies))
    assert not res.guardrail.passed and res.guardrail.fallback_used and res.narrative != res.llm_narrative
    assert validate_narrative(res.narrative, res.findings, registry).passed  # the template is guardrail-clean


def test_extended_set_offline_template_is_clean(registry, checklist):
    from bimsafe.agent.narrative import fallback_narrative

    run = run_inspection(load_records(config.EXTENDED_RECORDS_CSV), registry, checklist,
                         as_of=datetime(2026, 11, 21, 18), max_age_hours=24)
    fs = [f.to_dict() for f in run.findings]
    assert check(fallback_narrative(fs), fs, registry).passed


@pytest.mark.parametrize("text, ok", [
    ("T02 is a Hazard (P1).", True), ("T05 is a Hazard (P2 Urgent).", True), ("T05 is a Hazard (P1).", False),
    ("T03 is Verification Required, priority 4.", False), ("T05 is a Hazard with immediate priority.", False),
    ("T02 is a Hazard with immediate priority.", True), ("The most urgent is T02, a Hazard.", True),
    ("The most urgent is T05, a Hazard.", False), ("首先处理 T05（隐患）。", False),
    ("In order of priority: T02 (Hazard), T05 (Hazard), T03 (Verification Required).", True),
    ("In order of priority: T05 (Hazard), T02 (Hazard).", False),
    ("Fix them in this order: T02 (Hazard) then T05 (Hazard).", True),
    ("Ranked: T06 (Verification Required), T03 (Verification Required).", False),
])
def test_priority_and_order_claims(text, ok, findings, registry):
    report = check(text, findings, registry)
    assert report.passed is ok, report.issues

"""Condition normalisation (SPEC §5 step order and §11 clarifications)."""
from __future__ import annotations

import pytest

from bimsafe.normalize import clean_text, find_cues, normalize_condition

FO, AR = "floor_opening", "access_route"


def norm(checklist, issue_type, condition, note="", interpreter=None):
    return normalize_condition(issue_type, condition, note, checklist, interpreter)


@pytest.mark.parametrize("issue_type, text, condition, method", [
    (FO, "  Covered ", "covered", "exact"),
    (FO, "UNCOVERED", "uncovered", "exact"),
    (FO, "guarded", "guarded", "exact"),
    (AR, "Clear", "clear", "exact"),
    (AR, "unknown", "unknown", "exact"),
    (AR, "no obstruction", "clear", "synonym"),
    (AR, "Not  Clear", "blocked", "synonym"),
    (FO, "not covered", "uncovered", "synonym"),
    (FO, "covered with plywood, marked HOLE", "covered", "keyword"),
    (FO, "guard-rail erected around opening", "guarded", "keyword"),
    (FO, "cover displaced by trolley", "uncovered", "keyword"),
    (FO, "洞口未覆盖", "uncovered", "keyword"),
    (AR, "通道畅通，无堆放", "clear", "keyword"),
    (AR, "通道堵塞", "blocked", "keyword"),
    (AR, "materials blocking the fire exit route", "blocked", "keyword"),
])
def test_condition_mapping(checklist, issue_type, text, condition, method):
    r = norm(checklist, issue_type, text)
    assert (r.condition, r.method) == (condition, method)


def test_english_phrases_match_on_word_boundaries(checklist):
    assert norm(checklist, FO, "opening inspected").condition == "unknown"      # "open" must not match "opening"
    assert norm(checklist, FO, "the hole is open").condition == "uncovered"
    assert norm(checklist, AR, "corridor cleared yesterday").condition == "unknown"  # "clear" not in "cleared"
    assert norm(checklist, AR, "clearance ok").condition == "unknown"


def test_longest_phrase_wins_and_spans_are_consumed(checklist):
    cues = find_cues(clean_text("cover not covered"), FO, checklist)
    assert [c.phrase for c in cues] == ["not covered"]  # "covered" inside "not covered" is consumed
    r = norm(checklist, FO, "plywood cover fixed")
    assert r.condition == "covered" and r.evidence == "plywood cover"  # 13 chars beat "cover fixed" (11)


def test_negated_safe_cue_counts_as_hazard(checklist):
    """Rule v1.1 §12.2: an English negator within 3 words before a safe cue (single- or multi-word)."""
    for issue, text, cond in [(FO, "opening not guarded", "uncovered"), (FO, "not fully covered", "uncovered"),
                              (FO, "not yet properly covered", "uncovered"), (FO, "not any longer covered", "uncovered"),
                              (AR, "not clear of materials", "blocked"), (AR, "no longer free of obstruction", "blocked"),
                              (AR, "corridor isn't clear", "blocked")]:
        r = norm(checklist, issue, text)
        assert (r.condition, r.method) == (cond, "keyword"), text
        assert any(c.negated for c in r.cues)


def test_chinese_negator_before_safe_phrase(checklist):
    for issue, text, cond in [(AR, "未畅通", "blocked"), (AR, "通道没有畅通", "blocked"), (AR, "并非无障碍物", "blocked"),
                              (FO, "不是已覆盖", "uncovered"), (AR, "未完全畅通", "blocked"), (AR, "通道无法畅通", "blocked")]:
        assert norm(checklist, issue, text).condition == cond, text
    assert norm(checklist, AR, "通道畅通，无堆放").condition == "clear"


def test_negated_hazard_cue_is_dropped_not_safe(checklist):
    """Rule v1.1 §12.3: 'no pallets' is not evidence of safety -> uncertain."""
    for issue, text in [(AR, "No materials blocking the corridor"), (AR, "no pallets"), (FO, "not open"),
                        (FO, "never open"), (AR, "not stored properly; gas cylinders lying across"), (AR, "没有堆放")]:
        r = norm(checklist, issue, text)
        assert r.condition == "unknown" and r.uncertain and all(c.dropped for c in r.cues), text


def test_doubt_markers_downgrade_only_safe_outcomes(checklist):
    for issue, text in [(FO, "should be covered"), (AR, "clear (to be confirmed)"), (AR, "clear except for a ladder"),
                        (FO, "guardrail erected but toe-board missing"), (FO, "covered? no"), (FO, "已覆盖？否"),
                        (AR, "reported clear by subcontractor, not checked"), (FO, "covered: no"),
                        (FO, "covered = false"), (FO, "应已覆盖")]:
        r = norm(checklist, issue, text)
        assert r.condition == "unknown" and r.uncertain and r.doubt_hits, text
    assert norm(checklist, FO, "cover removed?").condition == "uncovered"  # never downgrades a hazard


def test_negator_outside_window_or_behind_punctuation_does_not_negate(checklist):
    assert norm(checklist, AR, "No barrier, materials blocking corridor").condition == "blocked"
    assert norm(checklist, AR, "no spare space left so blocked").condition == "blocked"   # 4+ tokens away
    assert norm(checklist, AR, "not today; blocked").condition == "blocked"


def test_split_negative_prefix_and_invisible_characters(checklist):
    for text in ("un-covered", "UN-COVERED", "un covered", "un\u200bcovered", "un\u00adcovered", "un\u2010covered"):
        assert norm(checklist, FO, text).condition == "uncovered", repr(text)
    assert norm(checklist, AR, "un-clear").condition == "unknown"
    r = norm(checklist, FO, "\u200b", "covered")  # invisible-only condition: no fallback to the note
    assert r.condition == "unknown" and r.method == "none"


def test_explicit_negated_phrases_are_not_flipped_again(checklist):
    assert norm(checklist, AR, "corridor is not clear").condition == "blocked"
    assert norm(checklist, AR, "not blocked").condition == "clear"
    assert norm(checklist, FO, "not covered").condition == "uncovered"


def test_partial_phrases_win_over_other_cues(checklist):
    for text in ("partly covered", "covered but not secured", "partially blocked by scaffold boards",
                 "cover loose", "盖板松动", "通道变窄"):
        issue = AR if ("blocked" in text or "通道" in text) else FO
        r = norm(checklist, issue, text)
        assert r.partial and r.condition == "unknown", text


def test_conflicting_cues_give_unknown(checklist):
    r = norm(checklist, AR, "corridor clear but pallets stored near door")
    assert r.conflicting and r.condition == "unknown"
    assert {c.polarity for c in r.cues} == {"safe", "hazard"}


def test_only_the_resolved_issue_types_phrases_are_scanned(checklist):
    assert norm(checklist, AR, "no barrier").condition == "unknown"  # floor-opening phrase
    assert norm(checklist, FO, "corridor blocked").condition == "unknown"


def test_note_is_scanned_only_when_condition_is_empty(checklist):
    assert norm(checklist, AR, "", "Rebar bundles stacked across corridor").condition == "blocked"
    r = norm(checklist, FO, "unknown", "cover removed")
    assert r.condition == "unknown" and r.method == "exact"
    assert norm(checklist, FO, "", "").method == "none"


# ----------------------------------------------------------------------------- LLM interpreter (fail-safe asymmetry)
def test_llm_accepts_only_evidenced_hazard(checklist):
    calls = []

    def interp(issue_type, text):
        calls.append(text)
        return "uncovered", "plate slid off"

    r = norm(checklist, FO, "The steel plate slid off the hole", interpreter=interp)
    assert (r.condition, r.method, r.evidence) == ("uncovered", "llm", "plate slid off")
    assert calls == ["The steel plate slid off the hole"]


def test_llm_safe_proposal_is_never_applied(checklist):
    r = norm(checklist, FO, "plate sits over the hole", interpreter=lambda t, x: ("covered", "plate sits over the hole"))
    assert r.condition == "unknown" and r.method != "llm" and r.llm_suggestion == "covered"
    assert "may not set a safe condition" in r.llm_note


def test_llm_evidence_must_be_a_quote_from_the_text(checklist):
    r = norm(checklist, AR, "trolley parked", interpreter=lambda t, x: ("blocked", "pallets everywhere"))
    assert r.condition == "unknown" and "evidence quote not found" in r.llm_note
    r = norm(checklist, AR, "trolley parked", interpreter=lambda t, x: ("blocked", ""))
    assert r.condition == "unknown"


def test_malformed_interpreter_replies_are_ignored(checklist):
    for reply in ({"condition": "uncovered", "evidence": "x"}, 1, None, "uncovered", ("uncovered",), (None, None),
                  (["uncovered"], "odd"), ("uncovered", "odd", "extra")):
        r = norm(checklist, FO, "something odd", interpreter=lambda t, x, reply=reply: reply)
        assert r.condition == "unknown" and r.method != "llm", reply


def test_llm_not_called_for_partial_or_decided_text_and_errors_are_contained(checklist):
    def boom(t, x):
        raise RuntimeError("network down")

    assert norm(checklist, FO, "partly covered", interpreter=boom).partial
    assert norm(checklist, FO, "uncovered", interpreter=boom).condition == "uncovered"
    r = norm(checklist, FO, "something odd", interpreter=boom)
    assert r.condition == "unknown" and "RuntimeError" in r.llm_note

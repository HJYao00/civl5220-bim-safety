"""Deterministic rules: each reason path, order, actions and safety invariants (SPEC §5, design principles 1–2)."""
from __future__ import annotations

import random
import re
from datetime import datetime, timedelta

import pytest

from bimsafe.models import STATUS_HAZARD, STATUS_SAFE, STATUS_VERIFY
from bimsafe.normalize import clean_text, phrase_pattern
from bimsafe.rules import check_record

AS_OF = datetime(2026, 11, 21, 18, 0)


def check(rec, registry, checklist, **kw):
    return check_record(rec, registry, checklist, **kw)


@pytest.mark.parametrize("kw, reason, action, checklist_id, priority", [
    (dict(location_id=""), "MISSING_LOCATION", "confirm_location", "", "P4"),
    (dict(location_id="  "), "MISSING_LOCATION", "confirm_location", "", "P4"),
    (dict(location_id="O9"), "UNMATCHED_LOCATION", "confirm_location", "", "P4"),
    (dict(location_id="R1", issue_type="floor_opening"), "TYPE_MISMATCH", "correct_record", "", "P4"),
    (dict(timestamp=None, timestamp_raw="yesterday"), "INVALID_TIMESTAMP", "correct_record", "FO-01", "P4"),
    (dict(timestamp=AS_OF + timedelta(minutes=6)), "FUTURE_TIMESTAMP", "correct_record", "FO-01", "P4"),
    (dict(timestamp=AS_OF - timedelta(hours=24, minutes=1)), "STALE_RECORD", "re_inspect", "FO-01", "P3"),
    (dict(observed_condition="unknown"), "UNKNOWN_CONDITION", "verify_on_site", "FO-01", "P3"),
    (dict(observed_condition="partly covered"), "PARTIAL_CONDITION", "verify_on_site", "FO-01", "P3"),
    (dict(observed_condition="covered but cover removed"), "CONFLICTING_CONDITION", "verify_on_site", "FO-01", "P3"),
    (dict(observed_condition="should be covered"), "UNCERTAIN_CONDITION", "verify_on_site", "FO-01", "P3"),
    (dict(observed_condition="not open"), "UNCERTAIN_CONDITION", "verify_on_site", "FO-01", "P3"),
])
def test_verification_paths(registry, checklist, make_record, kw, reason, action, checklist_id, priority):
    kw.setdefault("observed_condition", "covered")
    f = check(make_record(**kw), registry, checklist, as_of=AS_OF, max_age_hours=24)
    assert (f.status, f.reason_code, f.action_code, f.checklist_id, f.priority) == \
        (STATUS_VERIFY, reason, action, checklist_id, priority)
    assert f.finding and "{" not in f.finding


def test_ok_paths(registry, checklist, make_record):
    safe = check(make_record(observed_condition="covered"), registry, checklist)
    hazard = check(make_record(location_id="R2", observed_condition="blocked"), registry, checklist)
    assert (safe.status, safe.reason_code, safe.action_code, safe.priority) == (STATUS_SAFE, "OK", "none", "-")
    assert (hazard.status, hazard.action_code, hazard.priority) == (STATUS_HAZARD, "clear_route", "P2")
    uncovered = check(make_record(observed_condition="uncovered"), registry, checklist)
    assert uncovered.action_code == "install_protection"
    assert safe.checklist_ref == checklist.short_ref("FO-01") and safe.suggested_action == checklist.action_text("none")


def test_check_order_missing_location_beats_bad_timestamp(registry, checklist, make_record):
    f = check(make_record(location_id="", timestamp=None, timestamp_raw="??"), registry, checklist)
    assert f.reason_code == "MISSING_LOCATION"
    f = check(make_record(location_id="R1", issue_type="floor_opening", timestamp=None), registry, checklist)
    assert f.reason_code == "TYPE_MISMATCH"


def test_location_fields_and_canonical_id(registry, checklist, make_record, mini_ctx):
    f = check(make_record(location_id=" r2 ", observed_condition="blocked"), registry, checklist, ctx=mini_ctx)
    assert (f.location_id, f.location_matched, f.element_id, f.floor) == ("R2", True, registry["R2"].element_id, "6/F")
    assert f.bim_context == "Test context for R2"
    unmatched = check(make_record(location_id=" o9 "), registry, checklist)
    assert (unmatched.location_id, unmatched.location_matched, unmatched.element_id) == ("o9", False, "")
    assert unmatched.finding == "Location 'o9' is not in the 6/F BIM location registry."


def test_type_mismatch_keeps_registry_location_and_type(registry, checklist, make_record):
    f = check(make_record(location_id="R1", issue_type="floor_opening", observed_condition="uncovered"), registry, checklist)
    assert (f.issue_type, f.location_name, f.checklist_id) == ("access_route", registry["R1"].name, "")
    assert "(floor_opening)" in f.finding and "(access_route)" in f.finding


def test_blank_issue_type_is_taken_from_registry(registry, checklist, make_record):
    f = check(make_record(location_id="O2", issue_type="", observed_condition="uncovered"), registry, checklist)
    assert (f.issue_type, f.status) == ("floor_opening", STATUS_HAZARD)


def test_time_boundaries(registry, checklist, make_record):
    at = lambda ts: check(make_record(timestamp=ts, observed_condition="covered"), registry, checklist,  # noqa: E731
                          as_of=AS_OF, max_age_hours=24).reason_code
    assert at(AS_OF + timedelta(minutes=5)) == "OK"        # within the 5-minute tolerance
    assert at(AS_OF + timedelta(minutes=5, seconds=1)) == "FUTURE_TIMESTAMP"
    assert at(AS_OF - timedelta(hours=24)) == "OK"         # exactly the max age is still current
    assert at(AS_OF - timedelta(hours=24, seconds=1)) == "STALE_RECORD"


def test_no_age_check_without_max_age(registry, checklist, make_record):
    f = check(make_record(timestamp=datetime(2000, 1, 1), observed_condition="covered"), registry, checklist)
    assert f.status == STATUS_SAFE


def test_future_check_uses_current_time_without_as_of(registry, checklist, make_record):
    """Rule v1.1 §12.5: a typo year cannot pass when no as-of time is set."""
    for ts in (datetime(2062, 11, 19, 9, 0), datetime.now() + timedelta(hours=1)):
        f = check(make_record(timestamp=ts, observed_condition="covered"), registry, checklist)
        assert (f.status, f.reason_code) == (STATUS_VERIFY, "FUTURE_TIMESTAMP")


def test_finding_templates_are_filled(registry, checklist, make_record):
    f = check(make_record(timestamp=AS_OF - timedelta(hours=50)), registry, checklist, as_of=AS_OF, max_age_hours=24)
    assert f.finding == ("The record (2026-11-19 16:00) is older than 24 h at the report time (2026-11-21 18:00) "
                         "and may no longer show the current condition.")
    p = check(make_record(observed_condition="partly covered"), registry, checklist)
    assert "('partly covered')" in p.finding


def test_fall_height_appears_in_context_summary(registry, checklist, make_record, mini_ctx):
    mini_ctx["locations"]["O1"]["summary"] = "800 x 600 mm slab opening"
    f = check(make_record(observed_condition="uncovered"), registry, checklist, ctx=mini_ctx)
    assert "fall height approx. 3.0 m" in f.bim_context


# ----------------------------------------------------------------------------- safety invariants
FAILURE_CASES = {
    "missing location": dict(location_id=""),
    "unmatched location": dict(location_id="O9"),
    "type mismatch": dict(location_id="R1", issue_type="floor_opening"),
    "invalid timestamp": dict(timestamp=None, timestamp_raw="yesterday"),
    "future timestamp": dict(timestamp=AS_OF + timedelta(days=1)),
    "stale record": dict(timestamp=AS_OF - timedelta(days=3)),
    "empty condition": dict(observed_condition="", note=""),
    "unknown condition": dict(observed_condition="unknown"),
    "partial condition": dict(observed_condition="partly covered"),
    "conflicting condition": dict(observed_condition="covered, cover removed"),
    "uncertain condition": dict(observed_condition="covered? to be confirmed"),
    "negated hazard only": dict(observed_condition="no pallets, not open"),
}


@pytest.mark.parametrize("case", sorted(FAILURE_CASES))
@pytest.mark.parametrize("safe_text", ["covered", "clear", "guarded"])
def test_no_failure_path_can_yield_safe(registry, checklist, make_record, case, safe_text):
    kw = dict(observed_condition=safe_text, note=safe_text)
    kw.update(FAILURE_CASES[case])
    f = check(make_record(**kw), registry, checklist, as_of=AS_OF, max_age_hours=24,
              llm_interpreter=lambda t, x: ("covered" if t == "floor_opening" else "clear", x))
    assert f.status != STATUS_SAFE, f"{case} with '{safe_text}' gave Safe"


def test_llm_proposing_safe_or_unquoted_evidence_never_gives_safe(registry, checklist, make_record):
    rec = make_record(location_id="R3", observed_condition="workers walking through without trouble")
    f = check(rec, registry, checklist, llm_interpreter=lambda t, x: ("clear", "workers walking through"))
    assert f.status == STATUS_VERIFY and f.normalization_method != "llm"
    f = check(rec, registry, checklist, llm_interpreter=lambda t, x: ("blocked", "a quote that is not there"))
    assert f.status == STATUS_VERIFY
    f = check(rec, registry, checklist, llm_interpreter=lambda t, x: ("blocked", "walking through"))
    assert (f.status, f.normalization_method) == (STATUS_HAZARD, "llm")  # escalation is allowed


FILLER = ["corridor", "opening", "materials", "near", "door", "plywood", "trolley", "the", "and", "but", "work",
          "area", "site", "inspected", "riser", "cable", "safe", "ok", "fine", "cleared", "clearance", "covering",
          "coverage", "uncleared", "安全", "洞口", "通道", "工人", "已检查", "opening's", "HOLE", "marked"]
PUNCT = [",", ";", ".", "!", "?", ":", "，", "。", "-", "(", ")"]


def _safe_phrase_present(text: str, issue_type: str, checklist) -> bool:
    phrases = checklist.phrases(issue_type)
    t = clean_text(text)
    return any(phrase_pattern(p).search(t) for c in checklist.safe_conditions(issue_type) for p in phrases.get(c, []))


def _has_negator(text: str, checklist) -> bool:
    words = re.findall(r"[a-z]+(?:'[a-z]+)?", clean_text(text))
    negs = set(checklist.negators)
    return any(w in negs or w.endswith("n't") for w in words)


def _random_text(rng: random.Random, pool: list[str]) -> str:
    parts = [rng.choice(pool) for _ in range(rng.randint(0, 7))]
    parts = [p.upper() if rng.random() < 0.15 else p for p in parts]
    return rng.choice([" ", "  ", ""]).join(parts) if rng.random() < 0.2 else " ".join(parts)


def test_property_no_safe_phrase_means_never_safe(registry, checklist, make_record):
    """Random phrase / negator / doubt / punctuation soup (rule v1.1):
    (1) without a safe phrase the status is never Safe — negated hazard words included;
    (2) every Safe result contains a safe phrase and no doubt marker.
    The interpreter always proposes the safe condition, which must never be applied.
    """
    from bimsafe.normalize import find_doubts

    rng = random.Random(5220)
    safe_ever, checked = 0, 0
    for issue_type, loc in (("floor_opening", "O1"), ("access_route", "R1")):
        phrases = checklist.phrases(issue_type)
        hazard = [p for c in checklist.hazard_conditions(issue_type) for p in phrases[c]]
        safe = [p for c in checklist.safe_conditions(issue_type) for p in phrases[c]]
        no_safe_pool = hazard + checklist.partial_phrases + checklist.negators + checklist.negators_zh + FILLER + PUNCT
        full_pool = no_safe_pool + safe * 3 + checklist.doubt_phrases
        interp = (lambda t, x: (checklist.safe_conditions(t)[0], x[:10]))
        for _ in range(2000):
            cond, note = _random_text(rng, no_safe_pool), _random_text(rng, no_safe_pool)
            f = check(make_record(location_id=loc, observed_condition=cond, note=note), registry, checklist,
                      llm_interpreter=interp)
            if not _safe_phrase_present(cond + " | " + note, issue_type, checklist):
                checked += 1
                assert f.status != STATUS_SAFE, f"Safe without a safe phrase: {cond!r} / {note!r}"
        for _ in range(2000):
            cond = _random_text(rng, full_pool)
            f = check(make_record(location_id=loc, observed_condition=cond), registry, checklist,
                      llm_interpreter=interp)
            if f.status == STATUS_SAFE:
                safe_ever += 1
                text = clean_text(cond)
                assert _safe_phrase_present(cond, issue_type, checklist) and not find_doubts(text, checklist), cond
    assert checked > 3000 and safe_ever > 0  # the generator exercises both branches

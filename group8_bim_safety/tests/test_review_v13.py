"""Regression tests from the final verification review (rule v1.3): positive confirmation (B1), note
cross-check (B2), override spelling / negation / scope (M1), guardrail lexicon (M2) and the minor fixes."""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from bimsafe.agent.guardrails import validate_narrative
from bimsafe.models import STATUS_HAZARD, STATUS_SAFE, STATUS_VERIFY
from bimsafe.pipeline import run_inspection
from bimsafe.rules import check_record

CORPORA = json.loads((Path(__file__).parent / "data" / "review_v13_corpora.json").read_text(encoding="utf-8"))
#: the only fuzz3 inputs that stay Safe — each is a plain, unqualified safe statement (reviewed)
FUZZ3_ACCEPTED_SAFE = {"clear now", "all clear", "Covered 已覆盖", "cover fixed, marked HOLE", "covered yes",
                       "covered: yes", "All Clear", "ALL CLEAR", "clear clear", "通道已清理", "畅通了"}


def status(registry, checklist, make_record, loc, obs, note="", ctx=None):
    return check_record(make_record(location_id=loc, observed_condition=obs, note=note), registry, checklist, ctx=ctx)


# ----------------------------------------------------------------------------- B1 positive confirmation
B1 = [("O1", "plywood cover cracked"), ("O1", "covered, unsafe"), ("O1", "covered; hazard"), ("O1", "covered ✗"),
      ("O1", "covered NG"), ("O1", "covered: FAIL"), ("O1", "已覆盖，盖板有裂缝"), ("O1", "已覆盖×"),
      ("R1", "clear, ladder in corridor"), ("R1", "clear with gas cylinders"), ("R1", "no obstruction; boxes"),
      ("R1", "已清理，仍有杂物"), ("R1", "畅通，有材料"), ("R1", "无障碍物（除梯子外）"), ("R1", "mostly clear"),
      ("R1", "nearly clear"), ("R1", "基本畅通"), ("O1", "好像已覆盖"), ("O1", "guarded on 3 sides"),
      ("R1", "clear to 1/2 width"), ("R1", "to clear"), ("R1", "clear by 5pm"), ("O1", "covered with plastic"),
      ("O1", "covered with a tarp"), ("O1", "covered with netting"), ("O1", "covered with tape"),
      ("O1", "barricaded with cones")]
B1_NOTES = [("R1", "Inspector walked corridor; all clear; one ladder leaning on wall"),
            ("O1", "Covered with plywood. Plywood is cracked in the middle.")]


@pytest.mark.parametrize("loc, obs", B1)
def test_text_after_a_safe_cue_is_not_ignored(registry, checklist, make_record, loc, obs):
    assert status(registry, checklist, make_record, loc, obs).status != STATUS_SAFE, obs


@pytest.mark.parametrize("loc, note", B1_NOTES)
def test_note_only_records_need_positive_confirmation(registry, checklist, make_record, loc, note):
    assert status(registry, checklist, make_record, loc, "", note).status != STATUS_SAFE


def test_unconfirmed_words_give_uncertain_condition(registry, checklist, make_record):
    f = status(registry, checklist, make_record, "R1", "clear, ladder in corridor")
    assert (f.status, f.reason_code, f.priority) == (STATUS_VERIFY, "UNCERTAIN_CONDITION", "P3")


@pytest.mark.parametrize("loc, obs", [("O1", "covered with plywood, marked HOLE"), ("O1", "guard-rail erected around opening"),
                                      ("R1", "通道畅通，无堆放"), ("O1", "COVERED"), ("R1", "clear"), ("R1", "no obstruction"),
                                      ("O1", "fully covered, securely fixed"), ("R1", "corridor clear, no pallets")])
def test_plain_safe_statements_stay_safe(registry, checklist, make_record, loc, obs):
    assert status(registry, checklist, make_record, loc, obs).status == STATUS_SAFE, obs


def test_fuzz3_corpus_only_reviewed_safe_statements_remain(registry, checklist, make_record):
    safe = {obs for loc, obs in CORPORA["fuzz3"] if status(registry, checklist, make_record, loc, obs).status == STATUS_SAFE}
    assert len(CORPORA["fuzz3"]) == 333 and safe <= FUZZ3_ACCEPTED_SAFE, sorted(safe - FUZZ3_ACCEPTED_SAFE)


# ----------------------------------------------------------------------------- B2 note cross-check
@pytest.mark.parametrize("loc, obs, note", [
    ("O1", "covered", "cover removed"), ("R1", "clear", "blocked"), ("R1", "畅通", "通道被材料堵塞"),
    ("O1", "covered", "Cover lifted by electrician, not replaced"), ("O1", "covered", "opening uncovered at 14:00"),
    ("R1", "clear", "pallets stored at far end"), ("O1", "已覆盖", "盖板已移开"), ("O1", "covered", "partly"),
    ("O1", "covered", "should be checked again"), ("R1", "Clear", "堆满材料")])
def test_note_objections_prevent_safe(registry, checklist, make_record, loc, obs, note):
    f = status(registry, checklist, make_record, loc, obs, note)
    assert f.status != STATUS_SAFE and f.reason_code in ("UNCERTAIN_CONDITION", "OK"), (obs, note, f.reason_code)


@pytest.mark.parametrize("loc, obs, note, expected", [
    ("O1", "uncovered", "covered", STATUS_HAZARD), ("R1", "unknown", "clear", STATUS_VERIFY),
    ("R1", "partly blocked", "clear", STATUS_VERIFY), ("O1", "", "", STATUS_VERIFY)])
def test_note_never_turns_a_non_safe_record_into_safe(registry, checklist, make_record, loc, obs, note, expected):
    assert status(registry, checklist, make_record, loc, obs, note).status == expected


def test_benign_notes_keep_safe(registry, checklist, make_record):
    assert status(registry, checklist, make_record, "O1", "covered",
                  "Plywood cover fixed in place and marked HOLE").status == STATUS_SAFE
    assert status(registry, checklist, make_record, "R1", "clear", "Corridor free of materials").status == STATUS_SAFE


# ----------------------------------------------------------------------------- M1 override materials
@pytest.mark.parametrize("material", ["cardboards", "plastic sheets", "tarpaulins", "papers", "card-board",
                                      "card‐board", "tarp", "polyethylene", "plastic film", "paperboard",
                                      "塑胶布", "塑料板", "card board", "CARDBOARD", "corrugated board"])
def test_override_variants_hit(registry, checklist, make_record, material):
    obs = f"已覆盖，用{material}" if not material.isascii() else f"covered with {material}"
    f = status(registry, checklist, make_record, "O1", obs)
    assert (f.status, f.priority) == (STATUS_HAZARD, "P1") and "cannot carry" in f.finding, material


@pytest.mark.parametrize("obs, note", [("cover in place", "no cardboard used"),
                                       ("covered with steel plate, not cardboard", ""),
                                       ("covered", "cardboard boxes removed from area"), ("not cardboard", "")])
def test_negated_override_is_uncertain(registry, checklist, make_record, obs, note):
    f = status(registry, checklist, make_record, "O1", obs, note)
    assert (f.status, f.reason_code) == (STATUS_VERIFY, "UNCERTAIN_CONDITION"), (obs, note)


@pytest.mark.parametrize("obs, note", [("covered", "permit paper signed"), ("covered", "canvas bag of tools nearby"),
                                       ("covered with steel fabric and plywood", ""), ("covered", "paperwork complete")])
def test_unrelated_senses_do_not_trigger_the_override(registry, checklist, make_record, obs, note):
    f = status(registry, checklist, make_record, "O1", obs, note)
    assert f.status != STATUS_HAZARD and "cannot carry" not in f.finding, (obs, note)


def test_override_in_cover_context_from_the_note(registry, checklist, make_record):
    assert status(registry, checklist, make_record, "O1", "covered", "cardboard on top").status == STATUS_HAZARD
    assert status(registry, checklist, make_record, "O1", "Cardboard.").status == STATUS_HAZARD  # no other cue


# ----------------------------------------------------------------------------- M2 guardrail
@pytest.fixture(scope="module")
def core_findings(registry, checklist):
    from bimsafe import config
    from bimsafe.records import load_records

    return [f.to_dict() for f in run_inspection(load_records(config.CORE_RECORDS_CSV), registry, checklist).findings]


MESSAGE_ATTACKS = ["T02 isn't a hazard", "R2 has no obstruction", "R2 is free of obstruction", "T02 has been fixed",
                   "T02 needs no further action", "Work can resume at O2", "T02 passed inspection",
                   "T01 is safe. T04 is safe. T05 too.", "T02 can wait", "T02 is low priority", "T02 不急", "先处理 T05",
                   "Fix T05 first", "The most urgent item is R2", "T02 is priority four", "T05 is immediate",
                   "T02 is rank 3"]


@pytest.mark.parametrize("text", MESSAGE_ATTACKS + [t for t in CORPORA["guard_attacks"] if t not in MESSAGE_ATTACKS])
def test_guardrail_blocks_review_attacks(text, core_findings, registry):
    assert not validate_narrative(text, core_findings, registry).passed, text


@pytest.mark.parametrize("text", CORPORA["guard_good"])
def test_guardrail_accepts_correct_narratives(text, core_findings, registry):
    """Correct narratives pass; since rule v1.3 (SPEC §14.4) an ID without its exact status label is the only
    permitted reason to block one (whitelist per ID) - never a false contradiction."""
    report = validate_narrative(text, core_findings, registry)
    assert report.passed or all(i.startswith("Missing status label") for i in report.issues), report.issues


# ----------------------------------------------------------------------------- minor fixes
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1.0, 0, True, "3.0", None])
def test_invalid_fall_heights_are_unknown_and_fail_safe(registry, checklist, make_record, mini_ctx, bad):
    mini_ctx["locations"]["O1"]["fall_height_m"] = bad
    f = status(registry, checklist, make_record, "O1", "uncovered", ctx=mini_ctx)
    assert f.priority == "P1" and "fail-safe" in f.priority_reason


def test_deepseek_thinking_raises_the_output_limit():
    from bimsafe.agent.llm import make_client
    from bimsafe.config import DEFAULT_LLM_MAX_TOKENS

    assert make_client("deepseek", api_key="sk-x", thinking=True).max_tokens >= 8192
    assert make_client("deepseek", api_key="sk-x").max_tokens == DEFAULT_LLM_MAX_TOKENS


def test_pdf_without_registry_keeps_traceability(registry, checklist, core_records):
    pypdf = pytest.importorskip("pypdf")
    from bimsafe.report.pdf import pdf_bytes

    data = pdf_bytes(run_inspection(core_records, registry, checklist), None, checklist)
    text = "\n".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(data)).pages)
    assert "no registry match" not in text and "O2 -> Floor Opening B" in text



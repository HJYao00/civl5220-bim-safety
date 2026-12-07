"""Evaluation: scoring, metrics, batching and outputs (SPEC §7, §11)."""
from __future__ import annotations

import json

from bimsafe import config
from bimsafe.evaluation import code_version, compute_metrics, evaluate, score_case, write_outputs
from bimsafe.evaluation_report import render_report

ROW = dict(case_id="X1", set="core", expected_location_id="O1", expected_status="Hazard", expected_checklist_id="FO-01",
           expected_action_code="install_protection", expected_reason_code="OK", expected_priority="P1", description="")


def test_wrong_priority_fails_full_pass():
    got = dict(location_id="O1", location_matched=True, status="Hazard", checklist_id="FO-01",
               action_code="install_protection", reason_code="OK", priority="P2")
    c = score_case(ROW, got, "floor_opening", "pipeline")
    assert c.status_ok and c.action_ok and not c.priority_ok and not c.full_pass


def test_score_case_flags_false_safe_and_false_alarm():
    got_safe = dict(location_id="O1", location_matched=True, status="Safe", checklist_id="FO-01", action_code="none",
                    reason_code="OK", priority="-")
    c = score_case(ROW, got_safe, "floor_opening", "pipeline")
    assert c.false_safe and not c.status_ok and c.location_ok and not c.full_pass
    alarm = score_case({**ROW, "expected_status": "Safe", "expected_action_code": "none"},
                       {**got_safe, "status": "Hazard", "action_code": "install_protection"}, "floor_opening", "pipeline")
    assert alarm.false_alarm and not alarm.false_safe
    unmatched = score_case({**ROW, "expected_location_id": ""}, {**got_safe, "location_matched": False, "location_id": "o9"},
                           "floor_opening", "pipeline")
    assert unmatched.location_ok and unmatched.got_location_id == ""
    assert score_case(ROW, None, "floor_opening", "pipeline").error == "no finding returned"


def test_metrics():
    rows = [score_case(ROW, dict(location_id="O1", location_matched=True, status=s, checklist_id="FO-01",
                                 action_code="install_protection", reason_code="OK", priority="P1"),
                       "floor_opening", "pipeline")
            for s in ("Hazard", "Safe", "Verification Required")]
    m = compute_metrics(rows)
    assert m["n"] == 3 and m["false_safe"] == 1 and m["status_ok_rate"] == round(1 / 3, 4)
    assert m["hazard_recall"] == round(1 / 3, 4) and m["verification_recall"] is None


def test_pipeline_evaluation_reproduces_answer_key(registry, checklist):
    res = evaluate(config.SAMPLE_SETS, config.ANSWER_KEY_CSV, registry, checklist)
    o = res.metrics["overall"]
    assert (o["n"], o["all_fields_count"], o["false_safe"], o["false_alarm"]) == (63, 63, 0, 0)
    assert o["priority_ok_rate"] == 1.0
    assert {k: v["n"] for k, v in res.metrics["by_set"].items()} == {"adversarial": 27, "core": 6, "extended": 30}
    assert set(res.metrics["by_issue_type"]) == {"access_route", "floor_opening"}
    assert [(b["set"], b["as_of"], b["max_age_hours"], b["cases"]) for b in res.metadata["batches"]] == [
        ("core", "", None, 6), ("extended", "2026-11-21T18:00:00", 24.0, 30),
        ("adversarial", "2026-11-21T18:00:00", 24.0, 27)]


def test_agent_mode_offline(registry, checklist, mini_ctx):
    res = evaluate(config.SAMPLE_SETS, config.ANSWER_KEY_CSV, registry, checklist, mini_ctx, mode="agent",
                   sets=["core"])
    o = res.metrics["overall"]
    assert o["all_fields_count"] == 6 and o["tools_ok_rate"] == o["ids_preserved_rate"] == o["guardrail_pass_rate"] == 1.0
    assert res.metadata["provider"] == "offline" and res.metadata["model"] == "offline-planner-1"


def test_ids_preserved_compares_the_final_answer_with_the_tool_output(registry, checklist, core_records):
    from bimsafe.agent import AgentSettings, ToolBox, make_client, run_agent
    from bimsafe.evaluation import ids_preserved
    from bimsafe.pipeline import run_inspection

    truth = run_inspection(core_records, registry, checklist).finding("T02").to_dict()
    res = run_agent("Check T02", ToolBox(core_records, registry, checklist), make_client("offline"))
    args = (res.grounded_ids, res.grounded_global_ids, registry)
    assert ids_preserved(res.answer_markdown, truth, *args)
    assert not ids_preserved(res.answer_markdown.replace("| T02 | O2 |", "| T02 | O3 |"), truth, *args)
    assert not ids_preserved(res.answer_markdown.replace("| Hazard |", "| Safe |"), truth, *args)
    assert not ids_preserved("T09 is a Hazard.\n\n" + res.answer_markdown, truth, *args)
    assert not ids_preserved("T02 is safe.\n\n" + res.answer_markdown, truth, *args)
    assert not ids_preserved(res.answer_markdown, None, *args)


def test_agent_errors_fail_the_guardrail_metric(registry, checklist):
    class Broken:
        provider, model = "openai", "x"

        def complete(self, *a):
            raise ConnectionError("offline")

    res = evaluate(config.SAMPLE_SETS, config.ANSWER_KEY_CSV, registry, checklist, mode="agent", sets=["core"],
                   client=Broken())
    o = res.metrics["overall"]
    assert o["guardrail_pass_rate"] == 0.0 and o["all_fields_count"] == 0 and all(c.error for c in res.cases)


def test_run_evaluation_without_key_exits_non_zero(monkeypatch, capsys, tmp_path):
    import importlib.util

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    spec = importlib.util.spec_from_file_location("run_evaluation", config.PROJECT_ROOT / "scripts" / "run_evaluation.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(["--mode", "agent", "--provider", "openai", "--set", "core", "--out", str(tmp_path)]) == 2
    assert "no API key" in capsys.readouterr().err and not any(tmp_path.iterdir())


def test_wrong_answer_key_is_detected(registry, checklist, tmp_path):
    text = config.ANSWER_KEY_CSV.read_text(encoding="utf-8").replace("T02,core,O2,Hazard", "T02,core,O2,Safe", 1)
    key = tmp_path / "key.csv"
    key.write_text(text, encoding="utf-8")
    res = evaluate(config.SAMPLE_SETS, key, registry, checklist, sets=["core"])
    assert res.metrics["overall"]["all_fields_count"] == 5 and res.metrics["overall"]["false_alarm"] == 1


def test_outputs_and_metadata(registry, checklist, tmp_path):
    res = evaluate(config.SAMPLE_SETS, config.ANSWER_KEY_CSV, registry, checklist, mode="both", sets=["core"])
    out = write_outputs(res, tmp_path / "run")
    assert sorted(p.name for p in out.iterdir()) == ["metrics.json", "report.md", "results.csv"]
    data = json.loads((out / "metrics.json").read_text(encoding="utf-8"))
    meta = data["metadata"]
    assert len(meta["code_sha256"]) == 64 and meta["code_sha256"] == code_version()
    assert len(meta["inputs"]["records_core"]["sha256"]) == 64 and meta["python"]
    report = (out / "report.md").read_text(encoding="utf-8")
    assert "False Safe (must be 0)" in report and "| T06 | core | pipeline |" in report
    assert "## Limitations" in render_report(res, for_docs=True)

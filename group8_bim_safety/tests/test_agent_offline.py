"""Offline agent: tools, planner intents and the full tool loop without any network (SPEC §6)."""
from __future__ import annotations

from datetime import datetime

import pytest

from bimsafe.agent import AgentSettings, ToolBox, make_client, run_agent
from bimsafe.agent.llm import LLMError
from bimsafe.agent.narrative import parse_table
from bimsafe.agent.planner import parse_request

EXT = dict(as_of=datetime(2026, 11, 21, 18, 0), max_age_hours=24.0)
REQUESTS = ["Check all records and summarise the hazards", "Check T02", "What is at location R2?",
            "Which corridors are blocked?", "Show the BIM context of O1", "检查所有记录", "T05 怎么处理",
            "Check E04 and E20", "Check A06 and A17", "Is O3 ok?", "anything?", "Check E99 and O9", "T03 怎么处理",
            "What should we fix first?", "按优先级列出需要处理的事项"]


@pytest.fixture()
def core_box(core_records, registry, checklist, mini_ctx):
    return ToolBox(core_records, registry, checklist, mini_ctx, AgentSettings(live_ifc=False))


def ask(box, request):
    return run_agent(request, box, make_client("offline"))


# ----------------------------------------------------------------------------- tools
def test_tool_specs(core_box):
    names = [s["name"] for s in core_box.specs]
    assert names == ["list_inspection_records", "lookup_location", "get_bim_context", "check_inspection_record",
                     "check_all_records", "get_action_list", "get_checklist_item", "query_ifc_element"]
    assert all(s["parameters"]["type"] == "object" for s in core_box.specs)


def test_tools_return_data_and_trace(core_box, registry):
    assert core_box.call("check_inspection_record", {"inspection_id": "t02"})["finding"]["status"] == "Hazard"
    assert core_box.call("lookup_location", {"location_id": " r1 "})["location"]["element_id"] == registry["R1"].element_id
    assert core_box.call("get_bim_context", {"location_id": "O1"})["summary"].startswith("800 x 600 mm")
    assert core_box.call("list_inspection_records", {"issue_type": "access_route"})["count"] == 3
    assert core_box.call("check_all_records", {"issue_type": "floor_opening"})["count"] == 3
    assert core_box.call("get_checklist_item", {"checklist_id": "fo-01"})["title"]
    q = core_box.call("query_ifc_element", {"global_id": registry["O2"].element_id})
    assert q["registry_location_id"] == "O2" and q["source"] == "bim_context.json (cached)"
    assert [t["name"] for t in core_box.trace][:2] == ["check_inspection_record", "lookup_location"]
    assert all({"step", "name", "args", "ok", "summary", "sha256", "ms"} <= set(t) for t in core_box.trace)


@pytest.mark.parametrize("name, args, message", [
    ("drop_tables", {}, "unknown tool"),
    ("check_inspection_record", {}, "missing required argument"),
    ("check_inspection_record", {"inspection_id": "T99"}, "not found"),
    ("lookup_location", {"location_id": "O9"}, "not in the 6/F BIM location registry"),
    ("get_checklist_item", {"checklist_id": "XX-99"}, "not found"),
    ("query_ifc_element", {"global_id": "0000000000000000000000"}, "not found"),
])
def test_tool_errors_are_returned_not_raised(core_box, name, args, message):
    result = core_box.call(name, args)
    assert message in result["error"] and core_box.trace[-1]["ok"] is False


def test_tool_exceptions_are_contained(core_box, monkeypatch):
    monkeypatch.setitem(core_box._tools, "check_all_records", lambda **kw: 1 / 0)
    assert "ZeroDivisionError" in core_box.call("check_all_records", {})["error"]


def test_bim_context_tool_without_context(core_records, registry, checklist):
    box = ToolBox(core_records, registry, checklist, None)
    assert "BIM context not available" in box.call("get_bim_context", {"location_id": "O1"})["error"]


# ----------------------------------------------------------------------------- planner
@pytest.mark.parametrize("request_text, field, value", [
    ("Check T02", "inspection_ids", ["T02"]),
    ("T05 怎么处理", "inspection_ids", ["T05"]),
    ("T05 怎么处理", "wants_action", True),
    ("What is at location R2?", "location_ids", ["R2"]),
    ("Which corridors are blocked?", "issue_type", "access_route"),
    ("Which corridors are blocked?", "status_filter", "Hazard"),
    ("Which corridors are blocked?", "check_all", True),
    ("检查所有记录", "check_all", True),
    ("how do I install a cover", "check_all", True),
    ("Check T02", "check_all", False),
])
def test_parse_request(request_text, field, value):
    assert getattr(parse_request(request_text), field) == value


# ----------------------------------------------------------------------------- loop
@pytest.mark.parametrize("request_text", REQUESTS)
@pytest.mark.parametrize("dataset", ["core", "extended", "adversarial"])
def test_offline_answers_are_grounded(request_text, dataset, core_records, extended_records, registry, checklist,
                                      mini_ctx):
    from bimsafe import config
    from bimsafe.records import load_records

    recs, kw = {"core": (core_records, {}), "extended": (extended_records, EXT),
                "adversarial": (load_records(config.ADVERSARIAL_RECORDS_CSV), EXT)}[dataset]
    res = ask(ToolBox(recs, registry, checklist, mini_ctx, AgentSettings(live_ifc=False, **kw)), request_text)
    assert res.ok and res.guardrail.passed and not res.guardrail.fallback_used, res.guardrail.issues
    assert "| Inspection | Location | GlobalId | Status | Priority | Checklist | Action | Current |" in res.answer_markdown \
        or "No findings were returned" in res.answer_markdown
    assert f"_Tool calls: {len(res.tool_trace)}" in res.answer_markdown
    table = parse_table(res.answer_markdown)
    for f in res.findings:  # the table is built only from tool results and preserves IDs
        row = table[f["inspection_id"]]
        assert (row["Location"], row["GlobalId"], row["Status"], row["Priority"]) == (
            f["location_id"] or "-", f["element_id"] or "-", f["status"], f["priority"])


def test_check_one_record_flow(core_box):
    res = ask(core_box, "Check T02")
    assert [f["inspection_id"] for f in res.findings] == ["T02"]
    assert [t["name"] for t in res.tool_trace] == ["check_inspection_record", "get_checklist_item"]
    assert "T02 is a Hazard (P1 Immediate) at O2" in res.narrative and "1aPabvCjuwvjd5BzrGiGeB" in res.narrative


def test_location_question_is_multi_step(core_box):
    res = ask(core_box, "What is at location R2?")
    assert res.steps == 4
    assert [t["name"] for t in res.tool_trace] == ["lookup_location", "get_bim_context", "list_inspection_records",
                                                   "check_inspection_record"]
    assert "Test context for R2" in res.narrative and "T05 is a Hazard" in res.narrative


def test_context_question_is_backed_by_a_check(core_box):
    """Every answer that names a location is backed by a check-tool call (guardrail rule (a))."""
    res = ask(core_box, "Show the BIM context of O1")
    assert any(t["name"] == "check_inspection_record" for t in res.tool_trace)
    assert [f["inspection_id"] for f in res.findings] == ["T01"]
    assert "800 x 600 mm slab opening (test) for O1" in res.narrative


def test_filtered_question(core_box):
    res = ask(core_box, "Which corridors are blocked?")
    assert res.tool_trace[0]["args"] == {"issue_type": "access_route"}
    assert "T05 is a Hazard" in res.narrative and "T02" not in res.narrative


def test_chinese_requests(core_box):
    res = ask(core_box, "T05 怎么处理")
    assert "Required action for T05 (Hazard): remove the obstruction" in res.narrative and "AR-01" in res.narrative
    assert "**Priority action list (by rank)**" in res.answer_markdown
    assert "Remove the materials or equipment from the corridor" in res.answer_markdown
    assert len(ask(core_box, "检查所有记录").findings) == 6


def test_action_list_tool_and_question(core_box):
    result = core_box.call("get_action_list", {})
    assert [(a["rank"], a["inspection_id"], a["priority"]) for a in result["actions"]] == [
        (1, "T02", "P1"), (2, "T05", "P2"), (3, "T03", "P3"), (4, "T06", "P3")]
    assert result["actions"][0]["response"].startswith("Stop access")
    res = ask(core_box, "What should we fix first?")
    assert [t["name"] for t in res.tool_trace] == ["get_action_list"] and res.guardrail.passed
    assert "Rank 1: T02 is a Hazard (P1 Immediate)" in res.narrative
    table = res.answer_markdown.split("**Priority action list (by rank)**")[1]
    assert table.index("| 1 | P1 Immediate | T02") < table.index("| 2 | P2 Urgent | T05")


def test_provider_error_returns_result(core_box):
    class Broken:
        provider, model = "openai", "gpt-test"

        def complete(self, *a):
            raise LLMError("OpenAI-compatible request failed (APIConnectionError): connection refused")

    res = run_agent("Check T02", core_box, Broken())
    assert not res.ok and "connection refused" in res.error and res.stop_reason == "error"
    assert res.answer_markdown.startswith("**Agent error:**") and res.findings == []

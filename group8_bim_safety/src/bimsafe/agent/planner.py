"""Deterministic offline planner: the same tool loop as an LLM, without a network.

It parses the request (inspection IDs, location IDs, GlobalIds, issue-type and status
words, "all", a few Chinese keywords), emits tool calls in the internal format, follows
up on the results (context, records and checks of a location; checklist items of non-Safe
findings) and finally writes a templated narrative from the tool results only. Every answer
that names a record or location is backed by a check-tool call (guardrail rule).
The planner is stateless: each step is derived from the conversation so far.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from ..models import STATUS_HAZARD, STATUS_SAFE, STATUS_VERIFY
from .llm import LLMResponse, Message, ToolCall
from .narrative import ACTION_LABEL, current_location_status, finding_sentence, overview, status_phrase

_INSPECTION_ID = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{1,2}\d{2,4})(?![A-Za-z0-9])")
_LOCATION_ID = re.compile(r"(?<![A-Za-z0-9/])([A-Za-z]\d)(?![A-Za-z0-9/])")
_GLOBAL_ID = re.compile(r"(?<![A-Za-z0-9_$])([0-9A-Za-z_$]{22})(?![A-Za-z0-9_$])")

_ROUTE_WORDS = ("corridor", "route", "access", "passage", "egress", "exit", "通道", "走廊", "走道")
_OPENING_WORDS = ("opening", "hole", "riser", "chute", "cover", "洞口", "开口", "孔洞", "预留洞")
_ACTION_LIST_WORDS = ("priority", "priorities", "action list", "urgent", "first", "rank", "order", "优先", "先处理",
                      "紧急", "排序")
_ALL_WORDS = ("all", "every", "each", "summar", "overview", "report", "list", "which", "any", "所有", "全部",
              "汇总", "总结", "哪些", "列出")
_STATUS_WORDS = {
    STATUS_HAZARD: ("blocked", "obstructed", "uncovered", "hazard", "unsafe", "danger", "堵塞", "危险", "隐患", "未覆盖"),
    STATUS_VERIFY: ("verify", "verification", "unknown", "unclear", "核实", "不确定", "未知"),
    STATUS_SAFE: ("is safe", "are safe", "which are clear", "安全"),
}
_ACTION_WORDS = ("how", "action", "what should", "fix", "handle", "do ", "处理", "怎么", "措施", "办")


@dataclass
class Intent:
    """What the request asks for (all fields derived by keyword / regex rules)."""

    inspection_ids: list[str] = field(default_factory=list)
    location_ids: list[str] = field(default_factory=list)
    global_ids: list[str] = field(default_factory=list)
    issue_type: str = ""
    status_filter: str = ""
    check_all: bool = False
    wants_action: bool = False
    wants_action_list: bool = False


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _has(text: str, words: tuple[str, ...]) -> bool:
    """Keyword test: Chinese words as substrings, English words at a word start ("all" not in "install")."""
    return any(w in text if re.search(r"[^\x00-\x7f]", w) else re.search(r"(?<![a-z])" + re.escape(w), text)
               for w in words)


def parse_request(request: str) -> Intent:
    """Rule-based intent extraction (English and a few Chinese keywords)."""
    text = request or ""
    low = text.lower()
    gids = _unique(_GLOBAL_ID.findall(text))
    scrubbed = _GLOBAL_ID.sub(" ", text)
    intent = Intent(
        inspection_ids=_unique([m.upper() for m in _INSPECTION_ID.findall(scrubbed)]),
        location_ids=_unique([m.upper() for m in _LOCATION_ID.findall(scrubbed)]),
        global_ids=[g for g in gids if re.search(r"[0-9_$]", g) or (g.lower() != g and g.upper() != g)],
    )
    if _has(low, _ROUTE_WORDS) and not _has(low, _OPENING_WORDS):
        intent.issue_type = "access_route"
    elif _has(low, _OPENING_WORDS) and not _has(low, _ROUTE_WORDS):
        intent.issue_type = "floor_opening"
    intent.status_filter = next((s for s, words in _STATUS_WORDS.items() if _has(low, words)), "")
    specific = intent.inspection_ids or intent.location_ids or intent.global_ids
    intent.check_all = not specific or _has(low, _ALL_WORDS) and not intent.inspection_ids
    intent.wants_action = _has(low, _ACTION_WORDS)
    intent.wants_action_list = _has(low, _ACTION_LIST_WORDS) and not intent.inspection_ids
    if intent.wants_action_list and not (intent.location_ids or intent.global_ids):
        intent.check_all = False
    return intent


def _done_calls(messages: list[Message]) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """(tool name, args, result) for every tool result in the conversation, in order."""
    calls = {c.id: c for m in messages if m.role == "assistant" for c in m.tool_calls}
    out = []
    for m in messages:
        if m.role == "tool" and m.tool_call_id in calls:
            try:
                result = json.loads(m.content)
            except ValueError:
                result = {"error": "unparseable tool result"}
            call = calls[m.tool_call_id]
            out.append((call.name, call.arguments, result if isinstance(result, dict) else {}))
    return out


def _key(name: str, args: dict[str, Any]) -> str:
    return name + json.dumps(args, sort_keys=True)


def desired_calls(intent: Intent, done: list[tuple[str, dict, dict]]) -> list[tuple[str, dict[str, Any]]]:
    """All calls the plan needs given the results so far (initial calls plus follow-ups)."""
    calls: list[tuple[str, dict[str, Any]]] = [("check_inspection_record", {"inspection_id": i})
                                               for i in intent.inspection_ids]
    calls += [("lookup_location", {"location_id": loc}) for loc in intent.location_ids]
    calls += [("query_ifc_element", {"global_id": g}) for g in intent.global_ids]
    if intent.check_all:
        calls.append(("check_all_records", {"issue_type": intent.issue_type} if intent.issue_type else {}))
    if intent.wants_action_list:
        calls.append(("get_action_list", {}))
    for name, args, result in done:
        if name == "lookup_location" and result.get("found"):
            loc = result["location"]["location_id"]
            calls += [("get_bim_context", {"location_id": loc}), ("list_inspection_records", {"location_id": loc})]
        elif name == "query_ifc_element" and result.get("registry_location_id"):
            calls.append(("list_inspection_records", {"location_id": result["registry_location_id"]}))
        elif name == "list_inspection_records" and args.get("location_id"):
            calls += [("check_inspection_record", {"inspection_id": r["inspection_id"]}) for r in result["records"]]
        elif name == "check_inspection_record" and "finding" in result and intent.inspection_ids:
            f = result["finding"]
            if f["status"] != STATUS_SAFE and f["checklist_id"]:
                calls.append(("get_checklist_item", {"checklist_id": f["checklist_id"]}))
    seen: set[str] = set()
    return [c for c in calls if not (_key(*c) in seen or seen.add(_key(*c)))]


class OfflinePlanner:
    """Scripted planner with the :class:`~bimsafe.agent.llm.ChatClient` interface (no API key)."""

    provider = "offline"
    model = "offline-planner-1"

    def complete(self, system: str, messages: list[Message], tools: list[dict[str, Any]]) -> LLMResponse:
        request = next((m.content for m in messages if m.role == "user"), "")
        intent = parse_request(request)
        done = _done_calls(messages)
        allowed = {t["name"] for t in tools} if tools else None
        done_keys = {_key(n, a) for n, a, _ in done}
        new = [(n, a) for n, a in desired_calls(intent, done)
               if _key(n, a) not in done_keys and (allowed is None or n in allowed)]
        step = sum(1 for m in messages if m.role == "assistant")
        if new:
            return LLMResponse(tool_calls=[ToolCall(id=f"offline_{step}_{i}", name=n, arguments=a)
                                           for i, (n, a) in enumerate(new)], stop_reason="tool_use")
        return LLMResponse(content=compose_narrative(intent, done), stop_reason="end_turn")


def _tag(loc: str, loc_status: dict[str, str]) -> str:
    """' (current status: Hazard)' for a location with a checked finding (whitelist per ID, SPEC §14.4)."""
    return f" (current status: {loc_status[loc]})" if loc in loc_status else ""


def _location_lines(name: str, args: dict, result: dict, loc_status: dict[str, str],
                    record_status: dict[str, str]) -> list[str]:
    if name == "lookup_location":
        if "error" in result:
            return ["The requested location ID is not in the 6/F BIM location registry; see the registry table for the "
                    "valid location IDs."]
        loc = result["location"]
        lid = loc["location_id"]
        return [f"{lid}{_tag(lid, loc_status)} is {loc['name']}, an {loc['element_type']} on {loc['floor']} with IFC "
                f"GlobalId {loc['element_id']} (registry source: {loc['source']})."]
    if name == "get_bim_context":
        lid = result.get("location_id", args.get("location_id", ""))
        if "error" in result:
            return [f"BIM context for {lid}{_tag(lid, loc_status)}: {result['error']}."]
        return [f"BIM context of {lid}{_tag(lid, loc_status)}: {result['summary']}."]
    if name == "list_inspection_records" and args.get("location_id"):
        recs = result.get("records", [])
        listed = ", ".join(
            f"{r['inspection_id']} ({record_status[r['inspection_id']] + ', ' if r['inspection_id'] in record_status else ''}"
            f"{r['timestamp']})" for r in recs) or "none"
        return [f"Records at {args['location_id']}: {listed}."]
    if name == "query_ifc_element":
        if "error" in result:
            return [f"GlobalId {args.get('global_id', '')} was not found in the registry, cache or model."]
        cached = result.get("cached") or {}
        live = result.get("live") or {}
        desc = live.get("ifc_class") or cached.get("ifc_class") or cached.get("kind", "")
        lid = result.get("registry_location_id") or ""
        extra = f", registry location {lid}{_tag(lid, loc_status)}" if lid else ""
        return [f"GlobalId {result['global_id']} is {desc or 'an element'} ({result['source']}{extra})."]
    return []


def compose_narrative(intent: Intent, done: list[tuple[str, dict, dict]]) -> str:
    """Templated answer from tool results only (no status is created here)."""
    lines: list[str] = []
    checked = [r["finding"] for n, _, r in done if n == "check_inspection_record" and "finding" in r]
    seen = checked + [f for n, _, r in done if n in ("check_all_records", "get_action_list") and "error" not in r
                      for f in r.get("findings", [])]
    loc_status = current_location_status(seen)
    record_status = {f["inspection_id"]: f["status"] for f in seen}
    for name, args, result in done:
        lines += _location_lines(name, args, result, loc_status, record_status)
    for name, args, result in done:
        if name == "check_inspection_record" and "error" in result:
            lines.append(f"Inspection {args.get('inspection_id', '')} was not found in the supplied records.")
    lines += [finding_sentence(f, current_location_status(checked)) for f in checked]
    if intent.wants_action:
        for f in checked:
            if f.get("status") != STATUS_SAFE:
                lines.append(f"Required action for {f['inspection_id']} ({f['status']}): "
                             f"{ACTION_LABEL.get(f['action_code'], '')} (the full checklist text is listed under "
                             f"Required actions).")
    for name, _, result in done:
        if name == "get_checklist_item" and "error" not in result:
            refs = "; ".join(s.get("ref", "") for s in result.get("sources", []))
            lines.append(f"Checklist item {result['checklist_id']} cites {refs}.")
        elif name == "get_action_list" and "error" not in result:
            acts = result.get("actions", [])
            lines.append(f"Priority action list{(' as of ' + result['as_of']) if result.get('as_of') else ''}: "
                         f"{len(acts)} open items, ranked by the deterministic priority rules.")
            lines += [f"- Rank {a['rank']}: {a['inspection_id']} is {status_phrase(a['status'])} ({a['priority']} "
                      f"{a['priority_label']}) at {a['location_id'] or 'no location'}; action: "
                      f"{ACTION_LABEL.get(a['action_code'], a['action_code'])}." for a in acts]
        elif name == "check_all_records" and "error" not in result:
            scope = {"access_route": "access-route", "floor_opening": "floor-opening"}.get(
                result.get("issue_type_filter", ""), "")
            lines += overview(result["findings"], result.get("location_status"), result.get("as_of", ""),
                              intent.status_filter, scope)
    if not lines:
        lines.append("The tools returned no information for this request.")
    lines.append("All statuses and priorities above come from the deterministic rule engine; a competent person "
                 "reviews every report and signs it off.")
    return _layout(lines)


def _layout(lines: list[str]) -> str:
    """Markdown: finding sentences and ranked items as bullet lists, other sentences as paragraphs."""
    out: list[str] = []
    for line in lines:
        bullet = line.startswith("- ") or bool(re.match(r"[A-Z]{1,2}\d{2,} is ", line))
        text = line if line.startswith("- ") or not bullet else f"- {line}"
        if out and not (bullet and out[-1].startswith("- ")):
            out.append("")
        out.append(text)
    return "\n".join(out)

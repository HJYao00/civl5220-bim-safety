"""Agent loop: provider-neutral tool calling over the deterministic pipeline (SPEC §6).

The final answer is (1) the narrative — from the LLM if it passes the guardrail, else
the deterministic template — (2) a findings table and (3) a list of required actions, both
built only from check-tool results, and (4) a tool-call count line. Provider errors are
returned as a result (type + redacted short message), never raised. A reply cut off by the
token limit is never used as the narrative.
"""
from __future__ import annotations

import json
import logging
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any

from ..config import DEFAULT_MAX_STEPS
from .guardrails import (CHECK_TOOLS, GUID_TOKEN, ID_TOKEN, GuardrailReport, looks_like_guid, tool_strings,
                         validate_narrative)
from .llm import ChatClient, LLMError, Message, redact
from .narrative import actions_block, fallback_narrative, findings_table
from .tools import ToolBox

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are the site-safety assistant for 6/F of the HKUST GGT building model (CIVL 5220 Group 8).
You help a human inspector review inspection records of floor openings and access routes.
Rules you must follow (an automatic guardrail checks every sentence; a violation replaces your answer):
1. Statuses (Safe, Hazard, Verification Required) come ONLY from the tools check_inspection_record,
   check_all_records and get_action_list, which run deterministic rules. Never decide, change or soften a status.
2. Always call a check tool before you state the status of any record or location.
3. EVERY sentence or list item that names an inspection ID (e.g. T02) or a location ID (e.g. O2, R2) must contain
   that ID's exact status label next to it - "Safe", "Hazard" or "Verification Required" (in Chinese: 安全, 隐患,
   需核实) - and, for non-Safe findings, its priority, e.g. "T02 is a Hazard (P1 Immediate) at O2." Never put a
   different status label in the same clause, and do not describe a status with other words (fine, under control,
   sealed, passable, needs checking ...). Give each ID its own clause when statuses differ.
4. Priorities (P1 Immediate, P2 Urgent, P3 Verify, P4 Record) and ranks come only from the tools. Quote them exactly;
   list items in rank order (rank 1 first) and never re-order or re-prioritise.
5. Quote suggested actions verbatim from the tool results (suggested_action / response); do not paraphrase them.
6. Cite inspection IDs, location IDs and IFC GlobalIds exactly as the tools return them; never invent IDs.
7. If a tool returns Verification Required, say "Verification Required" and that on-site verification is needed;
   do not guess the condition. Use "Safe" only for a finding whose tool status is Safe.
8. Counts must match the tool results ("2 Hazard, 2 Verification Required, 2 Safe").
9. Keep the answer under 200 words. A findings table and a priority action list are appended automatically, so do
   not draw tables.
10. A competent person reviews every report; you support the inspector and do not replace them."""

#: Stop reasons meaning the reply was cut off by the token limit (OpenAI / Anthropic).
TRUNCATED = frozenset({"length", "max_tokens"})


@dataclass
class AgentResult:
    """Outcome of :func:`run_agent`."""

    answer_markdown: str
    narrative: str
    findings: list[dict[str, Any]]
    tool_trace: list[dict[str, Any]]
    guardrail: GuardrailReport
    provider: str
    model: str
    steps: int
    error: str = ""
    llm_narrative: str = ""
    stop_reason: str = ""
    grounded_ids: list[str] = field(default_factory=list)
    grounded_global_ids: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.error

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["guardrail"] = self.guardrail.to_dict()
        return d


def collect_findings(results: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """Finding dicts from check-tool results, de-duplicated by inspection ID (first-seen order)."""
    out: dict[str, dict[str, Any]] = {}
    for name, result in results:
        if name == "check_inspection_record" and "finding" in result:
            out.setdefault(result["finding"]["inspection_id"], result["finding"])
        elif name in ("check_all_records", "get_action_list"):
            for f in result.get("findings", []):
                out.setdefault(f["inspection_id"], f)
    return list(out.values())


def grounded_tokens(results: list[tuple[str, dict[str, Any]]]) -> tuple[set[str], set[str]]:
    """ID-like tokens and GlobalIds that appear anywhere in the tool results (grounded mentions)."""
    text = " ".join(json.dumps(r, ensure_ascii=False) for _, r in results)
    guids = {g for g in GUID_TOKEN.findall(text) if looks_like_guid(g)}
    ids = {t.upper() for t in ID_TOKEN.findall(GUID_TOKEN.sub(" ", text))} - {"P1", "P2", "P3", "P4"}
    return ids, guids


def summarise_error(exc: BaseException) -> str:
    """Short, safe description of a provider error: type + redacted first line (never raw headers or keys)."""
    if isinstance(exc, LLMError):
        return redact(str(exc))[:300]
    first = redact(str(exc).strip().splitlines()[0] if str(exc).strip() else "")[:120]
    return f"{type(exc).__name__}: {first}" if first else f"{type(exc).__name__} (no details)"


def tool_count_line(trace: list[dict[str, Any]], provider: str, model: str, steps: int) -> str:
    counts = Counter(t["name"] for t in trace)
    detail = ", ".join(f"{n} x{c}" for n, c in sorted(counts.items()))
    return f"_Tool calls: {len(trace)}{f' ({detail})' if detail else ''} · steps: {steps} · provider: {provider} ({model})_"


def _compose(narrative: str, findings: list[dict[str, Any]], trace: list[dict[str, Any]], provider: str,
             model: str, steps: int, report: GuardrailReport, error: str = "",
             responses: dict[str, str] | None = None) -> str:
    parts = []
    if error:
        parts.append(f"**Agent error:** {error}")
    if narrative:
        parts.append(narrative)
    if report.fallback_used:
        parts.append("> Guardrail: the model's narrative was replaced by the deterministic summary "
                     f"({len(report.issues)} issue(s)).")
    parts.append("**Findings (from tool results)**\n\n" + findings_table(findings))
    actions = actions_block(findings, responses)
    if actions:
        parts.append("**Priority action list (by rank)**\n\n" + actions)
    parts.append(tool_count_line(trace, provider, model, steps))
    return "\n\n".join(parts)


def run_agent(request: str, toolbox: ToolBox, client: ChatClient, max_steps: int = DEFAULT_MAX_STEPS,
              system_prompt: str = SYSTEM_PROMPT) -> AgentResult:
    """Run the tool loop until the client answers without tool calls or ``max_steps`` is reached."""
    provider, model = getattr(client, "provider", "unknown"), getattr(client, "model", "")
    messages: list[Message] = [Message(role="user", content=request)]
    results: list[tuple[str, dict[str, Any]]] = []
    trace_start = len(toolbox.trace)
    final_text, error, stop, steps = "", "", "max_steps", 0
    for steps in range(1, max_steps + 1):
        try:
            response = client.complete(system_prompt, messages, toolbox.specs)
        except Exception as exc:  # LLMError (already redacted) or anything unexpected
            error, stop = summarise_error(exc), "error"
            log.warning("agent stopped: provider error (%s)", type(exc).__name__)
            break
        messages.append(Message(role="assistant", content=response.content, tool_calls=list(response.tool_calls),
                                reasoning=response.reasoning))
        if not response.tool_calls:
            truncated = (response.stop_reason or "").lower() in TRUNCATED
            final_text, stop = ("" if truncated else response.content.strip()), ("truncated" if truncated else "final")
            break
        for call in response.tool_calls:
            result = toolbox.call(call.name, call.arguments)
            results.append((call.name, result))
            messages.append(Message(role="tool", content=json.dumps(result, ensure_ascii=False, default=str),
                                    tool_call_id=call.id, name=call.name))
    trace = toolbox.trace[trace_start:]
    findings = collect_findings(results)
    extra_ids, extra_guids = grounded_tokens(results)
    check_called = any(t["name"] in CHECK_TOOLS for t in trace)
    if final_text:
        report = validate_narrative(final_text, findings, toolbox.registry, extra_ids, extra_guids, check_called,
                                    tool_texts=tool_strings([r for _, r in results]))
        narrative = final_text if report.passed else fallback_narrative(findings)
        report.fallback_used = not report.passed
    elif error:
        report = GuardrailReport(passed=False, notes=["no narrative: the provider call failed"])
        narrative = ""
    else:
        report = GuardrailReport(passed=True)
        narrative = fallback_narrative(findings)
        report.notes.append({"max_steps": f"no final answer within max_steps={max_steps}; deterministic summary used",
                             "truncated": "the reply was cut off by the token limit; deterministic summary used",
                             }.get(stop, "the model returned an empty answer; deterministic summary used"))
    responses = {k: v.get("response", "") for k, v in toolbox.checklist.priority_levels().items()}
    answer = _compose(narrative, findings, trace, provider, model, steps, report, error, responses)
    return AgentResult(answer_markdown=answer, narrative=narrative, findings=findings, tool_trace=trace,
                       guardrail=report, provider=provider, model=model, steps=steps, error=error,
                       llm_narrative=final_text, stop_reason=stop, grounded_ids=sorted(extra_ids),
                       grounded_global_ids=sorted(extra_guids))

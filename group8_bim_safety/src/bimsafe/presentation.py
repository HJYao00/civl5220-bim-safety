"""Presentation helpers shared by the web app and the PDF (pure functions, no UI imports)."""
from __future__ import annotations

from typing import Any

from . import bimctx
from .checklist import Checklist
from .models import STATUS_HAZARD, STATUS_NO_RECORD, STATUS_SAFE, STATUS_VERIFY, Location

STATUS_COLORS: dict[str, str] = {STATUS_SAFE: "#2E7D32", STATUS_HAZARD: "#C62828", STATUS_VERIFY: "#F9A825",
                                 STATUS_NO_RECORD: "#9E9E9E"}
STATUS_TEXT_COLORS: dict[str, str] = {STATUS_SAFE: "#FFFFFF", STATUS_HAZARD: "#FFFFFF", STATUS_VERIFY: "#212121",
                                      STATUS_NO_RECORD: "#FFFFFF"}
REASON_LABELS: dict[str, str] = {
    "OK": "Condition recorded", "MISSING_LOCATION": "Missing location ID", "UNMATCHED_LOCATION": "Location not in registry",
    "TYPE_MISMATCH": "Issue type contradicts registry", "INVALID_TIMESTAMP": "Unreadable timestamp",
    "FUTURE_TIMESTAMP": "Timestamp after report time", "STALE_RECORD": "Record too old",
    "UNKNOWN_CONDITION": "Condition unknown", "PARTIAL_CONDITION": "Partial / deficient protection",
    "CONFLICTING_CONDITION": "Conflicting description", "UNCERTAIN_CONDITION": "No unqualified safe statement",
}


def status_css(status: str) -> str:
    """CSS for a status cell (used by pandas Styler in the app)."""
    bg = STATUS_COLORS.get(status)
    return f"background-color: {bg}; color: {STATUS_TEXT_COLORS.get(status, '#FFFFFF')}; font-weight: 600" if bg else ""


def trace_chain(finding: dict[str, Any], registry: dict[str, Location], checklist: Checklist,
                ctx: dict | None = None, brief: bool = False) -> list[tuple[str, str]]:
    """Traceability chain of one finding: record -> registry -> GlobalId -> context -> rule -> checklist -> action.

    ``brief`` cites checklist sources by reference only (the PDF lists them in full separately).
    """
    f = finding
    obs = f.get("observed_condition") or "(empty)"
    note = f.get("note") or "(none)"
    chain = [("1 Inspection record", f"{f['inspection_id']} · {f.get('timestamp') or '(no timestamp)'} · "
                                     f"observed: {obs} · note: {note}")]
    loc = registry.get(f.get("location_id", "")) if f.get("location_matched") else None
    if loc is not None:
        chain.append(("2 Registry row", f"{loc.location_id} → {loc.name} · {loc.issue_type} · {loc.floor} · "
                                        f"source {loc.source}"))
        chain.append(("3 IFC element", f"{loc.element_type} · GlobalId {loc.element_id}"))
        summary = f.get("bim_context") or bimctx.context_summary(ctx, loc.location_id)
        chain.append(("4 BIM context", summary or "not available (bim_context.json not loaded)"))
    elif f.get("location_matched"):  # matched by the pipeline, but no registry passed: use the finding's own fields
        chain.append(("2 Registry row", f"{f.get('location_id')} → {f.get('location_name') or '-'} · "
                                        f"{f.get('issue_type') or '-'} · {f.get('floor') or '-'}"))
        chain.append(("3 IFC element", f"{f.get('element_type') or '-'} · GlobalId {f.get('element_id') or '-'}"))
        summary = f.get("bim_context") or bimctx.context_summary(ctx, f.get("location_id"))
        chain.append(("4 BIM context", summary or "not available (bim_context.json not loaded)"))
    else:
        raw = f.get("location_id") or "(empty)"
        chain.append(("2 Registry row", f"no registry match for location '{raw}'"))
        chain.append(("3 IFC element", "not linked — the record cannot be placed in the model"))
        chain.append(("4 BIM context", "not available for an unlinked record"))
    cond = f.get("normalized_condition") or "-"
    chain.append(("5 Rule decision", f"{f['status']} · {f['reason_code']} ({REASON_LABELS.get(f['reason_code'], '')}) · "
                                     f"condition '{cond}' via {f.get('normalization_method', 'none')} · {f.get('finding', '')}"))
    cid = f.get("checklist_id")
    if cid:
        item = checklist.item(cid)
        srcs = item.get("sources", [])
        sources = "; ".join(s.get("ref", "") for s in srcs) if brief else \
            "; ".join(f"{s.get('ref')} ({s.get('section', '')})" for s in srcs)
        chain.append(("6 Checklist item", f"{cid} {item.get('title', '')} · sources: {sources}"))
    else:
        chain.append(("6 Checklist item", "none — the issue type could not be resolved against the registry"))
    chain.append(("7 Action", f"{f['action_code']} · {f.get('suggested_action', '')}"))
    rank = f"rank {f['rank']}" if f.get("rank") else "not ranked (Safe or superseded)"
    chain.append(("8 Priority", f"{f.get('priority', '')} {f.get('priority_label', '')} · {rank} · "
                                f"{f.get('priority_reason', '')}"))
    current = "current record" if f.get("is_current", True) else f"superseded by {f.get('superseded_by') or '-'}"
    chain.append(("9 Record status", current))
    return chain


# ----------------------------------------------------------------------------- table builders (app views)
def priority_css(level: str, levels: dict[str, dict[str, str]]) -> str:
    """CSS for a priority chip cell, using the colours of checklist.json ``priority.levels``."""
    colour = (levels.get(level) or {}).get("colour")
    if not colour or level in ("", "-"):
        return "color: #616161"
    text = "#212121" if level == "P3" else "#FFFFFF"
    return f"background-color: {colour}; color: {text}; font-weight: 600"


def findings_rows(findings: list[dict[str, Any]], show_superseded: bool = True) -> list[dict[str, Any]]:
    """Readable rows for the results table, ranked first (rank 1..n), then the rest in file order."""
    rows = [f for f in findings if show_superseded or f.get("is_current", True)]
    rows = sorted(rows, key=lambda f: (not f.get("rank"), f.get("rank") or 0))
    return [{"Rank": str(f["rank"]) if f.get("rank") else "", "Inspection": f["inspection_id"], "Location": f.get("location_id") or "(missing)",
             "Element": f.get("location_name") or "", "IFC GlobalId": f.get("element_id") or "", "Status": f["status"],
             "Priority": f.get("priority") or "-", "Reason": REASON_LABELS.get(f["reason_code"], f["reason_code"]),
             "Finding": f.get("finding", ""), "Checklist": f.get("checklist_id") or "",
             "Action": f["action_code"].replace("_", " "),
             "Current": "yes" if f.get("is_current", True) else f"superseded by {f.get('superseded_by')}"}
            for f in rows]


def action_rows(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Readable rows of the priority action list (output of :func:`bimsafe.priority.action_list`)."""
    return [{"Rank": a["rank"], "Priority": a["priority"], "Level": a.get("priority_label", ""),
             "Inspection": a["inspection_id"], "Location": a.get("location_id") or "(missing)",
             "Element": a.get("location_name") or "", "IFC GlobalId": a.get("element_id") or "",
             "Why (BIM context)": a.get("priority_reason", ""), "Action": a["action_code"].replace("_", " "),
             "Response": a.get("response", "")} for a in actions]


def registry_table_rows(registry: dict[str, Location], ctx: dict | None) -> list[dict[str, str]]:
    return [{"Location": loc.location_id, "Name": loc.name, "IFC class": loc.element_type, "IFC GlobalId": loc.element_id,
             "Issue type": loc.issue_type.replace("_", " "), "BIM context": bimctx.context_summary(ctx, loc.location_id)}
            for loc in registry.values()]


def matrix_rows(matrix: list[dict[str, str]]) -> list[dict[str, str]]:
    return [{"Rule": r["rule"], "Recorded condition": r["condition"], "Examples": r["examples"], "Status": r["status"],
             "Priority": r["priority"], "Clause": r["clause"], "Action": r["action"].split(":")[0].replace("_", " ")}
            for r in matrix]


def trace_rows(trace: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tool-call trace without raw JSON: arguments as key=value."""
    return [{"Step": t["step"], "Tool": t["name"],
             "Arguments": ", ".join(f"{k}={v}" for k, v in sorted(t.get("args", {}).items())) or "-",
             "OK": "yes" if t.get("ok") else "error", "Result": t.get("summary", ""), "ms": t.get("ms", "")}
            for t in trace]


def priority_table_html(actions: list[dict[str, Any]], levels: dict[str, dict[str, str]]) -> str:
    """Wrapped HTML table of the priority action list with coloured priority chips (for screenshots / print)."""
    from html import escape

    head = ("<table class='bs-table'><thead><tr><th>#</th><th>Priority</th><th>Record</th><th>Location</th>"
            "<th>IFC GlobalId</th><th>Why (BIM context)</th><th>Action</th><th>Response</th></tr></thead><tbody>")
    rows = []
    for a in actions:
        level = a.get("priority", "")
        colour = (levels.get(level) or {}).get("colour", "#9E9E9E")
        fg = "#212121" if level == "P3" else "#FFFFFF"
        where = escape(a.get("location_id") or "(missing)") + (
            f"<br><span class='bs-muted'>{escape(a['location_name'])}</span>" if a.get("location_name") else "")
        rows.append(
            f"<tr><td>{a['rank']}</td><td><span class='bs-chip' style='background:{colour};color:{fg}'>"
            f"{escape(level)} {escape(a.get('priority_label', ''))}</span></td><td>{escape(a['inspection_id'])}</td>"
            f"<td>{where}</td><td class='bs-mono'>{escape(a.get('element_id') or '-')}</td>"
            f"<td>{escape(a.get('priority_reason', ''))}</td><td>{escape(a['action_code'].replace('_', ' '))}</td>"
            f"<td>{escape(a.get('response', ''))}</td></tr>")
    return head + "".join(rows) + "</tbody></table>"

"""Interface documentation (SPEC §13.5), generated from the code so that docs/INTERFACES.md never drifts.

Covers the user interface (tabs and flow) and the data interfaces: inspection CSV, registry CSV,
bim_context.json, agent tool JSON schemas (from :data:`bimsafe.agent.tools.TOOL_SPECS`), Finding
fields, LLM provider mapping, BCF mapping and the IDS specifications.
"""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from dataclasses import fields
from pathlib import Path

from .config import BIM_CONTEXT_JSON, IDS_FILE
from .models import Finding
from .records import COLUMN_ALIASES, REQUIRED_COLUMNS, TIMESTAMP_FORMATS
from .registry import REGISTRY_COLUMNS

APP_TABS: tuple[tuple[str, str], ...] = (
    ("Overview", "Workflow and data-flow figure, interface summary, BIM location registry with GlobalIds, 6/F plan."),
    ("Run inspection", "Choose a sample set or upload a CSV; status tiles, priority action list (P1 to P4), plan "
                       "coloured by status, results table, traceability chain per finding."),
    ("AI agent", "Provider (DeepSeek, OpenAI-compatible, Anthropic, offline), request, answer with findings table "
                 "and ranked action list, tool-call trace, guardrail result."),
    ("Regulations", "Regulatory traceability matrix: rule, condition, status, priority, clause, requirement, action, "
                    "source."),
    ("Reports", "Downloads: findings CSV, PDF report, BCF 2.1 issues, run JSON."),
    ("Evaluation", "Answer-key evaluation of the pipeline and the offline agent; false-Safe count first."),
)

FINDING_DOC: dict[str, str] = {
    "inspection_id": "record ID from the CSV", "location_id": "canonical registry ID if matched, else raw input",
    "timestamp": "ISO 8601 (Hong Kong local) or the raw text if unreadable", "issue_type": "floor_opening | access_route",
    "observed_condition": "as recorded", "note": "as recorded",
    "normalized_condition": "covered | guarded | uncovered | clear | blocked | unknown | ''",
    "normalization_method": "exact | synonym | keyword | llm | none", "status": "Safe | Hazard | Verification Required",
    "reason_code": "OK or one of 10 reason codes", "finding": "one sentence from the checklist templates",
    "checklist_id": "FO-01 | AR-01 | ''", "checklist_ref": "short regulatory citation",
    "action_code": "none | install_protection | clear_route | verify_on_site | confirm_location | correct_record | "
                   "re_inspect", "suggested_action": "action text from checklist.json",
    "priority": "P1 | P2 | P3 | P4 | -", "priority_label": "Immediate | Urgent | Verify | Record | None",
    "priority_reason": "sentence with the BIM numbers (fall height, size, rooms served, stair distance)",
    "rank": "1 = most urgent current finding; 0 = Safe or superseded", "floor": "6/F",
    "element_id": "IFC GlobalId", "element_type": "IfcOpeningElement | IfcSpace", "location_name": "registry name",
    "bim_context": "one-line BIM context summary", "is_current": "false when a later record supersedes it",
    "superseded_by": "inspection ID of the later record", "location_matched": "true if the registry matched",
}

BCF_MAPPING: tuple[tuple[str, str], ...] = (
    ("status + location_name + inspection_id", "Topic/Title \"<status>: <location_name> (<inspection_id>)\""),
    ("status", "Topic@TopicType (Hazard → Issue, Verification Required → Request for Verification); "
               "Topic@TopicStatus Open (Closed only for Safe)"),
    ("priority", "Topic/Priority (written verbatim: P1–P4)"),
    ("issue_type, checklist_id", "Topic/Labels"),
    ("finding, suggested_action, status, priority, reason_code, checklist_ref, inspection_id, timestamp, "
     "observed_condition, location, element_id, bim_context", "Topic/Description (one line each)"),
    ("suggested_action", "Comment/Comment \"Action required: …\""),
    ("element_id", "viewpoint.bcfv Components/Selection/Component@IfcGuid and Coloring (status colour)"),
    ("BIM context centroid (+ origin, z)", "viewpoint.bcfv PerspectiveCamera looking down at the element (world "
                                           "coordinates)"),
    ("plan_view crop", "snapshot.png"),
)

PROVIDERS: tuple[tuple[str, str], ...] = (
    ("Internal", "Message(role, content, tool_calls[ToolCall(id, name, arguments)], tool_call_id, reasoning); "
                 "tool specs {name, description, parameters (JSON schema)}"),
    ("DeepSeek", "OpenAI SDK, base_url https://api.deepseek.com, model deepseek-flash, extra_body thinking disabled "
                 "by default; with thinking on, reasoning_content is stored and re-sent"),
    ("OpenAI-compatible", "chat.completions, tools=[{type: function, function: {...}}], role=tool messages with "
                          "tool_call_id"),
    ("Anthropic", "messages API, tools=[{name, description, input_schema}], tool_use / tool_result blocks, "
                  "top-level system"),
    ("Offline planner", "same internal format, scripted tool calls, templated answer"),
)


def interface_summary() -> list[dict[str, str]]:
    """Short table for the app's Overview tab."""
    return [
        {"Interface": "Inspection records", "Format": "CSV (UTF-8 / GBK)", "Defined in": "records.py"},
        {"Interface": "BIM location registry", "Format": "CSV, 7 columns", "Defined in": "data/bim_locations.csv"},
        {"Interface": "BIM context", "Format": "JSON from IFC", "Defined in": "data/bim_context.json"},
        {"Interface": "Checklist and rules", "Format": "JSON", "Defined in": "data/checklist.json"},
        {"Interface": "Agent tools", "Format": "JSON schema, 8 tools", "Defined in": "agent/tools.py"},
        {"Interface": "LLM providers", "Format": "DeepSeek / OpenAI / Anthropic / offline", "Defined in": "agent/llm.py"},
        {"Interface": "Reports", "Format": "CSV, PDF, BCF 2.1, JSON", "Defined in": "report/"},
        {"Interface": "Information requirements", "Format": "IDS 1.0", "Defined in": "data/requirements.ids"},
    ]


def _ids_specs(path: Path = IDS_FILE) -> list[tuple[str, str]]:
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return []
    ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
    return [(s.get("name", ""), s.get("description", "") or "") for s in root.iter(f"{ns}specification")]


def _context_keys(path: Path = BIM_CONTEXT_JSON) -> tuple[list[str], dict[str, list[str]]]:
    try:
        ctx = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], {}
    by_class: dict[str, list[str]] = {}
    for entry in (ctx.get("locations") or {}).values():
        by_class.setdefault(entry.get("ifc_class", "?"), sorted(entry))
    return sorted(ctx), by_class


def render_markdown() -> str:
    """docs/INTERFACES.md content (tool schemas are serialised from tools.py)."""
    from .agent.tools import TOOL_SPECS

    lines = ["# Interfaces", "", "_Generated by `python scripts/write_interfaces.py` from the code; do not edit by "
             "hand._", "", "## 1. User interface (Streamlit app)", "",
             "Launch: `streamlit run app/streamlit_app.py`. Flow: Overview → Run inspection (or upload) → AI agent → "
             "Regulations → Reports → Evaluation.", "", "| Tab | Content |", "|---|---|"]
    lines += [f"| {t} | {d} |" for t, d in APP_TABS]
    lines += ["", "## 2. Inspection records CSV", "", "| Column | Accepted aliases | Required |", "|---|---|---|"]
    lines += [f"| `{c}` | {', '.join(a)} | {'yes' if c in REQUIRED_COLUMNS else 'no'} |"
              for c, a in COLUMN_ALIASES.items()]
    lines += ["", "Timestamp formats (tried in order; slash dates are DD/MM/YYYY): "
              + ", ".join(f"`{f}`" for f in TIMESTAMP_FORMATS) + ".", "",
              "## 3. BIM location registry CSV (`data/bim_locations.csv`)", "",
              "Exactly these columns: " + ", ".join(f"`{c}`" for c in REGISTRY_COLUMNS) + ".", "",
              "## 4. BIM context (`data/bim_context.json`)", ""]
    top, by_class = _context_keys()
    if top:
        lines.append("Top-level keys: " + ", ".join(f"`{k}`" for k in top) + ".")
        lines += [f"- `{cls}` location entry: " + ", ".join(f"`{k}`" for k in keys) for cls, keys in by_class.items()]
    else:
        lines.append("(file not present; see SPEC §4)")
    lines += ["", "## 5. Agent tools (JSON schema)", ""]
    for spec in TOOL_SPECS:
        lines += [f"### `{spec['name']}`", "", spec["description"], "", "```json",
                  json.dumps(spec["parameters"], indent=2, sort_keys=True), "```", ""]
    lines += ["## 6. Finding (`Finding.to_dict()`)", "", "| Field | Type | Meaning |", "|---|---|---|"]
    lines += [f"| `{f.name}` | {getattr(f.type, '__name__', f.type)} | {FINDING_DOC.get(f.name, '')} |"
              for f in fields(Finding)]
    lines += ["", "## 7. LLM providers", "", "| Provider | Mapping |", "|---|---|"]
    lines += [f"| {p} | {m} |" for p, m in PROVIDERS]
    lines += ["", "## 8. BCF 2.1 mapping (`report/bcf.py`)", "", "| Finding field | BCF element |", "|---|---|"]
    lines += [f"| {a} | {b} |" for a, b in BCF_MAPPING]
    lines += ["", "## 9. IDS (`data/requirements.ids`)", ""]
    specs = _ids_specs()
    lines += [f"- **{n}** — {d}" for n, d in specs] if specs else ["(file not present)"]
    lines.append("")
    return "\n".join(lines)


"""Agent tools over the deterministic pipeline and the BIM context (SPEC §6).

``ToolBox.call(name, args)`` never raises: errors are returned as ``{"error": ...}`` and
every call is appended to ``ToolBox.trace`` (name, args, short result digest, ms).
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .. import bimctx
from ..checklist import Checklist
from ..config import IFC_MODEL
from ..models import InspectionRecord, Location
from ..normalize import LLMInterpreter
from ..pipeline import InspectionRun, run_inspection, summarize
from ..priority import action_list
from ..records import normalize_issue_type
from ..registry import lookup_location, registry_rows
from ..rules import display_time

#: Context keys too bulky for an LLM prompt.
_CONTEXT_DROP = {"footprint", "polygon", "polygons", "bbox_min", "bbox_max", "rooms_served_spec_rule"}
_MAX_LIST = 12


@dataclass
class AgentSettings:
    """Run settings shared by the check tools (same meaning as in :func:`run_inspection`)."""

    as_of: datetime | None = None
    max_age_hours: float | None = None
    llm_interpreter: LLMInterpreter | None = None
    ifc_path: str | Path | None = None
    live_ifc: bool = True  # allow query_ifc_element to open the IFC file when ifcopenshell exists
    records_label: str = ""


def _schema(props: dict[str, str], required: tuple[str, ...] = ()) -> dict:
    return {"type": "object", "properties": {k: {"type": "string", "description": v} for k, v in props.items()},
            "required": list(required), "additionalProperties": False}


TOOL_SPECS: list[dict[str, Any]] = [
    {"name": "list_inspection_records",
     "description": "List the supplied inspection records (raw values, no status). Optional filters.",
     "parameters": _schema({"issue_type": "floor_opening or access_route", "location_id": "e.g. O1 or R2"})},
    {"name": "lookup_location",
     "description": "Resolve a location ID in the 6/F BIM location registry to its IFC element (GlobalId, class, name).",
     "parameters": _schema({"location_id": "registry location ID, e.g. O1"}, ("location_id",))},
    {"name": "get_bim_context",
     "description": "BIM context of a registry location from the IFC model: host slab, containing room, size, "
                    "rooms served by a corridor, nearest stair, one-line summary.",
     "parameters": _schema({"location_id": "registry location ID, e.g. R1"}, ("location_id",))},
    {"name": "check_inspection_record",
     "description": "Run the deterministic safety rules on one inspection record and return its finding "
                    "(status, reason, checklist item, action, GlobalId). The only source of a status.",
     "parameters": _schema({"inspection_id": "e.g. T02"}, ("inspection_id",))},
    {"name": "check_all_records",
     "description": "Run the deterministic safety rules on all records (optionally one issue type) and return "
                    "all findings, counts and the current status of every registry location.",
     "parameters": _schema({"issue_type": "optional: floor_opening or access_route"})},
    {"name": "get_action_list",
     "description": "Priority action list: current non-Safe findings sorted by rank (1 = most urgent) with "
                    "priority P1-P4, label, BIM-based reason, required action and response time. Deterministic.",
     "parameters": _schema({})},
    {"name": "get_checklist_item",
     "description": "Checklist item text (requirement, decision rule, regulatory sources) by checklist ID.",
     "parameters": _schema({"checklist_id": "FO-01 or AR-01"}, ("checklist_id",))},
    {"name": "query_ifc_element",
     "description": "Look up an IFC element by GlobalId (live IFC query if IfcOpenShell is installed, "
                    "otherwise the cached BIM context).",
     "parameters": _schema({"global_id": "22-character IFC GlobalId"}, ("global_id",))},
]


def result_digest(name: str, result: dict) -> str:
    """Short human-readable digest of a tool result for the trace table."""
    if "error" in result:
        return f"error: {result['error']}"
    if name == "check_all_records":
        c = result.get("summary", {}).get("by_status", {})
        return f"{result.get('count', 0)} findings: " + ", ".join(f"{v} {k}" for k, v in c.items())
    if name == "check_inspection_record":
        f = result.get("finding", {})
        return f"{f.get('inspection_id')}: {f.get('status')} ({f.get('reason_code')}) at {f.get('location_id') or '-'}"
    if name == "list_inspection_records":
        return f"{result.get('count', 0)} records: " + ", ".join(r["inspection_id"] for r in result.get("records", []))
    if name == "lookup_location":
        loc = result.get("location", {})
        return f"{loc.get('location_id')} -> {loc.get('element_type')} {loc.get('element_id')}"
    if name == "get_bim_context":
        return (result.get("summary") or "no summary")[:120]
    if name == "get_action_list":
        return f"{result.get('count', 0)} actions: " + ", ".join(
            f"{a['rank']}.{a['inspection_id']}({a['priority']})" for a in result.get("actions", [])[:8])
    if name == "get_checklist_item":
        return f"{result.get('checklist_id')}: {result.get('title', '')}"
    if name == "query_ifc_element":
        return f"{result.get('global_id')}: {result.get('source', '')}"
    return "ok"


def _trim(value: Any) -> Any:
    """Drop geometry and cap long lists so a context entry fits an LLM prompt."""
    if isinstance(value, dict):
        return {k: _trim(v) for k, v in value.items() if k not in _CONTEXT_DROP}
    if isinstance(value, list):
        items = [_trim(v) for v in value[:_MAX_LIST]]
        if len(value) > _MAX_LIST:
            items.append(f"... {len(value) - _MAX_LIST} more")
        return items
    return value


class ToolBox:
    """JSON tools for the agent, built from one data set and one set of run settings."""

    def __init__(self, records: list[InspectionRecord], registry: dict[str, Location], checklist: Checklist,
                 ctx: dict | None = None, settings: AgentSettings | None = None) -> None:
        self.records = records
        self.registry = registry
        self.checklist = checklist
        self.ctx = ctx
        self.settings = settings or AgentSettings()
        self.trace: list[dict[str, Any]] = []
        self._run: InspectionRun | None = None
        self._tools: dict[str, Callable[..., dict]] = {
            "list_inspection_records": self.list_inspection_records, "lookup_location": self.lookup_location,
            "get_bim_context": self.get_bim_context, "check_inspection_record": self.check_inspection_record,
            "check_all_records": self.check_all_records, "get_action_list": self.get_action_list,
            "get_checklist_item": self.get_checklist_item,
            "query_ifc_element": self.query_ifc_element,
        }

    # ---- infrastructure
    @property
    def specs(self) -> list[dict[str, Any]]:
        """Provider-neutral tool specs: ``{name, description, parameters (JSON schema)}``."""
        return [dict(s) for s in TOOL_SPECS]

    @property
    def run(self) -> InspectionRun:
        """The pipeline run over all records (computed once, so supersession is consistent)."""
        if self._run is None:
            s = self.settings
            self._run = run_inspection(self.records, self.registry, self.checklist, ctx=self.ctx, as_of=s.as_of,
                                       max_age_hours=s.max_age_hours, llm_interpreter=s.llm_interpreter)
        return self._run

    def call(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        """Execute a tool by name; never raises. The call is recorded in :attr:`trace`."""
        start = time.perf_counter()
        args = dict(args) if isinstance(args, dict) else {}
        try:
            result = self._dispatch(name, args)
        except Exception as exc:  # a tool bug must not break the agent loop
            result = {"error": f"{type(exc).__name__}: {exc}"}
        payload = json.dumps(result, sort_keys=True, ensure_ascii=False, default=str)
        self.trace.append({
            "step": len(self.trace) + 1, "name": name, "args": args, "ok": "error" not in result,
            "summary": result_digest(name, result), "sha256": hashlib.sha256(payload.encode()).hexdigest()[:12],
            "ms": round((time.perf_counter() - start) * 1000, 1),
        })
        return result

    def _dispatch(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        fn = self._tools.get(name)
        spec = next((s for s in TOOL_SPECS if s["name"] == name), None)
        if fn is None or spec is None:
            return {"error": f"unknown tool {name!r}; available: {', '.join(self._tools)}"}
        props = spec["parameters"]["properties"]
        if "_invalid_json" in args or "_value" in args:
            return {"error": "invalid JSON arguments: send a JSON object matching the tool's parameters"}
        missing = [r for r in spec["parameters"]["required"] if not str(args.get(r) or "").strip()]
        if missing:
            return {"error": f"missing required argument(s): {', '.join(missing)}"}
        clean = {k: str(v).strip() for k, v in args.items() if k in props and v not in (None, "")}
        return fn(**clean)

    # ---- tools
    def list_inspection_records(self, issue_type: str = "", location_id: str = "") -> dict[str, Any]:
        itype, loc_key = normalize_issue_type(issue_type), location_id.strip().upper()
        rows = []
        for r in self.records:
            loc = lookup_location(self.registry, r.location_id)
            resolved_type = r.issue_type or (loc.issue_type if loc else "")
            if itype and resolved_type != itype:
                continue
            if loc_key and (loc.location_id if loc else r.location_id.strip().upper()) != loc_key:
                continue
            rows.append({"inspection_id": r.inspection_id, "location_id": r.location_id.strip(),
                         "timestamp": r.timestamp_raw, "issue_type": r.issue_type,
                         "observed_condition": r.observed_condition, "note": r.note})
        return {"count": len(rows), "records": rows, "filters": {"issue_type": itype, "location_id": loc_key},
                "source": self.settings.records_label}

    def lookup_location(self, location_id: str) -> dict[str, Any]:
        loc = lookup_location(self.registry, location_id)
        if loc is None:
            return {"error": f"location {location_id!r} is not in the 6/F BIM location registry",
                    "found": False, "known_location_ids": list(self.registry)}
        row = next(r for r in registry_rows(self.registry) if r["location_id"] == loc.location_id)
        return {"found": True, "location": row}

    def get_bim_context(self, location_id: str) -> dict[str, Any]:
        loc = lookup_location(self.registry, location_id)
        if loc is None:
            return {"error": f"location {location_id!r} is not in the registry", "known_location_ids": list(self.registry)}
        entry = bimctx.location_context(self.ctx, loc.location_id)
        if entry is None:
            return {"error": "BIM context not available (data/bim_context.json not loaded)",
                    "location_id": loc.location_id, "global_id": loc.element_id}
        return {"location_id": loc.location_id, "global_id": loc.element_id,
                "summary": bimctx.context_summary(self.ctx, loc.location_id), "context": _trim(entry),
                "source": f"bim_context.json ({(self.ctx or {}).get('source_ifc', '')})"}

    def check_inspection_record(self, inspection_id: str) -> dict[str, Any]:
        f = self.run.finding(inspection_id)
        if f is None:
            return {"error": f"inspection {inspection_id!r} not found",
                    "known_inspection_ids": [r.inspection_id for r in self.records]}
        return {"finding": f.to_dict(), "as_of": display_time(self.run.as_of),
                "decided_by": "deterministic rules (bimsafe.rules)"}

    def check_all_records(self, issue_type: str = "") -> dict[str, Any]:
        itype = normalize_issue_type(issue_type)
        run = self.run
        findings = [f for f in run.findings if not itype or f.issue_type == itype]
        statuses = {k: v for k, v in run.location_status.items()
                    if not itype or self.registry[k].issue_type == itype}
        return {"count": len(findings), "findings": [f.to_dict() for f in findings],
                "summary": summarize(findings, statuses), "location_status": statuses,
                "as_of": display_time(run.as_of), "max_age_hours": self.settings.max_age_hours,
                "issue_type_filter": itype, "decided_by": "deterministic rules (bimsafe.rules)"}

    def get_action_list(self) -> dict[str, Any]:
        rows = action_list(self.run.findings, self.checklist)
        keep = ("rank", "priority", "priority_label", "priority_reason", "inspection_id", "location_id",
                "location_name", "element_id", "status", "reason_code", "action_code", "suggested_action", "response")
        return {"count": len(rows), "actions": [{k: r.get(k, "") for k in keep} for r in rows],
                "findings": [r for r in rows], "as_of": display_time(self.run.as_of),
                "ranking": self.checklist.priority_info().get("ranking", ""),
                "decided_by": "deterministic rules (bimsafe.priority)"}

    def get_checklist_item(self, checklist_id: str) -> dict[str, Any]:
        cid = checklist_id.strip().upper()
        item = self.checklist.item(cid)
        if not item:
            return {"error": f"checklist item {checklist_id!r} not found", "known_ids": self.checklist.item_ids()}
        return {"checklist_id": cid, **item, "checklist_version": self.checklist.version}

    def query_ifc_element(self, global_id: str) -> dict[str, Any]:
        gid = global_id.strip()
        reg = next((loc for loc in self.registry.values() if loc.element_id == gid), None)
        live = bimctx.live_lookup(gid, self.settings.ifc_path or IFC_MODEL) if self.settings.live_ifc else \
            {"available": False, "reason": "live IFC lookup disabled"}
        cached = bimctx.find_global_id(self.ctx, gid)
        if not (live.get("found") or cached or reg):
            return {"error": f"GlobalId {gid!r} not found in the registry, the BIM context or the IFC model",
                    "live_lookup": live}
        source = "IFC model (live)" if live.get("found") else "bim_context.json (cached)" if cached else "registry"
        return {"global_id": gid, "source": source, "registry_location_id": reg.location_id if reg else "",
                "live": live if live.get("found") else None, "cached": _trim(cached) if cached else None,
                "live_status": "" if live.get("found") else live.get("reason", live.get("error", ""))}

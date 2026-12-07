"""Defensive access to the BIM context and plan renderer.

:mod:`bimsafe.ifc_context` and :mod:`bimsafe.plan_view` are owned by the BIM work package.
This adapter imports them lazily and falls back to reading the cached JSON directly, so
the pipeline, app and PDF keep working when the context file or a module is missing
(graceful degradation, design principle 5).
"""
from __future__ import annotations

import importlib
import json
import logging
import os
from pathlib import Path
from typing import Any

from .config import BIM_CONTEXT_JSON, IFC_MODEL

log = logging.getLogger(__name__)


def _module(name: str):
    """Import ``bimsafe.<name>`` or return None (missing or broken module)."""
    try:
        return importlib.import_module(f"bimsafe.{name}")
    except Exception as exc:  # ImportError or an error inside a half-finished module
        log.info("bimsafe.%s not available: %s", name, exc)
        return None


def load_context(path: str | os.PathLike | None = None) -> dict | None:
    """Load ``bim_context.json`` (via ifc_context when available); None if it cannot be read."""
    p = Path(path) if path else BIM_CONTEXT_JSON
    mod = _module("ifc_context")
    try:
        if mod is not None and hasattr(mod, "load_bim_context"):
            return mod.load_bim_context(p)
        with open(p, encoding="utf-8") as fh:
            ctx = json.load(fh)
        return ctx if isinstance(ctx, dict) and "locations" in ctx else None
    except (OSError, ValueError) as exc:
        log.info("BIM context not loaded: %s", exc)
        return None


def location_context(ctx: dict | None, location_id: str | None) -> dict | None:
    """Context entry of a registry location (case-insensitive) or None."""
    if not ctx or not location_id:
        return None
    mod = _module("ifc_context")
    if mod is not None and hasattr(mod, "get_location_context"):
        return mod.get_location_context(ctx, location_id)
    key = str(location_id).strip().upper()
    return next((v for k, v in (ctx.get("locations") or {}).items() if k.upper() == key), None)


def context_summary(ctx: dict | None, location_id: str | None) -> str:
    """One-line BIM context summary ("" when unknown); mentions the fall height if recorded."""
    entry = location_context(ctx, location_id)
    if not entry:
        return ""
    mod = _module("ifc_context")
    summary = mod.context_summary(ctx, location_id) if mod and hasattr(mod, "context_summary") \
        else str(entry.get("summary", ""))
    fall = entry.get("fall_height_m")
    if isinstance(fall, (int, float)) and "fall height" not in summary.lower():
        summary = f"{summary}; fall height approx. {float(fall):.1f} m" if summary else \
            f"Fall height approx. {float(fall):.1f} m"
    return summary


def find_global_id(ctx: dict | None, global_id: str) -> dict | None:
    """Search the cached context for an element GlobalId (registry locations, hosts, plan items)."""
    if not ctx or not global_id:
        return None
    gid = global_id.strip()
    for loc_id, entry in sorted((ctx.get("locations") or {}).items()):
        if entry.get("global_id") == gid:
            return {"kind": "registry location", "location_id": loc_id, **_brief(entry)}
        host = entry.get("host") or {}
        if host.get("global_id") == gid:
            return {"kind": f"host of {loc_id}", **host}
        for key in ("adjacent_spaces", "rooms_served", "doors"):
            for item in entry.get(key) or []:
                if item.get("global_id") == gid:
                    return {"kind": f"{key[:-1].replace('_', ' ')} of {loc_id}", **item}
    for kind, items in sorted((ctx.get("plan") or {}).items()):
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and item.get("global_id") == gid:
                    return {"kind": f"plan {kind[:-1]}", **{k: v for k, v in item.items()
                                                            if k not in ("polygon", "polygons")}}
    return None


def _brief(entry: dict) -> dict:
    keep = ("global_id", "ifc_class", "storey", "summary", "long_name", "name", "size_mm", "area_m2",
            "fall_height_m", "centroid")
    return {k: entry[k] for k in keep if k in entry}


def live_lookup(global_id: str, ifc_path: str | os.PathLike | None = None) -> dict:
    """Direct IFC lookup when ifcopenshell and ifc_context are available, else ``{"available": False}``."""
    mod = _module("ifc_context")
    if mod is None or not hasattr(mod, "live_lookup"):
        return {"available": False, "reason": "live IFC lookup module not available"}
    try:
        return mod.live_lookup(ifc_path or IFC_MODEL, global_id)
    except Exception as exc:
        return {"available": False, "reason": f"live IFC lookup failed: {type(exc).__name__}"}


def plan_png(ctx: dict | None, statuses: dict[str, str] | None = None, highlight: str | None = None,
             dpi: int = 150, layout: str = "sheet") -> bytes | None:
    """6/F plan PNG coloured by status via :mod:`bimsafe.plan_view`; None if unavailable.

    ``layout="report"`` is the print layout (drawn for 170 mm width); older plan_view versions without
    the ``layout`` parameter fall back to the default sheet layout.
    """
    if not ctx:
        return None
    mod = _module("plan_view")
    if mod is None or not hasattr(mod, "plan_png_bytes"):
        return None
    try:
        try:
            return mod.plan_png_bytes(ctx, statuses=statuses, highlight=highlight, dpi=dpi, layout=layout)
        except TypeError:  # plan_view without the layout parameter
            return mod.plan_png_bytes(ctx, statuses=statuses, highlight=highlight, dpi=dpi)
    except Exception as exc:
        log.warning("plan rendering failed: %s", exc)
        return None


def context_metadata(ctx: dict | None) -> dict[str, Any]:
    """Model metadata for reports and the sidebar (empty values when ctx is None)."""
    ctx = ctx or {}
    return {
        "source_ifc": ctx.get("source_ifc", ""), "ifc_schema": ctx.get("ifc_schema", ""),
        "storey": ctx.get("storey", ""), "generated_at": ctx.get("generated_at", ""),
        "storey_elevation_m": ctx.get("storey_elevation_m"),
    }

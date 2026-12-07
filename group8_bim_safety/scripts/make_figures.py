"""Regenerate the report / slide figure pack in docs/figures/ (matplotlib only, no network).

    python scripts/make_figures.py [--out docs/figures] [--only fig_priority fig_ids ...]

Every figure is drawn for a 170 mm text width (A4 portrait), saved as PNG (300 dpi) and SVG,
with one sans font (DejaVu Sans), the project status colours and the priority colours of
data/checklist.json.  All numbers come from the repository: data/*.csv, data/checklist.json,
data/bim_context.json, data/requirements.ids, the IFC model (via IfcOpenShell, for the BIM
workflow numbers and the BCF viewpoint render) and the project's own modules
(bimsafe.ifc_context, bimsafe.report.bcf, scripts/check_ids.py).  The inspection pipeline is not
imported; figures that need pipeline results are made elsewhere.

Output is deterministic for a given environment (fixed SVG hash salt, no time stamps).
"""
from __future__ import annotations

import argparse
import ast
import csv
import datetime as dt
import importlib.util
import json
import math
import random
import re
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import matplotlib  # noqa: E402
from matplotlib.backends.backend_agg import FigureCanvasAgg  # noqa: E402
from matplotlib.collections import PolyCollection  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.font_manager import FontProperties  # noqa: E402
from matplotlib.patches import Circle, FancyArrowPatch, FancyBboxPatch, Polygon, Rectangle  # noqa: E402
from matplotlib.textpath import TextToPath  # noqa: E402

DATA = ROOT / "data"
IFC_PATH = DATA / "model" / "HKUST_GGTv3.ifc"
DEFAULT_OUT = ROOT / "docs" / "figures"

# ----------------------------------------------------------------------------- style
WIDTH_MM = 170.0
DPI = 300
FONT = "DejaVu Sans"
PT_MM = 25.4 / 72.0

STATUS = {"Safe": "#2E7D32", "Hazard": "#C62828", "Verification Required": "#F9A825"}
INK = "#212121"
MUTED = "#616161"
LINE = "#9E9E9E"
EDGE = "#BDBDBD"
PANEL = "#F5F5F5"
PANEL2 = "#ECEFF1"
WHITE = "#FFFFFF"

FS = 7.5        # body text (pt, as printed at 170 mm width)
FS_SMALL = 7.0  # smallest text used anywhere
FS_HEAD = 8.5

RC = {
    "font.family": FONT,
    "font.size": FS,
    "svg.hashsalt": "bimsafe-figures",
    "svg.fonttype": "path",
    "axes.unicode_minus": True,
}

_T2P = TextToPath()


def text_width_mm(s: str, size: float = FS, weight: str = "normal") -> float:
    prop = FontProperties(family=FONT, size=size, weight=weight)
    w, _, _ = _T2P.get_text_width_height_descent(s, prop, ismath=False)
    return w * PT_MM


_NB_UNIT = re.compile(r"(\d) (m\u00b2|mm|m|kB|MB|s)(?=\W|$)")


def _nb(s: str) -> str:
    """Keep numbers with their units and clause references together when wrapping."""
    s = _NB_UNIT.sub("\\1\u00a0\\2", s)
    return s.replace("Cap. 59I ", "Cap.\u00a059I\u00a0").replace("Cap. 59I", "Cap.\u00a059I")


def wrap(s: str, width_mm: float, size: float = FS, weight: str = "normal") -> List[str]:
    """Greedy word wrap measured with the real font metrics (explicit newlines are kept)."""
    s = _nb(s)
    lines: List[str] = []
    for para in s.split("\n"):
        words = para.split(" ")
        cur = ""
        for w in words:
            cand = w if not cur else cur + " " + w
            if text_width_mm(cand, size, weight) <= width_mm or not cur:
                cur = cand
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
    return lines


def line_h(size: float = FS, spacing: float = 1.22) -> float:
    return size * PT_MM * spacing


class Sheet:
    """A figure whose single axes uses millimetres, origin top-left, y downwards."""

    def __init__(self, height_mm: float, width_mm: float = WIDTH_MM):
        self.w, self.h = width_mm, height_mm
        self.fig = Figure(figsize=(width_mm / 25.4, height_mm / 25.4), dpi=DPI, facecolor="white")
        FigureCanvasAgg(self.fig)
        self.ax = self.fig.add_axes([0, 0, 1, 1])
        self.ax.set_xlim(0, width_mm)
        self.ax.set_ylim(height_mm, 0)
        self.ax.set_axis_off()

    # -- primitives
    def text(self, x, y, s, size=FS, weight="normal", color=INK, ha="left", va="top", wrap_mm=None,
             spacing=1.22, style="normal", zorder=5, **kw):
        lines = wrap(s, wrap_mm, size, weight) if wrap_mm else s.split("\n")
        t = self.ax.text(x, y, "\n".join(lines), fontsize=size, fontweight=weight, color=color, ha=ha, va=va,
                         linespacing=spacing, fontstyle=style, zorder=zorder, parse_math=False, family=FONT, **kw)
        return t, len(lines) * line_h(size, spacing)

    def rect(self, x, y, w, h, fc=WHITE, ec=EDGE, lw=0.6, r=1.2, zorder=1, ls="-", alpha=1.0):
        p = FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={r}", fc=fc, ec=ec, lw=lw,
                           zorder=zorder, linestyle=ls, alpha=alpha, mutation_aspect=1)
        self.ax.add_patch(p)
        return p

    def node(self, x, y, w, title, body="", h=None, fc=WHITE, ec=EDGE, lw=0.6, title_color=INK, body_color=MUTED,
             size=FS, title_size=None, pad=1.6, align="center", zorder=3) -> dict:
        title_size = title_size or size
        tl = wrap(title, w - 2 * pad, title_size, "bold") if title else []
        bl = wrap(body, w - 2 * pad, size) if body else []
        need = 2 * pad + len(tl) * line_h(title_size) + (0.6 if tl and bl else 0) + len(bl) * line_h(size)
        h = max(h or 0, need)
        self.rect(x, y, w, h, fc=fc, ec=ec, lw=lw, zorder=zorder)
        tx = x + w / 2 if align == "center" else x + pad
        top = y + (h - need) / 2 + pad
        if tl:
            self.ax.text(tx, top, "\n".join(tl), fontsize=title_size, fontweight="bold", color=title_color,
                         ha=align, va="top", linespacing=1.22, zorder=zorder + 1, parse_math=False, family=FONT)
            top += len(tl) * line_h(title_size) + 0.6
        if bl:
            self.ax.text(tx, top, "\n".join(bl), fontsize=size, color=body_color, ha=align, va="top",
                         linespacing=1.22, zorder=zorder + 1, parse_math=False, family=FONT)
        return {"x": x, "y": y, "w": w, "h": h, "l": (x, y + h / 2), "r": (x + w, y + h / 2),
                "t": (x + w / 2, y), "b": (x + w / 2, y + h), "c": (x + w / 2, y + h / 2)}

    def arrow(self, p0, p1, color=LINE, lw=0.9, style="-|>", both=False, rad=0.0, label=None, label_xy=None,
              label_ha="left", label_va="center", label_size=FS_SMALL, label_color=MUTED, ls="-", zorder=2,
              shrink=0.6, label_bg=True):
        st = "<|-|>" if both else style
        a = FancyArrowPatch(p0, p1, arrowstyle=st, mutation_scale=7, color=color, lw=lw, linestyle=ls,
                            connectionstyle=f"arc3,rad={rad}", shrinkA=shrink * 2.835, shrinkB=shrink * 2.835,
                            zorder=zorder)
        self.ax.add_patch(a)
        if label:
            lx, ly = label_xy or ((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2)
            kw = {}
            if label_bg:
                kw["bbox"] = dict(boxstyle="square,pad=0.15", fc="white", ec="none")
            self.ax.text(lx, ly, label, fontsize=label_size, color=label_color, ha=label_ha, va=label_va,
                         zorder=zorder + 4, parse_math=False, family=FONT, **kw)
        return a

    def polyline_arrow(self, pts, color=LINE, lw=0.9, both=False):
        """Orthogonal connector: straight segments with an arrow head on the last one."""
        for p, q in zip(pts[:-2], pts[1:-1]):
            self.ax.plot([p[0], q[0]], [p[1], q[1]], color=color, lw=lw, solid_capstyle="butt", zorder=2)
        self.arrow(pts[-2], pts[-1], color=color, lw=lw, shrink=0.0 if len(pts) > 2 else 0.6)
        if both:
            self.arrow(pts[1], pts[0], color=color, lw=lw, shrink=0.0)

    def chip(self, x, y, s, fc, fg="white", size=FS, weight="bold", padx=1.2, h=None, ha="left"):
        w = text_width_mm(s, size, weight) + 2 * padx
        h = h or size * PT_MM * 1.55
        x0 = x if ha == "left" else (x - w / 2 if ha == "center" else x - w)
        self.rect(x0, y, w, h, fc=fc, ec=fc, lw=0.0, r=0.8, zorder=4)
        self.ax.text(x0 + w / 2, y + h / 2, s, fontsize=size, fontweight=weight, color=fg, ha="center",
                     va="center_baseline", zorder=5, parse_math=False, family=FONT)
        return w, h

    def save(self, outdir: Path, name: str) -> List[Path]:
        outdir.mkdir(parents=True, exist_ok=True)
        png, svg = outdir / f"{name}.png", outdir / f"{name}.svg"
        self.fig.savefig(png, dpi=DPI, facecolor="white", metadata={"Software": None})
        self.fig.savefig(svg, facecolor="white", metadata={"Date": None, "Creator": None})
        return [png, svg]


# ----------------------------------------------------------------------------- data
def load_json(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def load_csv(p: Path) -> List[dict]:
    with open(p, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def checklist() -> dict:
    return load_json(DATA / "checklist.json")


def context() -> dict:
    return load_json(DATA / "bim_context.json")


def priority_colours() -> Dict[str, str]:
    return {k: v["colour"] for k, v in checklist()["priority"]["levels"].items()}


def text_on(colour: str) -> str:
    """Black or white text for a fill colour (WCAG relative luminance)."""
    c = colour.lstrip("#")
    rgb = [int(c[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
    lum = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    return INK if lum > 0.35 else "white"


def tool_names() -> List[str]:
    """Agent tool names, read from src/bimsafe/agent/tools.py without importing it."""
    p = SRC / "bimsafe" / "agent" / "tools.py"
    names: List[str] = []
    try:
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(isinstance(t, ast.Name) and t.id == "TOOL_SPECS" for t in targets) and \
                        isinstance(node.value, ast.List):
                    for d in node.value.elts:
                        if isinstance(d, ast.Dict):
                            for k, v in zip(d.keys, d.values):
                                if isinstance(k, ast.Constant) and k.value == "name" and isinstance(v, ast.Constant):
                                    names.append(v.value)
    except (OSError, SyntaxError):
        pass
    return names or ["list_inspection_records", "lookup_location", "get_bim_context", "check_inspection_record",
                     "check_all_records", "get_checklist_item", "query_ifc_element"]


def finding_fields() -> List[str]:
    """Finding dataclass fields, read from src/bimsafe/models.py without importing it."""
    p = SRC / "bimsafe" / "models.py"
    try:
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == "Finding":
                return [s.target.id for s in node.body if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name)]
    except (OSError, SyntaxError):
        pass
    return ["inspection_id", "location_id", "timestamp", "issue_type", "observed_condition", "note",
            "normalized_condition", "normalization_method", "status", "reason_code", "finding", "checklist_id",
            "checklist_ref", "action_code", "suggested_action", "priority", "priority_label", "priority_reason",
            "rank", "floor", "element_id", "element_type", "location_name", "bim_context", "is_current",
            "superseded_by", "location_matched"]


def have(*mods: str) -> bool:
    return all(importlib.util.find_spec(m) is not None for m in mods)


def t02_finding() -> dict:
    """Hand-made Finding.to_dict() for record T02 (values from the data files and the BIM context)."""
    ck = checklist()
    rec = next(r for r in load_csv(DATA / "inspections_core.csv") if r["inspection_id"] == "T02")
    reg = next(r for r in load_csv(DATA / "bim_locations.csv") if r["location_id"] == rec["location_id"])
    loc = context()["locations"][reg["location_id"]]
    lv = ck["priority"]["levels"]["P1"]
    return {
        "inspection_id": "T02", "location_id": reg["location_id"],
        "timestamp": dt.datetime.strptime(rec["timestamp"], "%Y-%m-%d %H:%M").isoformat(),
        "issue_type": reg["issue_type"], "observed_condition": rec["observed_condition"], "note": rec["note"],
        "normalized_condition": "uncovered", "normalization_method": "exact", "status": "Hazard", "reason_code": "OK",
        "finding": ck["findings"]["floor_opening:uncovered"],
        "checklist_id": ck["issue_types"]["floor_opening"]["checklist_id"],
        "checklist_ref": ck["items"]["FO-01"]["short_ref"], "action_code": "install_protection",
        "suggested_action": ck["actions"]["install_protection"], "priority": "P1", "priority_label": lv["label"],
        "priority_reason": (f"Uncovered {loc['size_mm']['x']} x {loc['size_mm']['y']} mm opening with a "
                            f"{loc['fall_height_m']:.1f} m fall to {loc['storey_below']} (>= "
                            f"{ck['priority']['fall_height_threshold_m']:g} m, Cap. 59I r.38B)"),
        "rank": 1, "floor": reg["floor"], "element_id": reg["element_id"], "element_type": reg["element_type"],
        "location_name": reg["name"], "bim_context": loc["summary"], "is_current": True, "superseded_by": "",
        "location_matched": True,
    }


def t02_bcf(tmpdir: Path) -> Tuple[ET.Element, ET.Element, dict]:
    """Export the T02 finding with the project's BCF writer and return (markup, visinfo, camera)."""
    from bimsafe.report import bcf

    ctx = context()
    out = bcf.export_bcf([t02_finding()], ctx, tmpdir / "t02.bcf", rng=random.Random(2026),
                         created_at=dt.datetime(2026, 11, 20, 9, 30), snapshots=False)
    with zipfile.ZipFile(out) as z:
        folder = next(n.split("/")[0] for n in z.namelist() if n.endswith("markup.bcf"))
        markup = ET.fromstring(z.read(f"{folder}/markup.bcf"))
        vis = ET.fromstring(z.read(f"{folder}/viewpoint.bcfv"))
    cam = bcf.camera_for(ctx, ctx["locations"]["O2"])
    return markup, vis, cam


# ----------------------------------------------------------------------------- figure 1: architecture
def fig_architecture(out: Path) -> List[Path]:
    ctx = context()
    reg = load_csv(DATA / "bim_locations.csv")
    n_ids = _ids_spec_count()
    W = WIDTH_MM
    x0, ncol, gap = 4.0, 5, 5.5
    bw = (W - 2 * x0 - (ncol - 1) * gap) / ncol
    cx = [x0 + i * (bw + gap) for i in range(ncol)]
    head_h, bh, gap_v = 10.5, 21.0, 14.0
    lane_h = head_h + bh + 2.5
    ya, yb, yc = 1.5, 1.5 + lane_h + gap_v, 1.5 + 2 * (lane_h + gap_v)
    s = Sheet(yc + lane_h + 1.5)

    def lane(y, title, sub, strong=False):
        s.rect(1.0, y, W - 2.0, lane_h, fc=PANEL, ec=INK if strong else EDGE, lw=1.1 if strong else 0.6, r=1.8,
               zorder=0)
        s.text(3.0, y + 1.5, title, size=FS_HEAD, weight="bold")
        s.text(3.0, y + 1.5 + line_h(FS_HEAD) + 0.2, sub, size=FS_SMALL, color=MUTED)

    lane(ya, "(a) BIM preparation", "personal PC: Revit + IfcOpenShell, run once per model version")
    lane(yb, "(b) Deterministic checking", "the only place a status or priority is decided", strong=True)
    lane(yc, "(c) AI agent", "explains, never decides")

    n_open = sum(r["element_type"] == "IfcOpeningElement" for r in reg)
    n_corr = len([s_ for s_ in ctx["plan"]["spaces"] if s_["long_name"].startswith("CORRIDOR")])
    ra, rb, rc = ya + head_h, yb + head_h, yc + head_h
    a = [
        s.node(cx[0], ra, bw, "Revit model", f"{n_open} shaft openings and {n_corr} corridor rooms added", h=bh),
        s.node(cx[1], ra, bw, "IFC2X3 export", f"IDS check: {n_ids}/{n_ids} specifications pass", h=bh),
        s.node(cx[2], ra, bw, "Location registry", f"{len(reg)} GlobalIds on {reg[0]['floor']}", h=bh),
        s.node(cx[3], ra, bw, "BIM context JSON", "rooms, fall height, rooms served, plan", h=bh),
    ]
    b = [
        s.node(cx[0], rb, bw, "Inspection CSV", "site records in English or Chinese", h=bh),
        s.node(cx[1], rb, bw, "Normalise text", "phrases, negation, doubt markers", h=bh),
        s.node(cx[2], rb, bw, "Safety rules", "FO-01 \u2192 r.38B\nAR-01 \u2192 r.38A\n(Cap. 59I)", h=bh, ec=INK, lw=0.9,
               size=FS_SMALL, title_size=FS),
        s.node(cx[3], rb, bw, "Findings", "status, priority, action, GlobalId\n ", h=bh, ec=INK, lw=0.9),
        s.node(cx[4], rb, bw, "Reports", "web app, PDF, CSV, BCF 2.1", h=bh),
    ]
    c = [
        s.node(cx[0], rc, bw, "User request", "question in English or Chinese", h=bh),
        s.node(cx[1], rc, bw, "LLM agent", "DeepSeek, OpenAI, Claude or offline planner", h=bh),
        s.node(cx[3], rc, bw, "Guardrail", "IDs, statuses and priorities checked", h=bh),
        s.node(cx[4], rc, bw, "Answer", "findings table + checked narrative", h=bh),
    ]
    _priority_chips(s, b[3]["c"][0], b[3]["y"] + b[3]["h"] - 5.2, ha="center", size=FS_SMALL, gap=0.5)
    for row in (a, b):
        for p, q in zip(row[:-1], row[1:]):
            s.arrow(p["r"], q["l"], color=INK)
    s.arrow(c[0]["r"], c[1]["l"], color=INK)
    y_draft = c[1]["y"] + bh * 0.72
    s.arrow((c[1]["r"][0], y_draft), (c[2]["l"][0], y_draft), color=INK, label="draft answer",
            label_xy=(cx[2] + bw / 2 + 4.0, y_draft - 2.2), label_ha="center")
    s.arrow(c[2]["r"], c[3]["l"], color=INK)

    lab = dict(size=FS_SMALL, color=INK, va="center")
    gap_ab = (ya + lane_h + yb) / 2
    gap_bc = (yb + lane_h + yc) / 2
    # (a) -> (b)
    s.arrow(a[2]["b"], b[2]["t"], color=MUTED, lw=1.0)
    s.text(a[2]["b"][0] + 1.3, gap_ab, "registry lookup", **lab)
    s.arrow(a[3]["b"], b[3]["t"], color=MUTED, lw=1.0)
    xr = b[4]["t"][0]
    s.polyline_arrow([a[3]["r"], (xr, a[3]["r"][1]), b[4]["t"]], color=MUTED, lw=1.0)
    s.text(a[3]["b"][0] + 1.3, gap_ab, "BIM context, plan,\nBCF camera", **lab)
    # (b) -> (c)
    s.arrow(b[3]["b"], c[2]["t"], color=MUTED, lw=1.0)
    s.text(b[3]["b"][0] + 1.3, gap_bc, "tool results", **lab)
    # tool calls: LLM agent <-> deterministic lane (elbow through the empty column of lane c)
    xt = cx[2] + bw / 2
    y_call = c[1]["y"] + bh * 0.28
    s.polyline_arrow([(c[1]["r"][0], y_call), (xt, y_call), (xt, yb + lane_h)], color=MUTED, lw=1.0)
    s.arrow((xt, y_call), (c[1]["r"][0], y_call), color=MUTED, lw=1.0, shrink=0.0)
    s.text(xt - 1.3, gap_bc, "tool calls: check records,\nlook up location, BIM context", ha="right", **lab)
    return s.save(out, "fig_architecture")


def _ids_spec_count() -> int:
    root = ET.parse(DATA / "requirements.ids").getroot()
    return len(root.findall(".//{http://standards.buildingsmart.org/IDS}specification"))


def text_block_h(s: str, width_mm: float, size: float = FS, weight: str = "normal") -> float:
    return len(wrap(s, width_mm, size, weight)) * line_h(size)


# ----------------------------------------------------------------------------- figure 5: priority
def fig_priority(out: Path) -> List[Path]:
    ck = checklist()
    pr = ck["priority"]
    lv = pr["levels"]
    col = priority_colours()
    thr = pr["fall_height_threshold_m"]
    rules = pr["rules"]

    def why(level, contains):
        return next(r["why"] for r in rules if r["level"] == level and contains in r["when"])

    # (edge label, level, why, BIM factor, regulatory anchor)
    leaves = [
        (f"floor opening, fall height \u2265 {thr:g} m or unknown", "P1", why("P1", "floor_opening"),
         "fall_height_m", "Cap. 59I r.38B"),
        (f"floor opening, fall height < {thr:g} m", "P2", why("P2", "fall_height_m <"), "fall_height_m",
         f"below the {thr:g} m threshold of r.38B"),
        ("access route", "P2", why("P2", "access_route"), "rooms served (ranking)", "Cap. 59I r.38A"),
        ("UNKNOWN, PARTIAL, CONFLICTING or UNCERTAIN condition; STALE record", "P3", why("P3", "Verification"),
         "", "FO-01 / AR-01: unsafe until confirmed"),
        ("MISSING or UNMATCHED location, TYPE_MISMATCH, INVALID or FUTURE timestamp", "P4",
         why("P4", "Verification"), "", "record cannot be traced"),
        ("", "-", why("-", "Safe"), "", "checklist item satisfied"),
    ]
    W = WIDTH_MM
    x_root, w_root = 2.0, 21.0
    x_st, w_st = 28.0, 25.0
    x_el = x_st + w_st + 3.0          # elbow x
    x_leaf = 101.0
    w_leaf = W - x_leaf - 2.0
    w_lab = x_leaf - x_el - 3.0
    inner = w_leaf - 6.0
    pad, gap = 1.4, 2.0

    # measure leaves
    lay = []
    y = 2.0
    for edge, code, why_txt, bim, anchor in leaves:
        label = f"{code}  {lv[code]['label']}"
        chip_w = text_width_mm(label, FS, "bold") + 2.4
        resp_lines = wrap(lv[code]["response"], inner - chip_w - 1.5, FS_SMALL, "bold")
        h_top = max(FS * PT_MM * 1.55, len(resp_lines) * line_h(FS_SMALL))
        why_h = text_block_h(why_txt, inner, FS_SMALL)
        foot = "  \u00b7  ".join(t for t in (f"BIM factor: {bim}" if bim else "", f"anchor: {anchor}") if t)
        foot_h = text_block_h(foot, inner, FS_SMALL)
        h = pad + h_top + 0.8 + why_h + 0.4 + foot_h + pad
        lay.append(dict(edge=edge, code=code, label=label, chip_w=chip_w, resp=resp_lines, h_top=h_top,
                        why=why_txt, foot=foot, y=y, h=h))
        y += h + gap
    note = "Ranking: " + pr["ranking"][0].lower() + pr["ranking"][1:]
    note2 = pr["note"]
    note_h = 2 * 1.4 + text_block_h(note, W - 8, FS_SMALL) + 0.6 + text_block_h(note2, W - 8, FS_SMALL)
    y_note = y + 1.0
    s = Sheet(y_note + note_h + 1.5)

    centres = []
    for L in lay:
        c = col[L["code"]]
        y0, h = L["y"], L["h"]
        s.rect(x_leaf, y0, w_leaf, h, fc=WHITE, ec=c, lw=1.0, r=1.2)
        s.rect(x_leaf, y0, 2.4, h, fc=c, ec=c, lw=0, r=0.6, zorder=2)
        yy = y0 + pad
        s.chip(x_leaf + 4.0, yy, L["label"], fc=c, fg=text_on(c), size=FS)
        s.text(x_leaf + 4.0 + L["chip_w"] + 1.5, yy + 0.1, "\n".join(L["resp"]), size=FS_SMALL, weight="bold")
        yy += L["h_top"] + 0.8
        _, hh = s.text(x_leaf + 4.0, yy, L["why"], size=FS_SMALL, color=INK, wrap_mm=inner)
        yy += hh + 0.4
        s.text(x_leaf + 4.0, yy, L["foot"], size=FS_SMALL, color=MUTED, style="italic", wrap_mm=inner)
        centres.append(y0 + h / 2)

    def dnode(x, yc, w, title, body="", bar=None):
        n_h = 2 * 1.6 + line_h(FS) * len(wrap(title, w - 3.2, FS, "bold")) + \
            (0.6 + text_block_h(body, w - 3.2, FS_SMALL) if body else 0)
        n = s.node(x, yc - n_h / 2, w, title, body, fc=PANEL, ec=EDGE, size=FS_SMALL, title_size=FS)
        if bar:
            s.rect(n["x"], n["y"], 1.8, n["h"], fc=bar, ec=bar, lw=0, r=0.5, zorder=4)
        return n

    st_h = dnode(x_st, (centres[0] + centres[2]) / 2, w_st, "Hazard", "issue type and fall height (BIM)",
                 STATUS["Hazard"])
    st_v = dnode(x_st, (centres[3] + centres[4]) / 2, w_st, "Verification Required", "reason code",
                 STATUS["Verification Required"])
    st_s = dnode(x_st, centres[5], w_st, "Safe", "", STATUS["Safe"])
    root = dnode(x_root, (st_h["c"][1] + st_s["c"][1]) / 2, w_root, "Finding status", "set by the safety rules")

    def elbow(p, q, xm, label=""):
        s.polyline_arrow([p, (xm, p[1]), (xm, q[1]), q], color=LINE, lw=0.8)
        if label:
            s.text(xm + 1.5, q[1] - 0.7, label, size=FS_SMALL, color=INK, va="bottom", wrap_mm=w_lab)

    for n in (st_h, st_v, st_s):
        elbow(root["r"], n["l"], (root["r"][0] + x_st) / 2)
    for i, n in ((0, st_h), (1, st_h), (2, st_h), (3, st_v), (4, st_v), (5, st_s)):
        elbow(n["r"], (x_leaf, centres[i]), x_el, lay[i]["edge"])

    s.rect(2.0, y_note, W - 4.0, note_h, fc=PANEL, ec=EDGE, lw=0.5, r=1.2)
    _, hh = s.text(4.0, y_note + 1.4, note, size=FS_SMALL, wrap_mm=W - 8)
    s.text(4.0, y_note + 1.4 + hh + 0.6, note2, size=FS_SMALL, color=MUTED, wrap_mm=W - 8)
    return s.save(out, "fig_priority")


# ----------------------------------------------------------------------------- shared IFC / IDS facts
_CACHE: Dict[str, object] = {}


def ifc_model():
    if "model" not in _CACHE:
        if not have("ifcopenshell") or not IFC_PATH.is_file():
            raise _Skip("ifcopenshell or the IFC model is not available")
        import ifcopenshell

        _CACHE["model"] = ifcopenshell.open(str(IFC_PATH))
    return _CACHE["model"]


def ifc_facts() -> dict:
    """Numbers quoted in the BIM workflow figure, read from the IFC model."""
    if "facts" in _CACHE:
        return _CACHE["facts"]
    import ifcopenshell.util.element as ue

    from bimsafe.ifc_context import _storey_of

    m = ifc_model()
    storeys = {s.Name: s for s in m.by_type("IfcBuildingStorey")}
    counts = {n: len(ue.get_decomposition(s)) for n, s in storeys.items()}
    s6 = storeys["6/F"]
    members = ue.get_decomposition(s6)
    slab_ops = [e for e in members if e.is_a("IfcOpeningElement") and e.VoidsElements
                and e.VoidsElements[0].RelatingBuildingElement.is_a("IfcSlab")]
    reg_ids = {r["element_id"] for r in load_csv(DATA / "bim_locations.csv")}
    other = [o for o in slab_ops if o.GlobalId not in reg_ids]
    other_hosts = sorted({(o.VoidsElements[0].RelatingBuildingElement.ObjectType or "").split(":")[-1] for o in other})
    spaces = [e for e in members if e.is_a("IfcSpace")]
    corr = sorted((s for s in spaces if (s.LongName or "").startswith("CORRIDOR")), key=lambda s: s.Name)
    header = m.header.file_description.description
    facts = {
        "counts": counts, "n_6f": counts.get("6/F", 0), "slab_openings": len(slab_ops), "other_openings": len(other),
        "other_hosts": other_hosts, "spaces": len(spaces),
        "corridors": [(s.Name, s.LongName) for s in corr],
        "corr_areas": [round(float(ue.get_psets(s, qtos_only=True)["BaseQuantities"]["NetFloorArea"]), 1) for s in corr],
        "schema": m.schema, "size_mb": IFC_PATH.stat().st_size / 1e6,
        "view": next((h.split("[")[1].split(",")[0] for h in header if h.startswith("ViewDefinition")), ""),
        "shared_coords": any("CoordinateBase" in h for h in header),
        "storey_of_regs": {r["location_id"]: (_storey_of(m.by_guid(r["element_id"])).Name)
                           for r in load_csv(DATA / "bim_locations.csv")},
    }
    _CACHE["facts"] = facts
    return facts


def _check_ids_module():
    spec = importlib.util.spec_from_file_location("check_ids", ROOT / "scripts" / "check_ids.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def ids_results(mutated: str = "") -> dict:
    """IfcTester results on the model, or on an in-memory mutated copy ("r2_longname" / "stair_guid")."""
    key = f"ids_{mutated}"
    if key in _CACHE:
        return _CACHE[key]
    if not have("ifctester", "ifcopenshell") or not IFC_PATH.is_file():
        raise _Skip("ifctester / ifcopenshell or the IFC model is not available")
    import ifcopenshell
    from ifctester import ids as ids_mod

    if mutated:
        import ifcopenshell.guid

        m = ifcopenshell.open(str(IFC_PATH))
        if mutated == "r2_longname":
            m.by_guid("29UWRDDafB_hvUbgmoGFfz").LongName = None                    # R2: LongName removed
        elif mutated == "stair_guid":
            # deterministic replacement GUID (the stair as if deleted and re-created)
            m.by_guid("2THaoB6wX1sOD09lVWfkTm").GlobalId = "0" * 21 + "1"
        else:
            raise ValueError(mutated)
    else:
        m = ifc_model()
    spec = ids_mod.open(str(DATA / "requirements.ids"), validate=True)
    spec.validate(m)
    res = {}
    for sp in spec.specifications:
        ident = (sp.name or "").split(" ")[0]
        res[ident] = {"name": sp.name, "status": bool(sp.status),
                      "applicable": len(sp.applicable_entities or []),
                      "failed": len(getattr(sp, "failed_entities", None) or [])}
    _CACHE[key] = res
    return res


# ----------------------------------------------------------------------------- figure 2: BIM workflow
def fig_bim_workflow(out: Path) -> List[Path]:
    f = ifc_facts()
    ctx = context()
    reg = load_csv(DATA / "bim_locations.csv")
    sel = load_csv(DATA / "selection.csv")
    ids = ids_results()
    plan = ctx["plan"]
    n_tess = sum(len(plan[k]) for k in ("spaces", "walls", "doors", "stairs", "openings"))
    corr = f["corridors"]
    ops = [ctx["locations"][r["location_id"]] for r in reg if r["element_type"] == "IfcOpeningElement"]
    rooms = ", ".join(f"{o['containing_space']['long_name']} {o['containing_space']['name']}" for o in ops)
    rs = [ctx["locations"][r["location_id"]] for r in reg if r["element_type"] == "IfcSpace"]
    others = ", ".join(f"{k} {v}" for k, v in sorted(f["counts"].items(), key=lambda kv: -kv[1])[1:4] if v)
    n_pass = sum(v["status"] for v in ids.values())
    stair_txt = " / ".join("{:.1f}".format(r["nearest_stair"]["distance_m"]) for r in rs)
    reg_cols = list(load_csv(DATA / "bim_locations.csv")[0].keys())
    steps = [
        ("Model review", "Revit", (
            f"Only 6/F is fully modelled ({f['n_6f']:,} elements; next: {others}). "
            f"{f['other_openings']} existing slab openings are cut-outs in 50 mm floor-finish slabs "
            f"({', '.join(f['other_hosts'])}); the corridors had no rooms."), "course Revit model (v2)"),
        ("Revit edits", "Revit", (
            f"{len(corr)} corridor rooms {corr[0][0]}…{corr[-1][0]} ({corr[0][1]}…{corr[-1][1]}, "
            f"{min(f['corr_areas']):.1f}–{max(f['corr_areas']):.1f} m²) and {len(ops)} shaft openings "
            f"{ops[0]['size_mm']['x']} × {ops[0]['size_mm']['y']} mm in {rooms} "
            "(Revit shaft base −100 mm, height 300 mm; IFC keeps the 50 mm cut through the slab)."),
         "edited Revit model (v3)"),
        ("IFC2X3 export", "Revit", (
            f"{f['view']} + quantity take-off, length unit mm, shared coordinates "
            f"(X ≈ {ctx['origin'][0]:,.0f}, Y ≈ {ctx['origin'][1]:,.0f}); IFC GUIDs stored so GlobalIds "
            "stay stable between exports."), f"HKUST_GGTv3.ifc ({f['size_mb']:.1f} MB, {f['schema']})"),
        ("Candidates", "Python", (
            f"ifc_to_registry.py candidates lists {f['slab_openings']} slab openings and {f['spaces']} spaces on 6/F "
            "with host slab, centre, size and area; --baseline flags elements that are NEW against an older "
            "export (v2)."), "candidates_6F.csv"),
        ("Manual selection", "Team", (
            f"{sum(r['location_id'].startswith('O') for r in sel)} openings and "
            f"{sum(r['location_id'].startswith('R') for r in sel)} corridors chosen in the model viewer and "
            "given location IDs O1–O3, R1–R3."), "selection.csv"),
        ("Registry build checks", "Python", (
            "ifc_to_registry.py build: GlobalId exists · class is IfcOpeningElement or IfcSpace · "
            "opening hosted by an IfcSlab · storey found and all on one floor · unique location ID."),
         "rejects the file on any error"),
        ("Location registry", "Python", (
            f"{len(reg)} locations, {len(reg_cols)} columns: {', '.join(reg_cols)}; evidence table with host slab, "
            "centre, bounding box and size."), "bim_locations.csv, bim_locations_details.csv"),
        ("BIM context", "Python", (
            f"build_bim_context.py tessellates {n_tess} 6/F elements (about 9 s): containing rooms, rooms served "
            f"({' / '.join(str(len(r['rooms_served'])) for r in rs)}), nearest stair "
            f"({stair_txt} m), fall height "
            f"{ops[0]['fall_height_m']:.1f} m to {ops[0]['storey_below']}, plan geometry."),
         f"bim_context.json ({(DATA / 'bim_context.json').stat().st_size / 1024:.0f} kB)"),
        ("IDS check", "IfcTester", (
            f"requirements.ids (IDS 1.0, {len(ids)} specifications): storey, spaces, corridor names and areas, "
            f"registry GlobalIds, slab hosts, opening sizes, 6/F stair. Result: {n_pass}/{len(ids)} pass."),
         "ids_report.html"),
    ]
    tool_col = {"Revit": "#455A64", "Python": "#37474F", "Team": "#616161", "IfcTester": "#455A64"}
    W = WIDTH_MM
    x0, w_left = 2.0, 38.0
    x_body = x0 + w_left + 2.0
    w_body = W - x_body - 3.0
    gap, pad = 2.8, 1.6
    lay, y = [], 1.5
    for title, tool, body, art in steps:
        h = max(2 * pad + text_block_h(body, w_body, FS) + 0.6 + text_block_h(art, w_body, FS_SMALL),
                2 * pad + line_h(FS) * len(wrap(title, w_left - 10.5, FS, "bold")) + 5.2)
        lay.append((title, tool, body, art, y, h))
        y += h + gap
    s = Sheet(y - gap + 1.5)
    for i, (title, tool, body, art, y0, h) in enumerate(lay, start=1):
        s.rect(x0, y0, W - x0 - 1.5, h, fc=WHITE, ec=EDGE, lw=0.6, r=1.2)
        s.rect(x0, y0, w_left, h, fc=PANEL, ec=EDGE, lw=0.6, r=1.2, zorder=1)
        s.ax.add_patch(Circle((x0 + 4.4, y0 + pad + 2.4), 2.6, fc=INK, ec="none", zorder=4))
        s.text(x0 + 4.4, y0 + pad + 2.4, str(i), size=FS, weight="bold", color="white", ha="center",
               va="center_baseline")
        _, th = s.text(x0 + 8.6, y0 + pad + 0.2, title, size=FS, weight="bold", wrap_mm=w_left - 10.5)
        s.chip(x0 + 8.6, y0 + pad + th + 0.8, tool, fc=tool_col[tool], size=FS_SMALL, weight="normal", padx=1.0)
        _, bh = s.text(x_body, y0 + pad, body, size=FS, wrap_mm=w_body)
        s.text(x_body, y0 + pad + bh + 0.6, "→ " + art, size=FS_SMALL, color=MUTED, style="italic",
               wrap_mm=w_body)
        if i < len(lay):
            s.arrow((x0 + 4.4, y0 + h), (x0 + 4.4, lay[i][4]), color=INK, lw=0.9, shrink=0.0)
    return s.save(out, "fig_bim_workflow")


# ----------------------------------------------------------------------------- figure 3: data interfaces
FIELD_GROUPS = [
    ("record", ("inspection_id", "location_id", "timestamp", "issue_type", "observed_condition", "note")),
    ("decision", ("normalized_condition", "normalization_method", "status", "reason_code", "finding")),
    ("checklist", ("checklist_id", "checklist_ref", "action_code", "suggested_action")),
    ("priority", ("priority", "priority_label", "priority_reason", "rank")),
    ("BIM", ("floor", "element_id", "element_type", "location_name", "bim_context")),
    ("history", ("is_current", "superseded_by", "location_matched")),
]


def _grouped_fields(fields: List[str]) -> str:
    seen, parts = set(), []
    for g, names in FIELD_GROUPS:
        got = [n for n in names if n in fields]
        seen.update(got)
        if got:
            parts.append(f"{g}: {', '.join(got)}")
    rest = [f for f in fields if f not in seen]
    if rest:
        parts.append(f"other: {', '.join(rest)}")
    return "\n".join(parts)


def _priority_chips(s: "Sheet", x: float, y: float, ha: str = "left", size: float = FS_SMALL, gap: float = 0.7,
                    labels: bool = False) -> float:
    """Row of priority chips (P1..P4, -) in the checklist colours; returns the row width."""
    lv = checklist()["priority"]["levels"]
    items = [(k, f"{k} {v['label']}" if labels else k, v["colour"]) for k, v in lv.items()]
    widths = [text_width_mm(t, size, "bold") + 1.6 for _, t, _ in items]
    total = sum(widths) + gap * (len(items) - 1)
    cx = x if ha == "left" else (x - total if ha == "right" else x - total / 2)
    for (k, t, c), w in zip(items, widths):
        s.chip(cx, y, t, fc=c, fg=text_on(c), size=size, padx=0.8)
        cx += w + gap
    return total


def fig_data_interfaces(out: Path) -> List[Path]:
    ck = checklist()
    ctx = context()
    insp_cols = list(load_csv(DATA / "inspections_core.csv")[0].keys())
    reg_cols = list(load_csv(DATA / "bim_locations.csv")[0].keys())
    loc_keys = ["global_id", "containing_space", "size_mm", "fall_height_m", "rooms_served", "nearest_stair",
                "summary"]
    loc_keys = [k for k in loc_keys if any(k in v for v in ctx["locations"].values())]
    tools = tool_names()
    fields = finding_fields()
    n_ids = _ids_spec_count()
    rows = [
        ("Inputs and reference data", None, None, None),
        ("Site inspector (spreadsheet)", "Inspection CSV",
         f"{', '.join(insp_cols)}; UTF-8 or GBK; dates ISO or DD/MM/YYYY",
         "records loader (pipeline); app upload"),
        ("ifc_to_registry.py build", f"bim_locations.csv ({len(reg_cols)} columns)", ", ".join(reg_cols),
         "registry lookup; agent tool lookup_location"),
        ("build_bim_context.py", "bim_context.json",
         f"origin, storey, storey_world_z_m; locations: {', '.join(loc_keys)}; plan: spaces, walls, doors, stairs, "
         "openings", "rules (context, priority), plan view, BCF, agent get_bim_context"),
        ("Project lead", f"checklist.json (v{ck['version'].split(' ')[0]})",
         "issue_types, items + regulatory sources, phrases, negators, doubt phrases, actions, finding templates, "
         "priority levels and rules", "normaliser, rules, PDF, Regulations tab, get_checklist_item"),
        ("Internal interfaces", None, None, None),
        ("agent/tools.py", f"Agent tool API ({len(tools)} tools, JSON schema)", ", ".join(tools),
         "LLM agent (DeepSeek, OpenAI, Claude) or offline planner"),
        ("rules.py / pipeline", f"Finding.to_dict() ({len(fields)} fields)", _grouped_fields(fields),
         "reports, BCF export, guardrail, evaluation"),
        ("Outward interfaces", None, None, None),
        ("report modules", "PDF, CSV, JSON", "findings table, priority, traceability, plan, sign-off block",
         "inspectors and site managers (people)"),
        ("report/bcf.py", "BCF 2.1 (.bcfzip)",
         "one topic per open finding; viewpoint selects IfcGuid = element_id, status colour, camera above the "
         "element, section plane at storey + 1.2 m, snapshot", "BIM software that reads BCF 2.1 (e.g. BIMcollab, "
                                                               "Solibri, BlenderBIM)"),
        ("Project team", f"requirements.ids (IDS 1.0, {n_ids} specs)",
         "information the model must carry before the registry and context are rebuilt",
         "model authors; IfcTester check before each rebuild"),
    ]
    W = WIDTH_MM
    x_w, w_w = 2.0, 30.0
    x_i = x_w + w_w + 5.0
    w_i = 92.0
    x_r = x_i + w_i + 5.0
    w_r = W - x_r - 2.0
    pad, gap = 1.4, 2.0
    lay, y = [], 7.0
    for writer, title, body, reader in rows:
        if title is None:
            lay.append(("section", writer, y, 6.0))
            y += 6.5
            continue
        hi = 2 * pad + line_h(FS) * len(wrap(title, w_i - 2 * pad, FS, "bold")) + 0.5 + \
            text_block_h(body, w_i - 2 * pad, FS_SMALL)
        hw = 2 * pad + text_block_h(writer, w_w - 2 * pad, FS_SMALL)
        hr = 2 * pad + text_block_h(reader, w_r - 2 * pad, FS_SMALL)
        h = max(hi, hw, hr) + 0.2
        lay.append(("row", (writer, title, body, reader), y, h))
        y += h + gap
    s = Sheet(y + 0.5)
    for x, w, t in ((x_w, w_w, "Written by"), (x_i, w_i, "Interface (file, schema or API)"), (x_r, w_r, "Read by")):
        s.text(x + 1.0, 1.6, t, size=FS, weight="bold", color=MUTED)
    for kind, payload, y0, h in lay:
        if kind == "section":
            s.ax.plot([2.0, W - 2.0], [y0 + 4.6, y0 + 4.6], color=EDGE, lw=0.6)
            s.text(2.0, y0 + 0.6, payload, size=FS, weight="bold")
            continue
        writer, title, body, reader = payload
        ni = s.node(x_i, y0, w_i, title, body, h=h, ec=INK, lw=0.7, size=FS_SMALL, title_size=FS, align="left",
                    body_color=INK)
        nw = s.node(x_w, y0, w_w, "", writer, h=ni["h"], fc=PANEL, body_color=INK, size=FS_SMALL, align="left")
        nr = s.node(x_r, y0, w_r, "", reader, h=ni["h"], fc=PANEL, body_color=INK, size=FS_SMALL, align="left")
        ym = y0 + ni["h"] / 2
        s.arrow((nw["r"][0], ym), (ni["l"][0], ym), color=INK, lw=0.8, shrink=0.2)
        s.arrow((ni["r"][0], ym), (nr["l"][0], ym), color=INK, lw=0.8, shrink=0.2)
        if title.startswith("Finding"):
            _priority_chips(s, x_i + w_i - 1.5, y0 + 1.5, ha="right")
    return s.save(out, "fig_data_interfaces")


# ----------------------------------------------------------------------------- figure 4: traceability
def fig_traceability(out: Path) -> List[Path]:
    ck = checklist()
    ctx = context()
    f = t02_finding()
    loc = ctx["locations"][f["location_id"]]
    rec = next(r for r in load_csv(DATA / "inspections_core.csv") if r["inspection_id"] == f["inspection_id"])
    reg = next(r for r in load_csv(DATA / "bim_locations.csv") if r["location_id"] == f["location_id"])
    pcol = priority_colours()
    lv = ck["priority"]["levels"][f["priority"]]
    thr = ck["priority"]["fall_height_threshold_m"]
    item = ck["items"][f["checklist_id"]]
    srcs = item["sources"]
    with tempfile.TemporaryDirectory() as td:
        markup, vis, cam = t02_bcf(Path(td))
    title = markup.find("Topic/Title").text
    guid_sel = vis.find("Components/Selection/Component").get("IfcGuid")
    cs = loc["containing_space"]
    host = loc["host"]
    steps = [
        ("Inspection record", "inspections_core.csv", None,
         f"{rec['inspection_id']} · location {rec['location_id']} · {rec['timestamp']} · "
         f"{rec['issue_type']} · observed “{rec['observed_condition']}” · note “{rec['note']}”"),
        ("Registry", "bim_locations.csv", None,
         f"{reg['location_id']} = {reg['name']} · floor {reg['floor']} · {reg['element_type']} · "
         f"issue type {reg['issue_type']}"),
        ("IFC element", "HKUST_GGTv3.ifc", None,
         f"GlobalId {reg['element_id']} · host {host['ifc_class']} {host['global_id']} ({host['type']}) · "
         f"in IfcSpace {cs['name']} {cs['long_name']} · Revit id {loc['revit_element_id']}"),
        ("BIM context", "bim_context.json", None,
         f"{loc['size_mm']['x']} × {loc['size_mm']['y']} mm opening · fall height {loc['fall_height_m']:.1f} m "
         f"to {loc['storey_below']} (storey {ctx['storey_elevation_m']:.2f} m − "
         f"{ctx['storey_elevation_m'] - loc['fall_height_m']:.2f} m)"),
        ("Safety rule", "checklist.json", None,
         f"{f['checklist_id']} {item['title']}: “uncovered” is a hazard condition → "
         f"{srcs[0]['ref']}; {next(x['ref'] for x in srcs if 'SSA' in x['ref'])} (OSHA 1926.502(i) for comparison)"),
        ("Status", "safety rules", STATUS[f["status"]], f"{f['status']} · reason {f['reason_code']} · "
                                                         "decided by the deterministic rules, never by the LLM"),
        ("Priority", "checklist.json priority", pcol[f["priority"]],
         f"{f['priority']} {lv['label']}: Hazard at a floor opening and fall {loc['fall_height_m']:.1f} m "
         f"≥ {thr:g} m → {lv['response']}"),
        ("Action", f"actions.{f['action_code']}", None, f["suggested_action"]),
        ("Outputs", "PDF, CSV, BCF 2.1", None,
         f"PDF/CSV row: {f['inspection_id']} | {f['location_id']} | {f['status']} | {f['priority']} | "
         f"{f['action_code']} · BCF topic “{title}” selects IfcGuid {guid_sel}; camera "
         f"({cam['x']:.1f}, {cam['y']:.1f}, {cam['z']:.1f}) looking down"),
    ]
    W = WIDTH_MM
    x0, w_lab = 2.0, 34.0
    x_v = x0 + w_lab + 3.0
    w_v = W - x_v - 3.0
    pad, gap = 1.5, 3.0
    lay, y = [], 1.5
    for lab, src, colour, val in steps:
        h = max(2 * pad + text_block_h(val, w_v, FS), 2 * pad + line_h(FS) + line_h(FS_SMALL) + 0.3)
        lay.append((lab, src, colour, val, y, h))
        y += h + gap
    s = Sheet(y - gap + 1.5)
    for i, (lab, src, colour, val, y0, h) in enumerate(lay):
        strong = colour is not None
        s.rect(x0, y0, W - x0 - 1.5, h, fc=WHITE, ec=colour or EDGE, lw=1.1 if strong else 0.6, r=1.2)
        s.rect(x0, y0, w_lab, h, fc=colour or PANEL, ec=colour or EDGE, lw=0.6, r=1.2, zorder=1)
        fg = text_on(colour) if colour else INK
        s.text(x0 + 2.0, y0 + pad, lab, size=FS, weight="bold", color=fg)
        s.text(x0 + 2.0, y0 + pad + line_h(FS) + 0.3, src, size=FS_SMALL, color=fg if colour else MUTED,
               style="italic")
        s.text(x_v, y0 + h / 2, val, size=FS, va="center", wrap_mm=w_v)
        if i < len(lay) - 1:
            s.arrow((x0 + w_lab / 2, y0 + h), (x0 + w_lab / 2, lay[i + 1][4]), color=INK, lw=0.9, shrink=0.0)
    return s.save(out, "fig_traceability")


# ----------------------------------------------------------------------------- figure 6: BCF viewpoint
VIEW_CLASSES = ("IfcWallStandardCase", "IfcWall", "IfcSlab", "IfcDoor", "IfcWindow", "IfcBuildingElementProxy",
                "IfcMember", "IfcRailing", "IfcStairFlight", "IfcFlowTerminal")


def _clip3d_below(tri, zc):
    """Clip one 3D triangle to z <= zc; returns a list of 3D points (0, 3 or 4 of them)."""
    pts = []
    for i in range(3):
        p, q = tri[i], tri[(i + 1) % 3]
        pin, qin = p[2] <= zc, q[2] <= zc
        if pin:
            pts.append(tuple(p))
        if pin != qin:
            t = (zc - p[2]) / (q[2] - p[2])
            pts.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1]), zc))
    return pts


def _render_viewpoint(ax, ctx: dict, cam: dict, selected_gid: str, colour: str, radius_m: float = 12.0) -> dict:
    """Perspective render of 6/F around the camera, exactly as the BCF viewpoint defines it."""
    import ifcopenshell.geom
    import ifcopenshell.util.element as ue
    import numpy as np

    m = ifc_model()
    ox, oy = ctx["origin"]
    cx, cy, cz, zc = cam["x"], cam["y"], cam["z"], cam["cut_z"]
    f = 1.0 / math.tan(math.radians(30.0))  # FieldOfView 60 deg
    st = next(x for x in m.by_type("IfcBuildingStorey") if x.Name == ctx["storey"])
    near_plan = set()
    for key in ("walls", "doors"):
        for it in ctx["plan"][key]:
            rings = it.get("polygons") or [it.get("polygon") or []]
            if any(math.hypot(px + ox - cx, py + oy - cy) <= radius_m for r in rings for px, py in r):
                near_plan.add(it["global_id"])
    els = [e for e in ue.get_decomposition(st) if e.is_a() in VIEW_CLASSES
           and (not e.is_a() in ("IfcWallStandardCase", "IfcWall", "IfcDoor") or e.GlobalId in near_plan)]
    els.append(m.by_guid(selected_gid))
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    it = ifcopenshell.geom.iterator(settings, m, 1, include=els)
    light = np.array([-0.45, 0.55, 0.70])
    light /= np.linalg.norm(light)
    base = {"IfcSlab": (0.91, 0.90, 0.88), "IfcDoor": (0.84, 0.84, 0.84), "IfcWindow": (0.80, 0.86, 0.90)}
    polys, cols, depths = [], [], []
    sel_polys = []
    if it.initialize():
        while True:
            shp = it.get()
            cls = shp.type
            v = np.asarray(shp.geometry.verts, dtype=float).reshape(-1, 3)
            fc = np.asarray(shp.geometry.faces, dtype=np.int64).reshape(-1, 3)
            if len(v) and np.hypot(v[:, 0].mean() - cx, v[:, 1].mean() - cy) <= radius_m + 15:
                is_sel = shp.guid == selected_gid
                for tri in v[fc]:
                    if tri[:, 2].min() > zc:
                        continue
                    n = np.cross(tri[1] - tri[0], tri[2] - tri[0])
                    nn = np.linalg.norm(n)
                    if nn < 1e-12:
                        continue
                    n /= nn
                    if np.dot(np.array([cx, cy, cz]) - tri.mean(axis=0), n) <= 0 and not is_sel:
                        continue  # back face
                    pts = _clip3d_below(tri, zc) if tri[:, 2].max() > zc else [tuple(p) for p in tri]
                    if len(pts) < 3:
                        continue
                    P = np.asarray(pts)
                    dep = cz - P[:, 2]
                    uv = np.column_stack(((P[:, 0] - cx) / dep * f, (P[:, 1] - cy) / dep * f))
                    if uv[:, 0].max() < -1.05 or uv[:, 0].min() > 1.05 or uv[:, 1].max() < -1.05 or \
                            uv[:, 1].min() > 1.05:
                        continue
                    if is_sel:
                        c = matplotlib.colors.to_rgb(colour)
                        sel_polys.append(uv)
                    else:
                        b = base.get(cls, (0.70, 0.70, 0.70))
                        if abs(n[2]) > 0.7:
                            shade = 1.0
                        else:
                            shade = 0.62 + 0.38 * max(0.0, float(np.dot(n, light)))
                        c = tuple(min(1.0, ch * shade) for ch in b)
                    polys.append(uv)
                    cols.append(c)
                    depths.append(float(dep.mean()) - (0.5 if is_sel else 0.0))
            if not it.next():
                break
    # section caps: wall footprints at the clipping plane (what a section-capping viewer shows)
    for w in ctx["plan"]["walls"]:
        if w.get("above_cut") or w["global_id"] not in near_plan:
            continue
        for ring in w["polygons"]:
            P = np.asarray(ring, dtype=float) + [ox, oy]
            dep = cz - zc
            uv = np.column_stack(((P[:, 0] - cx) / dep * f, (P[:, 1] - cy) / dep * f))
            polys.append(uv)
            cols.append((0.24, 0.24, 0.24))
            depths.append(dep - 0.01)
    order = np.argsort(-np.asarray(depths), kind="stable")
    ax.add_collection(PolyCollection([polys[i] for i in order], facecolors=[cols[i] for i in order],
                                     edgecolors=[cols[i] for i in order], linewidths=0.15))
    for uv in sel_polys:  # selection highlight outline on top
        ax.add_patch(Polygon(uv, closed=True, fill=False, ec=colour, lw=0.8, zorder=5))
    ax.set_xlim(-1, 1)
    ax.set_ylim(-1, 1)
    ax.set_aspect("equal")
    ax.set_facecolor("#F4F4F2")
    ax.set_xticks([])
    ax.set_yticks([])
    for sp in ax.spines.values():
        sp.set_color(MUTED)
        sp.set_linewidth(0.8)

    def project(x, y, z):
        d = cz - z
        return ((x - cx) / d * f, (y - cy) / d * f)

    return {"project": project, "n_elements": len(els)}


def fig_bcf_viewpoint(out: Path) -> List[Path]:
    ctx = context()
    ck = checklist()
    with tempfile.TemporaryDirectory() as td:
        markup, vis, cam = t02_bcf(Path(td))
    topic = markup.find("Topic")
    comp = vis.find("Components/Selection/Component")
    gid = comp.get("IfcGuid")
    colour = "#" + vis.find("Components/Coloring/Color").get("Color")
    pc = vis.find("PerspectiveCamera")
    cv = [float(pc.find(f"CameraViewPoint/{k}").text) for k in "XYZ"]
    cd = [float(pc.find(f"CameraDirection/{k}").text) for k in "XYZ"]
    cu = [float(pc.find(f"CameraUpVector/{k}").text) for k in "XYZ"]
    fov = float(pc.find("FieldOfView").text)
    plane = vis.find("ClippingPlanes/ClippingPlane")
    pz = float(plane.find("Location/Z").text)
    pdir = [float(plane.find(f"Direction/{k}").text) for k in "XYZ"]
    hints = vis.find("Components/ViewSetupHints")
    cam_used = {"x": cv[0], "y": cv[1], "z": cv[2], "cut_z": pz}

    W, H = WIDTH_MM, 104.0
    s = Sheet(H)
    img = 96.0
    x_img, y_img = 2.0, 6.0
    s.text(x_img, 1.2, "BIM viewer opened at the topic's viewpoint", size=FS_SMALL, weight="bold", color=MUTED)
    ax = s.fig.add_axes([x_img / W, 1 - (y_img + img) / H, img / W, img / H])
    r = _render_viewpoint(ax, ctx, cam_used, gid, colour)
    proj = r["project"]
    loc = ctx["locations"]["O2"]
    ox, oy = ctx["origin"]
    # annotations (figure aids, not part of the viewer image)
    ann = dict(fontsize=FS_SMALL, color=INK, family=FONT, parse_math=False, zorder=8,
               bbox=dict(boxstyle="round,pad=0.25", fc="white", ec="none", alpha=0.9))
    sx, sy = proj(loc["centroid"][0] + ox, loc["centroid"][1] + oy, 154.2)
    ax.annotate(f"IfcOpeningElement {loc['location_id']}\nselected, coloured {colour.upper()}", xy=(sx, sy),
                xytext=(sx + 0.30, sy + 0.55), arrowprops=dict(arrowstyle="-", color=INK, lw=0.6), **ann)
    rooms = {sp["name"]: sp for sp in ctx["plan"]["spaces"]}
    for name in (loc["containing_space"]["name"],):
        sp = rooms[name]
        px = sum(p[0] for p in sp["polygon"]) / len(sp["polygon"])
        py = sum(p[1] for p in sp["polygon"]) / len(sp["polygon"])
        ux, uy = proj(px + ox, py + oy, 154.2)
        ax.text(ux - 0.05, uy - 0.30, f"{sp['long_name']} {sp['name']}", ha="center", **ann)
    ax.text(-0.97, -0.97, f"perspective, FOV {fov:g}°, looking down; section at +{pz:.2f} m",
            ha="left", va="bottom", **ann)
    # north arrow (camera up vector = +Y = north)
    ax.add_patch(FancyBboxPatch((-0.97, 0.66), 0.17, 0.31, boxstyle="round,pad=0.0,rounding_size=0.03",
                                fc="white", ec="none", alpha=0.9, zorder=7))
    ax.annotate("", xy=(-0.885, 0.95), xytext=(-0.885, 0.79),
                arrowprops=dict(arrowstyle="-|>", color=INK, lw=1.0), zorder=8)
    ax.text(-0.885, 0.72, "N", ha="center", va="center", fontsize=FS_SMALL, fontweight="bold", color=INK,
            family=FONT, zorder=8)

    # BCF fields panel
    x_p = x_img + img + 4.0
    w_p = W - x_p - 2.0
    y = 1.2
    s.rect(x_p, y, w_p, H - 2.4, fc=PANEL, ec=EDGE, lw=0.6, r=1.4)
    xx = x_p + 2.0
    ww = w_p - 4.0
    y += 1.8

    def head(t):
        nonlocal y
        s.text(xx, y, t, size=FS, weight="bold")
        y += line_h(FS) + 0.8

    def row(k, v, mono=False, chip=None):
        nonlocal y
        s.text(xx, y, k, size=FS_SMALL, color=MUTED)
        y += line_h(FS_SMALL)
        if chip:
            s.chip(xx, y, v, fc=chip, fg=text_on(chip), size=FS_SMALL)
            y += FS_SMALL * PT_MM * 1.55 + 1.2
            return
        _, hh = s.text(xx, y, v, size=FS_SMALL, wrap_mm=ww)
        y += hh + 1.1

    head("BCF 2.1 topic (markup.bcf)")
    row("Title", topic.find("Title").text)
    row("TopicType / TopicStatus", f"{topic.get('TopicType')} / {topic.get('TopicStatus')}")
    prio = topic.find("Priority").text
    row("Priority", f"{prio} {ck['priority']['levels'][prio]['label']}", chip=priority_colours()[prio])
    row("Labels", ", ".join(lab.text for lab in topic.findall("Labels")))
    desc = topic.find("Description").text.split("\n")
    excerpt = desc[0].replace("Finding: ", "") + " " + next(d for d in desc if d.startswith("BIM context")) \
        .replace("BIM context: ", "BIM: ").split("; room entered")[0]
    row("Description (excerpt)", excerpt)
    y += 0.6
    head("Viewpoint (viewpoint.bcfv)")
    row("Selection IfcGuid", gid)
    row("Coloring", f"{colour.upper()} (status colour) · OpeningsVisible = {hints.get('OpeningsVisible')}")
    row("PerspectiveCamera (world, m)",
        f"({cv[0]:.2f}, {cv[1]:.2f}, {cv[2]:.2f})\ndirection ({cd[0]:g}, {cd[1]:g}, {cd[2]:g}) · "
        f"up ({cu[0]:g}, {cu[1]:g}, {cu[2]:g}) · FOV {fov:g}°")
    row("ClippingPlane", f"z = {pz:.2f} m, direction ({pdir[0]:g}, {pdir[1]:g}, {pdir[2]:g}): "
                         "everything above is hidden")
    return s.save(out, "fig_bcf_viewpoint")


# ----------------------------------------------------------------------------- figure 7: IDS
IDS_NS = {"ids": "http://standards.buildingsmart.org/IDS", "xs": "http://www.w3.org/2001/XMLSchema"}
IFC_PRETTY = {"IFCBUILDINGSTOREY": "IfcBuildingStorey", "IFCSPACE": "IfcSpace", "IFCOPENINGELEMENT": "IfcOpeningElement",
              "IFCSTAIR": "IfcStair", "IFCSLAB": "IfcSlab"}


def _ids_value(el) -> str:
    if el is None:
        return ""
    sv = el.find("ids:simpleValue", IDS_NS)
    if sv is not None:
        return sv.text or ""
    r = el.find("xs:restriction", IDS_NS)
    if r is None:
        return ""
    b = {c.tag.split("}")[1]: c.get("value") for c in r}
    lo = ("(" + b["minExclusive"]) if "minExclusive" in b else (("[" + b["minInclusive"]) if "minInclusive" in b else "")
    hi = (b["maxExclusive"] + ")") if "maxExclusive" in b else ((b["maxInclusive"] + "]") if "maxInclusive" in b else "")
    if lo and hi:
        return f"in {lo},\u00a0{hi}"
    if lo:
        return ("> " if lo[0] == "(" else "\u2265 ") + lo[1:]
    if hi:
        return ("< " if hi[-1] == ")" else "\u2264 ") + hi[:-1]
    if "pattern" in b:
        return f"~ {b['pattern']}"
    return " | ".join(c.get("value") for c in r if c.tag.endswith("enumeration"))


def _ids_facets(el) -> List[str]:
    out = []
    for f in el:
        tag = f.tag.split("}")[1]
        if tag == "entity":
            name = _ids_value(f.find("ids:name", IDS_NS))
            pt = _ids_value(f.find("ids:predefinedType", IDS_NS))
            out.append(IFC_PRETTY.get(name, name) + (f" ({pt})" if pt else ""))
        elif tag == "attribute":
            n = _ids_value(f.find("ids:name", IDS_NS))
            v = _ids_value(f.find("ids:value", IDS_NS))
            out.append(f"{n} = {v}" if v and not v.startswith(("~", ">", "<", "in ", "≥", "≤")) else
                       (f"{n} {v}" if v else f"{n} present"))
        elif tag == "property":
            ps = _ids_value(f.find("ids:propertySet", IDS_NS))
            bn = _ids_value(f.find("ids:baseName", IDS_NS))
            v = _ids_value(f.find("ids:value", IDS_NS))
            unit = " m\u00b2" if "Area" in bn else (" m" if bn in ("Width", "Height", "Depth", "Length") else "")
            out.append(f"{ps}.{bn}" + (f" {v}{unit.replace(' ', chr(160))}" if v else " present"))
        elif tag == "partOf":
            rel = f.get("relation", "")
            ent = f.find("ids:entity", IDS_NS)
            name = IFC_PRETTY.get(_ids_value(ent.find("ids:name", IDS_NS)), "")
            pt = _ids_value(ent.find("ids:predefinedType", IDS_NS))
            verb = {"IFCRELAGGREGATES": "aggregated in", "IFCRELCONTAINEDINSPATIALSTRUCTURE": "contained in",
                    "IFCRELVOIDSELEMENT IFCRELFILLSELEMENT": "voids"}.get(rel, rel.lower())
            out.append(f"{verb} {name}" + (f" ({pt})" if pt else ""))
    return out


def fig_ids(out: Path) -> List[Path]:
    root = ET.parse(DATA / "requirements.ids").getroot()
    specs = root.findall(".//ids:specification", IDS_NS)
    res = ids_results()
    muts = {"r2_longname": ids_results("r2_longname"), "stair_guid": ids_results("stair_guid")}
    rows = []
    for sp in specs:
        name = sp.get("name")
        ident = sp.get("identifier") or name.split(" ")[0]
        short = name[len(ident):].strip()
        app = _ids_facets(sp.find("ids:applicability", IDS_NS))
        req = _ids_facets(sp.find("ids:requirements", IDS_NS)) if sp.find("ids:requirements", IDS_NS) is not None \
            else []
        rows.append((ident, short, "; ".join(app), "; ".join(req), res[ident]))
    W = WIDTH_MM
    cols = [("ID", 14.0), ("Specification", 39.0), ("Applies to", 42.0), ("Requirements", 49.0), ("Result", 22.0)]
    xs = [2.0]
    for _, w in cols[:-1]:
        xs.append(xs[-1] + w)
    pad = 1.2
    y = 1.5
    head_h = line_h(FS) + 2 * pad
    lay = []
    yy = y + head_h
    for r in rows:
        texts = (r[0], r[1], r[2], r[3])
        h = max(text_block_h(t, w - 2 * pad, FS_SMALL, "bold" if i == 0 else "normal")
                for i, (t, (_, w)) in enumerate(zip(texts, cols[:4])))
        h = max(h, FS_SMALL * PT_MM * 1.55) + 2 * pad
        lay.append((r, yy, h))
        yy += h
    table_bottom = yy
    # mutation inset: each change on its own in-memory copy of the model
    changes = [("R2 (CORRIDOR-B): LongName removed", "r2_longname"),
               ("6/F stair re-created (new GlobalId)", "stair_guid")]
    inset_rows = []
    for text, key in changes:
        r = muts[key]
        fails = [k for k, v in r.items() if not v["status"]]
        chips = []
        for k in fails:
            v = r[k]
            chips.append(f"{k} FAIL " + ("(no element)" if v["applicable"] == 0 else
                                         f"{v['applicable'] - v['failed']}/{v['applicable']}"))
        inset_rows.append((text, chips, len(r) - len(fails)))
    chip_h = FS_SMALL * PT_MM * 1.55
    inset_h = 2 * 1.5 + line_h(FS) + 1.0 + len(inset_rows) * (chip_h + 1.6) + line_h(FS_SMALL) + 0.5
    total_h = table_bottom + 3.0 + inset_h + 1.5
    s = Sheet(total_h)
    # header
    s.rect(xs[0], y, sum(w for _, w in cols), head_h, fc=INK, ec=INK, lw=0, r=0.8)
    for (t, w), x in zip(cols, xs):
        s.text(x + pad, y + head_h / 2, t, size=FS, weight="bold", color="white", va="center_baseline")
    for i, (r, y0, h) in enumerate(lay):
        if i % 2 == 0:
            s.ax.add_patch(Rectangle((xs[0], y0), sum(w for _, w in cols), h, fc=PANEL, ec="none", zorder=0))
        ident, short, app, req, rr = r
        for j, (t, x, (_, w)) in enumerate(zip((ident, short, app, req), xs, cols)):
            s.text(x + pad, y0 + pad, t, size=FS_SMALL, weight="bold" if j == 0 else "normal", wrap_mm=w - 2 * pad)
        ok = rr["status"]
        label = f"{'PASS' if ok else 'FAIL'} {rr['applicable'] - rr['failed']}/{rr['applicable']}"
        s.chip(xs[4] + pad, y0 + pad, label, fc=STATUS["Safe"] if ok else STATUS["Hazard"], size=FS_SMALL)
    s.ax.plot([xs[0], xs[0] + sum(w for _, w in cols)], [table_bottom, table_bottom], color=EDGE, lw=0.6)
    n_pass = sum(v["status"] for v in res.values())
    # inset
    yi = table_bottom + 3.0
    s.rect(2.0, yi, W - 4.0, inset_h, fc=WHITE, ec=EDGE, lw=0.6, r=1.2)
    s.text(4.0, yi + 1.5, f"Model as delivered: {n_pass}/{len(res)} specifications pass (IfcTester). "
                          "Mutation tests, each on a copy of the model:", size=FS, weight="bold")
    yr = yi + 1.5 + line_h(FS) + 1.0
    for text, chips, n_ok in inset_rows:
        s.text(4.0, yr + chip_h / 2, "\u2022 " + text, size=FS_SMALL, va="center_baseline")
        s.text(66.0, yr + chip_h / 2, "\u2192", size=FS_SMALL, color=MUTED, va="center_baseline")
        xc = 71.0
        for c in chips:
            w, _ = s.chip(xc, yr, c, fc=STATUS["Hazard"], size=FS_SMALL)
            xc += w + 1.2
        s.text(xc + 0.8, yr + chip_h / 2, f"other {n_ok} pass", size=FS_SMALL, color=MUTED, va="center_baseline")
        yr += chip_h + 1.6
    s.text(4.0, yr, "scripts/check_ids.py exits with code 1 when any specification fails.", size=FS_SMALL,
           color=MUTED)
    return s.save(out, "fig_ids")


FIGURES = {
    "fig_architecture": fig_architecture,
    "fig_bim_workflow": fig_bim_workflow,
    "fig_data_interfaces": fig_data_interfaces,
    "fig_traceability": fig_traceability,
    "fig_priority": fig_priority,
    "fig_bcf_viewpoint": fig_bcf_viewpoint,
    "fig_ids": fig_ids,
}


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default=str(DEFAULT_OUT))
    p.add_argument("--only", nargs="*", help="figure names to build (default: all)")
    a = p.parse_args(argv)
    out = Path(a.out)
    names = a.only or list(FIGURES)
    unknown = [n for n in names if n not in FIGURES]
    if unknown:
        print(f"unknown figure(s): {unknown}; available: {list(FIGURES)}")
        return 2
    written, skipped = [], []
    with matplotlib.rc_context(RC):
        for n in names:
            t0 = time.perf_counter()
            try:
                files = FIGURES[n](out)
            except _Skip as exc:
                skipped.append((n, str(exc)))
                print(f"skip {n}: {exc}")
                continue
            written += files
            print(f"{n}: {', '.join(f.name for f in files)} ({time.perf_counter() - t0:.1f} s)")
    print(f"{len(written)} files written to {out}" + (f"; skipped {len(skipped)}" if skipped else ""))
    return 0


class _Skip(Exception):
    """A figure needs an optional tool (ifcopenshell / ifctester) that is not installed."""


if __name__ == "__main__":
    raise SystemExit(main())

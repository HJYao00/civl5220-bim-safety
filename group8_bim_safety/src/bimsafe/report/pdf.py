"""PDF inspection report (reportlab, A4) — SPEC §5.

Layout: header / footer with "Page X of Y" on every page, metadata, status summary,
6/F plan coloured by current status (if :mod:`bimsafe.plan_view` and the BIM context are
available), findings table with a repeating header and colour-coded status cells, one
traceability block per non-Safe current finding, checklist references, human-review
sign-off and limitations. Chinese text uses an embeddable TrueType CJK font when one is found
on the system (Microsoft YaHei / SimHei / SimSun on Windows, WenQuanYi or Droid on Linux,
``BIMSAFE_CJK_FONT`` to override), else the CID font STSong-Light. Symbols that the PDF base
fonts cannot draw (arrows, check marks, emoji) are replaced by ASCII.
"""
from __future__ import annotations

import functools
import io
import logging
import os
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import IO, Any, Union
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (CondPageBreak, Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

from .. import __version__, bimctx
from ..checklist import Checklist
from ..config import MODEL_NAME, STOREY
from ..models import STATUS_HAZARD, STATUS_SAFE, STATUS_VERIFY, Location
from ..presentation import REASON_LABELS, STATUS_COLORS, STATUS_TEXT_COLORS, trace_chain
from ..priority import action_list
from ..regulatory import regulatory_matrix
from ..rules import display_time

log = logging.getLogger(__name__)

CID_FONT = "STSong-Light"
TTF_FONT = "BimsafeCJK"
#: (path, subfont index) candidates for an embeddable CJK TrueType font, tried in order.
CJK_FONT_CANDIDATES: tuple[tuple[str, int], ...] = (
    ("C:/Windows/Fonts/msyh.ttc", 0), ("C:/Windows/Fonts/msyh.ttf", 0), ("C:/Windows/Fonts/simhei.ttf", 0),
    ("C:/Windows/Fonts/simsun.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", 0), ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
    ("/usr/share/fonts/wqy-microhei/wqy-microhei.ttc", 0), ("/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc", 0),
    ("/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf", 0),
    ("/usr/share/fonts/truetype/arphic/uming.ttc", 0),
    ("/Library/Fonts/Arial Unicode.ttf", 0), ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", 0),
)
_ASCII_FOR = {"\u2192": "->", "\u2190": "<-", "\u2194": "<->", "\u21d2": "=>", "\u2713": "OK", "\u2714": "OK",
              "\u2717": "x", "\u2718": "x", "\u2265": ">=", "\u2264": "<=", "\u2248": "~", "\u2260": "!=",
              "\u2010": "-", "\u2011": "-", "\u2212": "-", "\u2610": "[ ]", "\u2611": "[x]", "\u2612": "[x]"}
MARGIN_X, MARGIN_TOP, MARGIN_BOTTOM = 18 * mm, 22 * mm, 20 * mm
CONTENT_W = A4[0] - 2 * MARGIN_X
INK, MUTED, RULE, ZEBRA = colors.HexColor("#212121"), colors.HexColor("#616161"), colors.HexColor("#BDBDBD"), \
    colors.HexColor("#F5F5F5")
ACCENT = colors.HexColor("#1F3A5F")
DEFAULT_TITLE = "Site safety inspection report — HKUST GGT 6/F"
PLAN_WIDTH = 170 * mm  # plan_view layout="report" is drawn 1:1 for this width
_CJK_RUN = re.compile(r"([⺀-鿿豈-﫿＀-￯　-〿]+)")

Target = Union[str, Path, IO[bytes]]


@functools.lru_cache(maxsize=1)
def cjk_font() -> str:
    """Register and return the CJK font name: an embeddable TTF/TTC if available, else STSong-Light."""
    candidates = [(os.environ["BIMSAFE_CJK_FONT"], 0)] if os.environ.get("BIMSAFE_CJK_FONT") else []
    for path, index in candidates + list(CJK_FONT_CANDIDATES):
        if not os.path.isfile(path):
            continue
        try:
            pdfmetrics.registerFont(TTFont(TTF_FONT, path, subfontIndex=index))
            return TTF_FONT
        except Exception as exc:  # e.g. CFF-based OpenType collections are not supported by reportlab
            log.info("CJK font %s not usable: %s", path, exc)
    if CID_FONT not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(CID_FONT))
    return CID_FONT


def pdf_safe(text: str) -> str:
    """Replace characters the base fonts cannot draw (outside cp1252 and CJK) with ASCII; drop emoji."""
    out = []
    for ch in text:
        if _CJK_RUN.match(ch):
            out.append(ch)
            continue
        try:
            ch.encode("cp1252")
            out.append(ch)
        except UnicodeEncodeError:
            out.append(_ASCII_FOR.get(ch, "" if unicodedata.category(ch) in ("So", "Sk", "Cf", "Cs", "Co", "Mn")
                                       else "?"))
    return "".join(out)


def _styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    body = ParagraphStyle("body", parent=base["BodyText"], fontName="Helvetica", fontSize=9, leading=12,
                          textColor=INK, alignment=TA_LEFT)
    return {
        "title": ParagraphStyle("title", parent=body, fontName="Helvetica-Bold", fontSize=18, leading=22,
                                textColor=ACCENT, spaceAfter=2),
        "subtitle": ParagraphStyle("subtitle", parent=body, fontSize=10, textColor=MUTED, spaceAfter=8),
        "h1": ParagraphStyle("h1", parent=body, fontName="Helvetica-Bold", fontSize=12.5, leading=16, textColor=ACCENT,
                             spaceBefore=10, spaceAfter=5, keepWithNext=1),
        "h2": ParagraphStyle("h2", parent=body, fontName="Helvetica-Bold", fontSize=10, leading=13, spaceBefore=6,
                             spaceAfter=3, keepWithNext=1),
        "body": body,
        "small": ParagraphStyle("small", parent=body, fontSize=7.5, leading=9.5),
        "muted": ParagraphStyle("muted", parent=body, fontSize=8, leading=10.5, textColor=MUTED),
        "cell": ParagraphStyle("cell", parent=body, fontSize=7.3, leading=9),
        "cellb": ParagraphStyle("cellb", parent=body, fontName="Helvetica-Bold", fontSize=7.3, leading=9),
        "mono": ParagraphStyle("mono", parent=body, fontName="Courier", fontSize=6.2, leading=8.5),
        "head": ParagraphStyle("head", parent=body, fontName="Helvetica-Bold", fontSize=7.5, leading=9,
                               textColor=colors.white),
        "tile": ParagraphStyle("tile", parent=body, fontName="Helvetica-Bold", fontSize=10, leading=13,
                               textColor=colors.white, alignment=1),
    }


def para(text: Any, style: ParagraphStyle) -> Paragraph:
    """Paragraph with XML escaping, ASCII fallbacks for unsupported symbols and CJK runs in the CJK font."""
    safe = escape(pdf_safe(str(text if text is not None else "")))
    font = cjk_font()
    safe = _CJK_RUN.sub(lambda m: f'<font name="{font}">{m.group(1)}</font>', safe)
    return Paragraph(safe, style)


class _NumberedCanvas(rl_canvas.Canvas):
    """Canvas that draws the header/footer after layout so the footer can say 'Page X of Y'."""

    footer_left = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._pages: list[dict] = []

    def showPage(self) -> None:  # noqa: N802 (reportlab API)
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total = len(self._pages)
        for state in self._pages:
            self.__dict__.update(state)
            self._decorate(total)
            super().showPage()
        super().save()

    def _decorate(self, total: int) -> None:
        w, h = A4
        self.saveState()
        self.setStrokeColor(RULE)
        self.setLineWidth(0.5)
        self.line(MARGIN_X, h - 14 * mm, w - MARGIN_X, h - 14 * mm)
        self.line(MARGIN_X, 13 * mm, w - MARGIN_X, 13 * mm)
        self.setFont("Helvetica-Bold", 8)
        self.setFillColor(ACCENT)
        self.drawString(MARGIN_X, h - 12 * mm, "CIVL 5220 Group 8 · BIM-linked safety inspection")
        self.setFont("Helvetica", 8)
        self.setFillColor(MUTED)
        self.drawRightString(w - MARGIN_X, h - 12 * mm, f"{MODEL_NAME} · {STOREY}")
        self.drawString(MARGIN_X, 9 * mm, self.footer_left)
        self.drawRightString(w - MARGIN_X, 9 * mm, f"Page {self._pageNumber} of {total}")
        self.restoreState()


def _status_cell(status: str, st: dict[str, ParagraphStyle]) -> Paragraph:
    style = ParagraphStyle("sc", parent=st["cellb"], textColor=colors.HexColor(STATUS_TEXT_COLORS.get(status, "#FFFFFF")))
    return para(status, style)


def _grid(data: list[list[Any]], widths: list[float], header: bool = True, zebra: bool = True,
          extra: list[tuple] | None = None) -> Table:
    t = Table(data, colWidths=widths, repeatRows=1 if header else 0, hAlign="LEFT")
    cmds: list[tuple] = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.25, RULE),
                         ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                         ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5)]
    if header:
        cmds.append(("BACKGROUND", (0, 0), (-1, 0), ACCENT))
    if zebra:
        cmds += [("BACKGROUND", (0, r), (-1, r), ZEBRA) for r in range(2 if header else 1, len(data), 2)]
    t.setStyle(TableStyle(cmds + (extra or [])))
    return t


def _metadata(run: Any, ctx: dict | None, checklist: Checklist, data_source: str, agent_provider: str,
              generated: datetime, st: dict) -> Table:
    meta = bimctx.context_metadata(ctx)
    rows = [
        ("Model file", meta["source_ifc"] or MODEL_NAME), ("Storey", meta["storey"] or STOREY),
        ("IFC schema", meta["ifc_schema"] or "IFC2X3"),
        ("BIM context", f"generated {meta['generated_at']}" if meta["generated_at"] else "not available"),
        ("Data source", data_source or "-"), ("Records checked", str(run.summary["total"])),
        ("As-of time", display_time(run.as_of) or "not set (no future / age check)"),
        ("Max record age", f"{run.inputs.get('max_age_hours'):g} h" if run.inputs.get("max_age_hours") else "not set"),
        ("Decision mode", "deterministic rules (bimsafe.rules); the LLM never sets a status"),
        ("LLM free-text interpretation", "on (hazard-only)" if run.inputs.get("llm_interpretation") else "off"),
        ("Agent provider", agent_provider or "none"), ("Checklist version", checklist.version),
        ("Generated", f"{generated:%Y-%m-%d %H:%M} · bimsafe {__version__}"),
    ]
    half = (len(rows) + 1) // 2
    left, right = rows[:half], rows[half:] + [("", "")] * (2 * half - len(rows))
    data = [[para(a, st["cellb"]), para(b, st["cell"]), para(c, st["cellb"]), para(d, st["cell"])]
            for (a, b), (c, d) in zip(left, right)]
    return _grid(data, [28 * mm, 59 * mm, 28 * mm, CONTENT_W - 115 * mm], header=False)


def _tiles(run: Any, st: dict) -> Table:
    cur = run.summary["current_by_status"]
    order = (STATUS_HAZARD, STATUS_VERIFY, STATUS_SAFE)
    cells = []
    for s in order:
        style = ParagraphStyle("t", parent=st["tile"], textColor=colors.HexColor(STATUS_TEXT_COLORS[s]))
        cells.append(para(f"{cur.get(s, 0)}  {s}", style))
    t = Table([cells], colWidths=[CONTENT_W / 3] * 3, rowHeights=[11 * mm])
    t.setStyle(TableStyle([("BACKGROUND", (i, 0), (i, 0), colors.HexColor(STATUS_COLORS[s])) for i, s in enumerate(order)]
                          + [("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LINEAFTER", (0, 0), (1, 0), 3, colors.white)]))
    return t


def _location_table(run: Any, registry: dict[str, Location] | None, st: dict) -> Table:
    data = [[para(h, st["head"]) for h in ("Location", "Registry name", "IFC GlobalId", "Current status")]]
    extra = []
    for i, (loc_id, status) in enumerate(run.location_status.items(), start=1):
        loc = (registry or {}).get(loc_id)
        data.append([para(loc_id, st["cellb"]), para(loc.name if loc else "", st["cell"]),
                     para(loc.element_id if loc else "", st["mono"]), _status_cell(status, st)])
        extra.append(("BACKGROUND", (3, i), (3, i), colors.HexColor(STATUS_COLORS.get(status, "#9E9E9E"))))
    return _grid(data, [18 * mm, 72 * mm, 44 * mm, CONTENT_W - 134 * mm], zebra=False, extra=extra)


def id_column_width(ids: list[str], font: str = "Helvetica-Bold", size: float = 7.3) -> float:
    """Width that fits the longest inspection ID on one line (11–26 mm incl. padding)."""
    widest = max((stringWidth(pdf_safe(i), font, size) for i in ids), default=0.0)
    return min(max(widest + 8, 11 * mm), 26 * mm)


def _chip(text: str, colour: str, st: dict, dark: bool = False) -> Paragraph:
    style = ParagraphStyle("chip", parent=st["cellb"], textColor=colors.HexColor("#212121" if dark else "#FFFFFF"))
    return para(text, style)


def _priority_colours(checklist: Checklist) -> dict[str, str]:
    return {k: v.get("colour", "#9E9E9E") for k, v in checklist.priority_levels().items()}


def _priority_table(run: Any, checklist: Checklist, st: dict) -> Table | Paragraph:
    """Rank, priority, location, GlobalId, why (BIM numbers), action, response time — sorted by rank."""
    rows = action_list(run.findings, checklist)
    if not rows:
        return para("No open items: every current record is Safe.", st["body"])
    heads = ("#", "Priority", "Record / location", "IFC GlobalId", "Why (BIM context)", "Action", "Response")
    widths = [7 * mm, 17 * mm, 28 * mm, 31 * mm, 46 * mm, 19 * mm, CONTENT_W - 148 * mm]
    colours = _priority_colours(checklist)
    data = [[para(h, st["head"]) for h in heads]]
    extra = []
    for i, r in enumerate(rows, start=1):
        loc = r.get("location_id") or "(missing)"
        data.append([para(str(r["rank"]), st["cellb"]),
                     _chip(f"{r['priority']} {r.get('priority_label', '')}", colours.get(r["priority"], "#9E9E9E"), st,
                           dark=r["priority"] == "P3"),
                     para(f"{r['inspection_id']} · {loc}" + (f" · {r['location_name']}" if r.get("location_name") else ""),
                          st["cell"]),
                     para(r.get("element_id") or "-", st["mono"]), para(r.get("priority_reason", ""), st["cell"]),
                     para(r["action_code"].replace("_", " "), st["cell"]), para(r.get("response", ""), st["cell"])])
        extra.append(("BACKGROUND", (1, i), (1, i), colors.HexColor(colours.get(r["priority"], "#9E9E9E"))))
    return _grid(data, widths, zebra=True, extra=extra)


def _matrix_table(checklist: Checklist, st: dict) -> Table:
    """Compact regulatory matrix: rule, condition, status, priority, clause, action."""
    heads = ("Rule", "Recorded condition", "Status", "Priority", "Clause", "Action")
    widths = [16 * mm, 58 * mm, 22 * mm, 26 * mm, 32 * mm, CONTENT_W - 154 * mm]
    data = [[para(h, st["head"]) for h in heads]]
    extra = []
    for i, r in enumerate(regulatory_matrix(checklist), start=1):
        data.append([para(r["rule"], st["cellb"]), para(r["condition"], st["cell"]),
                     _status_cell(r["status"], st), para(r["priority"], st["cell"]), para(r["clause"], st["small"]),
                     para(r["action"].split(":")[0].replace("_", " "), st["cell"])])
        extra.append(("BACKGROUND", (2, i), (2, i), colors.HexColor(STATUS_COLORS.get(r["status"], "#9E9E9E"))))
    return _grid(data, widths, zebra=True, extra=extra)


def _findings_table(findings: list[dict], st: dict, checklist: Checklist | None = None) -> Table:
    heads = ("ID", "Location", "IFC GlobalId", "Status", "Prio", "Reason", "Item", "Action", "Current")
    id_w = id_column_width([f["inspection_id"] for f in findings])
    extra = id_w - 11 * mm  # taken from the Location and Reason columns
    widths = [id_w, 26 * mm - extra * 0.6, 33 * mm, 21 * mm, 10 * mm, 24 * mm - extra * 0.4, 12 * mm, 22 * mm,
              CONTENT_W - 159 * mm]
    colours = _priority_colours(checklist) if checklist else {}
    data = [[para(h, st["head"]) for h in heads]]
    extra = []
    id_style = ParagraphStyle("id", parent=st["cellb"], splitLongWords=0)
    grey = ParagraphStyle("grey", parent=st["cell"], textColor=MUTED)
    for i, f in enumerate(findings, start=1):
        cs = st["cell"] if f.get("is_current", True) else grey
        loc = f.get("location_id") or "(missing)"
        loc_txt = f"{loc} · {f['location_name']}" if f.get("location_name") else (
            f"{loc} (not in registry)" if f.get("location_id") else loc)
        prio = f.get("priority") or "-"
        data.append([para(f["inspection_id"], id_style), para(loc_txt, cs), para(f.get("element_id") or "-", st["mono"]),
                     _status_cell(f["status"], st),
                     _chip(prio, colours.get(prio, "#9E9E9E"), st, dark=prio == "P3") if prio != "-" else para("-", cs),
                     para(REASON_LABELS.get(f["reason_code"], f["reason_code"]), cs),
                     para(f.get("checklist_id") or "-", cs), para(f["action_code"].replace("_", " "), cs),
                     para("yes" if f.get("is_current", True) else f"by {f.get('superseded_by')}", cs)])
        extra.append(("BACKGROUND", (3, i), (3, i), colors.HexColor(STATUS_COLORS.get(f["status"], "#9E9E9E"))))
        if prio != "-":
            extra.append(("BACKGROUND", (4, i), (4, i), colors.HexColor(colours.get(prio, "#9E9E9E"))))
    return _grid(data, widths, extra=extra)


def _detail_block(f: dict, registry: dict[str, Location], checklist: Checklist, ctx: dict | None, st: dict,
                  lead: list | None = None) -> KeepTogether:
    """Coloured title bar + traceability table, kept on one page (with an optional leading heading)."""
    color = colors.HexColor(STATUS_COLORS.get(f["status"], "#9E9E9E"))
    title = f"{f['inspection_id']} — {f['status']} — {f.get('location_id') or 'no location'}" + (
        f" · {f['location_name']}" if f.get("location_name") else "")
    head = Table([[para(title, ParagraphStyle("dh", parent=st["h2"], spaceBefore=0, spaceAfter=0,
                                              textColor=colors.HexColor(STATUS_TEXT_COLORS.get(f["status"], "#FFFFFF"))))]],
                 colWidths=[CONTENT_W])
    head.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), color), ("LEFTPADDING", (0, 0), (-1, -1), 5),
                              ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    rows = [[para(k, st["cellb"]), para(v, st["cell"])] for k, v in trace_chain(f, registry, checklist, ctx, brief=True)]
    body = _grid(rows, [30 * mm, CONTENT_W - 30 * mm], header=False, zebra=True,
                 extra=[("BOX", (0, 0), (-1, -1), 0.5, color)])
    return KeepTogether((lead or []) + [head, body, Spacer(1, 5 * mm)])


def _checklist_section(checklist: Checklist, st: dict) -> list:
    out: list = []
    for cid in checklist.item_ids():
        item = checklist.item(cid)
        block = [para(f"{cid} · {item.get('title', '')}", st["h2"]),
                 para(f"Requirement: {item.get('requirement', '')}", st["body"]),
                 para(f"Decision rule: {item.get('decision_rule', '')}", st["muted"])]
        for s in item.get("sources", []):
            block.append(para(f"• {s.get('ref')}: {s.get('title')} — {s.get('section')}. {s.get('url')}", st["small"]))
        out.append(KeepTogether(block + [Spacer(1, 3 * mm)]))
    return out


def _signoff(st: dict) -> Table:
    box = '<font name="Courier-Bold">[&nbsp;&nbsp;]</font>'
    outcome = Paragraph("&nbsp;&nbsp;&nbsp;".join(f"{box} {t}" for t in (
        "Findings confirmed", "Actions issued to site", "Re-inspection scheduled", "Corrections requested")), st["cell"])
    data = [[para("Reviewed by (name, role)", st["cellb"]), para("", st["cell"]), para("Date", st["cellb"]), para("", st["cell"])],
            [para("Signature", st["cellb"]), para("", st["cell"]), para("Site / permit ref.", st["cellb"]), para("", st["cell"])],
            [para("Review outcome", st["cellb"]),
             outcome, "", ""],
            [para("Comments", st["cellb"]), para("", st["cell"]), "", ""]]
    t = Table(data, colWidths=[32 * mm, 70 * mm, 28 * mm, CONTENT_W - 130 * mm],
              rowHeights=[11 * mm, 11 * mm, 9 * mm, 22 * mm])
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, RULE), ("SPAN", (1, 2), (3, 2)), ("SPAN", (1, 3), (3, 3)),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"), ("BACKGROUND", (0, 0), (0, -1), ZEBRA),
                           ("BACKGROUND", (2, 0), (2, 1), ZEBRA)]))
    return t


def _plan_section(png: bytes, st: dict) -> list:
    """The plan at the print width of plan_view's report layout (170 mm), on its own page section."""
    img = Image(io.BytesIO(png))
    width = min(PLAN_WIDTH, CONTENT_W)
    max_h = A4[1] - MARGIN_TOP - MARGIN_BOTTOM - 22 * mm
    scale = min(width / img.imageWidth, max_h / img.imageHeight)
    img.drawWidth, img.drawHeight = img.imageWidth * scale, img.imageHeight * scale
    return [CondPageBreak(img.drawHeight + 14 * mm), para("6/F plan coloured by current status", st["h1"]), img,
            para("Generated from the IFC model via the cached BIM context; colours as in the tables "
                 "(grey = no record).", st["muted"])]


def _default_registry() -> dict[str, Location]:
    """The project registry when the caller passes none (findings stay traceable); {} if unreadable."""
    try:
        from ..config import REGISTRY_CSV
        from ..registry import load_registry

        return load_registry(REGISTRY_CSV)
    except Exception as exc:  # the report still renders from the finding fields
        log.info("default registry not available: %s", exc)
        return {}


def export_pdf(run: Any, ctx: dict | None, checklist: Checklist, out_path: Target, title: str = DEFAULT_TITLE,
               reviewer_block: bool = True, registry: dict[str, Location] | None = None, data_source: str = "",
               agent_provider: str = "", plan_png: bytes | None = None, generated: datetime | None = None
               ) -> Union[Path, IO[bytes]]:
    """Write the inspection report PDF and return its path (or the given binary buffer)."""
    cjk_font()
    st = _styles()
    generated = generated or datetime.now()
    registry = registry or _default_registry()
    findings = [f.to_dict() for f in run.findings]
    story: list = [para(title, st["title"]),
                   para("Supplied inspection records checked against the 6/F BIM location registry and the site-safety "
                        "checklist. Prepared for review by a competent person.", st["subtitle"]),
                   _metadata(run, ctx, checklist, data_source, agent_provider, generated, st),
                   para("Summary of current records", st["h1"]), _tiles(run, st), Spacer(1, 2 * mm),
                   para(f"All records: {run.summary['total']} ({', '.join(f'{v} {k}' for k, v in run.summary['by_status'].items())}); "
                        f"{run.summary['superseded']} superseded by a later record for the same location. "
                        "Counts above are current records only.", st["muted"]),
                   para("Priority action list", st["h1"]),
                   para("Current open items ranked by the deterministic priority rules (checklist.json v"
                        f"{checklist.version.split()[0]}): P1 Immediate, P2 Urgent, P3 Verify, P4 Record. "
                        + checklist.priority_info().get("ranking", ""), st["muted"]),
                   Spacer(1, 1.5 * mm), _priority_table(run, checklist, st),
                   para("Location status (worst current finding per registry location)", st["h2"]),
                   _location_table(run, registry, st)]
    png = plan_png if plan_png is not None else bimctx.plan_png(ctx, run.location_status, layout="report", dpi=200)
    if png:
        story += _plan_section(png, st)
    story += [para("Findings", st["h1"]), _findings_table(findings, st, checklist)]
    open_items = [f for f in findings if f.get("is_current", True) and f["status"] != STATUS_SAFE]
    if open_items:
        heading = [para("Open items — traceability and required action", st["h1"])]
        ordered = sorted(open_items, key=lambda f: (not f.get("rank"), f.get("rank") or 0,
                                                    f["status"] != STATUS_HAZARD, findings.index(f)))
        story += [_detail_block(f, registry, checklist, ctx, st, lead=heading if i == 0 else None)
                  for i, f in enumerate(ordered)]
    story += [CondPageBreak(60 * mm), para("Regulatory traceability matrix", st["h1"]),
              para("Rule -> recorded condition -> status -> priority -> clause -> action, generated from checklist.json "
                   "(full version with requirements and URLs: docs/REGULATORY_MATRIX.md).", st["muted"]),
              Spacer(1, 1.5 * mm), _matrix_table(checklist, st)]
    story += [CondPageBreak(60 * mm), para("Checklist references", st["h1"]), para(checklist.jurisdiction_note, st["muted"]),
              Spacer(1, 2 * mm)] + _checklist_section(checklist, st)
    if reviewer_block:
        story += [CondPageBreak(75 * mm), para("Human review and sign-off", st["h1"]),
                  para("This report supports, and does not replace, the competent person's inspection. No action is closed "
                       "until it has been verified on site.", st["muted"]), Spacer(1, 2 * mm), _signoff(st)]
    story += [para("Limitations", st["h1"]), para(
        "Statuses are decided by deterministic rules from the supplied records only; the tool does not inspect the site, "
        "read photographs or certify legal compliance. Missing, unclear, stale, unmatched or contradictory records are "
        "reported as Verification Required, never as Safe. BIM context is derived from the IFC model and may differ from "
        "the as-built site. The sample records used in the course project are simulated.", st["body"])]
    canvas_cls = type("Canvas", (_NumberedCanvas,), {"footer_left": f"Generated {generated:%Y-%m-%d %H:%M} · "
                                                                    "deterministic rules · human review required"})
    target = out_path if hasattr(out_path, "write") else Path(out_path)
    if isinstance(target, Path):
        target.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(target if not isinstance(target, Path) else str(target), pagesize=A4,
                            leftMargin=MARGIN_X, rightMargin=MARGIN_X, topMargin=MARGIN_TOP, bottomMargin=MARGIN_BOTTOM,
                            title=title, author="bimsafe (CIVL 5220 Group 8)", subject="Site safety inspection report")
    doc.build(story, canvasmaker=canvas_cls)
    return target


def pdf_bytes(run: Any, ctx: dict | None, checklist: Checklist, **kwargs: Any) -> bytes:
    """The report as bytes (for download buttons)."""
    buf = io.BytesIO()
    export_pdf(run, ctx, checklist, buf, **kwargs)
    return buf.getvalue()

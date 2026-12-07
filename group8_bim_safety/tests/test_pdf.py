"""PDF report: builds with and without BIM context, page numbering, repeated table header, CJK text."""
from __future__ import annotations

import io
from datetime import datetime

import pytest

from bimsafe.pipeline import run_inspection
from bimsafe.report.pdf import export_pdf, pdf_bytes

pypdf = pytest.importorskip("pypdf")


def _text(data: bytes) -> list[str]:
    return [p.extract_text() or "" for p in pypdf.PdfReader(io.BytesIO(data)).pages]


def _png() -> bytes:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(4, 2.5))
    ax.plot([0, 1], [0, 1])
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def test_core_report_without_context(core_records, registry, checklist, tmp_path):
    run = run_inspection(core_records, registry, checklist)
    out = export_pdf(run, None, checklist, tmp_path / "sub" / "r.pdf", registry=registry, data_source="core.csv")
    data = out.read_bytes()
    assert data.startswith(b"%PDF")
    pages = _text(data)
    assert len(pages) >= 2 and f"Page 1 of {len(pages)}" in pages[0]
    full = "\n".join(pages)
    assert full.index("Priority action list") < full.index("Location status")  # right after the summary
    for needle in ("Site safety inspection report", "T02", "1aPabvCjuwvjd5BzrGiGeB", "Open items", "FO-01",
                   "Human review and sign-off", "Limitations", "deterministic rules", "not available",
                   "Priority action list", "P1 Immediate", "Stop access to the area", "Regulatory traceability matrix",
                   "FO-01.M", "REC.TIME"):
        assert needle in full, needle


def test_extended_report_repeats_header_and_renders_chinese(extended_records, registry, checklist, mini_ctx):
    run = run_inspection(extended_records, registry, checklist, as_of=datetime(2026, 11, 21, 18), max_age_hours=24)
    data = pdf_bytes(run, mini_ctx, checklist, registry=registry, plan_png=_png(), agent_provider="offline")
    pages = _text(data)
    table_pages = [p for p in pages if "E1" in p or "E2" in p]
    assert sum("IFC GlobalId" in p for p in table_pages) >= 2  # findings header repeated after a page break
    reader = pypdf.PdfReader(io.BytesIO(data))
    assert any(page.images for page in reader.pages)  # the plan image is embedded
    assert "Test context for R1" in "\n".join(pages)  # R1 (E28 Hazard) is an open item; R2 is Safe


def test_cjk_font_symbols_and_id_column():
    from bimsafe.report.pdf import CID_FONT, TTF_FONT, cjk_font, id_column_width, pdf_safe

    assert cjk_font() in (CID_FONT, TTF_FONT)
    assert pdf_safe("O3 \u2192 R1 \u2713 \u2265 2 m \U0001F6A7 安全") == "O3 -> R1 OK >= 2 m  安全"
    from reportlab.lib.units import mm

    assert id_column_width(["T01"]) == 11 * mm and 11 * mm < id_column_width(["INSP-2026-0001"]) <= 26 * mm


def test_long_ids_and_symbols_build(registry, checklist, make_record):
    rec = make_record("INSP-2026-0001", "O1", observed_condition="covered \u2713 \U0001F6A7", note="盖板完好 \u2192 ok")
    data = pdf_bytes(run_inspection([rec], registry, checklist), None, checklist, registry=registry)
    assert "INSP-2026-0001" in "\n".join(_text(data))


def test_report_without_reviewer_block(core_records, registry, checklist):
    run = run_inspection(core_records, registry, checklist)
    assert "Human review and sign-off" not in "\n".join(_text(pdf_bytes(run, None, checklist, reviewer_block=False)))

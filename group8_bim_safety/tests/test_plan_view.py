"""Tests for bimsafe.plan_view (uses the committed data/bim_context.json; no IfcOpenShell)."""
from __future__ import annotations

import copy
import itertools
from pathlib import Path

import pytest

matplotlib = pytest.importorskip("matplotlib")

from matplotlib.figure import Figure  # noqa: E402

from bimsafe import plan_view as pv  # noqa: E402
from bimsafe.ifc_context import load_bim_context  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
IDS = ["O1", "O2", "O3", "R1", "R2", "R3"]
STATUS_VALUES = ["Safe", "Hazard", "Verification Required", "No record"]


@pytest.fixture(scope="module")
def ctx() -> dict:
    return load_bim_context(ROOT / "data" / "bim_context.json")


def _texts(fig: Figure) -> str:
    out = [t.get_text() for t in fig.texts]
    for ax in fig.axes:
        out += [t.get_text() for t in ax.texts if t.get_visible()]
        out.append(ax.get_title(loc="left"))
    return "\n".join(out)


def test_status_colours_match_spec():
    assert pv.STATUS_COLORS["Safe"] == "#2E7D32"
    assert pv.STATUS_COLORS["Hazard"] == "#C62828"
    assert pv.STATUS_COLORS["Verification Required"] == "#F9A825"
    assert pv.STATUS_COLORS["No record"] == "#616161"  # grey, dark enough for white label text


@pytest.mark.parametrize("raw,expected", [
    ("Safe", "Safe"), ("safe ", "Safe"), ("HAZARD", "Hazard"), ("Verification Required", "Verification Required"),
    ("verify", "Verification Required"), ("No record", "No record"), ("", "No record"), (None, "No record"),
    ("banana", "Verification Required"), ("HAZARDOUS", "Verification Required"),  # unknown -> fail-safe
])
def test_normalize_status(raw, expected):
    assert pv.normalize_status(raw) == expected


# a Latin square: every location sees every status value across the four renders
LATIN = [{lid: STATUS_VALUES[(i + k) % 4] for k, lid in enumerate(IDS)} for i in range(4)]


@pytest.mark.parametrize("statuses", LATIN + [{lid: s for lid in IDS} for s in STATUS_VALUES],
                         ids=[f"latin{i}" for i in range(4)] + [f"all-{s}" for s in STATUS_VALUES])
def test_render_plan_all_status_combinations(ctx, statuses):
    fig = pv.render_plan(ctx, statuses)
    assert isinstance(fig, Figure)
    assert len(fig.axes) == 3  # full plan + details of the two cores with openings
    text = _texts(fig)
    for lid in IDS:
        assert lid in text
    for st in set(statuses.values()):
        assert pv.STATUS_SHORT[pv.normalize_status(st)] in text


def test_plan_png_bytes_sample(ctx, tmp_path):
    st = {"O1": "Safe", "O2": "Hazard", "O3": "Verification Required",
          "R1": "Safe", "R2": "Hazard", "R3": "Verification Required"}
    png = pv.plan_png_bytes(ctx, st, dpi=80)
    assert png.startswith(PNG_MAGIC) and len(png) > 10_000


def test_render_plan_without_statuses_and_with_lowercase_keys(ctx):
    assert isinstance(pv.render_plan(ctx), Figure)
    fig = pv.render_plan(ctx, {"o2": "hazard", " r1 ": "SAFE", "X9": "Hazard"}, highlight="o2", title="T")
    assert "O2  HAZARD" in _texts(fig) and "R1  SAFE" in _texts(fig)


def test_none_ctx_gives_placeholder(ctx):
    fig = pv.render_plan(None, {"O1": "Hazard"})
    assert isinstance(fig, Figure)
    assert "not available" in _texts(fig)
    assert pv.plan_png_bytes(None).startswith(PNG_MAGIC)
    assert pv.crop_png_bytes(None, "O1").startswith(PNG_MAGIC)
    broken = copy.deepcopy(ctx)
    broken.pop("plan")
    assert "not available" in _texts(pv.render_plan(broken))


def test_render_into_existing_axes(ctx):
    fig = Figure(figsize=(6, 4.5))
    ax = fig.add_subplot(111)
    out = pv.render_plan(ctx, {"R2": "Hazard"}, ax=ax, title="Existing axes")
    assert out is fig and len(fig.axes) == 1
    assert "R2  HAZARD" in _texts(fig)


def test_extent_view_without_details(ctx):
    fig = pv.render_plan(ctx, {"O1": "Safe"}, extent=[40, 15, 55, 30])
    assert len(fig.axes) == 1
    x0, x1 = fig.axes[0].get_xlim()
    assert x0 <= 40 and x1 >= 55


@pytest.mark.parametrize("lid", IDS + ["X9", None])
def test_render_crop_every_location(ctx, lid):
    png = pv.crop_png_bytes(ctx, lid, {"O1": "Hazard", "R3": "Verification Required"}, dpi=60)
    assert png.startswith(PNG_MAGIC)


def test_crop_centres_on_location(ctx):
    fig = pv.render_crop(ctx, "O3", size_m=10)
    ax = fig.axes[0]
    cx, cy = ctx["locations"]["O3"]["centroid"][:2]
    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    assert x0 < cx < x1 and y0 < cy < y1
    assert (x0 + x1) / 2 == pytest.approx(cx, abs=0.01)
    assert "O3" in _texts(fig) and "REFUSE RM 602" in _texts(fig)


def test_no_pyplot_state_leaks(ctx):
    plt = pytest.importorskip("matplotlib.pyplot")
    before = set(plt.get_fignums())
    pv.plan_png_bytes(ctx, dpi=50)
    assert set(plt.get_fignums()) == before


def test_labels_do_not_overlap(ctx):
    fig = pv.render_plan(ctx, {"O1": "Safe", "O2": "Hazard", "O3": "Verification Required",
                               "R1": "Safe", "R2": "Hazard", "R3": "Verification Required"})
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    for ax in fig.axes:
        boxes = [a.get_bbox_patch().get_window_extent(renderer) for a in ax.texts
                 if a.get_visible() and a.get_bbox_patch() is not None and a.get_text()[:1] in "OR"
                 and a.get_text()[:2] in IDS]
        for b1, b2 in itertools.combinations(boxes, 2):
            assert not b1.overlaps(b2)


def test_import_does_not_switch_global_backend(tmp_path):
    """Importing / using plan_view must leave the user's backend alone (e.g. Jupyter inline, svg)."""
    import os
    import subprocess
    import sys

    code = ("import sys; sys.path.insert(0, %r)\n"
            "import matplotlib\n"
            "from bimsafe import plan_view as pv\n"
            "from bimsafe.ifc_context import load_bim_context\n"
            "pv.plan_png_bytes(load_bim_context(), dpi=30)\n"
            "print(matplotlib.get_backend())\n") % str(ROOT / "src")
    env = dict(os.environ, MPLBACKEND="svg")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().lower() == "svg"


def test_report_layout_is_print_ready(ctx):
    w_mm, h_mm = pv.report_layout_size_mm(ctx)
    fig = pv.render_plan(ctx, {"O1": "Safe", "O2": "Hazard", "R3": "Verification Required"}, layout="report")
    fw, fh = fig.get_size_inches()
    assert fw * 25.4 == pytest.approx(170.0, abs=0.1) and fh * 25.4 == pytest.approx(h_mm, abs=0.1)
    assert w_mm == 170.0 and 120 < h_mm < 240
    assert len(fig.axes) == 3
    main = fig.axes[0]
    # main plan: status labels only (no room names); every status label >= 7 pt when printed at 170 mm
    for t in main.texts:
        if t.get_bbox_patch() is not None and t.get_text()[:2] in IDS:
            assert t.get_fontsize() >= 7.0
    assert not any(t.get_text().startswith("BEDROOM") for t in main.texts)
    for dax in fig.axes[1:]:
        for t in dax.texts:
            if t.get_visible():
                assert t.get_fontsize() >= 5.0
    for leg in fig.legends:
        assert all(t.get_fontsize() >= 6.5 for t in leg.get_texts())
    png = pv.plan_png_bytes(ctx, layout="report", dpi=100)
    assert png.startswith(PNG_MAGIC)


def test_unknown_layout_rejected(ctx):
    with pytest.raises(ValueError):
        pv.render_plan(ctx, layout="poster")


def test_whole_floor_crop_has_no_room_names(ctx):
    fig = pv.render_crop(ctx, None, statuses={"O1": "Hazard"})
    texts = [t.get_text() for t in fig.axes[0].texts if t.get_visible()]
    assert not any("BEDROOM" in t for t in texts)
    small = pv.render_crop(ctx, "O2", size_m=12)
    assert any("BEDROOM" in t.get_text() for t in small.axes[0].texts if t.get_visible())


def test_minimal_context_renders():
    tiny = {"storey": "6/F", "locations": {"O1": {"ifc_class": "IfcOpeningElement", "centroid": [0.5, 0.5, 0],
                                                  "footprint": [[0.4, 0.4], [0.6, 0.4], [0.6, 0.6]]}},
            "plan": {"spaces": [], "walls": [], "doors": [], "stairs": [], "openings": [], "bounds": [0, 0, 1, 1]}}
    for layout in ("sheet", "report"):
        assert pv.plan_png_bytes(tiny, {"O1": "Hazard"}, dpi=40, layout=layout).startswith(PNG_MAGIC)

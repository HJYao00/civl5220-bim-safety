"""Tests for scripts/make_figures.py (report / slide figure pack in docs/figures/).

Runs the whole script once into a temporary folder (about 15 s with IfcOpenShell and IfcTester;
figures that need them are skipped by the script when they are missing) and checks sizes, SVG
validity, the 7 pt minimum text size, determinism and the README captions.
"""
from __future__ import annotations

import importlib.util
import struct
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

pytest.importorskip("matplotlib")

ROOT = Path(__file__).resolve().parents[1]
FIG_DIR = ROOT / "docs" / "figures"
NEEDS_IFC = {"fig_bim_workflow", "fig_bcf_viewpoint", "fig_ids"}


def _have(*mods: str) -> bool:
    return all(importlib.util.find_spec(m) is not None for m in mods)


def _module():
    spec = importlib.util.spec_from_file_location("make_figures", ROOT / "scripts" / "make_figures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _png_size(p: Path):
    with open(p, "rb") as fh:
        head = fh.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", head[16:24])


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """Run the script once; capture every figure object to inspect its text sizes."""
    mod = _module()
    figs = {}
    orig_save = mod.Sheet.save

    def save(self, outdir, name):
        figs[name] = self.fig
        return orig_save(self, outdir, name)

    mod.Sheet.save = save
    out = tmp_path_factory.mktemp("figures")
    try:
        assert mod.main(["--out", str(out)]) == 0
    finally:
        mod.Sheet.save = orig_save
    return mod, out, figs


def expected_names(mod):
    full = _have("ifcopenshell", "ifctester") and (ROOT / "data" / "model" / "HKUST_GGTv3.ifc").is_file()
    return [n for n in mod.FIGURES if full or n not in NEEDS_IFC]


def test_all_figures_written_png_and_svg(built):
    mod, out, _ = built
    names = expected_names(mod)
    assert {"fig_architecture", "fig_data_interfaces", "fig_traceability", "fig_priority"} <= set(names)
    for n in names:
        png, svg = out / f"{n}.png", out / f"{n}.svg"
        assert png.is_file() and svg.is_file(), n
        w, h = _png_size(png)
        assert abs(w / 300 * 25.4 - 170.0) < 0.5, (n, w)          # 170 mm at 300 dpi
        assert 60 < h / 300 * 25.4 < 250, (n, h)                   # fits an A4 text block
        root = ET.parse(svg).getroot()
        assert root.tag.endswith("svg")


def test_text_is_at_least_7pt(built):
    _, _, figs = built
    import matplotlib.text

    for name, fig in figs.items():
        for t in fig.findobj(matplotlib.text.Text):
            if t.get_visible() and t.get_text().strip():
                assert t.get_fontsize() >= 7.0 - 1e-6, (name, t.get_text()[:40], t.get_fontsize())


def test_output_is_deterministic(tmp_path):
    mod = _module()
    a, b = tmp_path / "a", tmp_path / "b"
    assert mod.main(["--out", str(a), "--only", "fig_priority", "fig_architecture"]) == 0
    assert mod.main(["--out", str(b), "--only", "fig_priority", "fig_architecture"]) == 0
    for f in sorted(a.iterdir()):
        assert f.read_bytes() == (b / f.name).read_bytes(), f.name


def test_unknown_figure_name_rejected(tmp_path):
    assert _module().main(["--out", str(tmp_path), "--only", "fig_nope"]) == 2


def test_numbers_come_from_the_repository():
    mod = _module()
    assert len(mod.tool_names()) >= 7 and "check_inspection_record" in mod.tool_names()
    assert "priority" in mod.finding_fields() and "element_id" in mod.finding_fields()
    f = mod.t02_finding()
    assert (f["inspection_id"], f["location_id"], f["status"], f["priority"]) == ("T02", "O2", "Hazard", "P1")
    assert f["element_id"] == "1aPabvCjuwvjd5BzrGiGeB"
    assert "3.0 m fall to 5/F" in f["priority_reason"]
    assert mod.priority_colours()["P1"].startswith("#")


def test_readme_lists_every_figure():
    readme = (FIG_DIR / "README.md").read_text(encoding="utf-8")
    for n in _module().FIGURES:
        assert f"`{n}`" in readme, n


def test_committed_figures_exist():
    for n in _module().FIGURES:
        assert (FIG_DIR / f"{n}.png").is_file() and (FIG_DIR / f"{n}.svg").is_file(), n

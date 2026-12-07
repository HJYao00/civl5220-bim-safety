"""Tests for data/requirements.ids (IDS 1.0) and scripts/check_ids.py.

The IDS 1.0 XSD (buildingSMART/IDS, Schema/ids.xsd) is vendored in tests/schemas/ids;
validation uses ``allow="local"`` so no network access is needed.
"""
from __future__ import annotations

import csv
import importlib.util
import re
from pathlib import Path

import pytest

xmlschema = pytest.importorskip("xmlschema")

ROOT = Path(__file__).resolve().parents[1]
IDS_PATH = ROOT / "data" / "requirements.ids"
IDS_XSD = ROOT / "tests" / "schemas" / "ids" / "ids.xsd"
IFC_PATH = ROOT / "data" / "model" / "HKUST_GGTv3.ifc"
NS = {"ids": "http://standards.buildingsmart.org/IDS"}


def _have(*mods: str) -> bool:
    return all(importlib.util.find_spec(m) is not None for m in mods)


def _check_ids_module():
    spec = importlib.util.spec_from_file_location("check_ids", ROOT / "scripts" / "check_ids.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_ids_validates_against_ids10_xsd():
    schema = xmlschema.XMLSchema(str(IDS_XSD), allow="local")
    schema.validate(str(IDS_PATH))
    assert schema.version == "1.0.0"


def test_ids_targets_ifc2x3_and_has_identifiers():
    from xml.etree import ElementTree as ET

    root = ET.parse(IDS_PATH).getroot()
    specs = root.findall("ids:specifications/ids:specification", NS)
    assert len(specs) >= 8
    ids_ = [s.get("identifier") for s in specs]
    assert len(set(ids_)) == len(ids_)
    assert all(s.get("ifcVersion") == "IFC2X3" for s in specs)
    # existence checks are expressed with applicability minOccurs=1
    assert all(s.find("ids:applicability", NS).get("minOccurs") == "1" for s in specs)


def test_ids_covers_every_registry_element():
    text = IDS_PATH.read_text(encoding="utf-8")
    with open(ROOT / "data" / "bim_locations.csv", newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        assert f"<ids:simpleValue>{r['element_id']}</ids:simpleValue>" in text, r["location_id"]
    assert "<ids:simpleValue>6/F</ids:simpleValue>" in text
    assert re.search(r"CORRIDOR-\[A-Z\]", text)
    for qto in ("NetFloorArea", "Width", "Height"):
        assert f"<ids:simpleValue>{qto}</ids:simpleValue>" in text


@pytest.mark.skipif(not (_have("ifctester", "ifcopenshell") and IFC_PATH.is_file()),
                    reason="ifctester / ifcopenshell or the IFC model not available")
def test_model_passes_ids(tmp_path):
    mod = _check_ids_module()
    html = tmp_path / "ids_report.html"
    res = mod.run_check(IDS_PATH, IFC_PATH, html, console=False)
    failed = [s["name"] for s in res["specifications"] if not s["status"]]
    assert res["passed"], failed
    assert all(s["applicable"] >= 1 for s in res["specifications"])
    assert html.is_file() and html.stat().st_size > 1000


@pytest.mark.skipif(not (_have("ifctester", "ifcopenshell") and IFC_PATH.is_file()),
                    reason="ifctester / ifcopenshell or the IFC model not available")
def test_ids_detects_a_missing_registry_element(tmp_path):
    """The IDS is not vacuous: a registry GlobalId that is not in the model fails its specification."""
    mod = _check_ids_module()
    broken = tmp_path / "broken.ids"
    broken.write_text(IDS_PATH.read_text(encoding="utf-8").replace("0YWDdPAyLlRBE3flZFFRfw", "0YWDdPAyLlRBE3flZFFRfX"),
                      encoding="utf-8")
    res = mod.run_check(broken, IFC_PATH, None, console=False)
    status = {s["identifier"]: s["status"] for s in res["specifications"]}
    assert status["BIM-07"] is False
    assert not res["passed"]
    assert all(v for k, v in status.items() if k != "BIM-07")


def test_check_ids_main_reports_missing_tools(monkeypatch, capsys):
    import sys

    mod = _check_ids_module()
    monkeypatch.setitem(sys.modules, "ifctester", None)
    assert mod.main(["--quiet", "--html", ""]) == 2
    assert "not installed" in capsys.readouterr().out


@pytest.mark.skipif(not (_have("ifctester", "ifcopenshell") and IFC_PATH.is_file()),
                    reason="ifctester / ifcopenshell or the IFC model not available")
def test_ids_fails_on_a_mutated_model(tmp_path):
    """Change the MODEL (not the IDS): renamed corridor R2 and a re-created 6/F stair must fail."""
    import ifcopenshell
    import ifcopenshell.guid

    model = ifcopenshell.open(str(IFC_PATH))
    model.by_guid("29UWRDDafB_hvUbgmoGFfz").LongName = "LOBBY-B"          # R2 renamed
    model.by_guid("2THaoB6wX1sOD09lVWfkTm").GlobalId = ifcopenshell.guid.new()  # stair deleted / re-created
    broken = tmp_path / "broken.ifc"
    model.write(str(broken))
    res = _check_ids_module().run_check(IDS_PATH, broken, None, console=False)
    status = {s["identifier"]: s["status"] for s in res["specifications"]}
    assert status["BIM-05"] is False and status["BIM-10"] is False
    assert not res["passed"]
    assert all(v for k, v in status.items() if k not in ("BIM-05", "BIM-10")), status


def test_check_ids_missing_model_exit_code(tmp_path, capsys):
    if not _have("ifctester", "ifcopenshell"):
        pytest.skip("ifctester / ifcopenshell not installed")
    mod = _check_ids_module()
    assert mod.main(["--quiet", "--html", "", "--ifc", str(tmp_path / "missing.ifc")]) == 2
    assert "not found" in capsys.readouterr().out

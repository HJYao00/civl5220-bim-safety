"""Tests for bimsafe.report.bcf: BCF 2.1 zip structure, XSD validity, viewpoint and camera.

The official BCF 2.1 XSDs (buildingSMART/BCF-XML, branch release_2_1) are vendored in
tests/schemas/bcf21 so the tests run offline.  Findings are plain dicts with the keys of
Finding.to_dict() (SPEC section 2), built locally so this file does not depend on the
pipeline modules.
"""
from __future__ import annotations

import csv
import datetime as dt
import random
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

xmlschema = pytest.importorskip("xmlschema")

from bimsafe.ifc_context import load_bim_context  # noqa: E402
from bimsafe.report import bcf  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
XSD_DIR = ROOT / "tests" / "schemas" / "bcf21"
CREATED = dt.datetime(2026, 11, 30, 10, 0, 0, tzinfo=dt.timezone.utc)
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

REG = {
    "O1": ("0YWDdPAyLlRBE3flZFFRfw", "IfcOpeningElement", "Floor Opening A (EL/ELV ROOM 604 cable riser)", "floor_opening"),
    "O2": ("1aPabvCjuwvjd5BzrGiGeB", "IfcOpeningElement", "Floor Opening B (EL/ELV ROOM 606 cable riser)", "floor_opening"),
    "O3": ("3MIGBhJnz7nhekFN7v3VOM", "IfcOpeningElement", "Floor Opening C (REFUSE RM 602 refuse chute)", "floor_opening"),
    "R1": ("29UWRDDafB_hvUbgmoGFfw", "IfcSpace", "Access Route A (CORRIDOR-A)", "access_route"),
    "R2": ("29UWRDDafB_hvUbgmoGFfz", "IfcSpace", "Access Route B (CORRIDOR-B)", "access_route"),
    "R3": ("29UWRDDafB_hvUbgmoGFfm", "IfcSpace", "Access Route C (CORRIDOR-C)", "access_route"),
}


def finding(iid: str, lid: str, status: str, **kw) -> dict:
    gid, cls, name, itype = REG.get(lid, ("", "", "", kw.get("issue_type", "")))
    d = {
        "inspection_id": iid, "location_id": lid, "timestamp": "2026-11-21T09:30:00", "issue_type": itype,
        "observed_condition": "uncovered" if status == "Hazard" else "unclear", "note": "",
        "normalized_condition": "uncovered" if status == "Hazard" else "unknown",
        "normalization_method": "exact", "status": status, "reason_code": "OK",
        "finding": f"{name or lid} reported {status.lower()}.",
        "checklist_id": "FO-01" if itype == "floor_opening" else ("AR-01" if itype else ""),
        "checklist_ref": "Cap. 59I r.38B; OSHA 1926.502(i)" if itype == "floor_opening" else "Cap. 59I r.38A",
        "action_code": "install_protection" if status == "Hazard" else "verify_on_site",
        "suggested_action": "Install a secured cover or guard-rail before work continues.",
        "priority": {"Hazard": "High", "Verification Required": "Medium", "Safe": "Low"}[status],
        "floor": "6/F" if gid else "", "element_id": gid, "element_type": cls, "location_name": name,
        "bim_context": "", "is_current": True, "superseded_by": "", "location_matched": bool(gid),
    }
    d.update(kw)
    return d


FINDINGS = [
    finding("T01", "O2", "Hazard"),
    finding("T02", "R2", "Verification Required"),
    finding("T03", "O1", "Safe"),
    finding("T04", "X9", "Verification Required", reason_code="UNMATCHED_LOCATION", element_id="", issue_type=""),
    finding("T05", "R1", "Hazard", is_current=False, superseded_by="T06"),
    finding("T06", "R1", "Safe"),
    finding("T07", "O3", "Verification Required",
            finding="Cover status unclear ¥°å \x0b<&> 未覆盖"),  # odd chars must not break XML
]


@pytest.fixture(scope="module")
def ctx() -> dict:
    return load_bim_context(ROOT / "data" / "bim_context.json")


@pytest.fixture(scope="module")
def schemas() -> dict:
    return {k: xmlschema.XMLSchema(str(XSD_DIR / f"{k}.xsd")) for k in ("markup", "visinfo", "version", "project")}


@pytest.fixture(scope="module")
def bcf_zip(ctx, tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("bcf") / "issues.bcf"
    return bcf.export_bcf(FINDINGS, ctx, out, rng=random.Random(8), created_at=CREATED)


def _topics(z: zipfile.ZipFile) -> dict:
    folders = {}
    for n in z.namelist():
        if "/" in n:
            folders.setdefault(n.split("/")[0], set()).add(n.split("/")[1])
    return folders


def _markup(z, folder) -> ET.Element:
    return ET.fromstring(z.read(f"{folder}/markup.bcf"))


def _vis(z, folder) -> ET.Element:
    return ET.fromstring(z.read(f"{folder}/viewpoint.bcfv"))


def _by_inspection(z) -> dict:
    out = {}
    for folder in _topics(z):
        title = _markup(z, folder).find("Topic/Title").text
        out[title.rsplit("(", 1)[1].rstrip(")")] = folder
    return out


def test_zip_structure(bcf_zip):
    with zipfile.ZipFile(bcf_zip) as z:
        names = z.namelist()
        assert names[:2] == ["bcf.version", "project.bcfp"]
        topics = _topics(z)
        # current non-Safe findings only: T01, T02, T04, T07 (T03/T06 Safe, T05 superseded)
        assert len(topics) == 4
        for folder, files in topics.items():
            assert len(folder) == 36
            assert {"markup.bcf", "viewpoint.bcfv"} <= files
        assert set(_by_inspection(z)) == {"T01", "T02", "T04", "T07"}


def test_every_xml_validates_against_bcf21_xsd(bcf_zip, schemas):
    kinds = {"markup.bcf": "markup", "viewpoint.bcfv": "visinfo", "bcf.version": "version", "project.bcfp": "project"}
    n = 0
    with zipfile.ZipFile(bcf_zip) as z:
        for name in z.namelist():
            kind = kinds.get(name.split("/")[-1])
            if kind:
                schemas[kind].validate(z.read(name).decode("utf-8"))
                n += 1
        assert ET.fromstring(z.read("bcf.version")).get("VersionId") == "2.1"
    assert n == 2 + 2 * 4


def test_topic_content(bcf_zip):
    with zipfile.ZipFile(bcf_zip) as z:
        by = _by_inspection(z)
        m = _markup(z, by["T01"])
        topic = m.find("Topic")
        assert topic.get("TopicType") == "Issue" and topic.get("TopicStatus") == "Open"
        assert topic.find("Title").text == "Hazard: Floor Opening B (EL/ELV ROOM 606 cable riser) (T01)"
        assert topic.find("Priority").text == "High"
        assert topic.find("Index").text == "1"  # hazards first
        assert [lab.text for lab in topic.findall("Labels")] == ["floor_opening", "FO-01"]
        desc = topic.find("Description").text
        for part in ("Install a secured cover", "Cap. 59I r.38B", "2026-11-21T09:30:00", "T01",
                     "1aPabvCjuwvjd5BzrGiGeB", "EL/ELV ROOM 606", "fall height"):
            assert part in desc
        assert m.find("Comment/Comment").text.startswith("Action required:")
        assert m.find("Comment/Viewpoint").get("Guid") == m.find("Viewpoints").get("Guid")
        assert m.find("Header/File/Filename").text == "HKUST_GGTv3.ifc"
        verify = _markup(z, by["T02"]).find("Topic")
        assert verify.get("TopicType") == "Request for Verification"
        assert verify.find("CreationDate").text == "2026-11-30T10:00:00+00:00"


def test_viewpoint_selects_the_element_and_colours_it(bcf_zip):
    with zipfile.ZipFile(bcf_zip) as z:
        by = _by_inspection(z)
        for iid, lid, hexcol in (("T01", "O2", "C62828"), ("T02", "R2", "F9A825"), ("T07", "O3", "F9A825")):
            vis = _vis(z, by[iid])
            sel = vis.findall("Components/Selection/Component")
            assert [c.get("IfcGuid") for c in sel] == [REG[lid][0]]
            assert vis.find("Components/Visibility").get("DefaultVisibility") == "true"
            col = vis.find("Components/Coloring/Color")
            assert col.get("Color") == hexcol and col.find("Component").get("IfcGuid") == REG[lid][0]
            hints = vis.find("Components/ViewSetupHints")
            assert hints.get("OpeningsVisible" if lid.startswith("O") else "SpacesVisible") == "true"
            assert vis.get("Guid") == _markup(z, by[iid]).find("Viewpoints").get("Guid")


def test_camera_in_world_coordinates(bcf_zip, ctx):
    ox, oy = ctx["origin"]
    b = ctx["plan"]["bounds"]
    with open(ROOT / "data" / "bim_locations_details.csv", newline="", encoding="utf-8-sig") as fh:
        det = {r["location_id"]: r for r in csv.DictReader(fh)}
    with zipfile.ZipFile(bcf_zip) as z:
        by = _by_inspection(z)
        for iid, lid in (("T01", "O2"), ("T02", "R2"), ("T07", "O3")):
            cam = _vis(z, by[iid]).find("PerspectiveCamera")
            p = [float(cam.find(f"CameraViewPoint/{k}").text) for k in "XYZ"]
            d = [float(cam.find(f"CameraDirection/{k}").text) for k in "XYZ"]
            u = [float(cam.find(f"CameraUpVector/{k}").text) for k in "XYZ"]
            assert d == [0, 0, -1] and u == [0, 1, 0]
            assert float(cam.find("FieldOfView").text) == 60
            # inside the IFC (world) bounds of 6/F and above the floor
            assert ox + b[0] <= p[0] <= ox + b[2] and oy + b[1] <= p[1] <= oy + b[3]
            assert p[2] > ctx["storey_elevation_m"] + 1.2
            c = ctx["locations"][lid]["centroid"]
            assert p[0] == pytest.approx(c[0] + ox, abs=1e-3) and p[1] == pytest.approx(c[1] + oy, abs=1e-3)
            if lid.startswith("O"):
                assert p[0] == pytest.approx(float(det[lid]["centre_x_m"]), abs=0.05)
                assert p[1] == pytest.approx(float(det[lid]["centre_y_m"]), abs=0.05)
            plane = _vis(z, by[iid]).find("ClippingPlanes/ClippingPlane")
            assert float(plane.find("Location/Z").text) == pytest.approx(ctx["storey_world_z_m"] + 1.2)
            assert [float(plane.find(f"Direction/{k}").text) for k in "XYZ"] == [0, 0, 1]


def test_finding_without_element_has_no_selection(bcf_zip, schemas):
    with zipfile.ZipFile(bcf_zip) as z:
        folder = _by_inspection(z)["T04"]
        vis = _vis(z, folder)
        assert vis.find("Components/Selection") is None and vis.find("Components/Coloring") is None
        assert vis.find("Components/Visibility") is not None
        assert vis.find("PerspectiveCamera") is not None  # whole-storey overview
        topic = _markup(z, folder).find("Topic")
        assert topic.findall("Labels") == []  # issue type unresolved: no labels
        assert "no IFC element" in topic.find("Description").text
        schemas["visinfo"].validate(z.read(f"{folder}/viewpoint.bcfv").decode())


def test_snapshots_are_png(bcf_zip):
    with zipfile.ZipFile(bcf_zip) as z:
        for folder, files in _topics(z).items():
            assert "snapshot.png" in files
            assert z.read(f"{folder}/snapshot.png").startswith(PNG_MAGIC)
            assert _markup(z, folder).find("Viewpoints/Snapshot").text == "snapshot.png"


def test_include_safe_and_superseded(ctx, tmp_path, schemas):
    p = bcf.export_bcf(FINDINGS, ctx, tmp_path / "all.bcf", include_safe=True, include_superseded=True,
                       rng=random.Random(1), created_at=CREATED, snapshots=False)
    with zipfile.ZipFile(p) as z:
        by = _by_inspection(z)
        assert set(by) == {f"T0{i}" for i in range(1, 8)}
        safe = _markup(z, by["T03"]).find("Topic")
        assert safe.get("TopicStatus") == "Closed" and safe.find("Title").text.startswith("Safe:")
        for name in z.namelist():
            if name.endswith(".bcf"):
                schemas["markup"].validate(z.read(name).decode())
            assert not name.endswith(".png")


def test_deterministic_with_seeded_rng(ctx, tmp_path):
    a = bcf.export_bcf(FINDINGS, ctx, tmp_path / "a.bcf", rng=random.Random(3), created_at=CREATED, snapshots=False)
    b = bcf.export_bcf(FINDINGS, ctx, tmp_path / "b.bcf", rng=random.Random(3), created_at=CREATED, snapshots=False)
    assert a.read_bytes() == b.read_bytes()
    c = bcf.export_bcf(FINDINGS, ctx, tmp_path / "c.bcf", rng=random.Random(4), created_at=CREATED, snapshots=False)
    assert a.read_bytes() != c.read_bytes()


def test_default_uuid4_guids(ctx, tmp_path):
    p = bcf.export_bcf(FINDINGS[:1], ctx, tmp_path / "u.bcf", snapshots=False)
    with zipfile.ZipFile(p) as z:
        (folder,) = _topics(z)
        assert folder[14] == "4"  # uuid version nibble


def test_without_context(tmp_path, schemas):
    p = bcf.export_bcf(FINDINGS, None, tmp_path / "noctx.bcf", rng=random.Random(5), created_at=CREATED)
    with zipfile.ZipFile(p) as z:
        topics = _topics(z)
        assert len(topics) == 4
        for folder, files in topics.items():
            assert "snapshot.png" not in files
            vis = z.read(f"{folder}/viewpoint.bcfv").decode()
            schemas["visinfo"].validate(vis)
            schemas["markup"].validate(z.read(f"{folder}/markup.bcf").decode())
            assert "PerspectiveCamera" not in vis


def test_empty_selection_still_valid_zip(ctx, tmp_path, schemas):
    p = bcf.export_bcf([finding("T03", "O1", "Safe")], ctx, tmp_path / "empty.bcf", created_at=CREATED)
    with zipfile.ZipFile(p) as z:
        assert z.namelist() == ["bcf.version", "project.bcfp"]
        schemas["project"].validate(z.read("project.bcfp").decode())


def test_select_findings_order():
    sel = bcf.select_findings(FINDINGS)
    # Hazard first, then Verification Required by location id; Safe and superseded left out
    assert [f["inspection_id"] for f in sel] == ["T01", "T07", "T02", "T04"]


def test_clipping_plane_uses_storey_world_z_not_elevation(ctx, tmp_path):
    """IfcBuildingStorey.Elevation is building-relative; the section plane must use the world Z."""
    import copy

    moved = copy.deepcopy(ctx)
    moved["storey_world_z_m"] = 200.0          # as if the building were placed 45.85 m higher
    moved["storey_elevation_m"] = 154.15
    p = bcf.export_bcf([finding("T01", "O2", "Hazard")], moved, tmp_path / "z.bcf", created_at=CREATED,
                       snapshots=False, rng=random.Random(2))
    with zipfile.ZipFile(p) as z:
        (folder,) = _topics(z)
        plane = _vis(z, folder).find("ClippingPlanes/ClippingPlane/Location/Z")
        assert float(plane.text) == pytest.approx(200.0 + 1.2)


@pytest.mark.parametrize("raw", ["HAZARDOUS", None, "", "safe", "unknown"])
def test_unrecognised_status_is_exported_as_verification(ctx, tmp_path, raw, caplog, schemas):
    f = {**finding("T09", "O1", "Safe"), "status": raw}
    with caplog.at_level("WARNING", logger="bimsafe.report.bcf"):
        p = bcf.export_bcf([f], ctx, tmp_path / "u.bcf", created_at=CREATED, snapshots=False, rng=random.Random(9))
    assert any("unrecognised status" in r.getMessage() for r in caplog.records)
    with zipfile.ZipFile(p) as z:
        (folder,) = _topics(z)
        topic = _markup(z, folder).find("Topic")
        assert topic.find("Title").text.startswith("Verification Required:")
        assert topic.get("TopicType") == "Request for Verification" and topic.get("TopicStatus") == "Open"
        assert "fail-safe" in topic.find("Description").text
        schemas["markup"].validate(z.read(f"{folder}/markup.bcf").decode())


def test_only_exact_safe_is_left_out(ctx):
    sel = bcf.select_findings([finding("A", "O1", "Safe"), {**finding("B", "O1", "Safe"), "status": " Safe "},
                               {**finding("C", "O1", "Safe"), "status": "SAFE"}])
    assert [f["inspection_id"] for f in sel] == ["C"]


def test_snapshot_failure_is_logged(ctx, tmp_path, monkeypatch, caplog, schemas):
    from bimsafe import plan_view

    def boom(*a, **k):
        raise RuntimeError("renderer exploded")

    monkeypatch.setattr(plan_view, "crop_png_bytes", boom)
    with caplog.at_level("WARNING", logger="bimsafe.report.bcf"):
        p = bcf.export_bcf([finding("T01", "O2", "Hazard")], ctx, tmp_path / "s.bcf", created_at=CREATED,
                           rng=random.Random(4))
    rec = [r for r in caplog.records if "snapshot" in r.getMessage()]
    assert rec and rec[0].exc_info is not None
    with zipfile.ZipFile(p) as z:
        (folder,) = _topics(z)
        assert "snapshot.png" not in _topics(z)[folder]
        assert _markup(z, folder).find("Viewpoints/Snapshot") is None
        schemas["markup"].validate(z.read(f"{folder}/markup.bcf").decode())


def test_naive_timestamps_are_hong_kong_time(ctx, tmp_path):
    p = bcf.export_bcf([finding("T01", "O2", "Hazard")], ctx, tmp_path / "t.bcf",
                       created_at=dt.datetime(2026, 11, 21, 18, 0), snapshots=False, rng=random.Random(1))
    with zipfile.ZipFile(p) as z:
        (folder,) = _topics(z)
        m = _markup(z, folder)
        assert m.find("Topic/CreationDate").text == "2026-11-21T18:00:00+08:00"
        assert m.find("Comment/Date").text == "2026-11-21T18:00:00+08:00"
        assert z.getinfo(f"{folder}/markup.bcf").date_time == (2026, 11, 21, 18, 0, 0)
    utc = bcf.export_bcf([finding("T01", "O2", "Hazard")], ctx, tmp_path / "u.bcf", created_at=dt.datetime(2026, 1, 1),
                         snapshots=False, rng=random.Random(1), tz=dt.timezone.utc)
    with zipfile.ZipFile(utc) as z:
        (folder,) = _topics(z)
        assert _markup(z, folder).find("Topic/CreationDate").text.endswith("+00:00")

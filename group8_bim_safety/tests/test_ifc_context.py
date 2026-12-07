"""Tests for bimsafe.ifc_context and the committed data/bim_context.json.

Fast tests read the committed JSON; the module-scoped ``built_ctx`` fixture rebuilds the
context from the real IFC (about 10 s) and checks that the committed file is up to date.
"""
from __future__ import annotations

import csv
import importlib.util
import json
import math
import sys
from pathlib import Path

import pytest

from bimsafe import ifc_context as ic

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
CTX_PATH = DATA / "bim_context.json"
IFC_PATH = DATA / "model" / "HKUST_GGTv3.ifc"
REGISTRY = DATA / "bim_locations.csv"
DETAILS = DATA / "bim_locations_details.csv"

EXPECTED_ROOMS = {  # verified against the IFC model (IfcSpace Name / LongName)
    "O1": ("604", "EL/ELV ROOM"),
    "O2": ("606", "EL/ELV ROOM"),
    "O3": ("602", "REFUSE RM"),
}
EXPECTED_AREAS = {"R1": 17.67, "R2": 18.12, "R3": 17.69}
EXPECTED_CORRIDORS = {"R1": ("R-01", "CORRIDOR-A", "A"), "R2": ("R-02", "CORRIDOR-B", "B"),
                      "R3": ("R-03", "CORRIDOR-C", "C")}


def _registry() -> dict:
    with open(REGISTRY, newline="", encoding="utf-8-sig") as fh:
        return {r["location_id"]: r for r in csv.DictReader(fh)}


def _details() -> dict:
    with open(DETAILS, newline="", encoding="utf-8-sig") as fh:
        return {r["location_id"]: r for r in csv.DictReader(fh)}


def _have(*mods: str) -> bool:
    return all(importlib.util.find_spec(m) is not None for m in mods)


@pytest.fixture(scope="module")
def ctx() -> dict:
    return ic.load_bim_context(CTX_PATH)


@pytest.fixture(scope="module")
def built_ctx() -> dict:
    if not _have("ifcopenshell", "shapely", "numpy") or not IFC_PATH.is_file():
        pytest.skip("ifcopenshell/shapely or the IFC model not available")
    return ic.build_bim_context(IFC_PATH, REGISTRY, storey="6/F")


# ----------------------------------------------------------------------------- committed JSON
def test_header_fields(ctx):
    assert ctx["schema_version"] == 1
    assert ctx["source_ifc"] == "HKUST_GGTv3.ifc"
    assert ctx["ifc_schema"] == "IFC2X3"
    assert ctx["storey"] == "6/F"
    assert ctx["storey_elevation_m"] == pytest.approx(154.15, abs=1e-3)
    assert ctx["storey_world_z_m"] == pytest.approx(154.15, abs=1e-3)  # placement Z (site/building at z=0)
    assert len(ctx["source_ifc_sha256"]) == 64
    assert ctx["generator"] == "scripts/build_bim_context.py"
    assert len(ctx["origin"]) == 2 and all(float(v).is_integer() for v in ctx["origin"])
    assert 845000 < ctx["origin"][0] < 846000 and 821000 < ctx["origin"][1] < 822000


def test_json_is_compact():
    assert CTX_PATH.stat().st_size < 2 * 1024 * 1024


def test_every_registry_location_present_with_matching_guid_and_class(ctx):
    reg = _registry()
    assert set(reg) == set(ctx["locations"])
    for lid, row in reg.items():
        loc = ctx["locations"][lid]
        assert loc["location_id"] == lid
        assert loc["global_id"] == row["element_id"]
        assert loc["ifc_class"] == row["element_type"]
        assert loc["storey"] == row["floor"] == "6/F"
        assert loc["summary"] and isinstance(loc["summary"], str)
        assert len(loc["centroid"]) == 3 and len(loc["bbox_min"]) == 3 and len(loc["bbox_max"]) == 3
        assert len(loc["footprint"]) >= 3


def test_opening_containing_spaces(ctx):
    for lid, (name, long_name) in EXPECTED_ROOMS.items():
        cs = ctx["locations"][lid]["containing_space"]
        assert cs is not None, lid
        assert (cs["name"], cs["long_name"]) == (name, long_name)
        assert long_name in ctx["locations"][lid]["summary"] and name in ctx["locations"][lid]["summary"]


def test_opening_host_size_and_position_match_details_csv(ctx):
    det = _details()
    ox, oy = ctx["origin"]
    for lid in EXPECTED_ROOMS:
        loc, row = ctx["locations"][lid], det[lid]
        assert loc["host"]["ifc_class"] == "IfcSlab"
        assert loc["host"]["global_id"] == row["host_global_id"]
        assert loc["size_mm"] == {"x": 800, "y": 600}
        assert loc["depth_mm"] == 50
        assert loc["revit_element_id"] == row["revit_element_id"]
        # world centroid agrees with the registry evidence table (bbox centre, 2 dp)
        assert loc["centroid"][0] + ox == pytest.approx(float(row["centre_x_m"]), abs=0.05)
        assert loc["centroid"][1] + oy == pytest.approx(float(row["centre_y_m"]), abs=0.05)
        assert loc["centroid"][2] == pytest.approx(float(row["centre_z_m"]), abs=0.05)


def test_fall_height_of_openings(ctx):
    for lid in EXPECTED_ROOMS:
        loc = ctx["locations"][lid]
        assert loc["storey_below"] == "5/F"
        assert loc["fall_height_m"] == pytest.approx(3.0, abs=1e-6)  # 154.15 m - 151.15 m
        assert "fall height to 5/F approx. 3.0 m" in loc["summary"]
        assert "Cap. 59I r.38B" in loc["summary"]


def test_corridor_areas_names_and_rooms_served(ctx):
    for lid, area in EXPECTED_AREAS.items():
        loc = ctx["locations"][lid]
        name, long_name, wing = EXPECTED_CORRIDORS[lid]
        assert (loc["name"], loc["long_name"]) == (name, long_name)
        assert loc["area_m2"] == pytest.approx(area, abs=0.05)
        assert len(loc["rooms_served"]) >= 1
        adjacent = {s["global_id"] for s in loc["adjacent_spaces"]}
        assert {s["global_id"] for s in loc["rooms_served"]} <= adjacent
        served = {s["name"] for s in loc["rooms_served"]}
        n_bed = 12 if wing in "AC" else 6
        assert {f"{wing}6{i:02d}" for i in range(1, n_bed + 1)} <= served
        assert loc["doors"] and all(d["global_id"] for d in loc["doors"])
        assert loc["doors_opening_onto_corridor"] >= len(loc["rooms_served"])
        stair = loc["nearest_stair"]
        assert stair is not None and stair["ifc_class"] == "IfcStair"
        assert 0 < stair["distance_m"] < 30
        assert f"{area:.1f} m2" in loc["summary"] and "nearest stair" in loc["summary"]


def test_refined_rule_never_adds_rooms(ctx):
    for lid in EXPECTED_AREAS:
        loc = ctx["locations"][lid]
        spec_rule = {s["global_id"] for s in loc["rooms_served_spec_rule"]}
        assert {s["global_id"] for s in loc["rooms_served"]} <= spec_rule


def test_plan_geometry(ctx):
    plan = ctx["plan"]
    assert len(plan["spaces"]) == 83
    assert len(plan["walls"]) >= 400
    assert len(plan["doors"]) == 131
    assert len(plan["stairs"]) >= 1
    reg_openings = {o["location_id"] for o in plan["openings"] if o["location_id"]}
    assert reg_openings == {"O1", "O2", "O3"}
    xmin, ymin, xmax, ymax = plan["bounds"]
    assert 0 <= xmin < xmax and 0 <= ymin < ymax and xmax < 200 and ymax < 200
    for coll in ("spaces", "doors", "stairs", "openings"):
        for item in plan[coll]:
            assert len(item["polygon"]) >= 3
            for x, y in item["polygon"]:
                assert xmin - 1 <= x <= xmax + 1 and ymin - 1 <= y <= ymax + 1
                assert round(x, 3) == x and round(y, 3) == y
    for w in plan["walls"]:
        assert w["polygons"] and all(len(r) >= 3 for r in w["polygons"])
    for loc in ctx["locations"].values():
        x, y = loc["centroid"][:2]
        assert xmin <= x <= xmax and ymin <= y <= ymax


def test_dumps_context_round_trip(ctx):
    assert json.loads(ic.dumps_context(ctx)) == ctx


# ----------------------------------------------------------------------------- runtime API
def test_get_location_context_and_summary(ctx):
    assert ic.get_location_context(ctx, " o1 ")["location_id"] == "O1"
    assert ic.get_location_context(ctx, "R2")["long_name"] == "CORRIDOR-B"
    assert ic.get_location_context(ctx, "Z9") is None
    assert ic.get_location_context(ctx, "") is None
    assert ic.get_location_context(None, "O1") is None
    assert ic.context_summary(ctx, "r1").startswith("Corridor CORRIDOR-A")
    assert ic.context_summary(ctx, "nope") == ""
    assert ic.context_summary(None, "O1") == ""


def test_load_bim_context_missing_file_has_helpful_message(tmp_path):
    with pytest.raises(FileNotFoundError) as exc:
        ic.load_bim_context(tmp_path / "missing.json")
    assert "build_bim_context.py" in str(exc.value)


def test_load_bim_context_rejects_bad_files(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        ic.load_bim_context(bad)
    other = tmp_path / "other.json"
    other.write_text('{"hello": 1}', encoding="utf-8")
    with pytest.raises(ValueError):
        ic.load_bim_context(other)


@pytest.mark.parametrize("payload", [
    '{"locations": []}',
    '{"locations": {"O1": "not an object"}}',
    '{"locations": {}, "plan": []}',
])
def test_load_bim_context_rejects_bad_shapes(tmp_path, payload):
    p = tmp_path / "shape.json"
    p.write_text(payload, encoding="utf-8")
    with pytest.raises(ValueError, match="build_bim_context.py"):
        ic.load_bim_context(p)


def test_load_bim_context_rejects_non_utf8(tmp_path):
    p = tmp_path / "gbk.json"
    p.write_bytes('{"locations": {"O1": {"summary": "\u697c\u677f"}}}'.encode("utf-16"))
    with pytest.raises(ValueError):
        ic.load_bim_context(p)


def test_registry_duplicates_are_rejected(tmp_path):
    reg = tmp_path / "dup.csv"
    reg.write_text("location_id,floor,element_id,element_type,name,issue_type,source\n"
                   "O1,6/F,0YWDdPAyLlRBE3flZFFRfw,IfcOpeningElement,a,floor_opening,x\n"
                   " o1 ,6/F,1aPabvCjuwvjd5BzrGiGeB,IfcOpeningElement,b,floor_opening,x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate location_id"):
        ic._read_registry(reg)


def test_write_bim_context_is_deterministic(tmp_path, ctx):
    p = tmp_path / "ctx.json"
    ic.write_bim_context(ctx, p)
    first = p.read_bytes()
    again = dict(ctx, generated_at="2099-01-01T00:00:00+00:00")  # only the time stamp differs
    ic.write_bim_context(again, p)
    assert p.read_bytes() == first
    changed = dict(ctx, storey="6/F-test")
    ic.write_bim_context(changed, p)
    assert json.loads(p.read_text(encoding="utf-8"))["storey"] == "6/F-test"


def test_default_path_loads():
    assert ic.load_bim_context()["storey"] == "6/F"


def test_graceful_without_ifcopenshell(monkeypatch, ctx):
    monkeypatch.setitem(sys.modules, "ifcopenshell", None)  # makes `import ifcopenshell` raise ImportError
    assert ic.ifcopenshell_available() is False
    res = ic.live_lookup(IFC_PATH, "0YWDdPAyLlRBE3flZFFRfw")
    assert res["available"] is False and "ifcopenshell" in res["reason"]
    with pytest.raises(ImportError) as exc:
        ic.build_bim_context(IFC_PATH, REGISTRY)
    assert "bim_context.json" in str(exc.value)
    # the cached-context API keeps working
    assert ic.context_summary(ctx, "O1")


@pytest.mark.skipif(not _have("ifcopenshell"), reason="ifcopenshell not installed")
def test_live_lookup_real_model():
    res = ic.live_lookup(IFC_PATH, "0YWDdPAyLlRBE3flZFFRfw")
    assert res["available"] and res["found"]
    assert res["ifc_class"] == "IfcOpeningElement" and res["storey"] == "6/F"
    assert res["host"]["ifc_class"] == "IfcSlab"
    assert res["psets"]["BaseQuantities"]["Width"] == pytest.approx(800.0)
    json.dumps(res)  # plain JSON
    sp = ic.live_lookup(IFC_PATH, "29UWRDDafB_hvUbgmoGFfw")
    assert sp["long_name"] == "CORRIDOR-A" and sp["name"] == "R-01"
    miss = ic.live_lookup(IFC_PATH, "0000000000000000000000")
    assert miss["available"] and not miss["found"]
    assert ic.live_lookup(ROOT / "nope.ifc", "x")["available"] is False


# ----------------------------------------------------------------------------- rebuild from the IFC
def test_build_matches_committed_json(built_ctx, ctx):
    """The committed JSON is exactly what the current code derives from the model (deterministic)."""
    strip = lambda d: {k: v for k, v in d.items() if k != "generated_at"}  # noqa: E731
    assert json.loads(ic.dumps_context(strip(built_ctx))) == strip(ctx)
    assert built_ctx["origin"] == ctx["origin"]
    assert built_ctx["storey_elevation_m"] == ctx["storey_elevation_m"]
    for lid, loc in ctx["locations"].items():
        new = built_ctx["locations"][lid]
        for key in ("global_id", "ifc_class", "containing_space", "size_mm", "fall_height_m", "storey_below",
                    "area_m2", "nearest_stair", "summary"):
            assert new.get(key) == loc.get(key), (lid, key)
        for key in ("rooms_served", "adjacent_spaces"):
            assert [s["global_id"] for s in new.get(key, [])] == [s["global_id"] for s in loc.get(key, [])]
        assert new["centroid"] == pytest.approx(loc["centroid"], abs=1e-3)
    assert len(built_ctx["plan"]["walls"]) == len(ctx["plan"]["walls"])
    assert len(built_ctx["plan"]["openings"]) == len(ctx["plan"]["openings"])


def test_storey_world_z_from_placement(built_ctx):
    import ifcopenshell
    import ifcopenshell.util.placement as up

    model = ifcopenshell.open(str(IFC_PATH))
    st = next(s for s in model.by_type("IfcBuildingStorey") if s.Name == "6/F")
    z_world = up.get_local_placement(st.ObjectPlacement)[2][3] / 1000.0
    assert built_ctx["storey_world_z_m"] == pytest.approx(z_world, abs=1e-3)
    assert built_ctx["method"]["wall_cut_height_m"] == 1.2


def test_build_rejects_registry_element_on_another_storey(built_ctx, tmp_path):
    import ifcopenshell

    model = ifcopenshell.open(str(IFC_PATH))
    other = next(o for o in model.by_type("IfcOpeningElement")
                 if (ic._storey_of(o) is not None and ic._storey_of(o).Name not in ("6/F", None)))
    reg = tmp_path / "reg.csv"
    reg.write_text("location_id,floor,element_id,element_type,name,issue_type,source\n"
                   f"O9,6/F,{other.GlobalId},IfcOpeningElement,x,floor_opening,ifc:x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="O9.*not '6/F'"):
        ic.build_bim_context(IFC_PATH, reg)


def test_build_rejects_unknown_storey(built_ctx):
    with pytest.raises(ValueError, match="Storey"):
        ic.build_bim_context(IFC_PATH, REGISTRY, storey="99/F")


def test_build_rejects_unknown_registry_guid(built_ctx, tmp_path):
    reg = tmp_path / "reg.csv"
    reg.write_text("location_id,floor,element_id,element_type,name,issue_type,source\n"
                   "O9,6/F,0000000000000000000000,IfcOpeningElement,x,floor_opening,ifc:x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="O9"):
        ic.build_bim_context(IFC_PATH, reg)


def test_corner_math_helpers():
    pytest.importorskip("shapely")
    from shapely.geometry import box

    a, b = ic._mrr_dims(box(0, 0, 3, 1))
    assert (a, b) == (pytest.approx(3), pytest.approx(1))
    sides = ic._door_sides(box(0.9, -0.05, 1.8, 0.05), {
        "N": {"global_id": "N", "geom": box(0, 0.1, 3, 3)},
        "S": {"global_id": "S", "geom": box(0, -3, 3, -0.1)},
    })
    assert sorted(sides) == ["N", "S"]
    assert math.isclose(ic._r(1.23456), 1.235)

"""BIM location registry loader (SPEC §5)."""
from __future__ import annotations

import re

import pytest

from bimsafe.registry import REGISTRY_COLUMNS, RegistryError, load_registry, lookup_location

HEADER = ",".join(REGISTRY_COLUMNS)


def _write(tmp_path, text: str, encoding: str = "utf-8"):
    p = tmp_path / "reg.csv"
    p.write_text(text, encoding=encoding)
    return p


def test_real_registry_has_six_6f_locations(registry):
    assert list(registry) == ["O1", "O2", "O3", "R1", "R2", "R3"]
    assert {loc.floor for loc in registry.values()} == {"6/F"}
    assert registry["O1"].element_type == "IfcOpeningElement" and registry["O1"].issue_type == "floor_opening"
    assert registry["R2"].element_id == "29UWRDDafB_hvUbgmoGFfz" and registry["R2"].issue_type == "access_route"


@pytest.mark.parametrize("query", ["R2", " r2 ", "r2", "R2\t"])
def test_lookup_is_case_insensitive_and_trimmed(registry, query):
    assert lookup_location(registry, query).location_id == "R2"


@pytest.mark.parametrize("query", ["", None, "O9", "R 2", "RR2"])
def test_lookup_misses_return_none(registry, query):
    assert lookup_location(registry, query) is None


@pytest.mark.parametrize("body, message", [
    ("location_id,floor,element_id\nO1,6/F,abc\n", "expected columns"),
    (f"{HEADER}\nO1,6/F,abc,IfcOpeningElement,A,floor_opening,ifc\nO1,6/F,def,IfcOpeningElement,B,floor_opening,ifc\n",
     "line 3: duplicate location_id"),
    (f"{HEADER}\nO1,6/F,abc,IfcOpeningElement,A,fire_door,ifc\n", "line 2 (O1): unknown issue_type"),
    (f"{HEADER}\nO1,6/F,,IfcOpeningElement,A,floor_opening,ifc\n", "element_id (IFC GlobalId) is empty"),
    (f"{HEADER}\nO1,6/F,abc,IfcOpeningElement,A,floor_opening\n", "expected 7 values"),
    (f"{HEADER}\n", "no rows"),
    ("", "empty"),
])
def test_invalid_registries_raise_with_row(tmp_path, body, message):
    with pytest.raises(RegistryError, match=re.escape(message)):
        load_registry(_write(tmp_path, body))


def test_registry_ids_are_canonicalised(tmp_path):
    reg = load_registry(_write(tmp_path, f"{HEADER}\n o1 ,6/F,abc,IfcOpeningElement,A,floor_opening,ifc\n"))
    assert list(reg) == ["O1"]

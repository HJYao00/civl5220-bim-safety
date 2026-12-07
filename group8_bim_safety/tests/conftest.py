"""Shared pytest setup: make ``src/`` importable without installing the package."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


# ----------------------------------------------------------------------------- core-pipeline fixtures (appended)
import pytest  # noqa: E402

from bimsafe import config as _config  # noqa: E402


@pytest.fixture(scope="session")
def registry():
    """The real 6/F BIM location registry (data/bim_locations.csv)."""
    from bimsafe.registry import load_registry

    return load_registry(_config.REGISTRY_CSV)


@pytest.fixture(scope="session")
def checklist():
    """The real checklist (data/checklist.json)."""
    from bimsafe.checklist import load_checklist

    return load_checklist(_config.CHECKLIST_JSON)


@pytest.fixture(scope="session")
def core_records():
    from bimsafe.records import load_records

    return load_records(_config.CORE_RECORDS_CSV)


@pytest.fixture(scope="session")
def extended_records():
    from bimsafe.records import load_records

    return load_records(_config.EXTENDED_RECORDS_CSV)


@pytest.fixture()
def mini_ctx(registry):
    """Small hand-made BIM context (SPEC §4 shape) so core tests do not depend on bim_context.json."""
    locations = {}
    for loc_id, loc in registry.items():
        entry = {"location_id": loc_id, "global_id": loc.element_id, "ifc_class": loc.element_type, "storey": "6/F",
                 "centroid": [10.0, 20.0, 154.2], "footprint": [[0, 0], [1, 0], [1, 1]],
                 "summary": f"Test context for {loc_id}"}
        if loc.element_type == "IfcOpeningElement":
            entry.update(host={"global_id": "2HostSlabGlobalId00001", "ifc_class": "IfcSlab", "name": "Generic 50mm"},
                         size_mm={"x": 800, "y": 600}, fall_height_m=3.0,
                         summary=f"800 x 600 mm slab opening (test) for {loc_id}")
        else:
            entry.update(long_name=f"CORRIDOR-{loc_id}", area_m2=17.7,
                         rooms_served=[{"global_id": "3RoomGlobalId000000001", "name": "601", "long_name": "BEDROOM"}])
        locations[loc_id] = entry
    return {"schema_version": 1, "source_ifc": "HKUST_GGTv3.ifc", "ifc_schema": "IFC2X3", "storey": "6/F",
            "generated_at": "2026-11-30T00:00:00+00:00", "origin": [845400.0, 821500.0], "locations": locations,
            "plan": {"spaces": [], "walls": [], "doors": [], "stairs": [], "openings": [], "bounds": [0, 0, 1, 1]}}


@pytest.fixture()
def make_record():
    """Factory for InspectionRecord objects with sensible defaults."""
    from datetime import datetime

    from bimsafe.models import InspectionRecord

    def _make(inspection_id="X01", location_id="O1", timestamp=datetime(2026, 11, 21, 10, 0), issue_type="",
              observed_condition="", note="", timestamp_raw=None):
        raw = timestamp_raw if timestamp_raw is not None else (timestamp.strftime("%Y-%m-%d %H:%M") if timestamp else "")
        return InspectionRecord(inspection_id=inspection_id, location_id=location_id, timestamp_raw=raw,
                                timestamp=timestamp, issue_type=issue_type, observed_condition=observed_condition,
                                note=note, row_number=2)

    return _make


@pytest.fixture(autouse=True)
def _no_project_dotenv(monkeypatch, tmp_path):
    """Tests never read a developer's real .env (API keys); point the loader at an empty temp path."""
    from bimsafe import config as cfg

    monkeypatch.setattr(cfg, "ENV_FILE", tmp_path / ".env")

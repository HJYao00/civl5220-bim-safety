"""BIM location registry (``data/bim_locations.csv``), derived from the IFC model.

The registry is the single location reference: an inspection record is linked to the
model only through a registry row (location_id -> IFC GlobalId).
"""
from __future__ import annotations

import csv
import io
import os
import unicodedata
from pathlib import Path

from .models import Location

REGISTRY_COLUMNS: tuple[str, ...] = (
    "location_id", "floor", "element_id", "element_type", "name", "issue_type", "source",
)
KNOWN_ISSUE_TYPES: tuple[str, ...] = ("floor_opening", "access_route")


class RegistryError(ValueError):
    """The registry file is malformed (message names the offending row)."""


def _read_text(path: str | os.PathLike) -> str:
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise RegistryError(f"{path}: cannot decode the registry (expected UTF-8)")


def canonical_location_id(location_id: str | None) -> str:
    """Trimmed, upper-case NFKC form used for registry lookups (" r2 " -> "R2", "Ｏ２" -> "O2")."""
    s = unicodedata.normalize("NFKC", location_id or "")
    return "".join(ch for ch in s if unicodedata.category(ch) != "Cf").strip().upper()


def load_registry(path: str | os.PathLike, known_issue_types: tuple[str, ...] = KNOWN_ISSUE_TYPES
                  ) -> dict[str, Location]:
    """Load and validate the 7-column registry; return ``{location_id: Location}`` in file order.

    Raises:
        RegistryError: wrong columns, empty file, duplicate id, unknown issue type or empty
            element_id (the message names the CSV line).
    """
    reader = csv.reader(io.StringIO(_read_text(path)))
    rows = [r for r in reader if any(c.strip() for c in r)]
    if not rows:
        raise RegistryError(f"{path}: registry is empty")
    header = tuple(c.strip() for c in rows[0])
    if header != REGISTRY_COLUMNS:
        raise RegistryError(f"{path}: expected columns {','.join(REGISTRY_COLUMNS)}; got {','.join(header)}")
    registry: dict[str, Location] = {}
    for line_no, row in enumerate(rows[1:], start=2):
        if len(row) != len(REGISTRY_COLUMNS):
            raise RegistryError(f"{path} line {line_no}: expected 7 values, got {len(row)}")
        values = dict(zip(REGISTRY_COLUMNS, (c.strip() for c in row)))
        loc_id = canonical_location_id(values["location_id"])
        if not loc_id:
            raise RegistryError(f"{path} line {line_no}: location_id is empty")
        if loc_id in registry:
            raise RegistryError(f"{path} line {line_no}: duplicate location_id {loc_id!r}")
        if not values["element_id"]:
            raise RegistryError(f"{path} line {line_no} ({loc_id}): element_id (IFC GlobalId) is empty")
        if values["issue_type"] not in known_issue_types:
            raise RegistryError(f"{path} line {line_no} ({loc_id}): unknown issue_type "
                                f"{values['issue_type']!r}; expected one of {', '.join(known_issue_types)}")
        values["location_id"] = loc_id
        registry[loc_id] = Location(**values)
    if not registry:
        raise RegistryError(f"{path}: registry has a header but no rows")
    return registry


def lookup_location(registry: dict[str, Location], location_id: str | None) -> Location | None:
    """Return the registry row for ``location_id`` (case-insensitive, trimmed) or None."""
    key = canonical_location_id(location_id)
    return registry.get(key) if key else None


def registry_rows(registry: dict[str, Location]) -> list[dict[str, str]]:
    """Registry as a list of plain dicts (for tables and JSON)."""
    return [{c: getattr(loc, c) for c in REGISTRY_COLUMNS} for loc in registry.values()]

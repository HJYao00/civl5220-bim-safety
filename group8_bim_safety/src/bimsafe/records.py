"""Inspection-record CSV loader (SPEC §1 and §5).

Accepts column aliases, UTF-8 (with/without BOM) or GBK (Excel on Chinese Windows), and
several timestamp formats. An unreadable timestamp is *not* an error: it becomes
``timestamp=None`` and the rules engine reports INVALID_TIMESTAMP.

Slash dates are **DD/MM/YYYY** (Hong Kong convention); YYYY/MM/DD is also accepted. US-style
MM/DD/YYYY is not supported.
"""
from __future__ import annotations

import csv
import io
import logging
import os
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Union

from .config import LOCAL_UTC_OFFSET
from .models import InspectionRecord

log = logging.getLogger(__name__)

COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "inspection_id": ("inspection_id", "id", "record_id"),
    "location_id": ("location_id", "location", "loc_id"),
    "timestamp": ("timestamp", "time", "datetime", "inspected_at"),
    "issue_type": ("issue_type", "type", "issue"),
    "observed_condition": ("observed_condition", "condition", "observation", "observed"),
    "note": ("note", "notes", "remarks", "comment"),
}
REQUIRED_COLUMNS: tuple[str, ...] = ("inspection_id", "location_id", "timestamp", "observed_condition")

#: Accepted timestamp formats, tried in order (explicit list = same behaviour on 3.10 and 3.13).
TIMESTAMP_FORMATS: tuple[str, ...] = (
    "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M%z",
    "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M",
    "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
    "%Y-%m-%d %H:%M:%S%z", "%Y-%m-%d %H:%M%z",
    "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M",
    "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M",
    "%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y",
)

Source = Union[str, os.PathLike, bytes, IO]


class RecordsError(ValueError):
    """The inspection CSV cannot be used (missing columns, duplicates, empty, undecodable)."""


def parse_timestamp(text: str | None) -> datetime | None:
    """Parse a record timestamp to a naive Hong Kong local datetime, or None if unreadable.

    Aware timestamps (``Z``, ``+08:00`` …) are converted to UTC+8 and made naive. Full-width
    digits are normalised (NFKC). Out-of-range values (e.g. year 1 with a time zone) give None.
    """
    s = unicodedata.normalize("NFKC", text or "").strip()
    if not s:
        return None
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+0000"
    for fmt in TIMESTAMP_FORMATS:
        try:
            dt = datetime.strptime(s, fmt)
            if dt.tzinfo is not None:
                dt = dt.astimezone(timezone(LOCAL_UTC_OFFSET)).replace(tzinfo=None)
        except (ValueError, OverflowError):
            continue
        return dt
    return None


def normalize_issue_type(value: str | None) -> str:
    """'Floor Opening' / 'floor-opening' -> 'floor_opening'; '' stays ''."""
    return "_".join((value or "").strip().lower().replace("-", " ").split())


def _read_bytes(source: Source) -> bytes:
    if isinstance(source, bytes):
        return source
    if isinstance(source, (str, os.PathLike)):
        return Path(source).read_bytes()
    if hasattr(source, "getvalue"):
        data = source.getvalue()
    else:
        data = source.read()
    return data.encode("utf-8") if isinstance(data, str) else bytes(data)


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise RecordsError("cannot decode the CSV file: save it as UTF-8 (or GBK)")


def _map_header(header: list[str]) -> dict[str, int]:
    """Map canonical column names to column indexes using the alias table."""
    lookup = {alias: canon for canon, aliases in COLUMN_ALIASES.items() for alias in aliases}
    mapping: dict[str, int] = {}
    for idx, name in enumerate(header):
        canon = lookup.get(name.strip().lower())
        if canon and canon not in mapping:
            mapping[canon] = idx
    missing = [c for c in REQUIRED_COLUMNS if c not in mapping]
    if missing:
        raise RecordsError(f"missing required column(s): {', '.join(missing)} "
                           f"(found: {', '.join(h.strip() for h in header)})")
    return mapping


def load_records(source: Source) -> list[InspectionRecord]:
    """Read an inspection CSV (path, bytes or file-like) into records, in file order.

    Raises:
        RecordsError: empty file, missing required columns, duplicate inspection_id or an
            undecodable file. Unreadable timestamps are not errors.
    """
    text = _decode(_read_bytes(source))
    if "\x00" in text:
        raise RecordsError("the file contains NUL bytes (is it a CSV text file? re-save it as CSV UTF-8)")
    reader = csv.reader(io.StringIO(text))
    try:
        numbered = [(reader.line_num, r) for r in reader if any(c.strip() for c in r)]
    except csv.Error as exc:
        raise RecordsError(f"the CSV file cannot be parsed (line {reader.line_num}): {exc}") from None
    if not numbered:
        raise RecordsError("the CSV file is empty")
    _, header = numbered[0]
    cols = _map_header(header)
    if len(numbered) == 1:
        raise RecordsError("the CSV file has a header but no records")

    def cell(row: list[str], name: str) -> str:
        idx = cols.get(name)
        return row[idx] if idx is not None and idx < len(row) else ""

    records: list[InspectionRecord] = []
    seen: dict[str, int] = {}
    for line_no, row in numbered[1:]:
        insp_id = cell(row, "inspection_id").strip()
        if not insp_id:
            insp_id = f"ROW-{line_no}"
            log.warning("line %d has no inspection_id; using %s", line_no, insp_id)
        if insp_id in seen:
            raise RecordsError(f"duplicate inspection_id {insp_id!r} on lines {seen[insp_id]} and {line_no}")
        seen[insp_id] = line_no
        ts_raw = cell(row, "timestamp").strip()
        records.append(InspectionRecord(
            inspection_id=insp_id,
            location_id=cell(row, "location_id"),
            timestamp_raw=ts_raw,
            timestamp=parse_timestamp(ts_raw),
            issue_type=normalize_issue_type(cell(row, "issue_type")),
            observed_condition=cell(row, "observed_condition").strip(),
            note=cell(row, "note").strip(),
            row_number=line_no,
        ))
    return records

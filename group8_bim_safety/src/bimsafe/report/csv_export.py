"""CSV export of findings (UTF-8 with BOM so Excel shows Chinese text correctly).

Text cells that a spreadsheet would treat as a formula (starting with = + - @, tab or CR) are
prefixed with an apostrophe (CSV/formula-injection protection).
"""
from __future__ import annotations

import csv
import io
import os
from pathlib import Path
from typing import IO, Any, Iterable, Union

from ..models import FINDING_FIELDS, Finding

Target = Union[str, os.PathLike, IO[str], None]


FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value: Any) -> Any:
    """Neutralise spreadsheet formulas in text cells; other values pass through."""
    if isinstance(value, str) and value.startswith(FORMULA_PREFIXES) and value not in ("-", "+"):
        return "'" + value
    return value


def _as_dicts(findings: Iterable[Finding | dict[str, Any]]) -> list[dict[str, Any]]:
    return [f.to_dict() if isinstance(f, Finding) else dict(f) for f in findings]


def findings_to_csv(findings: Iterable[Finding | dict[str, Any]], target: Target = None) -> str:
    """Write findings as CSV (columns = Finding fields) and return the CSV text.

    ``target`` may be a path (written as UTF-8 with BOM), a text buffer, or None.
    """
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(FINDING_FIELDS), extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for row in _as_dicts(findings):
        writer.writerow({k: safe_cell(row.get(k, "")) for k in FINDING_FIELDS})
    text = buf.getvalue()
    if isinstance(target, (str, os.PathLike)):
        path = Path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8-sig", newline="")
    elif target is not None:
        target.write(text)
    return text


def findings_csv_bytes(findings: Iterable[Finding | dict[str, Any]]) -> bytes:
    """CSV as bytes with a UTF-8 BOM (for download buttons)."""
    return findings_to_csv(findings).encode("utf-8-sig")

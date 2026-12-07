"""Batch run: supersession, location status, summaries, JSON / CSV export (SPEC §5)."""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime

from bimsafe.models import FINDING_FIELDS, STATUS_HAZARD, STATUS_NO_RECORD, STATUS_SAFE, STATUS_VERIFY
from bimsafe.pipeline import findings_to_csv, run_inspection, run_to_json

AS_OF = datetime(2026, 11, 21, 18, 0)


def test_core_run_summary(core_records, registry, checklist):
    run = run_inspection(core_records, registry, checklist)
    assert run.summary["by_status"] == {STATUS_SAFE: 2, STATUS_HAZARD: 2, STATUS_VERIFY: 2}
    assert run.summary["current_by_status"] == run.summary["by_status"] and run.summary["superseded"] == 0
    assert run.location_status == {"O1": STATUS_SAFE, "O2": STATUS_HAZARD, "O3": STATUS_VERIFY,
                                   "R1": STATUS_SAFE, "R2": STATUS_HAZARD, "R3": STATUS_VERIFY}
    assert run.inputs["decision_mode"] == "deterministic rules"


def test_supersession_latest_valid_record_is_current(extended_records, registry, checklist):
    run = run_inspection(extended_records, registry, checklist, as_of=AS_OF, max_age_hours=24)
    f = {x.inspection_id: x for x in run.findings}
    assert not f["E01"].is_current and f["E01"].superseded_by == "E27"
    assert f["E27"].is_current and f["E29"].is_current and f["E28"].is_current
    # rule v1.1 §12.6: records with location / type / time problems neither supersede nor are superseded
    for rid in ("E18", "E19", "E21", "E23", "E24", "E25"):
        assert f[rid].is_current and f[rid].superseded_by == "", rid
    assert run.summary["superseded"] == 18 and run.summary["current_total"] == 12


def test_location_status_is_worst_current_finding(extended_records, registry, checklist):
    run = run_inspection(extended_records, registry, checklist, as_of=AS_OF, max_age_hours=24)
    assert run.location_status == {"O1": STATUS_VERIFY, "O2": STATUS_HAZARD, "O3": STATUS_HAZARD,
                                   "R1": STATUS_HAZARD, "R2": STATUS_VERIFY, "R3": STATUS_HAZARD}


def test_unordered_record_keeps_location_from_being_safe(registry, checklist, make_record):
    recs = [make_record("A", "R1", observed_condition="clear"),
            make_record("B", "R1", timestamp=None, timestamp_raw="??", observed_condition="clear")]
    run = run_inspection(recs, registry, checklist)
    assert run.location_status["R1"] == STATUS_VERIFY


def test_broken_records_never_supersede_a_hazard(registry, checklist, make_record):
    """Rule v1.1 §12.6: a later TYPE_MISMATCH / STALE / FUTURE record does not hide an earlier Hazard."""
    from datetime import timedelta

    base = make_record("A", "O2", timestamp=AS_OF - timedelta(hours=2), observed_condition="uncovered")
    later = [make_record("B", "O2", timestamp=AS_OF - timedelta(hours=1), issue_type="access_route",
                         observed_condition="clear"),
             make_record("C", "O2", timestamp=AS_OF + timedelta(days=1), observed_condition="covered")]
    run = run_inspection([base] + later, registry, checklist, as_of=AS_OF, max_age_hours=24)
    assert all(f.is_current for f in run.findings) and run.location_status["O2"] == STATUS_HAZARD
    stale = make_record("D", "O2", timestamp=AS_OF - timedelta(days=3), observed_condition="covered")
    run = run_inspection([stale, base], registry, checklist, as_of=AS_OF, max_age_hours=24)
    assert all(f.is_current for f in run.findings)


def test_same_timestamp_records_are_both_current(registry, checklist, make_record):
    recs = [make_record("A", "R1", observed_condition="clear"), make_record("B", "R1", observed_condition="blocked")]
    run = run_inspection(recs, registry, checklist)
    assert all(f.is_current for f in run.findings) and run.location_status["R1"] == STATUS_HAZARD


def test_locations_without_records(registry, checklist, make_record):
    run = run_inspection([make_record("A", "O1", observed_condition="covered")], registry, checklist)
    assert run.location_status["O1"] == STATUS_SAFE and run.location_status["R3"] == STATUS_NO_RECORD


def test_json_is_deterministic_and_complete(core_records, registry, checklist):
    a = run_to_json(run_inspection(core_records, registry, checklist))
    b = run_to_json(run_inspection(core_records, registry, checklist))
    assert a == b
    data = json.loads(a)
    assert [f["inspection_id"] for f in data["findings"]] == ["T01", "T02", "T03", "T04", "T05", "T06"]
    assert set(data) == {"as_of", "inputs", "summary", "location_status", "findings"}


def test_csv_export_neutralises_formulas(registry, checklist, make_record):
    rec = make_record("=HYPERLINK(\"http://x\")", "O1", observed_condition="@SUM(A1)", note="+1-2")
    text = findings_to_csv(run_inspection([rec], registry, checklist).findings)
    row = text.splitlines()[1]
    assert row.startswith("\"'=HYPERLINK") and "'@SUM(A1)" in row and "'+1-2" in row


def test_csv_export(core_records, registry, checklist, tmp_path):
    run = run_inspection(core_records, registry, checklist)
    path = tmp_path / "f.csv"
    findings_to_csv(run.findings, path)
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # BOM for Excel
    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
    assert list(rows[0]) == list(FINDING_FIELDS) and len(rows) == 6
    assert [r["priority"] for r in rows] == ["-", "P1", "P3", "-", "P2", "P3"] and rows[1]["rank"] == "1"
    buf = io.StringIO()
    findings_to_csv([f.to_dict() for f in run.findings], buf)
    assert buf.getvalue().splitlines()[0].startswith("inspection_id,location_id")

"""Inspection CSV loader: aliases, encodings, errors, timestamps (SPEC §1, §5)."""
from __future__ import annotations

import io
from datetime import datetime

import pytest

from bimsafe.records import RecordsError, load_records, normalize_issue_type, parse_timestamp


def test_core_file_loads_in_order(core_records):
    assert [r.inspection_id for r in core_records] == ["T01", "T02", "T03", "T04", "T05", "T06"]
    t02 = core_records[1]
    assert t02.timestamp == datetime(2026, 11, 20, 9, 10) and t02.issue_type == "floor_opening"
    assert t02.row_number == 3
    assert core_records[5].note == ""


def test_extended_file_keeps_raw_location_and_unreadable_timestamp(extended_records):
    by_id = {r.inspection_id: r for r in extended_records}
    assert by_id["E20"].location_id == " r2 "
    assert by_id["E23"].timestamp is None and by_id["E23"].timestamp_raw == "yesterday morning"
    assert by_id["E22"].issue_type == ""
    assert by_id["E01"].observed_condition == "Covered"


def test_aliases_case_and_whitespace_in_headers():
    text = " ID ,Location,Inspected_At,TYPE,Observation,Remarks\nA1,o1,2026/11/20 08:00,Floor Opening,covered,ok\n"
    (rec,) = load_records(text.encode())
    assert (rec.inspection_id, rec.location_id, rec.issue_type, rec.observed_condition, rec.note) == \
        ("A1", "o1", "floor_opening", "covered", "ok")
    assert rec.timestamp == datetime(2026, 11, 20, 8, 0)


def test_optional_columns_may_be_absent():
    (rec,) = load_records(b"record_id,loc_id,time,condition\nA1,R1,2026-11-20 08:00,clear\n")
    assert rec.issue_type == "" and rec.note == ""


def test_gbk_file_is_decoded():
    text = "inspection_id,location_id,timestamp,observed_condition,note\nC1,R2,2026-11-21 14:30,通道堵塞,中文记录\n"
    (rec,) = load_records(text.encode("gbk"))
    assert rec.observed_condition == "通道堵塞" and rec.note == "中文记录"


def test_utf8_bom_and_buffers(tmp_path):
    text = "inspection_id,location_id,timestamp,observed_condition\nB1,O2,2026-11-21 08:00,uncovered\n"
    path = tmp_path / "r.csv"
    path.write_bytes(text.encode("utf-8-sig"))
    assert load_records(path)[0].inspection_id == "B1"
    assert load_records(str(path))[0].inspection_id == "B1"
    assert load_records(io.BytesIO(text.encode()))[0].inspection_id == "B1"
    assert load_records(io.StringIO(text))[0].inspection_id == "B1"


@pytest.mark.parametrize("text, message", [
    (b"", "empty"),
    (b"\n\n", "empty"),
    (b"inspection_id,location_id,timestamp,observed_condition\n", "no records"),
    (b"inspection_id,location_id,observed_condition\nA,O1,covered\n", "missing required column.*timestamp"),
    (b"id,location_id,timestamp,observed_condition\nA,O1,2026-11-20 08:00,x\nA,O2,2026-11-20 08:00,y\n",
     "duplicate inspection_id 'A' on lines 2 and 3"),
])
def test_invalid_files_raise_records_error(text, message):
    with pytest.raises(RecordsError, match=message):
        load_records(text)


def test_overflowing_timestamp_is_invalid_not_an_exception():
    (rec,) = load_records(b"id,location_id,timestamp,observed_condition\nA,O1,0001-01-01T00:00:00+09:00,covered\n")
    assert rec.timestamp is None


def test_nul_bytes_raise_records_error():
    with pytest.raises(RecordsError, match="NUL"):
        load_records(b"id,location_id,timestamp,observed_condition\nA,O1,2026-11-20 08:00,cov\x00ered\n")


def test_blank_inspection_id_gets_row_based_id_and_blank_rows_are_skipped():
    recs = load_records(b"id,location_id,timestamp,observed_condition\n,O1,2026-11-20 08:00,covered\n,,,\n")
    assert [r.inspection_id for r in recs] == ["ROW-2"]


@pytest.mark.parametrize("raw, expected", [
    ("2026-11-20 09:00", datetime(2026, 11, 20, 9, 0)),
    ("2026-11-20 09:00:30", datetime(2026, 11, 20, 9, 0, 30)),
    ("2026-11-20T09:00", datetime(2026, 11, 20, 9, 0)),
    ("2026-11-20T09:00:00", datetime(2026, 11, 20, 9, 0)),
    ("2026/11/20 09:00", datetime(2026, 11, 20, 9, 0)),
    ("20/11/2026 09:00", datetime(2026, 11, 20, 9, 0)),
    ("2026-11-20T01:00:00Z", datetime(2026, 11, 20, 9, 0)),          # UTC -> Hong Kong local
    ("2026-11-20T09:00:00+08:00", datetime(2026, 11, 20, 9, 0)),
    ("  2026-11-20 09:00  ", datetime(2026, 11, 20, 9, 0)),
    ("11/12/2026 08:00", datetime(2026, 12, 11, 8, 0)),                 # DD/MM/YYYY (Hong Kong)
    ("２０２６-１１-２０ ０９:００", datetime(2026, 11, 20, 9, 0)),          # full-width digits
])
def test_timestamp_formats(raw, expected):
    assert parse_timestamp(raw) == expected


@pytest.mark.parametrize("raw", ["", "yesterday morning", "2026-13-01 09:00", "31/02/2026 10:00", "9am", None,
                                 "0001-01-01T00:00:00+09:00", "9999-12-31T23:59:59-08:00", "2026-11-20 09:00 HKT"])
def test_unreadable_timestamps_are_none_not_errors(raw):
    assert parse_timestamp(raw) is None


@pytest.mark.parametrize("raw, expected", [("Floor Opening", "floor_opening"), ("access-route", "access_route"),
                                           ("", ""), ("  ACCESS_ROUTE ", "access_route")])
def test_issue_type_normalisation(raw, expected):
    assert normalize_issue_type(raw) == expected

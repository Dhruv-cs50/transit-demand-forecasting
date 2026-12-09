"""Source checks and the History boundary. All ridership here is made up."""
import copy
import gc
import gzip
import hashlib
import json
import logging
import shutil
import stat
import sys
import tempfile
import traceback
import tracemalloc
import types
import weakref
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest
from crowding_old_history import OldHistory, assert_same_table

from crowding import source
from crowding.contract import load_config, service_slot
from crowding.source import (
    History,
    LeakError,
    SourceError,
    combine,
    normalise,
    station_days,
    write_months,
)
from machine_learning_files.bart_stations import API_TO_CODE, CODES

CFG = load_config()
FIXTURE = Path("tests/fixtures/crowding/hourly_unconfirmed.csv")
COLUMNS = ["calendar_date", "service_date", "origin", "destination", "service_hour", "riders"]
PAIRS = [("EMBR", "MONT"), ("12TH", "EMBR")]
GOOD = ["2026-11-01", "8", "EMBR", "MONT", "3"]
# Distinctive made-up values. Tests must use these names, not the values, on any line
# that could appear in a traceback.
ODD_CODE = "QZ7X"
ODD_NUMBER = "7654321"


def config(**contract):
    cfg = copy.deepcopy(CFG)
    cfg["source_contract"].update(contract)
    return cfg


SERVICE_CFG = config(date_meaning="service")


def days_between(first, last):
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def made_rows(first, last, hours=(0, 2, 3, 8, 23), bump=0):
    """Made-up rows. Hours 0 and 2 belong to the evening before in calendar-dated files."""
    return [[day.isoformat(), str(hour), o, d, str(day.day + hour + i + bump)]
            for day in days_between(first, last) for hour in hours
            for i, (o, d) in enumerate(PAIRS)]


def write_raw(path, rows):
    data = "".join(",".join(r) + "\n" for r in rows).encode()
    path.write_bytes(gzip.compress(data) if path.suffix == ".gz" else data)
    return path


@pytest.fixture
def load(tmp_path):
    """Write made-up rows to a raw file and normalise it."""
    def _load(rows, cfg=CFG, as_of=date(2027, 2, 1)):
        return normalise(write_raw(tmp_path / "raw.csv", rows), cfg, as_of)
    return _load


@pytest.fixture
def trips():
    return normalise(FIXTURE, CFG, as_of=date(2026, 12, 1))


@pytest.fixture
def root(tmp_path, load):
    """August-December 2026, so every test cutoff has later months on disk."""
    path = tmp_path / "root"
    write_months(load(made_rows(date(2026, 8, 1), date(2026, 12, 31))), path,
                 date_meaning="calendar")
    return path


@pytest.fixture
def temp_folder(tmp_path, monkeypatch):
    """Temporary folders go here, so tests can check that they are removed."""
    path = tmp_path / "temp"
    path.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(path))
    return path


def write_in_two_tables(trips, root, *, date_meaning):
    """`combine_and_write`, with each month's rows split between two tables."""
    return source.combine_and_write(iter([trips[::2], trips[1::2]]), root,
                                    date_meaning=date_meaning)


@pytest.fixture(params=["write_months", "combine_and_write"])
def write(request, temp_folder):
    """Run a test on both functions, and check that no temporary files are left."""
    yield write_months if request.param == "write_months" else write_in_two_tables
    assert not list(temp_folder.iterdir())


@pytest.fixture
def make_raw(tmp_path):
    """A good November file with exactly one fault."""
    def _make(bad):
        rows = made_rows(date(2026, 11, 1), date(2026, 11, 30))
        if bad == "columns":
            rows[-1] = rows[-1][:-1]
        elif bad == "station":
            rows[5][2] = "ZZZZ"
        elif bad == "duplicate":
            rows.append(rows[0][:-1] + ["999"])
        elif bad == "negative":
            rows[5][4] = "-1"
        elif bad == "missing_date":
            rows = [r for r in rows if r[0] != "2026-11-15"]
        elif bad == "future_date":
            rows += made_rows(date(2026, 12, 1), date(2026, 12, 2))
        raw = write_raw(tmp_path / f"{bad}.csv.gz", rows)
        if bad == "unreadable":
            raw.write_bytes(raw.read_bytes()[: raw.stat().st_size // 2])
        return raw
    return _make


# --- normalise ---------------------------------------------------------------


def test_fixture_is_normalised(trips):
    assert list(trips.columns) == COLUMNS
    assert str(trips.calendar_date.dtype) == str(trips.service_date.dtype) == "datetime64[us]"
    assert trips.riders.dtype == trips.service_hour.dtype == "int64"
    first, late = trips.iloc[0], trips.iloc[5]
    assert tuple(first) == (pd.Timestamp("2026-11-01"), pd.Timestamp("2026-10-31"),
                            "EM", "MT", 25, 4)
    assert tuple(late) == (pd.Timestamp("2026-11-02"), pd.Timestamp("2026-11-01"),
                           "EM", "DC", 24, 3)
    assert trips.riders.sum() == 473


def test_good_made_up_file_passes(make_raw):
    assert len(normalise(make_raw("none"), CFG, as_of=date(2026, 12, 1))) == 300


@pytest.mark.parametrize("bad", ["columns", "unreadable", "station", "duplicate",
                                 "negative", "missing_date", "future_date"])
def test_bad_file_is_rejected(bad, make_raw):
    with pytest.raises(SourceError, match=f"^{bad}"):
        normalise(make_raw(bad), CFG, as_of=date(2026, 12, 1))


@pytest.mark.parametrize("field,value,check", [
    # A value of some other type: the columns are not what we think they are.
    (0, "EMBR", "columns"), (0, "8", "columns"),
    (1, "EMBR", "columns"), (1, "2026-11-01", "columns"), (1, "abc", "columns"),
    (2, "8", "columns"), (2, "1234", "columns"), (2, "2026-11-01", "columns"),
    (3, "EM", "columns"), (3, "Embarcadero", "columns"),
    (4, "MONT", "columns"), (4, "2026-11-01", "columns"),
    # The right type with a bad value.
    (0, "", "unreadable"), (0, "2026-13-01", "unreadable"), (0, "11/01/2026", "unreadable"),
    (0, "20261101", "unreadable"), (0, "2026-W45-7", "unreadable"),
    (1, "", "unreadable"), (1, "24", "unreadable"), (1, "-1", "unreadable"),
    (1, "8.5", "unreadable"), (1, "NaN", "unreadable"),
    (2, "", "unreadable"), (3, " ", "unreadable"), (3, "NULL", "unreadable"),
    (4, "", "unreadable"), (4, "1.5", "unreadable"), (4, "nan", "unreadable"),
    (4, "9" * 30, "unreadable"),
    (2, "ZZZZ", "station"), (3, "18TH", "station"), (3, "embr", "station"),
    (4, "-3", "negative"),
])
def test_bad_value_names_its_check(field, value, check, load):
    row = list(GOOD)
    row[field] = value
    with pytest.raises(SourceError, match=f"^{check} "):
        load([GOOD[:1] + ["9"] + GOOD[2:], row])


def test_columns_is_reported_before_bad_values_in_other_fields(load):
    with pytest.raises(SourceError, match="^columns "):
        load([["", "EMBR", "ZZZZ", "MONT", "-1"]])


@pytest.mark.parametrize("row", [GOOD[:4], GOOD + ["1"]])
def test_wrong_number_of_fields_is_columns(row, load):
    with pytest.raises(SourceError, match="^columns "):
        load([GOOD, row])
    with pytest.raises(SourceError, match="^columns "):
        load([row])


def test_header_setting(load):
    header = CFG["source_contract"]["columns"]
    with_header = config(has_header=True)
    pd.testing.assert_frame_equal(load([header, GOOD], with_header), load([GOOD]))
    for rows, cfg in [
        ([GOOD, GOOD[:1] + ["9"] + GOOD[2:]], with_header),             # header missing
        ([header[::-1], GOOD], with_header),                            # wrong order
        ([header[:4], GOOD[:4]], with_header),                          # too few columns
        ([header, GOOD], CFG),                                          # header not expected
    ]:
        with pytest.raises(SourceError, match="^columns "):
            load(rows, cfg)


@pytest.mark.parametrize("name,data", [
    ("empty.csv", b""),
    ("empty.csv.gz", gzip.compress(b"")),
    ("zero_bytes.csv.gz", b""),
    ("not_gzip.csv.gz", b"2026-11-01,8,EMBR,MONT,3\n"),
    ("not_utf8.csv", b"2026-11-01,8,EMBR,MONT,\xff\n"),
    ("damaged.csv.gz", gzip.compress(b"2026-11-01,8,EMBR,MONT,3\n")[:-8] + b"\0" * 8),
])
def test_unreadable_files(name, data, tmp_path):
    (tmp_path / name).write_bytes(data)
    with pytest.raises(SourceError, match="^unreadable "):
        normalise(tmp_path / name, CFG, as_of=date(2026, 12, 1))


def test_header_without_rows_is_unreadable(load):
    with pytest.raises(SourceError, match="^unreadable "):
        load([CFG["source_contract"]["columns"]], config(has_header=True))


def test_missing_file_is_not_a_source_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        normalise(tmp_path / "nope.csv", CFG, as_of=date(2026, 12, 1))


def test_duplicate_in_a_different_chunk_is_rejected(make_raw, monkeypatch):
    whole = normalise(make_raw("none"), CFG, as_of=date(2026, 12, 1))
    monkeypatch.setattr(source, "BLOCK_BYTES", 256)
    chunks = []
    real = source._parse_chunk
    monkeypatch.setattr(source, "_parse_chunk",
                        lambda *a, **k: chunks.append(1) or real(*a, **k))
    pd.testing.assert_frame_equal(
        normalise(make_raw("none"), CFG, as_of=date(2026, 12, 1)), whole)
    assert len(chunks) > 10
    with pytest.raises(SourceError, match="^duplicate "):   # first row repeated at the end
        normalise(make_raw("duplicate"), CFG, as_of=date(2026, 12, 1))


def test_dates_are_checked_across_the_network_not_per_station(load):
    rows = made_rows(date(2026, 11, 1), date(2026, 11, 3))
    rows = [r for r in rows if not (r[0] == "2026-11-02" and r[2] == "EMBR")]
    days = station_days(load(rows), [date(2026, 11, 2)]).set_index("station").riders
    assert days["12"] > 0
    with pytest.raises(SourceError, match="^missing_date .*2026-11-02"):
        load([r for r in rows if r[0] != "2026-11-02"])


def test_source_date_on_as_of_is_not_in_the_future(load):
    rows = made_rows(date(2026, 11, 1), date(2026, 11, 2))
    assert len(load(rows, as_of=date(2026, 11, 2))) == len(rows)
    with pytest.raises(SourceError, match="^future_date "):
        load(rows, as_of=date(2026, 11, 1))


def test_future_check_uses_the_source_date_for_service_dated_files(load):
    # Hour 1 on service date Nov 2 is Nov 3 on the calendar, but its source date is Nov 2.
    got = load([["2026-11-02", "1", "EMBR", "MONT", "3"]], SERVICE_CFG, as_of=date(2026, 11, 2))
    assert got.calendar_date[0] == pd.Timestamp("2026-11-03")


@pytest.mark.parametrize("meaning", ["calendar", "service"])
def test_vectorised_slots_match_service_slot(meaning, load):
    # Covers an ordinary day, both clock changes, and month and year ends.
    blocks = [(date(2026, 3, 7), date(2026, 3, 9)), (date(2026, 10, 31), date(2026, 11, 2)),
              (date(2026, 12, 31), date(2027, 1, 1)), (date(2028, 2, 28), date(2028, 3, 1))]
    for first, last in blocks:
        wanted = [(day, hour) for day in days_between(first, last) for hour in range(24)]
        got = load([[d.isoformat(), str(h), "EMBR", "MONT", "1"] for d, h in wanted],
                   config(date_meaning=meaning), as_of=date(2028, 12, 31))
        assert list(zip(got.service_date.dt.date, got.service_hour)) == [
            service_slot(d, h, meaning) for d, h in wanted]
        late = timedelta(days=1 if meaning == "service" else 0)
        assert list(got.calendar_date.dt.date) == [
            d + late if h < 3 else d for d, h in wanted]


def test_unknown_date_meaning_is_refused(load, tmp_path, trips):
    with pytest.raises(ValueError, match="date_meaning"):
        load([GOOD], config(date_meaning="local"))
    with pytest.raises(ValueError, match="date_meaning"):
        write_months(trips, tmp_path / "root", date_meaning="local")


def test_rows_before_history_start_are_left_out_and_counted(load, caplog):
    rows = made_rows(date(2022, 1, 1), date(2022, 1, 2))
    with caplog.at_level(logging.INFO, logger="crowding.source"):
        got = load(rows)
    dropped = [r for r in rows if r[0] == "2022-01-01" and int(r[1]) < 3]
    riders = sum(int(r[4]) for r in dropped)
    assert got.service_date.min() == pd.Timestamp("2022-01-01")
    assert got.attrs == {"dropped_rows": 4, "dropped_riders": riders}
    assert got.riders.sum() + riders == sum(int(r[4]) for r in rows)
    assert any("4 rows" in m and f"{riders} riders" in m for m in caplog.messages)
    assert load(rows, SERVICE_CFG).attrs == {"dropped_rows": 0, "dropped_riders": 0}


def test_all_fifty_station_codes_are_mapped(load):
    rows = [["2026-11-01", "8", api, "EMBR", "1"] for api in API_TO_CODE]
    assert list(load(rows).origin) == list(API_TO_CODE.values())


# --- errors never contain raw values ------------------------------------------


def assert_no_raw_value(err, *values):
    """Check the message, formatted traceback and every linked exception."""
    texts, queue, seen = ["".join(traceback.format_exception(err))], [err], set()
    while queue:
        e = queue.pop()
        if e is None or id(e) in seen:
            continue
        seen.add(id(e))
        texts += [str(e), repr(e), repr(e.args), repr(getattr(e, "__notes__", []))]
        texts.append(repr(getattr(e, "object", None)))   # raw bytes in a UnicodeDecodeError
        texts += traceback.format_exception_only(e)
        queue += [e.__cause__, e.__context__]   # __context__ stays set after `from None`
    for value in values:
        assert not [t for t in texts if value in t]


def odd_rows(first=date(2026, 11, 1), last=date(2026, 11, 3)):
    """Good rows that all have the distinctive rider count."""
    return [r[:4] + [ODD_NUMBER] for r in made_rows(first, last)]


def with_value(field, value):
    rows = odd_rows()
    rows[7][field] = value
    return rows


HEADER = CFG["source_contract"]["columns"]
HEADER_CFG = config(has_header=True)


@pytest.mark.parametrize("check,rows,cfg,value", [
    ("columns", with_value(0, ODD_CODE), CFG, ODD_CODE),
    ("columns", with_value(1, ODD_CODE), CFG, ODD_CODE),
    ("columns", with_value(2, ODD_CODE + "Z"), CFG, ODD_CODE),
    ("columns", with_value(4, ODD_CODE), CFG, ODD_CODE),
    ("columns", odd_rows() + [GOOD[:2] + [ODD_CODE, "MONT"]], CFG, ODD_CODE),   # too few
    ("columns", odd_rows() + [GOOD + [ODD_CODE]], CFG, ODD_CODE),               # too many
    ("columns", odd_rows(), HEADER_CFG, ODD_NUMBER),                            # no header
    ("columns", [[ODD_CODE] + HEADER[1:]] + odd_rows(), HEADER_CFG, ODD_CODE),
    ("columns", [HEADER + [ODD_CODE]] + [GOOD + ["1"]], HEADER_CFG, ODD_CODE),
    ("unreadable", with_value(0, ODD_NUMBER), CFG, ODD_NUMBER),
    ("unreadable", with_value(0, "2026-77-77"), CFG, "-77"),
    ("unreadable", with_value(1, ODD_NUMBER), CFG, ODD_NUMBER),
    ("unreadable", with_value(4, ODD_NUMBER + ".5"), CFG, ODD_NUMBER),
    ("station", with_value(3, ODD_CODE), CFG, ODD_CODE),
    ("negative", with_value(4, "-" + ODD_NUMBER), CFG, ODD_NUMBER),
    ("duplicate", odd_rows() + odd_rows()[:1], CFG, ODD_NUMBER),
    ("missing_date", odd_rows() + odd_rows(date(2026, 11, 9), date(2026, 11, 9)), CFG,
     ODD_NUMBER),
    ("future_date", odd_rows(last=date(2026, 12, 2)), CFG, ODD_NUMBER),
])
def test_row_errors_do_not_contain_raw_values(check, rows, cfg, value, load):
    with pytest.raises(SourceError, match=f"^{check} ") as caught:
        load(rows, cfg, as_of=date(2026, 12, 1))
    assert_no_raw_value(caught.value, value, ODD_NUMBER)


@pytest.mark.parametrize("kind", ["cut_gzip", "damaged_gzip", "not_gzip", "not_utf8"])
def test_unreadable_file_errors_do_not_contain_raw_values(kind, tmp_path):
    data = f"{ODD_CODE},{ODD_NUMBER},EMBR,MONT,3\n".encode()
    packed = gzip.compress(data)
    name, content = {
        "cut_gzip": ("x.csv.gz", packed[: len(packed) // 2]),
        "damaged_gzip": ("x.csv.gz", packed[:-8] + b"\0" * 8),
        "not_gzip": ("x.csv.gz", data),
        "not_utf8": ("x.csv", data + b"\xff" + data),
    }[kind]
    (tmp_path / name).write_bytes(content)
    with pytest.raises(SourceError, match="^unreadable ") as caught:
        normalise(tmp_path / name, CFG, as_of=date(2026, 12, 1))
    # BadGzipFile quotes the first two bytes, so check for those as well.
    assert_no_raw_value(caught.value, ODD_CODE, ODD_CODE[:2], ODD_NUMBER)


@pytest.fixture
def unraisable(monkeypatch):
    """Collect errors that Python would print as `Exception ignored` instead of raising."""
    caught = []
    monkeypatch.setattr(sys, "unraisablehook", lambda u: caught.append(type(u.exc_value)))
    return caught


@pytest.mark.parametrize("first_row", [
    f"2026-11-01,8,{ODD_CODE},MONT".encode() + b"\xff," + ODD_NUMBER.encode(),   # no header
    b"date,hour,origin,destination,rid\xe9rs",                                  # Latin-1 header
], ids=["missing_header", "latin1_header"])
@pytest.mark.parametrize("rows_after", [0, 1])
def test_non_utf8_header_is_columns(first_row, rows_after, tmp_path, unraisable):
    raw = tmp_path / "raw.csv"
    raw.write_bytes(first_row + b"\n" + (",".join(GOOD) + "\n").encode() * rows_after)
    with pytest.raises(SourceError,
                       match=r"^columns raw\.csv: header is not valid UTF-8$") as caught:
        normalise(raw, HEADER_CFG, as_of=date(2026, 12, 1))
    assert_no_raw_value(caught.value, ODD_CODE, ODD_NUMBER, "MONT", "rid")
    assert unraisable == []


@pytest.mark.parametrize("block_bytes", [1 << 24, 256])     # one chunk, or a late chunk
@pytest.mark.parametrize("cfg", [CFG, HEADER_CFG], ids=["no_header", "header"])
@pytest.mark.parametrize("check,fields", [
    ("unreadable", GOOD[:2] + [ODD_CODE, "MONT", ODD_NUMBER]),
    ("columns", GOOD[:2] + [ODD_CODE]),                      # too few
    ("columns", GOOD[:2] + [ODD_CODE, "MONT", "1", "2"]),    # too many
], ids=["right_length", "short", "long"])
def test_non_utf8_data_rows_are_source_errors(
        check, fields, cfg, block_bytes, tmp_path, monkeypatch, unraisable):
    monkeypatch.setattr(source, "BLOCK_BYTES", block_bytes)
    rows = made_rows(date(2026, 11, 1), date(2026, 11, 3))
    if cfg is HEADER_CFG:
        rows.insert(0, HEADER)
    raw = write_raw(tmp_path / "raw.csv", rows)
    raw.write_bytes(raw.read_bytes() + ",".join(fields).encode() + b"\xff\n")
    with pytest.raises(SourceError, match=f"^{check} ") as caught:
        normalise(raw, cfg, as_of=date(2026, 12, 1))
    if check == "columns":
        assert str(caught.value).endswith(f"a row has {len(fields)} fields, expected 5")
    assert_no_raw_value(caught.value, ODD_CODE, ODD_NUMBER)
    assert unraisable == []


def test_combine_and_write_errors_do_not_contain_raw_values(load, tmp_path):
    frame = load(odd_rows())
    with pytest.raises(SourceError, match="^duplicate ") as caught:
        combine([frame, frame])
    assert_no_raw_value(caught.value, ODD_NUMBER)

    unknown = frame.astype({"origin": str})
    unknown.loc[3, "origin"] = ODD_CODE
    for call in (lambda: combine([unknown]),
                 lambda: write_months(unknown, tmp_path / "root", date_meaning="calendar")):
        with pytest.raises(SourceError, match="^station 1 unknown") as caught:
            call()
        assert_no_raw_value(caught.value, ODD_CODE, ODD_NUMBER)


def test_header_error_names_the_missing_expected_columns(load):
    with pytest.raises(SourceError, match="^columns .*missing.*hour, riders$"):
        load([["date", "x", "origin", "destination", "y"], GOOD], HEADER_CFG)
    with pytest.raises(SourceError, match="^columns .*order"):
        load([HEADER[::-1], GOOD], HEADER_CFG)
    with pytest.raises(SourceError, match="^columns .*6 fields, expected 5"):
        load([HEADER + ["x"], GOOD + ["1"]], HEADER_CFG)


def test_bad_value_error_gives_the_column_count_and_row(make_raw, load, monkeypatch):
    rows = made_rows(date(2026, 11, 1), date(2026, 11, 30))
    rows[250][2], rows[251][2] = "ZZZZ", "YYYY"
    with pytest.raises(SourceError, match="^station .*: 2 .*origin.*first at data row 251$"):
        load(rows)
    monkeypatch.setattr(source, "BLOCK_BYTES", 256)   # the row number counts earlier chunks
    with pytest.raises(SourceError, match="^station .*origin.*first at data row 251$"):
        load(rows)


# --- combine -----------------------------------------------------------------


def test_combine_rejects_duplicates_across_files(load):
    first = load(made_rows(date(2026, 11, 1), date(2026, 11, 3)))
    second = load(made_rows(date(2026, 11, 3), date(2026, 11, 5), bump=1))
    with pytest.raises(SourceError, match="^duplicate "):
        combine([first, second])


def test_combine_keeps_every_row_and_type(load):
    frames = [load(made_rows(date(2022, 1, 1), date(2022, 1, 3))),
              load(made_rows(date(2022, 1, 4), date(2022, 1, 5)))]
    got = combine(frames)
    assert got.dtypes.equals(frames[0].dtypes)
    assert len(got) == sum(map(len, frames))
    assert got.riders.sum() == sum(f.riders.sum() for f in frames)
    assert got.attrs == {}   # per-file drop counts would be wrong for the total


def test_december_31_after_midnight_comes_from_the_next_years_file(load, tmp_path):
    old = load(made_rows(date(2025, 12, 1), date(2025, 12, 31)))
    new = load(made_rows(date(2026, 1, 1), date(2026, 1, 31)))
    root = tmp_path / "root"
    alone = write_months(old, root, date_meaning="calendar")
    assert not alone["2025-12"].last_day_complete
    both = write_months(combine([old, new]), root, date_meaning="calendar")
    assert both["2025-12"].last_day_complete
    night = History.until(root, date(2026, 1, 31)).trips(date(2025, 12, 31), date(2025, 12, 31))
    late = night[night.service_hour >= 24]
    assert len(late) == 4 and (late.calendar_date == pd.Timestamp("2026-01-01")).all()


# --- write_months ------------------------------------------------------------


def november(load, **kwargs):
    return load(made_rows(date(2026, 11, 1), date(2026, 11, 30), **kwargs))


def expected_hash(rows):
    """The canonical hash, rebuilt with the standard library only."""
    lines = []
    for day, hour, o, d, riders in rows:
        service, slot = service_slot(date.fromisoformat(day), int(hour), "calendar")
        lines.append((service.isoformat(), slot, API_TO_CODE[o], API_TO_CODE[d], day, riders))
    text = "".join(f"{cal},{service},{o},{d},{slot},{riders}\n"
                   for service, slot, o, d, cal, riders in sorted(lines))
    return hashlib.sha256(text.encode()).hexdigest()


def test_hash_is_the_sorted_csv(load, tmp_path):
    rows = made_rows(date(2026, 11, 1), date(2026, 12, 1))
    info = write_months(load(rows), tmp_path / "root", date_meaning="calendar")["2026-11"]

    def service_day(r):
        return service_slot(date.fromisoformat(r[0]), int(r[1]), "calendar")[0]
    in_month = [r for r in rows if service_day(r).month == 11]
    assert info.content_sha256 == expected_hash(in_month)
    assert info.body_sha256 == expected_hash([r for r in in_month if service_day(r).day < 30])


def test_content_hash_ignores_row_order(load, tmp_path):
    frame = load(made_rows(date(2026, 11, 1), date(2026, 12, 1)))
    shuffled = frame.sample(frac=1, random_state=0)
    as_text = shuffled.astype({"origin": str, "destination": str})
    results = [write_months(f, tmp_path / name, date_meaning="calendar")
               for name, f in [("a", frame), ("b", shuffled), ("c", as_text), ("a", frame)]]
    assert list(results[0]) == ["2026-11"]
    assert all(r == results[0] for r in results)


def test_changing_one_old_month_changes_only_its_hash(load, tmp_path):
    rows = made_rows(date(2026, 8, 1), date(2026, 12, 31))
    before = write_months(load(rows), tmp_path / "root", date_meaning="calendar")
    for r in rows:
        if r[:4] == ["2026-09-15", "8", "EMBR", "MONT"]:
            r[4] = "1000"
    after = write_months(load(rows), tmp_path / "root", date_meaning="calendar")
    assert list(after) == ["2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
    assert [m for m in after if after[m] != before[m]] == ["2026-09"]
    assert after["2026-09"].body_sha256 != before["2026-09"].body_sha256
    assert after["2026-09"].content_sha256 != before["2026-09"].content_sha256


def test_next_file_completes_the_last_day(load, tmp_path):
    nov = november(load)
    first = write_months(nov, tmp_path / "root", date_meaning="calendar")["2026-11"]
    assert first.content_sha256 == first.body_sha256   # only full days are hashed
    december = load(made_rows(date(2026, 12, 1), date(2026, 12, 31)))
    second = write_months(combine([nov, december]), tmp_path / "root",
                          date_meaning="calendar")["2026-11"]
    assert (first.last_day_complete, second.last_day_complete) == (False, True)
    assert first.content_sha256 != second.content_sha256
    assert first.body_sha256 == second.body_sha256


def test_any_row_on_the_first_completes_the_last_day(load, tmp_path):
    # No rows before 3 AM on December 1, but the file does cover that date.
    frame = combine([november(load),
                     load(made_rows(date(2026, 12, 1), date(2026, 12, 1), hours=(8,)))])
    info = write_months(frame, tmp_path / "root", date_meaning="calendar")["2026-11"]
    assert info.last_day_complete


def test_monthly_totals_are_preserved(load, tmp_path):
    frame = load(made_rows(date(2026, 8, 1), date(2026, 12, 31)))
    root = tmp_path / "root"
    months = write_months(frame, root, date_meaning="calendar")
    totals = frame.groupby(frame.service_date.dt.strftime("%Y-%m")).riders.sum()
    for month in months:
        stored = pd.read_parquet(root / "trips" / f"{month}.parquet")
        assert stored.riders.sum() == totals[month]
        assert set(stored.service_date.dt.strftime("%Y-%m")) == {month}
    assert totals.drop(list(months)).index.tolist() == ["2026-07"]   # only Aug 1, 12-3 AM


def test_stored_month_keeps_the_open_day_and_its_calendar_dates(load, tmp_path):
    write_months(november(load), tmp_path / "root", date_meaning="calendar")
    stored = pd.read_parquet(tmp_path / "root" / "trips" / "2026-11.parquet")
    open_day = stored[stored.service_date == pd.Timestamp("2026-11-30")]
    assert list(stored.columns) == COLUMNS
    assert sorted(open_day.service_hour.unique()) == [3, 8, 23]
    assert (open_day.calendar_date == pd.Timestamp("2026-11-30")).all()


def test_month_with_a_missing_date_is_not_written(load, tmp_path):
    frame = load(made_rows(date(2026, 10, 2), date(2026, 11, 29)))
    assert write_months(frame, tmp_path / "root", date_meaning="calendar") == {}
    assert not list((tmp_path / "root").rglob("*.parquet"))


def test_service_dated_month_is_judged_by_service_dates(load, tmp_path):
    rows = made_rows(date(2026, 11, 1), date(2026, 11, 29))
    # Nov 29's 12-3 AM rows are dated Nov 30 on the calendar, but service day 30 is missing.
    assert write_months(load(rows, SERVICE_CFG), tmp_path / "a", date_meaning="service") == {}


def test_drop_counts_are_not_stored_in_parquet(load, tmp_path):
    frame = load(made_rows(date(2022, 1, 1), date(2022, 1, 31)))
    write_months(frame, tmp_path / "root", date_meaning="calendar")
    metadata = pq.read_schema(tmp_path / "root" / "trips" / "2022-01.parquet").metadata
    assert json.loads(metadata[b"pandas"])["attributes"] == {}
    assert frame.attrs["dropped_rows"] == 4   # the caller's frame is untouched


def test_second_date_meaning_is_refused_and_nothing_changes(load, root):
    def snapshot():
        return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    before = snapshot()
    assert json.loads((root / "meta.json").read_text())["date_meaning"] == "calendar"
    with pytest.raises(SourceError, match="^meta .*calendar.*service"):
        write_months(load(made_rows(date(2026, 11, 1), date(2026, 11, 30)), SERVICE_CFG),
                     root, date_meaning="service")
    assert snapshot() == before


def test_failed_write_keeps_the_old_month_and_leaves_no_partial_file(
        load, root, monkeypatch, write):
    def snapshot():   # meta.json may change: the month's flag is lowered first
        return {p: p.read_bytes() for p in root.rglob("*")
                if p.is_file() and p.name != "meta.json"}
    before = snapshot()
    real_write = pd.DataFrame.to_parquet
    half_written = []

    def half_write(self, path, **kwargs):
        if not Path(path).is_relative_to(root):   # combine_and_write's temporary files
            return real_write(self, path, **kwargs)
        half_written.append(Path(path).name)
        Path(path).write_bytes(b"PAR1 half a file")
        raise OSError("disk full")
    monkeypatch.setattr(pd.DataFrame, "to_parquet", half_write)
    with pytest.raises(OSError, match="disk full"):
        write(november(load, bump=5), root, date_meaning="calendar")
    assert len(half_written) == 1 and "2026-11.parquet" in half_written[0]
    assert snapshot() == before


def stored_flags(root):
    return json.loads((root / "meta.json").read_text())["last_day_complete"]


def test_last_day_flags_are_stored_and_updated_one_month_at_a_time(load, root):
    flags = {"2026-08": True, "2026-09": True, "2026-10": True, "2026-11": True,
             "2026-12": False}
    assert stored_flags(root) == flags
    write_months(november(load), root, date_meaning="calendar")          # now open
    assert stored_flags(root) == flags | {"2026-11": False}
    write_months(load(made_rows(date(2026, 11, 1), date(2026, 12, 1))), root,
                 date_meaning="calendar")                                # complete again
    assert stored_flags(root) == flags


@pytest.mark.parametrize("start,end", [
    ("none", "open"), ("none", "complete"), ("open", "complete"),
    ("complete", "open"), ("complete", "complete"), ("open", "open"),
])
def test_failure_at_any_point_never_marks_an_open_month_complete(
        start, end, load, tmp_path, monkeypatch, write):
    """Stop the run before each file replacement in turn, then check the result."""
    frames = {"open": november(load),
              "complete": load(made_rows(date(2026, 11, 1), date(2026, 12, 1), bump=1))}
    december = load(made_rows(date(2026, 12, 1), date(2026, 12, 31)))
    real_replace = source.os.replace
    open_after_failure = 0
    for fail_at in range(10):
        root = tmp_path / f"fail_{fail_at}"
        write_months(december, root, date_meaning="calendar")
        if start != "none":
            write_months(frames[start], root, date_meaning="calendar")
        calls = []

        def failing_replace(src, dst):
            calls.append(Path(dst).name)
            if len(calls) == fail_at + 1:
                raise OSError("stopped")
            real_replace(src, dst)

        with monkeypatch.context() as m:
            m.setattr(source.os, "replace", failing_replace)
            try:
                write(frames[end], root, date_meaning="calendar")
                finished = True
            except OSError:
                finished = False

        november_file = root / "trips" / "2026-11.parquet"
        truly_complete = november_file.exists() and (
            pd.read_parquet(november_file).calendar_date == pd.Timestamp("2026-12-01")).any()
        if november_file.exists() and not truly_complete:
            open_after_failure += not finished
            with pytest.raises(SourceError, match="^open_day .*2026-11"):
                History.until(root, date(2026, 12, 31))
        if stored_flags(root).get("2026-11"):
            assert truly_complete
        assert not list(root.rglob("*.tmp"))
        if finished:
            break
    assert finished and len(calls) == 2 and set(calls) == {"meta.json", "2026-11.parquet"}
    if start == "open":
        assert open_after_failure
    if end == "complete":
        assert not everything(History.until(root, date(2026, 12, 31))).empty


def test_failure_between_parquet_and_meta_leaves_the_new_month_rejected(
        load, root, monkeypatch, write):
    """The parquet file is replaced, then saving its flag fails."""
    write_months(november(load), root, date_meaning="calendar")
    real_replace = source.os.replace

    def meta_fails(src, dst):
        if Path(dst).name == "meta.json":
            raise OSError("stopped")
        real_replace(src, dst)

    monkeypatch.setattr(source.os, "replace", meta_fails)
    with pytest.raises(OSError, match="stopped"):
        write(load(made_rows(date(2026, 11, 1), date(2026, 12, 1))), root,
              date_meaning="calendar")
    stored = pd.read_parquet(root / "trips" / "2026-11.parquet")
    assert (stored.calendar_date == pd.Timestamp("2026-12-01")).any()   # it was replaced
    with pytest.raises(SourceError, match="^open_day .*2026-11"):
        History.until(root, date(2026, 12, 31))


def test_complete_month_rewritten_as_open_is_rejected_if_the_run_then_fails(
        load, root, monkeypatch, write):
    """Let the parquet replacement happen, then stop the run at once."""
    assert stored_flags(root)["2026-11"] is True
    real_replace = source.os.replace

    def stop_after_parquet(src, dst):
        real_replace(src, dst)
        if Path(dst).name == "2026-11.parquet":
            raise OSError("stopped")

    monkeypatch.setattr(source.os, "replace", stop_after_parquet)
    with pytest.raises(OSError, match="stopped"):
        write(november(load), root, date_meaning="calendar")
    stored = pd.read_parquet(root / "trips" / "2026-11.parquet")
    assert not (stored.calendar_date == pd.Timestamp("2026-12-01")).any()   # now open
    with pytest.raises(SourceError, match="^open_day .*2026-11"):
        History.until(root, date(2026, 12, 31))
    assert History.until(root, date(2026, 11, 30)).last_full_day == date(2026, 11, 29)


# --- combine_and_write --------------------------------------------------------


def files_in(root):
    """The exact bytes of every file, or None if the folder does not exist."""
    if not root.exists():
        return None
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file()}


def make_root(name, start, load, tmp_path, cfg=CFG):
    """`new` does not exist. `existing` has September 2025 to February 2026."""
    root = tmp_path / name
    if start == "existing":
        write_months(load(made_rows(date(2025, 9, 1), date(2026, 2, 28), bump=7), cfg), root,
                     date_meaning=cfg["source_contract"]["date_meaning"])
    return root


# Each gets the tables for October 15 to December 31, January to February, and March 1-10.
TABLES = {
    "in_order": lambda a, b, c: [a, b, c],
    "one_table": lambda a, b, c: [a],      # December 31 stays open in calendar-dated files
    "files_and_rows_shuffled": lambda a, b, c: [
        c, b.sample(frac=1, random_state=0), a.sample(frac=1, random_state=1)],
    "months_split_between_tables": lambda a, b, c: [b[1::2], c, a, b[::2]],
    "other_types": lambda a, b, c: [
        a.astype({"origin": str, "destination": str}),
        b.astype({"calendar_date": "datetime64[s]", "service_date": "datetime64[ns]"})],
    "mixed_number_types": lambda a, b, c: [
        a.astype({"riders": "int32", "service_hour": "int8"}), b, c.assign(riders=c.riders / 2)],
    "extra_column": lambda a, b, c: [a.assign(extra=1), b],
    "some_empty": lambda a, b, c: [b[:0], a, b, b[:0]],
    "all_empty": lambda a, b, c: [a[:0], b[:0]],
    "month_without_rows": lambda a, b, c: [
        b.assign(service_date=b.service_date - timedelta(days=800))],
}


@pytest.mark.parametrize("start", ["new", "existing"])
@pytest.mark.parametrize("cfg", [CFG, SERVICE_CFG], ids=["calendar", "service"])
@pytest.mark.parametrize("tables", TABLES.values(), ids=TABLES)
def test_combine_and_write_matches_combine_then_write_months(
        tables, cfg, start, load, tmp_path, temp_folder, caplog):
    meaning = cfg["source_contract"]["date_meaning"]
    frames = tables(load(made_rows(date(2025, 10, 15), date(2025, 12, 31)), cfg),
                    load(made_rows(date(2026, 1, 1), date(2026, 2, 28)), cfg),
                    load(made_rows(date(2026, 3, 1), date(2026, 3, 10)), cfg))
    for frame in frames:
        frame.attrs = {"dropped_rows": 4}
    before = [frame.copy() for frame in frames]
    roots = [make_root(name, start, load, tmp_path, cfg) for name in ("a", "b")]
    results, logs = [], []
    with caplog.at_level(logging.INFO, logger="crowding.source"):
        for root, run in zip(roots, [
                lambda root: write_months(combine(frames), root, date_meaning=meaning),
                lambda root: source.combine_and_write(iter(frames), root, date_meaning=meaning)]):
            caplog.clear()
            results.append(run(root))
            logs.append(caplog.messages[:])

    assert list(results[0].items()) == list(results[1].items())   # same order as well
    assert logs[0] == logs[1]
    old, new = [files_in(root) for root in roots]
    assert list(old) and old["meta.json"] == new["meta.json"]
    assert old == new   # same bytes, so the same rows, types and schema
    for month in results[1]:
        schema = pq.read_schema(roots[1] / "trips" / f"{month}.parquet")
        assert schema.names == COLUMNS
        assert json.loads(schema.metadata[b"pandas"])["attributes"] == {}
    for frame, copied in zip(frames, before):
        pd.testing.assert_frame_equal(frame, copied)
        assert frame.attrs == copied.attrs
    assert not list(temp_folder.iterdir())


def test_combine_and_write_completes_december_31_from_the_next_table(load, tmp_path):
    tables = [load(made_rows(date(2026, 1, 1), date(2026, 1, 31))),
              load(made_rows(date(2025, 12, 1), date(2025, 12, 31)))]
    info = source.combine_and_write(iter(tables), tmp_path / "root", date_meaning="calendar")
    assert [(m, i.last_day_complete) for m, i in info.items()] == [
        ("2025-12", True), ("2026-01", False)]
    night = History.until(tmp_path / "root", date(2026, 1, 31)).trips(
        date(2025, 12, 31), date(2025, 12, 31))
    assert sorted(night.service_hour.unique()) == [3, 8, 23, 24, 26]


# Each gets November and December 1-5. Only November is written. November 1's
# 12-3 AM rows belong to October, which has no source dates here.
DUPLICATES = {
    "in_a_written_month": (lambda nov, dec: [nov, dec, nov[10:13]], 3),
    "triples": (lambda nov, dec: [nov[10:13], nov, nov[10:13], dec], 6),
    "in_one_table": (lambda nov, dec: [nov, pd.concat([dec, dec[-2:]])], 2),
    "only_in_a_partial_month": (lambda nov, dec: [nov, dec, dec[-2:]], 2),
    "only_in_a_month_without_source_dates": (lambda nov, dec: [nov, nov[:4]], 4),
    "in_several_months": (lambda nov, dec: [nov, dec, nov, dec], 350),
}


@pytest.mark.parametrize("start", ["new", "existing"])
@pytest.mark.parametrize("tables,total", DUPLICATES.values(), ids=DUPLICATES)
def test_combine_and_write_finds_duplicates_before_changing_root(
        tables, total, start, load, tmp_path, temp_folder):
    frames = tables(load(odd_rows(date(2026, 11, 1), date(2026, 11, 30))),
                    load(odd_rows(date(2026, 12, 1), date(2026, 12, 5))))
    root = make_root("root", start, load, tmp_path)
    before = files_in(root)
    with pytest.raises(SourceError, match=f"^duplicate across files: {total} rows ") as expected:
        combine(frames)
    with pytest.raises(SourceError) as caught:
        source.combine_and_write(iter(frames), root, date_meaning="calendar")
    assert str(caught.value) == str(expected.value)
    assert_no_raw_value(caught.value, ODD_NUMBER)
    assert files_in(root) == before
    assert not list(temp_folder.iterdir())


def test_combine_and_write_allows_shared_dates_without_duplicates(load, tmp_path):
    frames = [load(made_rows(date(2026, 11, 1), date(2026, 12, 1), hours=(3, 8))),
              load(made_rows(date(2026, 11, 10), date(2026, 11, 30), hours=(0, 2, 23)))]
    old = write_months(combine(frames), tmp_path / "a", date_meaning="calendar")
    new = source.combine_and_write(iter(frames), tmp_path / "b", date_meaning="calendar")
    assert list(new) == ["2026-11"] and new == old
    assert files_in(tmp_path / "a") == files_in(tmp_path / "b")


BAD_TABLES = {
    "station": (SourceError, "^station 1 unknown origin codes$"),
    "missing_column": (KeyError, "riders"),
    "missing_date": (ValueError, "NaT"),
    "impossible_date": (NotImplementedError, "Timestamps"),
    "normalise": (SourceError, "^station .*first at data row 8$"),
    "normalise_not_utf8": (SourceError, "^unreadable "),
    "interrupt": (KeyboardInterrupt, None),
}


@pytest.mark.parametrize("start", ["new", "existing"])
@pytest.mark.parametrize("bad", BAD_TABLES)
def test_bad_later_file_leaves_root_unchanged(bad, start, load, tmp_path, temp_folder):
    root = make_root("root", start, load, tmp_path)
    before = files_in(root)
    good = load(odd_rows(date(2026, 11, 1), date(2026, 11, 30)))
    later = load(odd_rows(date(2026, 12, 1), date(2026, 12, 31)))
    saved, raised = [], []

    def bad_table():
        if bad == "station":
            frame = later.astype({"origin": str})
            frame.loc[3, "origin"] = ODD_CODE
            return frame
        if bad == "missing_column":
            return later.drop(columns="riders")
        if bad == "missing_date":
            return later.assign(calendar_date=later.calendar_date.where(later.index != 9))
        if bad == "impossible_date":
            return later.assign(calendar_date=np.datetime64("20000-01-01", "us"))
        if bad == "normalise":
            return load(with_value(2, ODD_CODE))
        if bad == "normalise_not_utf8":
            raw = tmp_path / "bad.csv"
            raw.write_bytes(f"{ODD_CODE},{ODD_NUMBER},".encode() + b"\xff,MONT,3\n")
            return normalise(raw, CFG, as_of=date(2026, 12, 1))
        raise KeyboardInterrupt

    def tables():
        yield good
        saved.extend(temp_folder.rglob("*.parquet"))
        try:
            yield bad_table()
        except BaseException as e:
            raised.append(e)
            raise

    error, message = BAD_TABLES[bad]
    with pytest.raises(error, match=message) as caught:
        source.combine_and_write(tables(), root, date_meaning="calendar")
    assert saved   # there were temporary files to remove
    assert not list(temp_folder.iterdir())
    assert files_in(root) == before
    # Errors from the caller come through as they are.
    assert [e for e in raised if not isinstance(e, GeneratorExit)] == (
        [caught.value] if bad.startswith("normalise") or bad == "interrupt" else [])
    if error is SourceError:
        assert_no_raw_value(caught.value, ODD_CODE, ODD_NUMBER)
        assert caught.value.__cause__ is None and caught.value.__context__ is None


def test_no_tables_is_an_error_and_leaves_root_unchanged(load, tmp_path, temp_folder):
    for start in ("new", "existing"):
        root = make_root(start, start, load, tmp_path)
        before = files_in(root)
        with pytest.raises(ValueError, match="at least one table"):
            source.combine_and_write(iter([]), root, date_meaning="calendar")
        assert files_in(root) == before
    assert not list(temp_folder.iterdir())


def test_settings_are_checked_before_the_first_table_is_requested(root, tmp_path):
    def tables():
        raise AssertionError("a table was requested")
        yield

    with pytest.raises(ValueError, match="date_meaning: 'local'"):
        source.combine_and_write(tables(), tmp_path / "new", date_meaning="local")
    assert not (tmp_path / "new").exists()
    before = files_in(root)
    with pytest.raises(SourceError, match="^meta .*calendar-dated months, not service$"):
        source.combine_and_write(tables(), root, date_meaning="service")
    assert files_in(root) == before
    (root / "meta.json").write_text("{")
    with pytest.raises(SourceError, match="^meta .* is not valid$"):
        source.combine_and_write(tables(), root, date_meaning="calendar")


def test_flags_changed_while_tables_are_read_are_kept(load, root):
    """Using flags read at the start would mark November complete again."""
    august = load(made_rows(date(2026, 8, 1), date(2026, 8, 31)))

    def tables():
        write_months(november(load), root, date_meaning="calendar")   # now open
        yield august

    assert stored_flags(root)["2026-11"] is True
    source.combine_and_write(tables(), root, date_meaning="calendar")
    assert stored_flags(root)["2026-11"] is False


def test_temporary_files_are_private_and_removed_month_by_month(
        load, tmp_path, temp_folder, monkeypatch):
    root = tmp_path / "root"
    frames = [load(made_rows(date(2026, 9, 1), date(2026, 10, 31))),
              load(made_rows(date(2026, 11, 1), date(2026, 11, 30)))]
    modes, during = [], {}

    def temp_files():
        return sorted("/".join(p.parts[-2:]) for p in temp_folder.rglob("*.parquet"))

    def tables():
        yield frames[0]
        modes.extend(stat.S_IMODE(p.stat().st_mode) for p in temp_folder.iterdir())
        during["reading"] = temp_files()
        yield frames[1]

    real_replace = source.os.replace

    def recording_replace(src, dst):
        real_replace(src, dst)
        if Path(dst).suffix == ".parquet":
            during[Path(dst).stem] = temp_files()

    monkeypatch.setattr(source.os, "replace", recording_replace)
    source.combine_and_write(tables(), root, date_meaning="calendar")
    assert modes == [0o700]
    november_parts = ["2026-11/1.parquet"]
    october_parts = ["2026-10/0.parquet", "2026-10/1.parquet"]   # October 31 is in both tables
    other = ["2026-08/0.parquet"]                                # never written
    assert during == {
        "reading": ["2026-08/0.parquet", "2026-09/0.parquet", "2026-10/0.parquet"],
        "2026-09": other + ["2026-09/0.parquet"] + october_parts + november_parts,
        "2026-10": other + october_parts + november_parts,
        "2026-11": other + november_parts,
    }
    assert not list(temp_folder.iterdir())


@pytest.mark.parametrize("error", [OSError("disk full"), KeyboardInterrupt()],
                         ids=["disk_full", "interrupt"])
@pytest.mark.parametrize("start", ["new", "existing"])
def test_failed_temporary_write_leaves_root_unchanged(
        start, error, load, tmp_path, temp_folder, monkeypatch):
    root = make_root("root", start, load, tmp_path)
    before = files_in(root)
    half_written = []

    def half_write(self, path, **kwargs):
        half_written.append(Path(path))
        Path(path).write_bytes(b"PAR1 half a file")
        raise error

    monkeypatch.setattr(pd.DataFrame, "to_parquet", half_write)
    with pytest.raises(type(error)):
        source.combine_and_write(iter([november(load)]), root, date_meaning="calendar")
    assert len(half_written) == 1 and half_written[0].is_relative_to(temp_folder)
    assert files_in(root) == before
    assert not list(temp_folder.iterdir())


def test_interrupt_while_writing_months_removes_temporary_files(
        load, tmp_path, temp_folder, monkeypatch):
    def interrupt(src, dst):
        assert list(temp_folder.iterdir())
        raise KeyboardInterrupt
    monkeypatch.setattr(source.os, "replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        source.combine_and_write(iter([november(load)]), tmp_path / "root",
                                 date_meaning="calendar")
    assert not list(temp_folder.iterdir())


def test_each_table_is_freed_before_the_next_is_requested(tmp_path, temp_folder):
    """A leftover view of a table would keep its NumPy arrays but not the table itself."""
    codes = np.tile(np.arange(50, dtype="int8"), 50 * 20)
    slots = pd.DataFrame({
        "origin": pd.Categorical.from_codes(np.sort(codes[:50 * 50]).repeat(20),
                                            dtype=source.STATION_DTYPE),
        "destination": pd.Categorical.from_codes(codes, dtype=source.STATION_DTYPE),
        "service_hour": np.arange(50 * 50 * 20) % 1000 // 50 + 3})
    refs, alive, used = [], [], []

    def numpy_bytes():
        wanted = tracemalloc.DomainFilter(True, np.lib.tracemalloc_domain)
        return sum(t.size for t in tracemalloc.take_snapshot().filter_traces([wanted]).traces)

    def make(day):
        frame = slots.assign(calendar_date=pd.Timestamp(2026, 11, day).as_unit("us"),
                             service_date=pd.Timestamp(2026, 11, day).as_unit("us"),
                             riders=np.arange(len(slots)))[COLUMNS]
        refs.append(weakref.ref(frame))
        return frame

    def tables():
        used.append(numpy_bytes())
        for day in (1, 2, 3):
            yield make(day)
            alive.append(refs[-1]() is not None)
            used.append(numpy_bytes())

    size = int(make(1).memory_usage(index=False).sum())
    refs.clear()
    gc.disable()   # a table that is only freed by garbage collection could stay too long
    tracemalloc.start()
    try:
        source.combine_and_write(tables(), tmp_path / "root", date_meaning="service")
    finally:
        tracemalloc.stop()
        gc.enable()
    assert size > 1_500_000 and alive == [False, False, False]
    assert max(used) - used[0] < size / 20


# --- station_days ------------------------------------------------------------


def test_station_without_rows_counts_zero_riders(trips):
    days = station_days(trips, [date(2026, 11, 2)])
    assert len(days) == 50
    assert days.set_index("station").riders["OA"] == 0


def test_station_days_adds_up_riders_by_origin_and_service_day(trips):
    days = station_days(trips, [date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 9)])
    assert list(days.columns) == ["service_date", "station", "riders"]
    assert list(days.station) == list(CODES) * 3
    by_day = days.set_index(["service_date", "station"]).riders
    assert by_day[pd.Timestamp("2026-11-01"), "EM"] == 33     # 30, plus 3 after midnight
    assert by_day[pd.Timestamp("2026-11-02"), "EM"] == 125    # 120, plus 5 after midnight
    assert by_day[pd.Timestamp("2026-11-02"), "MT"] == 12     # includes a same-station trip
    assert by_day[pd.Timestamp("2026-11-09")].sum() == 0
    assert days.riders.dtype == "int64"


# --- History -----------------------------------------------------------------


def everything(history):
    """Every row a caller can get: earliest possible start, latest allowed end."""
    return history.trips(date(2000, 1, 1), history.cutoff)


def test_history_cannot_read_past_cutoff(root):
    h = History.until(root, date(2026, 10, 31))
    assert h.station_days().service_date.max() <= pd.Timestamp(date(2026, 10, 31))
    with pytest.raises(LeakError):
        h.trips(date(2026, 10, 1), date(2026, 11, 1))


@pytest.mark.parametrize("cutoff", [date(2026, 8, 2), date(2026, 9, 30), date(2026, 10, 14),
                                    date(2026, 10, 31), date(2026, 11, 1), date(2026, 12, 31)])
def test_no_cutoff_shows_later_rows_or_the_open_day(cutoff, root):
    h = History.until(root, cutoff)
    rows = everything(h)
    assert h.cutoff == cutoff and h.last_full_day == cutoff - timedelta(days=1)
    assert rows.calendar_date.max() == pd.Timestamp(cutoff)          # its 12-3 AM rows only
    assert rows.service_date.max() == pd.Timestamp(h.last_full_day)
    assert set(rows[rows.calendar_date == pd.Timestamp(cutoff)].service_hour) == {24, 26}
    days = h.station_days()
    assert days.service_date.min() == pd.Timestamp("2026-08-01")
    assert days.service_date.max() == pd.Timestamp(h.last_full_day)
    assert days.riders.sum() == rows.riders.sum()
    assert len(days) == 50 * (h.last_full_day - date(2026, 7, 31)).days


def test_open_day_request_is_allowed_but_returns_nothing_for_it(root):
    h = History.until(root, date(2026, 10, 31))
    assert h.trips(date(2026, 10, 31), date(2026, 10, 31)).empty
    got = h.trips(date(2026, 10, 29), date(2026, 10, 31))
    assert sorted(got.service_date.dt.date.unique()) == [date(2026, 10, 29), date(2026, 10, 30)]
    for start in (date(2026, 11, 1), date(2026, 12, 1)):
        with pytest.raises(LeakError):
            h.trips(start, start)


def test_november_file_alone_allows_a_november_30_cutoff(load, tmp_path):
    info = write_months(november(load), tmp_path / "root", date_meaning="calendar")
    assert list(info) == ["2026-11"] and not info["2026-11"].last_day_complete
    h = History.until(tmp_path / "root", date(2026, 11, 30))
    assert h.last_full_day == date(2026, 11, 29)
    assert everything(h).service_date.max() == pd.Timestamp("2026-11-29")


def test_december_hours_are_hidden_from_a_november_cutoff(root):
    stored = pd.read_parquet(root / "trips" / "2026-11.parquet")
    assert (stored.calendar_date == pd.Timestamp("2026-12-01")).sum() == 4   # they are on disk
    h = History.until(root, date(2026, 11, 30))
    assert everything(h).calendar_date.max() == pd.Timestamp("2026-11-30")
    assert everything(h).service_date.max() == pd.Timestamp("2026-11-29")


def test_later_files_make_no_difference_to_history(load, root, tmp_path):
    cutoff = date(2026, 11, 30)
    with_december = History.until(root, cutoff)
    alone = tmp_path / "alone"
    write_months(load(made_rows(date(2026, 8, 1), cutoff)), alone, date_meaning="calendar")
    without = History.until(alone, cutoff)
    pd.testing.assert_frame_equal(everything(with_december), everything(without))
    pd.testing.assert_frame_equal(with_december.station_days(), without.station_days())
    (root / "trips" / "2026-12.parquet").write_bytes(b"not parquet")   # never opened
    pd.testing.assert_frame_equal(everything(History.until(root, cutoff)), everything(without))


def test_rows_filed_under_the_wrong_month_are_still_hidden(root):
    shutil.copy(root / "trips" / "2026-12.parquet", root / "trips" / "2026-10.parquet")
    h = History.until(root, date(2026, 10, 31))
    assert everything(h).calendar_date.max() <= pd.Timestamp("2026-10-31")
    assert h.station_days().riders.sum() == everything(h).riders.sum()


def test_changing_a_returned_frame_does_not_change_history(root):
    h = History.until(root, date(2026, 10, 31))
    before = everything(h).copy()
    got = everything(h)
    got["riders"] = 0
    got.loc[:, "service_date"] = pd.Timestamp("2030-01-01")
    pd.testing.assert_frame_equal(everything(h), before)
    with pytest.raises(AttributeError):
        h.cutoff = date(2026, 12, 31)


def test_service_dated_history_has_no_open_day(load, tmp_path):
    root = tmp_path / "root"
    info = write_months(load(made_rows(date(2026, 10, 1), date(2026, 12, 31)), SERVICE_CFG),
                        root, date_meaning="service")
    assert [i.last_day_complete for i in info.values()] == [True, True, True]
    assert all(i.content_sha256 != i.body_sha256 for i in info.values())
    h = History.until(root, date(2026, 11, 30))
    rows = everything(h)
    assert h.last_full_day == h.cutoff == date(2026, 11, 30)
    assert rows.service_date.max() == pd.Timestamp("2026-11-30")
    last = rows[rows.service_date == pd.Timestamp("2026-11-30")]
    assert sorted(last.service_hour.unique()) == [3, 8, 23, 24, 26]
    assert last.calendar_date.max() == pd.Timestamp("2026-12-01")
    with pytest.raises(LeakError):
        h.trips(date(2026, 11, 1), date(2026, 12, 1))


@pytest.mark.parametrize("missing,cutoff", [
    ("2026-09", date(2026, 10, 31)),     # a gap
    ("2026-10", date(2026, 10, 14)),     # the cutoff's own month
    (None, date(2027, 1, 31)),           # the cutoff is after the data
    (None, date(2026, 7, 31)),           # the cutoff is before the data
])
def test_missing_month_is_refused(missing, cutoff, root):
    if missing:
        (root / "trips" / f"{missing}.parquet").unlink()
    with pytest.raises(SourceError, match="^missing_month "):
        History.until(root, cutoff)


def test_missing_month_after_the_cutoff_is_fine(root):
    (root / "trips" / "2026-11.parquet").unlink()
    assert not everything(History.until(root, date(2026, 10, 31))).empty


def test_root_without_months_or_valid_meta_is_refused(root, tmp_path):
    with pytest.raises(SourceError, match="^meta "):
        History.until(tmp_path / "nowhere", date(2026, 10, 31))
    for text in ("{", "[]", "{}", '{"date_meaning": "Calendar"}',
                 '{"date_meaning": "calendar", "last_day_complete": []}'):
        (root / "meta.json").write_text(text)
        with pytest.raises(SourceError, match="^meta "):
            History.until(root, date(2026, 10, 31))
    (root / "meta.json").write_text('{"date_meaning": "calendar"}')
    shutil.rmtree(root / "trips")
    with pytest.raises(SourceError, match="^missing_month "):
        History.until(root, date(2026, 10, 31))


def test_yearly_files_written_without_combine_are_rejected(load, tmp_path):
    old = load(made_rows(date(2025, 11, 1), date(2025, 12, 31)))
    new = load(made_rows(date(2026, 1, 1), date(2026, 2, 28)))
    for name, order in [("a", [old, new]), ("b", [new, old])]:
        for frame in order:
            write_months(frame, tmp_path / name, date_meaning="calendar")
        for cutoff in (date(2026, 1, 1), date(2026, 2, 28)):
            with pytest.raises(SourceError, match="^open_day .*2025-12"):
                History.until(tmp_path / name, cutoff)
        # The cutoff's own month may be open.
        h = History.until(tmp_path / name, date(2025, 12, 31))
        assert h.last_full_day == date(2025, 12, 30)

    write_months(combine([old, new]), tmp_path / "c", date_meaning="calendar")
    h = History.until(tmp_path / "c", date(2026, 2, 28))
    night = h.trips(date(2025, 12, 31), date(2025, 12, 31))
    assert sorted(night.service_hour.unique()) == [3, 8, 23, 24, 26]


@pytest.mark.parametrize("flag", [None, False, "true", 1])
def test_only_a_true_flag_counts_as_complete(flag, root):
    meta = json.loads((root / "meta.json").read_text())
    meta["last_day_complete"]["2026-09"] = flag
    if flag is None:
        del meta["last_day_complete"]["2026-09"]
    (root / "meta.json").write_text(json.dumps(meta))
    with pytest.raises(SourceError, match="^open_day .*2026-09"):
        History.until(root, date(2026, 10, 31))
    assert History.until(root, date(2026, 9, 30)).last_full_day == date(2026, 9, 29)


def test_meta_without_flags_is_refused_for_earlier_months(root):
    (root / "meta.json").write_text('{"date_meaning": "calendar"}')
    with pytest.raises(SourceError, match="^open_day .*2026-08"):
        History.until(root, date(2026, 10, 31))


def test_first_day_cutoff_has_no_full_days(root):
    h = History.until(root, date(2026, 8, 1))
    assert everything(h).empty and h.station_days().empty


def test_first_day_is_the_first_stored_day_and_is_read_only(root):
    h = History.until(root, date(2026, 10, 31))
    assert type(h.first_day) is date and h.first_day == date(2026, 8, 1)
    assert h.station_days().service_date.min() == pd.Timestamp(h.first_day)
    with pytest.raises(AttributeError):
        h.first_day = date(2026, 9, 1)
    assert h.first_day == date(2026, 8, 1)


def test_complete_weeks_end_by_the_last_full_day(root):
    h = History.until(root, date(2026, 10, 31))   # a Saturday
    assert h.complete_weeks(2) == days_between(date(2026, 10, 12), date(2026, 10, 25))
    # Sunday November 1 is still open at its own cutoff, and full a day later.
    assert max(History.until(root, date(2026, 11, 1)).complete_weeks(1)) == date(2026, 10, 25)
    assert max(History.until(root, date(2026, 11, 2)).complete_weeks(1)) == date(2026, 11, 1)


def test_complete_weeks_needs_enough_history(root):
    h = History.until(root, date(2026, 10, 31))   # August 1 was a Saturday
    assert h.complete_weeks(12)[0] == date(2026, 8, 3)
    for n in (13, 0, -1):
        with pytest.raises(ValueError):
            h.complete_weeks(n)


# --- The compact History matches the old one -----------------------------------


def random_trips(first, last, seed, per_day=30, riders="small", stations=CODES):
    """Made-up trips (COLUMNS) on every service day, with no repeated keys."""
    rng = np.random.default_rng(seed)
    days = pd.date_range(first, last, unit="us").to_numpy()
    n = len(days) * per_day
    if riders == "large":       # too big for a float to hold exactly
        values = rng.integers(10**14, 10**15, n)
        values[::7] = 2**53 + 1
    elif riders == "distinct":  # more than int16 category codes can number
        values = rng.permutation(n).astype("int64") * 3 + 1
    else:
        values = rng.integers(0, 40, n)
    trips = pd.DataFrame({
        "service_date": np.repeat(days, per_day),
        "origin": pd.Categorical(rng.choice(stations, n), dtype=source.STATION_DTYPE),
        "destination": pd.Categorical(rng.choice(stations, n), dtype=source.STATION_DTYPE),
        "service_hour": rng.integers(3, 27, n),
        "riders": values})
    trips = trips.drop_duplicates(["service_date", "service_hour", "origin", "destination"])
    trips["calendar_date"] = trips.service_date + pd.to_timedelta(trips.service_hour // 24,
                                                                  unit="D")
    return trips[COLUMNS].reset_index(drop=True)


def made_root(path, meaning):
    """August to November 2026, plus December 1 so November is complete.

    Every month has different rider values: September's are too big for a float, and
    October has over 32,767 of them.
    """
    trips = pd.concat([
        random_trips(date(2026, 8, 1), date(2026, 8, 31), 1),
        random_trips(date(2026, 9, 1), date(2026, 9, 30), 2, riders="large"),
        random_trips(date(2026, 10, 1), date(2026, 10, 31), 3, per_day=1200, riders="distinct"),
        random_trips(date(2026, 11, 1), date(2026, 12, 1), 4, stations=["EM", "MT", "12"])],
        ignore_index=True)
    write_months(trips, path, date_meaning=meaning)
    return path


def variants(base, tmp_path):
    """The made-up root, and copies with misfiled months or different types."""
    roots = {"plain": base}
    for name, source_month, target_month in [("later_as_earlier", "2026-11", "2026-09"),
                                             ("earlier_twice", "2026-08", "2026-09")]:
        roots[name] = shutil.copytree(base, tmp_path / name)
        shutil.copy(base / "trips" / f"{source_month}.parquet",
                    roots[name] / "trips" / f"{target_month}.parquet")
    # Float riders and int32 hours in August: today's table turns every month's riders
    # into floats, so September's big riders are summed as floats too.
    roots["mixed_types"] = shutil.copytree(base, tmp_path / "mixed_types")
    path = roots["mixed_types"] / "trips" / "2026-08.parquet"
    august = pd.read_parquet(path)
    august.assign(riders=august.riders / 2, service_hour=august.service_hour.astype("int32")
                  ).to_parquet(path, index=False)
    return roots


def ranges_to_read(h):
    first, cutoff, last = h.first_day, h.cutoff, h.last_full_day
    spans = [(date(2000, 1, 1), cutoff), (first, last), (first, first), (last, last),
             (cutoff, cutoff), (last, cutoff), (date(2000, 1, 1), date(2000, 1, 9)),
             (first + timedelta(days=5), first),                       # empty: start > end
             (date(2026, 9, 30), date(2026, 10, 1)), (date(2026, 10, 1), date(2026, 10, 1)),
             (date(2026, 8, 3), date(2026, 10, 20)), (date(2026, 9, 1), date(2026, 9, 30))]
    return ([span for span in spans if max(span) <= cutoff]
            + [(cutoff, cutoff + timedelta(days=1)), (cutoff + timedelta(days=40),) * 2])


def assert_same_result(new, old):
    """Run both, and check they give the same table, value or error."""
    try:
        want = old()
    except Exception as error:
        with pytest.raises(type(error)) as caught:
            new()
        assert str(caught.value) == str(error)
        return
    got = new()
    if isinstance(want, pd.DataFrame):
        assert_same_table(got, want)
    else:
        assert got == want


def assert_same_history(root, cutoff):
    new = old = None

    def until(cls):
        nonlocal new, old
        h = cls.until(root, cutoff)
        new, old = (h, old) if cls is History else (new, h)
        return h.cutoff, h.last_full_day, h.first_day, repr(h).removeprefix("Old")

    assert_same_result(lambda: until(History), lambda: until(OldHistory))
    if old is None:
        return
    assert_same_result(new.station_days, old.station_days)
    for start, end in ranges_to_read(old):
        assert_same_result(lambda: new.trips(start, end), lambda: old.trips(start, end))
    for n in (1, 2, 9, 0):
        assert_same_result(lambda: new.complete_weeks(n), lambda: old.complete_weeks(n))


@pytest.fixture(scope="module", params=["calendar", "service"])
def made_roots(request, tmp_path_factory):
    folder = tmp_path_factory.mktemp(request.param)
    return variants(made_root(folder / "base", request.param), folder)


@pytest.mark.parametrize("name", ["plain", "later_as_earlier", "earlier_twice", "mixed_types"])
def test_history_matches_the_old_one(made_roots, name):
    for cutoff in (date(2026, 7, 31), date(2026, 8, 1), date(2026, 8, 2), date(2026, 9, 1),
                   date(2026, 9, 30), date(2026, 10, 15), date(2026, 11, 30)):
        assert_same_history(made_roots[name], cutoff)


def test_history_matches_the_old_one_for_months_from_normalise(root):
    for cutoff in (date(2026, 8, 2), date(2026, 10, 31), date(2026, 12, 31)):
        assert_same_history(root, cutoff)


# --- The compact History keeps nothing it shouldn't ----------------------------


def held_objects(history):
    """Everything the object can reach, apart from classes, modules and functions."""
    skip = (type, types.ModuleType, types.FunctionType, types.BuiltinFunctionType,
            types.MethodType)
    seen, todo = {}, [history]
    while todo:
        obj = todo.pop()
        if id(obj) not in seen and not isinstance(obj, skip):
            seen[id(obj)] = obj
            todo.extend(gc.get_referents(obj))
    return list(seen.values())


LATER = 7_654_321   # riders on the open day and later. Earlier rows have fewer than 40.


def test_packed_history_has_no_later_values(tmp_path):
    cutoff = date(2026, 10, 15)
    trips = random_trips(date(2026, 8, 1), date(2026, 12, 1), 5)
    later = trips.service_date >= pd.Timestamp(cutoff)
    trips.loc[later, "riders"] = LATER + np.arange(later.sum())
    root = tmp_path / "root"
    write_months(trips, root, date_meaning="calendar")
    # A file that holds only later rows, filed as an earlier month.
    shutil.copy(root / "trips" / "2026-11.parquet", root / "trips" / "2026-09.parquet")
    h = History.until(root, cutoff)

    rows = everything(h)
    assert rows.riders.max() < 40 and rows.calendar_date.max() == pd.Timestamp(cutoff)
    assert rows.service_date.max() == pd.Timestamp(h.last_full_day)
    assert len(h._months) == 3 and len(h._months[1]) == 0   # the misfiled month is empty
    for month in h._months:
        for column in ("calendar_date", "service_date", "service_hour", "riders"):
            categories = month[column].cat.categories
            assert set(categories) == set(month[column])   # only values that are there
    assert h._daily.service_date.max() == pd.Timestamp(h.last_full_day)

    held = held_objects(h)
    arrays = [obj for obj in held if isinstance(obj, np.ndarray)]
    dates = np.concatenate([a.ravel() for a in arrays if a.dtype.kind == "M"])
    numbers = np.concatenate([a.ravel() for a in arrays if a.dtype.kind in "iuf"])
    assert dates.max() == np.datetime64(cutoff)   # calendar dates of the 12-3 AM rows
    assert not np.isin(numbers, trips.riders[later]).any()
    for unit in ("us", "ns"):   # later dates kept as plain numbers, as an index can
        limits = [pd.Timestamp(day).as_unit(unit).value for day in (cutoff, date(2026, 12, 2))]
        assert not ((numbers > limits[0]) & (numbers <= limits[1])).any()
    assert np.datetime64(h.last_full_day) in dates and np.int64(39) in numbers   # data seen
    assert not [obj for obj in held if isinstance(obj, (Path, str)) and "root" in str(obj)]
    assert not [obj for obj in held if isinstance(obj, (pd.Timestamp, date))
                and pd.Timestamp(obj) > pd.Timestamp(cutoff)]



def test_category_lists_saved_in_a_file_are_not_kept(tmp_path):
    """A file's own category list can hold values from rows that the filter removes."""
    cutoff = date(2026, 10, 15)
    trips = random_trips(date(2026, 10, 1), date(2026, 10, 31), 7)
    root = tmp_path / "root"
    write_months(trips, root, date_meaning="calendar")
    path = root / "trips" / "2026-10.parquet"
    stored = pd.read_parquet(path)
    hours = stored.service_hour.astype(str).where(
        stored.service_date < pd.Timestamp(cutoff), "later only")
    stored.assign(service_hour=hours.astype("category")).to_parquet(path, index=False)
    h = History.until(root, cutoff)
    kept = [obj for obj in held_objects(h) if isinstance(obj, pd.CategoricalDtype)]
    assert kept and not [dtype for dtype in kept if "later only" in dtype.categories]
    assert everything(h).service_hour.isin([str(hour) for hour in range(3, 27)]).all()


def test_files_changed_after_until_change_nothing(root, monkeypatch):
    h = History.until(root, date(2026, 10, 31))

    def results():
        return [everything(h), h.station_days(), h.trips(date(2026, 9, 3), date(2026, 9, 3)),
                h.trips(date(2026, 10, 30), date(2026, 10, 31)), pd.DataFrame(h.complete_weeks(4))]

    before = results()
    for path in (root / "trips").glob("*.parquet"):
        trips = pd.read_parquet(path)
        trips.assign(riders=trips.riders * 7 + 1000).to_parquet(path, index=False)
    (root / "meta.json").write_text('{"date_meaning": "service", "last_day_complete": {}}')
    assert not everything(History.until(root, date(2026, 10, 31))).equals(before[0])
    for got, want in zip(results(), before, strict=True):
        assert_same_table(got, want)

    shutil.rmtree(root)
    monkeypatch.setattr(pd, "read_parquet", lambda *args, **kwargs: pytest.fail("read a file"))
    for got, want in zip(results(), before, strict=True):
        assert_same_table(got, want)


def test_changing_any_returned_table_changes_nothing(root):
    h = History.until(root, date(2026, 10, 31))
    calls = [everything, lambda h: h.trips(date(2026, 9, 1), date(2026, 9, 30)),
             lambda h: h.trips(date(2026, 9, 3), date(2026, 9, 3)),
             lambda h: h.trips(date(2000, 1, 1), date(2000, 1, 1)), History.station_days]
    before = [call(h) for call in calls]
    for call in calls:
        got = call(h)
        got["added"] = 1
        if len(got):
            got.loc[0, got.columns[1]] = got.loc[1, got.columns[1]]   # a station on its own
            got.iloc[0, 0] = pd.Timestamp("2030-01-01")
            got.iloc[:, -2] = 0
    for call, want in zip(calls, before, strict=True):
        assert_same_table(call(h), want)


def test_trips_unpacks_only_matching_months(made_roots, monkeypatch):
    unpacked = []
    real = source._unpack
    monkeypatch.setattr(source, "_unpack", lambda month, rows: (
        unpacked.append(set(real(month, rows).service_date.dt.date)) or real(month, rows)))
    h = History.until(made_roots["earlier_twice"], date(2026, 11, 30))   # August twice
    old = OldHistory.until(made_roots["earlier_twice"], date(2026, 11, 30))
    for start, end, parts in [
            (date(2026, 10, 3), date(2026, 10, 5), [days_between(date(2026, 10, 3),
                                                                 date(2026, 10, 5))]),
            (date(2026, 10, 30), date(2026, 11, 2), [[date(2026, 10, 30), date(2026, 10, 31)],
                                                     [date(2026, 11, 1), date(2026, 11, 2)]]),
            (date(2026, 8, 7), date(2026, 8, 7), [[date(2026, 8, 7)]] * 2),
            (date(2026, 9, 7), date(2026, 9, 7), []),   # its file holds August
            (date(2000, 1, 1), date(2000, 1, 9), [])]:
        unpacked.clear()
        got = h.trips(start, end)
        assert unpacked == [set(days) for days in parts]
        assert_same_table(got, old.trips(start, end))


def test_each_month_is_freed_before_the_next_is_read(tmp_path, monkeypatch):
    """Rows a loop variable or a zero-row view still holds would show up here."""
    root = tmp_path / "root"
    (root / "trips").mkdir(parents=True)
    (root / "meta.json").write_text('{"date_meaning": "service"}')
    for month in ("2026-08", "2026-09", "2026-10", "2026-11"):
        trips = random_trips(f"{month}-01", f"{month}-28", 6, per_day=1000)
        trips.to_parquet(root / "trips" / f"{month}.parquet", index=False)
    size = int(trips.memory_usage(index=False).sum())
    real_read, real_types = pd.read_parquet, source._with_trip_types
    frames, alive, used = [], [], []

    def numpy_bytes():
        wanted = tracemalloc.DomainFilter(True, np.lib.tracemalloc_domain)
        return sum(t.size for t in tracemalloc.take_snapshot().filter_traces([wanted]).traces)

    def read(*args, **kwargs):
        alive.append([ref() is not None for ref in frames])
        used.append(numpy_bytes())
        return real_read(*args, **kwargs).copy(deep=True)   # memory that NumPy traces

    def with_types(trips):
        out = real_types(trips)
        frames.append(weakref.ref(out))
        return out

    monkeypatch.setattr(pd, "read_parquet", read)
    monkeypatch.setattr(source, "_with_trip_types", with_types)
    gc.disable()   # rows that are only freed by garbage collection could stay too long
    tracemalloc.start()
    try:
        History.until(root, date(2026, 11, 30))
    finally:
        tracemalloc.stop()
        gc.enable()
    assert size > 900_000 and len(used) == 4
    assert alive == [[], [False], [False, False], [False, False, False]]
    # Each month adds its packed rows (about a fifth of the unpacked size) and daily totals.
    assert max(np.diff(used)) < size / 2

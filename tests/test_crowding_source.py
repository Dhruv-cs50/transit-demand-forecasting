"""Source checks and the History boundary. All ridership here is made up."""
import copy
import gzip
import hashlib
import json
import logging
import shutil
import sys
import traceback
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import pytest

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


def test_failed_write_keeps_the_old_month_and_leaves_no_partial_file(load, root, monkeypatch):
    def snapshot():   # meta.json may change: the month's flag is lowered first
        return {p: p.read_bytes() for p in root.rglob("*")
                if p.is_file() and p.name != "meta.json"}
    before = snapshot()

    def half_write(self, path, **kwargs):
        Path(path).write_bytes(b"PAR1 half a file")
        raise OSError("disk full")
    monkeypatch.setattr(pd.DataFrame, "to_parquet", half_write)
    with pytest.raises(OSError, match="disk full"):
        write_months(november(load, bump=5), root, date_meaning="calendar")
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
        start, end, load, tmp_path, monkeypatch):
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
                write_months(frames[end], root, date_meaning="calendar")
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
        load, root, monkeypatch):
    """The parquet file is replaced, then saving its flag fails."""
    write_months(november(load), root, date_meaning="calendar")
    real_replace = source.os.replace

    def meta_fails(src, dst):
        if Path(dst).name == "meta.json":
            raise OSError("stopped")
        real_replace(src, dst)

    monkeypatch.setattr(source.os, "replace", meta_fails)
    with pytest.raises(OSError, match="stopped"):
        write_months(load(made_rows(date(2026, 11, 1), date(2026, 12, 1))), root,
                     date_meaning="calendar")
    stored = pd.read_parquet(root / "trips" / "2026-11.parquet")
    assert (stored.calendar_date == pd.Timestamp("2026-12-01")).any()   # it was replaced
    with pytest.raises(SourceError, match="^open_day .*2026-11"):
        History.until(root, date(2026, 12, 31))


def test_complete_month_rewritten_as_open_is_rejected_if_the_run_then_fails(
        load, root, monkeypatch):
    """Let the parquet replacement happen, then stop the run at once."""
    assert stored_flags(root)["2026-11"] is True
    real_replace = source.os.replace

    def stop_after_parquet(src, dst):
        real_replace(src, dst)
        if Path(dst).name == "2026-11.parquet":
            raise OSError("stopped")

    monkeypatch.setattr(source.os, "replace", stop_after_parquet)
    with pytest.raises(OSError, match="stopped"):
        write_months(november(load), root, date_meaning="calendar")
    stored = pd.read_parquet(root / "trips" / "2026-11.parquet")
    assert not (stored.calendar_date == pd.Timestamp("2026-12-01")).any()   # now open
    with pytest.raises(SourceError, match="^open_day .*2026-11"):
        History.until(root, date(2026, 12, 31))
    assert History.until(root, date(2026, 11, 30)).last_full_day == date(2026, 11, 29)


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

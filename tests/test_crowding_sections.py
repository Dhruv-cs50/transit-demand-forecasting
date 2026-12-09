"""Shares, section forecasts and the past-average baseline. All ridership here is made up."""
import json
import math
import pickle
import random
from collections import defaultdict
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from crowding_old_history import OldHistory, assert_same_table

from crowding import sections as sections_module
from crowding import stations as stations_module
from crowding.contract import cutoff_for, day_type, load_config, month_days
from crowding.network import DAY_TYPES, NoPath, assign, load_network
from crowding.sections import (
    NoShares,
    UnassignedRiders,
    baseline_sections,
    reconstruct,
    section_forecast,
    shares,
    split,
)
from crowding.source import DATE_DTYPE, STATION_DTYPE, TRIP_COLUMNS, History, write_months
from crowding.stations import baseline_stations, candidates, comparable_days, forecast_stations

CFG = load_config()
NETWORK_FILE = Path("tests/fixtures/crowding/gtfs_small_network.json")
NETWORK = load_network(NETWORK_FILE)
MONTH = "2026-11"
DAYS = month_days(MONTH)
CUTOFF = cutoff_for(MONTH)          # Wednesday September 30
LAST_FULL_DAY = date(2026, 9, 29)   # the files are calendar-dated, so the cutoff day is open
LAST_SUNDAY = date(2026, 9, 27)     # the end of the last complete week
FIRST, LAST = date(2026, 6, 1), date(2026, 12, 31)
PROPHET = next(spec for spec in candidates(CFG) if spec.kind == "prophet")
# The only stations with riders in `random_rows`. Trips can end where they started.
BUSY = ["12", "CL", "EM", "MB", "OA", "RM"]
SECTION_DTYPES = {"service_date": "datetime64[us]", "section": "str",
                  "service_hour": "int64", "riders": "float64"}
CELL = ["service_date", "section", "service_hour"]


def days_between(first, last):
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def make_trips(rows):
    """Each row is (service date, origin, destination, service hour, riders)."""
    trips = pd.DataFrame(rows, columns=["service_date", "origin", "destination",
                                        "service_hour", "riders"])
    trips = trips.astype({"service_date": DATE_DTYPE, "origin": STATION_DTYPE,
                          "destination": STATION_DTYPE})
    trips["calendar_date"] = trips.service_date + pd.to_timedelta(
        trips.service_hour // 24, unit="D")
    return trips[TRIP_COLUMNS]


def random_rows(seed=1, first=FIRST, last=LAST):
    rng = random.Random(seed)
    cells = [(d, hour) for d in BUSY for hour in range(3, 27)]
    return [(day, origin, d, hour, rng.randint(0, 40))
            for day in days_between(first, last) for origin in BUSY
            for d, hour in rng.sample(cells, 4)]


def write_root(path, rows):
    # A row with no riders on every day makes each month complete without adding a cell.
    empty = [(day, "ED", "WD", 9, 0) for day in days_between(FIRST, LAST)]
    write_months(make_trips([*rows, *empty]), path, date_meaning="calendar")
    return path


@pytest.fixture
def history_of(tmp_path):
    made = []

    def make(rows, cutoff=CUTOFF):
        made.append(write_root(tmp_path / f"root{len(made)}", rows))
        return History.until(made[-1], cutoff)
    return make


ROWS = random_rows()


@pytest.fixture(scope="module")
def history(tmp_path_factory):
    """Read-only history made from ROWS."""
    return History.until(write_root(tmp_path_factory.mktemp("random"), ROWS), CUTOFF)


@pytest.fixture(scope="module")
def slower_network(tmp_path_factory):
    """The same patterns as NETWORK, but every train takes four times as long."""
    data = json.loads(NETWORK_FILE.read_text())
    for pattern in data["patterns"]:
        pattern["offsets_min"] = [4 * minutes for minutes in pattern["offsets_min"]]
    path = tmp_path_factory.mktemp("network") / "network.json"
    path.write_text(json.dumps(data))
    return load_network(path)


@pytest.fixture
def read_spans(monkeypatch):
    """The (start, end) of every call to `History.trips`."""
    spans = []
    real = History.trips
    monkeypatch.setattr(History, "trips", lambda self, start, end: (
        spans.append((start, end)) or real(self, start, end)))
    return spans


def make_shares(*rows):
    return pd.DataFrame(rows, columns=["origin", "day_type", "service_hour", "destination",
                                       "share"])


def make_stations(*rows):
    out = pd.DataFrame(rows, columns=["service_date", "station", "riders"])
    return out.astype({"service_date": DATE_DTYPE})


def share_of(table, origin, kind):
    rows = table[(table.origin == origin) & (table.day_type == kind)]
    return {(hour, d): share for hour, d, share in
            zip(rows.service_hour, rows.destination, rows.share)}


def assert_sections(table):
    """Same columns, types and order as `AssignResult.sections`, with no empty cells."""
    assert table.dtypes.astype(str).to_dict() == SECTION_DTYPES
    assert list(table.columns) == list(SECTION_DTYPES)
    keys = list(zip(*(table[c] for c in CELL)))
    assert keys == sorted(set(keys))
    assert list(table.index) == list(range(len(table)))
    assert (table.riders > 0).all()


def assert_close(got, want):
    pd.testing.assert_frame_equal(got, want, check_exact=False, rtol=1e-9, atol=1e-9)


# --- Simple row-by-row versions ----------------------------------------------


def slow_shares(rows, window, alpha, start=FIRST, last=LAST_FULL_DAY):
    seen, counts = defaultdict(set), defaultdict(float)
    for day, origin, d, hour, riders in rows:
        if riders > 0 and start <= day <= last:
            seen[origin].add((hour, d))
        if day in window:
            counts[origin, day_type(day, CFG), hour, d] += riders
    out = {}
    for origin in seen:
        for kind in DAY_TYPES:
            kinds = [kind]
            if not any(counts.get((origin, kind, *cell), 0) for cell in seen[origin]):
                kinds = DAY_TYPES
            weights = {cell: alpha + sum(counts.get((origin, k, *cell), 0) for k in kinds)
                       for cell in seen[origin]}
            total = sum(weights.values())
            out |= {(origin, kind, *cell): weight / total
                    for cell, weight in weights.items() if weight}
    return out


def slow_split(stations, share_rows):
    out = {}
    for stamp, station, riders in stations.itertuples(index=False):
        for origin, kind, hour, d, share in share_rows.itertuples(index=False):
            if origin == station and kind == day_type(stamp.date(), CFG) and riders:
                moved = timedelta(days=1 if hour >= 24 else 0)
                out[stamp + moved, stamp, station, d, hour] = riders * share
    return out


def slow_baseline(rows, history, days, n, network):
    out = defaultdict(float)
    for target in days:
        for past in comparable_days(history, target, n, CFG):
            trips = make_trips([row for row in rows if row[0] == past])
            for _, section, hour, riders in assign(
                    trips, network, CFG).sections.itertuples(index=False):
                out[pd.Timestamp(target), section, hour] += riders / n
    return dict(out)


# --- Shares ------------------------------------------------------------------


def test_shares_use_only_complete_weeks_before_cutoff(history_of):
    cutoff = date(2026, 10, 31)   # a Saturday
    h = history_of(ROWS, cutoff)
    weeks = h.complete_weeks(8)
    assert (min(weeks), max(weeks)) == (date(2026, 8, 31), date(2026, 10, 25))
    got = shares(h, 8, 0, CFG)

    outside = [(*row[:4], row[4] * 9 + 1) if row[0] not in weeks else row for row in ROWS]
    assert outside != ROWS
    pd.testing.assert_frame_equal(got, shares(history_of(outside, cutoff), 8, 0, CFG))
    for day in (min(weeks), max(weeks)):
        inside = [*ROWS, (day, "EM", "MT", 4, 500)]
        assert not got.equals(shares(history_of(inside, cutoff), 8, 0, CFG))


@pytest.mark.parametrize("weeks", [1, 4, 8])
@pytest.mark.parametrize("alpha", [0, 1, 0.25])
def test_shares_match_a_row_by_row_calculation(history, weeks, alpha):
    window = days_between(LAST_SUNDAY - timedelta(days=7 * weeks - 1), LAST_SUNDAY)
    want = slow_shares(ROWS, window, alpha)
    got = shares(history, weeks, alpha, CFG)
    assert got.dtypes.astype(str).to_dict() == {
        "origin": "str", "day_type": "str", "service_hour": "int64", "destination": "str",
        "share": "float64"}
    keys = list(got.iloc[:, :4].itertuples(index=False, name=None))
    assert keys == sorted(want)
    assert got.share.tolist() == pytest.approx([want[key] for key in keys], rel=1e-12)
    totals = got.groupby(["origin", "day_type"]).share.sum()
    assert list(totals.index) == [(o, k) for o in BUSY for k in sorted(DAY_TYPES)]
    assert np.abs(totals - 1).max() < 1e-9


def test_a_day_type_without_riders_uses_all_day_types_before_alpha_is_added(history_of):
    sunday = LAST_SUNDAY
    rows = [(sunday - timedelta(days=1), "EM", "MT", 8, 6),      # Saturday
            (sunday - timedelta(days=2), "EM", "PL", 25, 2),     # Friday
            (sunday, "EM", "MT", 8, 0),                          # zero riders isn't riders
            (sunday - timedelta(days=60), "EM", "EM", 17, 5)]    # only before these weeks
    for alpha in (0, 1):
        got = shares(history_of(rows), 4, alpha, CFG)
        total = 8 + 3 * alpha
        want = {(8, "MT"): (6 + alpha) / total, (25, "PL"): (2 + alpha) / total,
                (17, "EM"): alpha / total}
        assert share_of(got, "EM", "sunday_holiday") == pytest.approx(
            {cell: share for cell, share in want.items() if share})
        saturday = {(8, "MT"): 6 + alpha, (25, "PL"): alpha, (17, "EM"): alpha}
        assert share_of(got, "EM", "saturday") == pytest.approx(
            {cell: riders / (6 + 3 * alpha) for cell, riders in saturday.items() if riders})


def test_a_week_without_a_saturday_schedule_uses_all_day_types(history_of):
    # Saturday, July 4 runs Sunday service.
    rows = [(date(2026, 7, 3), "EM", "MT", 8, 3), (date(2026, 7, 4), "EM", "PL", 9, 1)]
    got = shares(history_of(rows, date(2026, 7, 6)), 1, 0, CFG)
    assert share_of(got, "EM", "saturday") == {(8, "MT"): 0.75, (9, "PL"): 0.25}
    assert share_of(got, "EM", "weekday") == {(8, "MT"): 1}
    assert share_of(got, "EM", "sunday_holiday") == {(9, "PL"): 1}


def test_alpha_goes_only_to_cells_with_riders_from_history_start_to_the_last_full_day(
        history_of):
    start = date(2026, 7, 1)
    seen = [(LAST_SUNDAY, "EM", "MT", 8, 10),                  # counted: a Sunday
            (start, "EM", "EM", 26, 1),                        # the first allowed day
            (LAST_FULL_DAY, "EM", "PL", 3, 1),                 # after the last complete week
            (LAST_FULL_DAY, "EM", "SO", 25, 1)]                # dated the next day
    unseen = [(start - timedelta(days=1), "EM", "BE", 9, 50),  # before history_start
              (CUTOFF, "EM", "WD", 9, 50),                     # the open day
              (CUTOFF, "EM", "ED", 25, 50),                    # its hours after midnight
              (date(2026, 12, 1), "EM", "RM", 9, 50),          # a later month
              (LAST_SUNDAY, "EM", "AN", 9, 0)]                 # no riders
    cfg = {**CFG, "history_start": start.isoformat()}
    got = shares(history_of(seen + unseen), 2, 1, cfg)
    want = {(8, "MT"): 11 / 14, (26, "EM"): 1 / 14, (3, "PL"): 1 / 14, (25, "SO"): 1 / 14}
    for kind in DAY_TYPES:
        assert share_of(got, "EM", kind) == pytest.approx(want)
    assert set(got.origin) == {"EM"}


def test_stations_are_covered_if_they_have_riders_since_history_start(history_of):
    start = date(2026, 7, 1)
    cfg = {**CFG, "history_start": start.isoformat()}
    rows = [(LAST_SUNDAY, "EM", "MT", 8, 10), (LAST_SUNDAY, "SO", "SO", 8, 4),
            (start - timedelta(days=1), "AN", "MT", 8, 10), (CUTOFF, "BE", "MT", 8, 10)]
    for alpha in (0, 1):
        got = shares(history_of(rows), 2, alpha, cfg)
        assert list(got.origin.unique()) == ["EM", "SO"]
        assert share_of(got, "SO", "weekday") == {(8, "SO"): 1}
        # Riders before or after the chosen weeks are not enough.
        for day in (start, LAST_FULL_DAY):
            old = [*rows, (day, "WD", "MT", 8, 3), (day, "PL", "MT", 8, 3)]
            with pytest.raises(NoShares) as error:
                shares(history_of(old), 2, alpha, cfg)
            assert error.value.origin == "PL"


def test_no_shares_survives_pickling():
    error = pickle.loads(pickle.dumps(NoShares("EM")))
    assert error.origin == "EM" and "EM" in str(error)


@pytest.mark.parametrize("weeks,alpha", [
    (0, 1), (-1, 1), (4, -0.1), (4, math.nan), (4, math.inf), (4, -math.inf), (100, 1)])
def test_bad_share_settings_are_refused(history, weeks, alpha):
    with pytest.raises(ValueError):
        shares(history, weeks, alpha, CFG)


@pytest.mark.parametrize("start", ["2026-09-01", "2027-01-01"])
def test_shares_never_count_riders_from_before_history_start(history, start):
    with pytest.raises(ValueError, match="history_start"):
        shares(history, 4, 1, {**CFG, "history_start": start})   # from August 31
    shares(history, 4, 1, {**CFG, "history_start": "2026-08-31"})


def test_each_day_type_is_worked_out_once(history, monkeypatch):
    days = []
    monkeypatch.setattr(sections_module, "day_type",
                        lambda day, cfg: days.append(day) or day_type(day, cfg))
    shares(history, 4, 1, CFG)
    assert sorted(days) == history.complete_weeks(4)
    days.clear()
    split(baseline_stations(history, DAYS, 4, CFG), shares(history, 4, 1, CFG), CFG)
    assert sorted(days) == sorted([*history.complete_weeks(4), *DAYS])


@pytest.mark.parametrize("length", [1, 5, None, 1000])
def test_shares_read_every_day_once_in_short_parts(history, monkeypatch, read_spans, length):
    want = shares(history, 8, 1, CFG)
    read_spans.clear()
    if length:
        monkeypatch.setattr(sections_module, "READ_DAYS", length)
    length = length or sections_module.READ_DAYS
    pd.testing.assert_frame_equal(shares(history, 8, 1, CFG), want, check_exact=True)
    read = [days_between(*span) for span in read_spans]
    assert sum(read, []) == days_between(FIRST, LAST_FULL_DAY)
    assert max(map(len, read)) <= length


# --- Split -------------------------------------------------------------------


@pytest.fixture(scope="module")
def station_rows(history):
    """A month for the BUSY stations, with fractional riders."""
    rows = baseline_stations(history, DAYS, 4, CFG)
    rows["riders"] *= 1.1
    return rows[rows.station.isin(BUSY)].reset_index(drop=True)


@pytest.fixture(scope="module")
def share_rows(history):
    return shares(history, 4, 1, CFG)


def test_split_keeps_every_station_day_rider(station_rows, share_rows):
    assert (station_rows.riders > 0).all()
    got = (split(station_rows, share_rows, CFG)
           .groupby(["service_date", "origin"], observed=True).riders.sum())
    want = station_rows.set_index(["service_date", "station"]).riders
    assert list(got.index) == list(want.index)
    np.testing.assert_allclose(got, want, rtol=1e-12)


def test_split_matches_a_row_by_row_calculation(station_rows, share_rows):
    stations = station_rows[station_rows.service_date.between("2026-11-25", "2026-11-29")]
    got = split(stations, share_rows, CFG)
    want = slow_split(stations, share_rows)
    keys = list(got[TRIP_COLUMNS[:5]].astype({"origin": str, "destination": str})
                .itertuples(index=False, name=None))
    assert len(keys) == len(set(keys)) and set(keys) == set(want)
    assert got.riders.tolist() == pytest.approx([want[key] for key in keys], rel=1e-12)


def test_split_returns_trip_columns_and_moves_late_hours_to_the_next_calendar_day():
    # Thanksgiving runs Sunday service, so it uses those shares.
    share_rows = make_shares(("EM", "sunday_holiday", 26, "EM", 0.25),
                             ("EM", "sunday_holiday", 23, "MT", 0.5),
                             ("EM", "sunday_holiday", 24, "MT", 0.25),
                             ("EM", "weekday", 8, "MT", 1.0))
    got = split(make_stations((date(2026, 11, 27), "EM", 3), (date(2026, 11, 26), "EM", 10)),
                share_rows, CFG)
    thursday, friday = pd.Timestamp("2026-11-26"), pd.Timestamp("2026-11-27")
    assert got.astype({"origin": str, "destination": str}).to_numpy().tolist() == [
        [thursday, thursday, "EM", "MT", 23, 5.0], [friday, thursday, "EM", "MT", 24, 2.5],
        [friday, thursday, "EM", "EM", 26, 2.5], [friday, friday, "EM", "MT", 8, 3.0]]
    want = make_trips([(thursday, "EM", "MT", 8, 1.0)])
    pd.testing.assert_series_equal(got.dtypes, want.dtypes)
    assert list(got.columns) == TRIP_COLUMNS


def test_split_ignores_input_order_and_text_types_and_leaves_its_inputs_alone(
        station_rows, share_rows):
    inputs = [station_rows, share_rows]
    copies = [table.copy(deep=True) for table in inputs]
    want = split(*inputs, CFG)
    for table, copy in zip(inputs, copies):
        pd.testing.assert_frame_equal(table, copy, check_exact=True)
    for seed in (1, 2):
        shuffled = [table.sample(frac=1, random_state=seed) for table in inputs]
        pd.testing.assert_frame_equal(split(*shuffled, CFG), want, check_exact=True)
    categories = [station_rows.astype({"station": STATION_DTYPE}),
                  share_rows.astype({"origin": STATION_DTYPE, "destination": "category",
                                     "day_type": "category"})]
    pd.testing.assert_frame_equal(split(*categories, CFG), want, check_exact=True)


def test_split_keeps_riders_exactly_even_if_shares_are_slightly_off():
    share_rows = make_shares(("EM", "weekday", 8, "MT", 0.5 + 9e-10),
                             ("EM", "weekday", 9, "MT", 0.5))
    got = split(make_stations((DAYS[1], "EM", 1e6)), share_rows, CFG)
    assert got.riders.sum() == pytest.approx(1e6, rel=1e-15)


def test_zero_riders_need_no_shares_but_positive_riders_do():
    share_rows = make_shares(("EM", "weekday", 8, "MT", 1.0))
    weekday, saturday = date(2026, 11, 2), date(2026, 11, 7)
    quiet = [(saturday, "EM", 0.0), (weekday, "AN", 0.0)]
    got = split(make_stations((weekday, "EM", 2.0), *quiet), share_rows, CFG)
    assert (len(got), got.riders.sum()) == (1, 2)

    none = split(make_stations(*quiet), share_rows, CFG)
    pd.testing.assert_series_equal(none.dtypes, got.dtypes)
    assert none.empty
    result = section_forecast(make_stations(*quiet), share_rows, NETWORK, CFG)
    assert result.sections.empty and result.unassigned == 0
    assert_sections(result.sections)
    assert split(make_stations(*quiet), share_rows.iloc[:0], CFG).empty

    for day, station in ((saturday, "EM"), (weekday, "AN")):
        with pytest.raises(NoShares) as error:
            split(make_stations((weekday, "EM", 2.0), (day, station, 1e-9))
                  .drop_duplicates(["service_date", "station"], keep="last"), share_rows, CFG)
        assert error.value.origin == station


GOOD_SHARES = [("EM", "weekday", 8, "MT", 0.5), ("EM", "weekday", 9, "MT", 0.5)]
BAD_SHARES = {
    "negative": [("EM", "weekday", 8, "MT", 1.5), ("EM", "weekday", 9, "MT", -0.5)],
    "NaN": [*GOOD_SHARES, ("EM", "weekday", 10, "MT", math.nan)],
    "infinite": [*GOOD_SHARES, ("EM", "weekday", 10, "MT", math.inf)],
    "duplicate": [("EM", "weekday", 8, "MT", 0.5), ("EM", "weekday", 8, "MT", 0.5)],
    "too small": [("EM", "weekday", 8, "MT", 1 - 2e-9)],
    "too big": [("EM", "weekday", 8, "MT", 1 + 2e-9)],
    "unused group is zero": [*GOOD_SHARES, ("MT", "saturday", 8, "EM", 0.0)],
    "unknown origin": [*GOOD_SHARES, ("ZZ", "weekday", 8, "MT", 1.0)],
    "unknown destination": [("EM", "weekday", 8, "ZZ", 1.0)],
    "hour too early": [("EM", "weekday", 2, "MT", 1.0)],
    "hour too late": [("EM", "weekday", 27, "MT", 1.0)],
    "part of an hour": [("EM", "weekday", 8.5, "MT", 1.0)],
}


@pytest.mark.parametrize("name", BAD_SHARES)
@pytest.mark.parametrize("riders", [0.0, 5.0])
def test_bad_shares_are_refused(name, riders):
    stations = make_stations((DAYS[1], "EM", riders))
    split(stations, make_shares(*GOOD_SHARES), CFG)
    with pytest.raises(ValueError):
        split(stations, make_shares(*BAD_SHARES[name]), CFG)


BAD_STATIONS = {
    "negative": [(DAYS[1], "EM", -1.0)],
    "NaN": [(DAYS[1], "EM", math.nan)],
    "infinite": [(DAYS[1], "EM", math.inf)],
    "duplicate": [(DAYS[1], "EM", 1.0), (DAYS[1], "EM", 2.0)],
    "duplicate with no riders": [(DAYS[1], "EM", 0.0), (DAYS[1], "EM", 0.0)],
    "unknown station": [(DAYS[1], "ZZ", 0.0)],
    "time of day": [(pd.Timestamp("2026-11-02 08:00"), "EM", 1.0)],
    "missing date": [(pd.NaT, "EM", 1.0)],
}


@pytest.mark.parametrize("name", BAD_STATIONS)
def test_bad_station_days_are_refused(name):
    with pytest.raises(ValueError):
        split(make_stations(*BAD_STATIONS[name]), make_shares(*GOOD_SHARES), CFG)


# --- Reconstruction ----------------------------------------------------------


def test_reconstruct_is_assign_with_a_check():
    trips = make_trips([row for row in ROWS if row[0] <= date(2026, 6, 7)])
    got, want = reconstruct(trips, NETWORK, CFG), assign(trips, NETWORK, CFG)
    pd.testing.assert_frame_equal(got.sections, want.sections, check_exact=True)
    assert (got.same_station, got.clamped, got.unassigned) == (
        want.same_station, want.clamped, 0)
    assert got.same_station > 0 and got.clamped > 0
    empty = reconstruct(trips.iloc[:0], NETWORK, CFG)
    assert empty.sections.empty and empty.unassigned == 0


def test_a_trip_without_a_path_is_not_hidden(tmp_path):
    path = tmp_path / "network.json"
    data = json.loads(NETWORK_FILE.read_text())
    data["operating"] = {}
    data["patterns"] = [p for p in data["patterns"] if p["id"].startswith("OA-CL")]
    path.write_text(json.dumps(data))
    with pytest.raises(NoPath):
        reconstruct(make_trips([(DAYS[1], "CL", "OA", 8, 1)]), load_network(path), CFG)


def lose(monkeypatch, unassigned):
    """Make `assign` report this many unassigned riders."""
    monkeypatch.setattr(sections_module, "assign", lambda *args: replace(
        assign(*args), unassigned=unassigned))


@pytest.mark.parametrize("riders,unassigned,ok", [
    (2000.5, 2e-6, True), (2000.5, -2e-6, True),         # the limit is 2.0005e-6
    (2000.5, 2.1e-6, False), (2000.5, -2.1e-6, False),
    (0.5, 1e-9, True), (0.5, 1.1e-9, False), (0.5, -1.1e-9, False),
    (0.5, math.nan, False), (0.5, math.inf, False),
    (2000, 0.0, True), (2000, 1e-12, False), (2000, -1e-12, False),
    (2000.0, 1e-12, False), (2000, math.nan, False), (0, 1e-12, False)])
def test_riders_lost_or_added_are_an_error(monkeypatch, riders, unassigned, ok):
    trips = make_trips([(DAYS[1], "EM", "MT", 8, riders)])
    lose(monkeypatch, unassigned)
    if ok:
        assert reconstruct(trips, NETWORK, CFG).unassigned == unassigned
    else:
        with pytest.raises(UnassignedRiders):
            reconstruct(trips, NETWORK, CFG)


@pytest.mark.parametrize("unassigned", [5.0, -5.0])
def test_the_forecast_and_baseline_also_check_for_lost_riders(
        history, station_rows, share_rows, monkeypatch, unassigned):
    lose(monkeypatch, unassigned)
    with pytest.raises(UnassignedRiders):
        section_forecast(station_rows, share_rows, NETWORK, CFG)
    with pytest.raises(UnassignedRiders):
        baseline_sections(history, DAYS, 4, NETWORK, CFG)


def test_section_forecast_reconstructs_the_split_trips(station_rows, share_rows):
    got = section_forecast(station_rows, share_rows, NETWORK, CFG)
    want = reconstruct(split(station_rows, share_rows, CFG), NETWORK, CFG)
    pd.testing.assert_frame_equal(got.sections, want.sections, check_exact=True)
    assert_sections(got.sections)
    assert (got.same_station, got.clamped) == (want.same_station, want.clamped)
    assert got.same_station > 0


# --- The baseline ------------------------------------------------------------


def value(table, day, section, hour):
    return table.set_index(CELL).riders.get((pd.Timestamp(day), section, hour), 0.0)


def test_missing_past_cell_counts_as_zero(history_of):
    """The last four comparable days have 40, 0, 0 and 0 riders."""
    target = date(2026, 11, 3)
    # With exit hours, 40 riders in each of these hours put exactly 40 on EM>MT at 22.
    rows = [(date(2026, 9, 8), "EM", "MT", hour, 40) for hour in (22, 23)]
    h = history_of(rows)
    assert comparable_days(h, target, 4, CFG)[0] == date(2026, 9, 8)
    actual = reconstruct(h.trips(date(2026, 9, 8), date(2026, 9, 8)), NETWORK, CFG)
    assert value(actual.sections, date(2026, 9, 8), "EM>MT", 22) == 40
    got = baseline_sections(h, [target], 4, NETWORK, CFG)
    assert value(got, target, "EM>MT", 22) == 10.0
    assert_sections(got)
    # September 8 isn't one of the last three comparable days, so nothing is left.
    none = baseline_sections(h, [target], 3, NETWORK, CFG)
    assert none.empty
    assert_sections(none)


@pytest.mark.parametrize("n", [1, 4, 8])
def test_the_baseline_matches_a_row_by_row_calculation(history, n):
    # Out of order. This has both kinds of holiday (November 11 and 26) and a weekend.
    days = [DAYS[i] for i in (25, 0, 1, 10, 6)]
    got = baseline_sections(history, days, n, NETWORK, CFG)
    assert_sections(got)
    want = slow_baseline(ROWS, history, days, n, NETWORK)
    keys = list(got[CELL].itertuples(index=False, name=None))
    assert keys == sorted(want)
    assert got.riders.tolist() == pytest.approx([want[key] for key in keys], rel=1e-12)


def test_a_baseline_day_does_not_depend_on_the_other_days(history):
    every = baseline_sections(history, DAYS[::-1], 4, NETWORK, CFG)
    for day in (DAYS[1], DAYS[25]):
        alone = baseline_sections(history, [day], 4, NETWORK, CFG)
        same_day = every[every.service_date == pd.Timestamp(day)].reset_index(drop=True)
        assert len(alone)
        assert_close(alone, same_day)


def test_the_baseline_reads_and_reconstructs_only_the_days_it_needs_once(
        history, monkeypatch, read_spans):
    lookups, assigned = [], []
    real = stations_module.other_holidays
    monkeypatch.setattr(stations_module, "other_holidays",
                        lambda *args: lookups.append(args[:2]) or real(*args))
    monkeypatch.setattr(sections_module, "assign", lambda trips, *args: (
        assigned.append(trips) or assign(trips, *args)))
    for days in (DAYS, [DAYS[1]]):
        for calls in (lookups, assigned, read_spans):
            calls.clear()
        baseline_sections(history, days, 8, NETWORK, CFG)
        assert lookups == [(FIRST, LAST_FULL_DAY)]
        needed = {d for day in days for d in comparable_days(history, day, 8, CFG)}
        read = sum((days_between(*span) for span in read_spans), [])
        assert read == sorted(needed)
        assert len(assigned) == 1
        assert set(assigned[0].service_date.dt.date) == needed


@pytest.mark.parametrize("days,n", [
    ([], 4), ([LAST_FULL_DAY], 4), ([CUTOFF, LAST_FULL_DAY - timedelta(days=9)], 4),
    ([DAYS[0], DAYS[1], DAYS[0]], 4), (DAYS, 0), (DAYS, 50)],
    ids=["empty", "last full day", "past", "duplicate", "n of 0", "too few days"])
def test_the_baselines_refuse_the_same_days(history, days, n):
    errors = []
    for call in (lambda: baseline_stations(history, days, n, CFG),
                 lambda: baseline_sections(history, days, n, NETWORK, CFG)):
        with pytest.raises(ValueError) as error:
            call()
        errors.append(str(error.value))
    assert errors[0] == errors[1]


# --- Fair comparison ---------------------------------------------------------


def test_all_three_methods_use_the_network_they_are_given(
        history, slower_network, monkeypatch):
    """A perfect station forecast must match the reconstructed actuals. The baseline must
    too when its only comparable day is that same day."""
    day, target = LAST_FULL_DAY, date(2026, 11, 3)
    assert comparable_days(history, target, 1, CFG) == [day]
    totals, cells = defaultdict(int), defaultdict(int)
    for _, origin, d, hour, riders in (row for row in ROWS if row[0] == day):
        totals[origin] += riders
        cells[origin, hour, d] += riders
    stations = make_stations(*((day, o, float(riders)) for o, riders in totals.items()))
    own_shares = make_shares(*((o, "weekday", hour, d, riders / totals[o])
                               for (o, hour, d), riders in cells.items()))

    def refuse(*args, **kwargs):
        raise AssertionError("tried to read a file")

    monkeypatch.setattr(Path, "read_bytes", refuse)
    monkeypatch.setattr("builtins.open", refuse)
    results = []
    for network in (NETWORK, slower_network):
        actual = reconstruct(history.trips(day, day), network, CFG)
        forecast = section_forecast(stations, own_shares, network, CFG)
        assert_close(forecast.sections, actual.sections)
        assert forecast.same_station == pytest.approx(actual.same_station)
        assert forecast.clamped == pytest.approx(actual.clamped)
        baseline = baseline_sections(history, [target], 1, network, CFG)
        assert_close(baseline.assign(service_date=actual.sections.service_date.iloc[0]),
                     actual.sections)
        results.append(actual.sections)
    assert NETWORK.sha256 != slower_network.sha256
    assert not results[0].equals(results[1])
    totals = [table.groupby("section").riders.sum() for table in results]
    pd.testing.assert_series_equal(*totals)   # the paths are the same, the hours are not


def scramble_from(root, cutoff):
    """Change rows on the open day and after it: riders, some origins, and some deleted.
    This adds cells and a station (WD) that had no riders before."""
    changed = defaultdict(int)
    for path in sorted((root / "trips").glob("*.parquet")):
        if path.stem < f"{cutoff:%Y-%m}":
            continue
        trips = pd.read_parquet(path).astype({"origin": str})
        late = trips.service_date >= pd.Timestamp(cutoff)
        trips.loc[late, "riders"] = trips.loc[late, "riders"] * 7 + 1000
        trips.loc[late & (trips.service_hour % 2 == 0), "origin"] = "WD"
        dropped = late & (trips.service_hour % 5 == 0)
        changed[path.stem] = int(late.sum())
        trips[~dropped].reset_index(drop=True).to_parquet(path, index=False)
    return changed


def everything(root, cutoff=CUTOFF, days=DAYS):
    """Every result the forecast and baseline give, from new reads of the files."""
    h = History.until(root, cutoff)
    share_rows = [shares(h, weeks, alpha, CFG) for weeks in (1, 4) for alpha in (0, 1)]
    stations = forecast_stations(h, days, PROPHET, CFG).rows
    forecast = section_forecast(stations, share_rows[-1], NETWORK, CFG)
    counts = pd.DataFrame({"same_station": [forecast.same_station],
                           "clamped": [forecast.clamped]})
    return [*share_rows, stations, forecast.sections, counts,
            *(baseline_sections(h, days, n, NETWORK, CFG) for n in (4, 8))]


def test_nothing_after_the_cutoff_changes_any_result(tmp_path):
    root = write_root(tmp_path / "root", ROWS)
    before = everything(root)
    later = CUTOFF + timedelta(days=12)   # a Monday, so its last full day is a Sunday
    seen_before = History.until(root, later)
    shares_before = shares(seen_before, 1, 1, CFG)
    baseline_before = baseline_sections(seen_before, DAYS, 4, NETWORK, CFG)

    changed = scramble_from(root, CUTOFF)
    assert set(changed) == {"2026-09", "2026-10", "2026-11", "2026-12"}
    assert changed["2026-09"] == 4 * len(BUSY) + 1   # one open day
    # With a later cutoff, the changes do show.
    seen_after = History.until(root, later)
    open_day = [h.trips(CUTOFF, CUTOFF) for h in (seen_before, seen_after)]
    assert not open_day[0].equals(open_day[1])
    assert not shares_before.equals(shares(seen_after, 1, 1, CFG))
    assert not baseline_before.equals(baseline_sections(seen_after, DAYS, 4, NETWORK, CFG))

    def assert_unchanged():
        for got, want in zip(everything(root), before, strict=True):
            assert len(want)
            pd.testing.assert_frame_equal(got, want, check_exact=True)

    assert_unchanged()
    for month in ("2026-10", "2026-11", "2026-12"):
        (root / "trips" / f"{month}.parquet").unlink()
    assert_unchanged()


def test_forecasts_and_baselines_match_the_old_history(tmp_path):
    """The compact History gives exactly the results that one big table gave."""
    root = write_root(tmp_path / "root", ROWS)
    sarima = next(spec for spec in candidates(CFG) if spec.kind == "sarima")
    short = {**CFG, "history_start": "2026-07-01"}   # a shorter fit, to keep this fast
    results = []
    for cls in (History, OldHistory):
        h = cls.until(root, CUTOFF)
        share_rows = [shares(h, weeks, alpha, CFG) for weeks, alpha in ((1, 0), (4, 1), (8, 0.25))]
        stations = forecast_stations(h, DAYS, sarima, short)
        forecast = section_forecast(stations.rows, share_rows[1], NETWORK, CFG)
        results.append([
            *share_rows, stations.rows, pd.Series(stations.warnings).to_frame(), forecast.sections,
            pd.DataFrame({"same_station": [forecast.same_station],
                          "clamped": [forecast.clamped], "unassigned": [forecast.unassigned]}),
            *(baseline_stations(h, DAYS, n, CFG) for n in (4, 8)),
            *(baseline_sections(h, DAYS, n, NETWORK, CFG) for n in (4, 8))])
    for got, want in zip(*results, strict=True):
        assert len(want)
        assert_same_table(got, want)

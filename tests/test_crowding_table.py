"""Crowding labels and the serving table. All ridership here is made up."""
import hashlib
import json
import re
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from crowding import evaluate as evaluate_module
from crowding.contract import day_type, load_config, month_days
from crowding.network import DAY_TYPES, load_network
from crowding.sections import reconstruct
from crowding.source import DATE_DTYPE, STATION_DTYPE, TRIP_COLUMNS, History, write_months
from crowding.table import (
    LEVELS,
    STALE_DAYS,
    WEEKS,
    build_table,
    forecast_id,
    level,
    level_codes,
    table_bytes,
    thresholds,
)
from machine_learning_files.bart_stations import CODE_TO_NAME, CODES

CFG = load_config()
NETWORK_FILE = Path("tests/fixtures/crowding/gtfs_small_network.json")
NETWORK = load_network(NETWORK_FILE)
# The only stations with riders. Every pair has a path in the small network.
RIDING = ["12", "CL", "EM", "MT", "OA"]
HOURS = (6, 8, 9, 17, 25)          # 25 is 1 AM on the next calendar day
FIRST, LAST = date(2026, 6, 1), date(2026, 10, 31)
CUTOFF = date(2026, 9, 30)         # a Wednesday; calendar-dated, so September 30 is open
WINDOW_FIRST, WINDOW_LAST = date(2026, 7, 6), date(2026, 9, 27)   # Monday .. Sunday
CELL = ["service_date", "section", "service_hour"]


def days_between(first, last):
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def make_trips(seed=3, first=FIRST, last=LAST, changes=None):
    """Calendar-dated trips between the RIDING stations. `changes` maps a service date to
    a factor that multiplies that day's riders."""
    days = pd.DatetimeIndex(days_between(first, last)).as_unit("us")
    weekly = np.select([days.dayofweek < 5, days.dayofweek == 5], [1.0, 0.6], 0.4)
    rng = np.random.default_rng(seed)
    frames = []
    for i, origin in enumerate(RIDING):
        for destination in RIDING:
            if destination == origin:
                continue
            for hour in HOURS:
                level_ = (10 + 4 * i) * weekly * (3.0 if hour == 8 else 1.0)
                frames.append(pd.DataFrame({
                    "service_date": days, "origin": origin, "destination": destination,
                    "service_hour": hour, "riders": rng.poisson(level_)}))
    frame = pd.concat(frames, ignore_index=True)
    for day, factor in (changes or {}).items():
        on_day = frame["service_date"] == pd.Timestamp(day)
        frame.loc[on_day, "riders"] = frame.loc[on_day, "riders"] * factor
    frame = frame.astype({"origin": STATION_DTYPE, "destination": STATION_DTYPE,
                          "service_hour": "int64", "riders": "int64"})
    frame["calendar_date"] = frame.service_date + pd.to_timedelta(
        frame.service_hour // 24, unit="D")
    return frame[TRIP_COLUMNS]


def history_from(path, trips, cutoff=CUTOFF):
    write_months(trips, path, date_meaning="calendar")
    return History.until(path, cutoff)


@pytest.fixture(scope="module")
def trips():
    return make_trips()


@pytest.fixture(scope="module")
def history(tmp_path_factory, trips):
    return history_from(tmp_path_factory.mktemp("history"), trips)


def operating_values(trips, days, cfg=CFG):
    """Every operating section-hour on `days`, with no riders as 0: worked out the long
    way, with the whole window reconstructed at once."""
    wanted = trips["service_date"].isin(pd.DatetimeIndex(days).as_unit("us"))
    found = reconstruct(trips[wanted].reset_index(drop=True), NETWORK, cfg).sections
    riders = {(r.service_date.date(), r.section, r.service_hour): r.riders
              for r in found.itertuples()}
    values = {}
    for day in days:
        for section, hour in NETWORK.operating(day_type(day, cfg)):
            values.setdefault(section, []).append(riders.get((day, section, hour), 0.0))
    return values


def expected_cuts(values):
    return {section: tuple(float(p) for p in np.percentile(v, [33, 67]))
            for section, v in values.items()}


# --- Labels ----------------------------------------------------------------------


def test_level_boundaries():
    assert level(33, 33, 67) == "quieter"
    assert level(67, 33, 67) == "moderate"
    assert level(67.1, 33, 67) == "busy"
    assert level(0, 0, 0) == "quieter"
    assert level(33.0001, 33, 67) == "moderate"


def test_level_codes_match_level_exactly_at_the_edges():
    riders = np.array([0.0, 32.999, 33.0, 33.0001, 50.0, 67.0, 67.0001, 1e9])
    low, high = np.full(len(riders), 33.0), np.full(len(riders), 67.0)
    assert [LEVELS[c] for c in level_codes(riders, low, high)] == [
        level(r, 33.0, 67.0) for r in riders]
    assert LEVELS == ("quieter", "moderate", "busy")


@pytest.mark.parametrize("riders,p33,p67", [
    (float("nan"), 33, 67), (-1.0, 33, 67), (10, 67, 33), (10, float("nan"), 67),
    (10, 33, float("inf"))])
def test_level_refuses_bad_numbers(riders, p33, p67):
    with pytest.raises(ValueError):
        level(riders, p33, p67)


# --- Thresholds ------------------------------------------------------------------


def test_thresholds_use_twelve_complete_weeks_and_all_operating_hours(history, trips):
    assert WEEKS == 12
    assert history.complete_weeks(WEEKS) == days_between(WINDOW_FIRST, WINDOW_LAST)
    values = operating_values(trips, days_between(WINDOW_FIRST, WINDOW_LAST))
    cuts = thresholds(history, NETWORK, CFG)
    assert cuts == expected_cuts(values)
    # Every section that operates on any day type has thresholds, keyed by direction.
    assert set(cuts) == {s for kind in DAY_TYPES for s, _ in NETWORK.operating(kind)}
    assert all(isinstance(p, float) for pair in cuts.values() for p in pair)
    # Sections with no riders at all still get thresholds, from their zeros.
    quiet = [s for s, v in values.items() if not any(v)]
    assert quiet and all(cuts[s] == (0.0, 0.0) for s in quiet)
    # Hours without riders count as 0: leaving them out would give other thresholds.
    without_zeros = {s: [x for x in v if x] for s, v in values.items()}
    assert any(cuts[s] != expected_cuts({s: v})[s]
               for s, v in without_zeros.items() if v)
    # A section-direction's two directions are kept apart.
    assert cuts["EM>MT"] != cuts["MT>EM"]


def test_thresholds_ignore_days_outside_the_twelve_weeks(tmp_path, history):
    cuts = thresholds(history, NETWORK, CFG)
    # The Sunday before the window, and the last full day after it (not a full week).
    outside = make_trips(changes={date(2026, 7, 5): 9, date(2026, 9, 29): 9})
    assert thresholds(history_from(tmp_path / "outside", outside), NETWORK, CFG) == cuts
    inside = make_trips(changes={date(2026, 8, 4): 9})
    assert thresholds(history_from(tmp_path / "inside", inside), NETWORK, CFG) != cuts


def test_future_data_does_not_change_the_thresholds(tmp_path, history, trips):
    cuts = thresholds(history, NETWORK, CFG)
    later = make_trips(seed=99, first=date(2026, 10, 1), last=date(2026, 12, 31))
    # The open cutoff day changes too: its riders are not known at the cutoff.
    changed = make_trips(changes={CUTOFF: 9})
    kept = changed[changed["service_date"] < pd.Timestamp("2026-10-01")]
    future = pd.concat([kept, later], ignore_index=True)
    assert thresholds(history_from(tmp_path / "future", future), NETWORK, CFG) == cuts


def test_thresholds_read_one_week_at_a_time(history, monkeypatch):
    spans = []
    real = History.trips

    def spy(self, start, end):
        spans.append((start, end))
        return real(self, start, end)

    monkeypatch.setattr(History, "trips", spy)
    thresholds(history, NETWORK, CFG)
    assert len(spans) == WEEKS
    assert all((end - start).days <= 6 for start, end in spans)
    assert spans[0][0] == WINDOW_FIRST and spans[-1][1] == WINDOW_LAST


def disrupted(*days, as_text=False):
    cfg = {**CFG, "disruptions": [
        {"date": d.isoformat() if as_text else d, "reason": "made up", "source": "test"}
        for d in days]}
    return cfg


@pytest.mark.parametrize("as_text", [False, True])
def test_disruption_days_change_thresholds_but_not_scores(tmp_path, as_text):
    storm = date(2026, 8, 4)          # a Tuesday inside the window, made very busy
    trips = make_trips(changes={storm: 20})
    history = history_from(tmp_path / "storm", trips)
    cfg = disrupted(storm, as_text=as_text)
    window = days_between(WINDOW_FIRST, WINDOW_LAST)
    normal = thresholds(history, NETWORK, CFG)
    left_out = thresholds(history, NETWORK, cfg)
    assert normal == expected_cuts(operating_values(trips, window))
    assert left_out == expected_cuts(operating_values(
        trips, [d for d in window if d != storm]))
    assert left_out != normal

    # Scores still count the day, with the same cells and errors either way.
    on_day = trips[trips["service_date"] == pd.Timestamp(storm)].reset_index(drop=True)
    actual = reconstruct(on_day, NETWORK, CFG).sections
    forecast = actual.assign(riders=actual["riders"] * 0.5)
    errors = evaluate_module.section_errors(forecast, actual, NETWORK, cfg)
    assert errors.equals(evaluate_module.section_errors(forecast, actual, NETWORK, CFG))
    assert set(errors["service_date"].dt.date) == {storm}
    assert len(errors) == len(NETWORK.operating("weekday"))
    month = evaluate_module._section_month(forecast, actual, NETWORK, cfg, left_out)
    assert month["labels"]["cells"] == len(errors)


def test_thresholds_refuse_when_every_day_is_left_out(history):
    cfg = disrupted(*days_between(WINDOW_FIRST, WINDOW_LAST))
    with pytest.raises(ValueError, match="left out"):
        thresholds(history, NETWORK, cfg)


def test_thresholds_need_twelve_weeks_after_history_start(history):
    with pytest.raises(ValueError, match="history_start"):
        thresholds(history, NETWORK, {**CFG, "history_start": "2026-07-07"})


GOOD_ENTRY = {"date": "2026-08-04", "reason": "made up", "source": "test"}


@pytest.mark.parametrize("entry", [
    {"reason": "no date", "source": "test"}, {**GOOD_ENTRY, "date": "August 4"},
    {**GOOD_ENTRY, "date": "2026-02-30"}, "2026-08-04",
    # M5: every entry says why and where from, so a changed label can be traced.
    {"date": "2026-08-04", "source": "test"}, {**GOOD_ENTRY, "reason": ""},
    {**GOOD_ENTRY, "reason": "  "}, {"date": "2026-08-04", "reason": "made up"},
    {**GOOD_ENTRY, "source": ""}, {**GOOD_ENTRY, "source": 7}, {**GOOD_ENTRY, "reason": None}])
def test_thresholds_refuse_a_bad_disruption_entry(history, entry):
    with pytest.raises(ValueError, match="disruption"):
        thresholds(history, NETWORK, {**CFG, "disruptions": [entry]})


# --- The serving table -----------------------------------------------------------

DATA_THROUGH = date(2026, 11, 30)
TARGET = month_days("2027-01")
CREATED = "2026-12-08T18:00:00Z"


def meta(**changes):
    return {"forecast_type": "month_ahead", "method": "stations",
            "data_through": DATA_THROUGH.isoformat(), "created_at": CREATED,
            "day_types": {d.isoformat(): day_type(d, CFG) for d in TARGET}, **changes}


def forecast_sections(days=TARGET, seed=5, network=NETWORK):
    """Made-up section riders on every section that runs, at every service hour (so
    some are outside the operating hours), with some cells missing."""
    rng = np.random.default_rng(seed)
    rows = []
    for day in days:
        for section in network.sections(day_type(day, CFG)):
            for hour in range(3, 27):
                if rng.random() < 0.8:
                    rows.append((day, section, hour, float(rng.uniform(0, 300))))
    frame = pd.DataFrame(rows, columns=["service_date", "section", "service_hour", "riders"])
    return frame.astype({"service_date": DATE_DTYPE, "service_hour": "int64"})


@pytest.fixture(scope="module")
def cuts(history):
    return thresholds(history, NETWORK, CFG)


@pytest.fixture(scope="module")
def forecast():
    return forecast_sections()


def test_table_has_version_1_shape(forecast, cuts):
    table = build_table(forecast, cuts, NETWORK, meta())
    assert set(table) == {"version", "forecast_id", "forecast_type", "method",
                          "data_through", "created_at", "network_sha256", "stations",
                          "sections", "day_types", "days", "direct"}
    assert (table["version"], table["forecast_type"], table["method"]) == (
        1, "month_ahead", "stations")
    assert (table["data_through"], table["created_at"]) == ("2026-11-30", CREATED)
    assert table["network_sha256"] == NETWORK.sha256
    assert table["sections"] == sorted({s for k in DAY_TYPES for s in NETWORK.sections(k)})
    codes = sorted({code for s in table["sections"] for code in s.split(">")})
    assert table["stations"] == {code: CODE_TO_NAME[code] for code in codes}
    assert table["day_types"] == meta()["day_types"]
    assert sorted(table["days"]) == [d.isoformat() for d in TARGET]
    # direct: every pair with a direct pattern, for each day type in the table.
    assert sorted(table["direct"]) == sorted(set(meta()["day_types"].values()))
    for kind, pairs in table["direct"].items():
        expected = {}
        for origin in codes:
            for destination in codes:
                found = None if origin == destination else NETWORK.direct(
                    origin, destination, kind)
                if found is not None:
                    expected[f"{origin}>{destination}"] = [
                        [table["sections"].index(s), round(m, 6)] for s, m in found]
        assert pairs == expected
    em_mt = NETWORK.direct("EM", "MT", "weekday")
    assert table["direct"]["weekday"]["EM>MT"] == [
        [table["sections"].index("EM>MT"), em_mt[0][1]]]
    # The whole table is plain JSON.
    assert json.loads(table_bytes(table)) == table


def test_only_operating_section_hours_are_included(forecast, cuts):
    table = build_table(forecast, cuts, NETWORK, meta())
    riders = {(r.service_date.date(), r.section, r.service_hour): r.riders
              for r in forecast.itertuples()}
    outside = [k for k in riders if (k[1], k[2]) not in NETWORK.operating(day_type(k[0], CFG))]
    assert outside and any(r > 0 for k, r in riders.items() if k in outside)
    for day in TARGET:
        kind = day_type(day, CFG)
        hours = table["days"][day.isoformat()]
        found = {(table["sections"][i], int(hour))
                 for hour, entries in hours.items() for i, _, _ in entries}
        # Every operating cell, and nothing else, even where the forecast had no row.
        assert found == NETWORK.operating(kind)
        assert sum(len(entries) for entries in hours.values()) == len(found)
        for hour, entries in hours.items():
            assert [e[0] for e in entries] == sorted(e[0] for e in entries)
            for i, rounded, label in entries:
                section = table["sections"][i]
                value = riders.get((day, section, int(hour)), 0.0)
                assert label == level(value, *cuts[section])
                assert type(rounded) is int and rounded == int(np.floor(value + 0.5))


def test_riders_are_rounded_after_the_level_is_set():
    monday = date(2027, 1, 4)
    section, hour = "EM>MT", 8
    assert (section, hour) in NETWORK.operating("weekday")
    one_day = {"day_types": {monday.isoformat(): "weekday"}}
    found = {}
    for riders in (33.4, 66.6, 67.4, 67.5):
        frame = pd.DataFrame({"service_date": [pd.Timestamp(monday)], "section": [section],
                              "service_hour": [hour], "riders": [riders]}).astype(
            {"service_date": DATE_DTYPE})
        cuts = {s: (33.0, 67.0) for k in DAY_TYPES for s, _ in NETWORK.operating(k)}
        table = build_table(frame, cuts, NETWORK, meta(**one_day))
        index = table["sections"].index(section)
        [entry] = [e for e in table["days"][monday.isoformat()][str(hour)] if e[0] == index]
        found[riders] = entry[1:]
    assert found == {33.4: [33, "moderate"], 66.6: [67, "moderate"],
                     67.4: [67, "busy"], 67.5: [68, "busy"]}


def test_two_builds_are_byte_identical_when_created_at_is_fixed(forecast, cuts):
    one = table_bytes(build_table(forecast, cuts, NETWORK, meta()))
    shuffled = forecast.sample(frac=1.0, random_state=7)
    reordered = dict(reversed(list(cuts.items())))
    two = table_bytes(build_table(shuffled, reordered, NETWORK, meta()))
    assert one == two
    # Canonical: sorted keys, no spaces, one final newline.
    table = json.loads(one)
    assert one == (json.dumps(table, sort_keys=True, separators=(",", ":"))
                   + "\n").encode("utf-8")
    later = table_bytes(build_table(forecast, cuts, NETWORK,
                                    meta(created_at="2026-12-08T18:00:01Z")))
    assert later != one


def test_forecast_id_is_the_creation_time_and_the_tables_own_hash(forecast, cuts):
    table = build_table(forecast, cuts, NETWORK, meta())
    assert re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}", table["forecast_id"])
    without = {k: v for k, v in table.items() if k != "forecast_id"}
    sha = hashlib.sha256(table_bytes(without)).hexdigest()
    assert table["forecast_id"] == f"20261208T180000Z-{sha[:8]}"
    assert forecast_id(table) == forecast_id(without) == table["forecast_id"]
    other = build_table(forecast_sections(seed=6), cuts, NETWORK, meta())
    assert other["forecast_id"][:17] == table["forecast_id"][:17]
    assert other["forecast_id"] != table["forecast_id"]


def test_freshness_allows_days_up_to_62_days_after_the_data(cuts):
    assert STALE_DAYS == CFG["stale_days"] == 62
    last_ok = DATA_THROUGH + timedelta(days=62)
    for day in (DATA_THROUGH + timedelta(days=1), last_ok):
        frame = forecast_sections(days=[day])
        build_table(frame, cuts, NETWORK, meta(day_types={day.isoformat(): day_type(day, CFG)}))
    for day in (DATA_THROUGH, last_ok + timedelta(days=1)):
        frame = forecast_sections(days=[day])
        with pytest.raises(ValueError, match="days after"):
            build_table(frame, cuts, NETWORK,
                        meta(day_types={day.isoformat(): day_type(day, CFG)}))


def bad_frames(forecast):
    first = forecast.iloc[[0]]
    return {
        "a date that is not a target day": pd.concat([forecast, first.assign(
            service_date=pd.Timestamp("2027-02-01"))], ignore_index=True),
        "an unknown section": pd.concat([forecast, first.assign(section="EM>XX")],
                                        ignore_index=True),
        "a repeated cell": pd.concat([forecast, first], ignore_index=True),
        "negative riders": forecast.assign(riders=-forecast["riders"]),
        "missing riders": forecast.assign(riders=np.nan),
        "an hour outside the service day": forecast.assign(service_hour=27),
        "a time of day": forecast.assign(
            service_date=forecast["service_date"] + pd.Timedelta(hours=1)),
    }


@pytest.mark.parametrize("name", list(bad_frames(forecast_sections(days=TARGET[:2]))))
def test_build_table_refuses_bad_sections(cuts, name):
    frame = bad_frames(forecast_sections(days=TARGET[:2]))[name]
    days = {d.isoformat(): day_type(d, CFG) for d in TARGET[:2]}
    with pytest.raises(ValueError):
        build_table(frame, cuts, NETWORK, meta(day_types=days))


@pytest.mark.parametrize("changes", [
    {"forecast_type": "weekly"}, {"method": "prophet"}, {"data_through": "30/11/2026"},
    {"created_at": "2026-12-08 18:00:00"}, {"created_at": "2026-12-08T18:00:00+00:00"},
    {"day_types": {}}, {"day_types": {"2027-01-04": "holiday"}},
    {"day_types": {"2027-1-4": "weekday"}}, {"extra": 1}])
def test_build_table_refuses_bad_meta(changes):
    frame = forecast_sections(days=[date(2027, 1, 4)])
    cuts = {s: (1.0, 2.0) for k in DAY_TYPES for s, _ in NETWORK.operating(k)}
    with pytest.raises(ValueError):
        build_table(frame, cuts, NETWORK, meta(**{"day_types": {"2027-01-04": "weekday"},
                                                  **changes}))


@pytest.mark.parametrize("change", ["drop", "zero", "outside"])
def test_build_table_refuses_a_target_day_the_forecast_does_not_cover(cuts, change):
    """I1: a day with no riders on its operating cells would be published as quieter
    with 0 riders everywhere. It must be refused, so the assistant shows no estimate."""
    days = TARGET[:3]
    frame = forecast_sections(days=days)
    gap = days[1]
    on_gap = frame["service_date"] == pd.Timestamp(gap)
    if change == "drop":
        frame = frame[~on_gap]
    elif change == "zero":
        frame.loc[on_gap, "riders"] = 0.0
    else:                               # riders only outside the operating hours
        kind = day_type(gap, CFG)
        inside = [(s, h) in NETWORK.operating(kind)
                  for s, h in zip(frame["section"], frame["service_hour"])]
        frame = frame[~(on_gap & np.array(inside))]
        assert frame.loc[frame["service_date"] == pd.Timestamp(gap), "riders"].sum() > 0
    day_types = {d.isoformat(): day_type(d, CFG) for d in days}
    with pytest.raises(ValueError, match=gap.isoformat()) as raised:
        build_table(frame.reset_index(drop=True), cuts, NETWORK, meta(day_types=day_types))
    message = str(raised.value)
    assert not re.search(r"[0-9]+\.[0-9]", message)       # the date only, no riders
    for other in (days[0], days[2]):
        assert other.isoformat() not in message


def test_created_at_must_be_a_real_time():
    """M6: an impossible time gets this module's own message, like an impossible date."""
    frame = forecast_sections(days=[date(2027, 1, 4)])
    cuts = {s: (1.0, 2.0) for k in DAY_TYPES for s, _ in NETWORK.operating(k)}
    for bad in ("2026-13-45T00:00:00Z", "2026-12-08T25:00:00Z"):
        with pytest.raises(ValueError, match="created_at must be") as raised:
            build_table(frame, cuts, NETWORK, meta(
                day_types={"2027-01-04": "weekday"}, created_at=bad))
        assert raised.value.__suppress_context__
        with pytest.raises(ValueError, match="created_at must be"):
            forecast_id({"created_at": bad})


def test_build_table_refuses_missing_or_bad_thresholds(forecast, cuts):
    missing = {s: c for s, c in cuts.items() if s != "EM>MT"}
    with pytest.raises(ValueError, match="EM>MT"):
        build_table(forecast, missing, NETWORK, meta())
    with pytest.raises(ValueError):
        build_table(forecast, {**cuts, "EM>MT": (5.0, 1.0)}, NETWORK, meta())
    with pytest.raises(ValueError):
        build_table(forecast, {**cuts, "EM>MT": (float("nan"), 1.0)}, NETWORK, meta())


def write_line_network(path):
    """The worst case for size: all 50 stations on one line, both ways, every day type,
    every section running every hour, with times that need six decimals."""
    offsets = [round(i * 61 / 60, 6) for i in range(len(CODES))]
    patterns = [
        {"id": "up", "day_types": list(DAY_TYPES), "stations": list(CODES),
         "offsets_min": offsets},
        {"id": "down", "day_types": list(DAY_TYPES), "stations": list(reversed(CODES)),
         "offsets_min": offsets}]
    sections = [f"{a}>{b}" for a, b in zip(CODES, CODES[1:])]
    sections += [f"{b}>{a}" for a, b in zip(CODES, CODES[1:])]
    path.write_text(json.dumps({
        "version": 1, "feed_sha256": "0" * 64, "source_url": "made-up",
        "published_on": None, "valid_from": "2027-01-01", "valid_to": "2027-01-31",
        "transfer_minutes": 5, "patterns": patterns,
        "operating": {kind: {s: list(range(3, 27)) for s in sections} for kind in DAY_TYPES}}))
    return path


def test_a_table_for_50_stations_and_31_days_is_under_5_mb(tmp_path):
    network = load_network(write_line_network(tmp_path / "line.json"))
    sections = sorted({s for k in DAY_TYPES for s in network.sections(k)})
    assert len(sections) == 98
    cells = [(pd.Timestamp(d), s, h) for d in TARGET for s in sections for h in range(3, 27)]
    frame = pd.DataFrame(cells, columns=["service_date", "section", "service_hour"]).astype(
        {"service_date": DATE_DTYPE, "service_hour": "int64"})
    frame["riders"] = 54321.25          # five digits, and the longest label
    cuts = {s: (1.0, 99999.0) for s in sections}
    table = build_table(frame, cuts, network, meta())
    assert len(table["stations"]) == 50
    assert {len(table["direct"][k]) for k in table["direct"]} == {50 * 49}
    assert sum(len(e) for day in table["days"].values() for e in day.values()) == 31 * 98 * 24
    size = len(table_bytes(table))
    print(f"50-station, 31-day table: {size} bytes")
    assert size < 5_000_000

"""Network paths, rider assignment and the GTFS builder. All data here is made up."""
import copy
import importlib.util
import json
import math
import os
import pickle
import random
import subprocess
import sys
import tempfile
import zipfile
from collections import defaultdict
from datetime import date
from fractions import Fraction
from hashlib import sha256
from pathlib import Path as FilePath

import numpy as np
import pandas as pd
import pytest

from crowding import network as network_module
from crowding.contract import day_type, load_config
from crowding.network import NoPath, Path, assign, load_network
from crowding.source import STATION_DTYPE
from machine_learning_files.bart_stations import CODES

# scripts/ is not a package, so load the builder from its file.
BUILDER = FilePath("scripts/build_bart_network.py")
_spec = importlib.util.spec_from_file_location("build_bart_network", BUILDER)
builder = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = builder   # dataclasses look their module up here
_spec.loader.exec_module(builder)

CFG = load_config()
FIXTURES = FilePath("tests/fixtures/crowding")
TOY_FILE = FIXTURES / "toy_network.json"
TOY = load_network(TOY_FILE)

DAY_TYPES = ["weekday", "saturday", "sunday_holiday"]
WEEKDAY, SATURDAY, SUNDAY = date(2026, 12, 1), date(2026, 12, 5), date(2026, 12, 6)
CHRISTMAS = date(2026, 12, 25)   # a Friday that runs Sunday service
RESULT_DTYPES = {"service_date": "datetime64[us]", "section": "str",
                 "service_hour": "int64", "riders": "float64"}


def cfg(hour_meaning, **changes):
    out = copy.deepcopy(CFG)
    out["source_contract"]["hour_meaning"] = hour_meaning
    out.update(changes)
    return out


def load_data(data):
    with tempfile.TemporaryDirectory() as folder:
        path = FilePath(folder) / "network.json"
        path.write_text(json.dumps(data))
        return load_network(path)


def network_data(*patterns, transfer_minutes=5):
    """Each pattern is (id, stations, offsets) or (id, stations, offsets, day types)."""
    data = json.loads(TOY_FILE.read_text())
    data["transfer_minutes"] = transfer_minutes
    data["operating"] = {}
    data["patterns"] = [
        {"id": name, "stations": list(stations), "offsets_min": offsets,
         "day_types": days[0] if days else DAY_TYPES}
        for name, stations, offsets, *days in patterns]
    return data


def make(*patterns, **options):
    return load_data(network_data(*patterns, **options))


SPLIT = make(("abd", "ABD", [0, 5, 10]), ("acd", "ACD", [0, 5, 10]))


def make_trips(*rows):
    """Each row is (service date, origin, destination, service hour, riders)."""
    trips = pd.DataFrame(rows, columns=["service_date", "origin", "destination",
                                        "service_hour", "riders"])
    return trips.astype({"service_date": "datetime64[us]"})


def one_trip(origin, destination, hour=8, riders=60, day=WEEKDAY):
    return make_trips((day, origin, destination, hour, riders))


def by_section_hour(result):
    rows = result.sections
    assert not rows.duplicated(["section", "service_hour"]).any()
    return dict(zip(zip(rows["section"], rows["service_hour"]), rows["riders"]))


def station_order(network, origin, destination, kind="weekday"):
    names = [name for name, _ in network.path(origin, destination, kind).sections]
    return "".join([names[0][0]] + [name[-1] for name in names])


# Sections on each toy weekday path, counted by hand.
TOY_LENGTHS = {("A", "B"): 1, ("A", "C"): 2, ("A", "D"): 2, ("A", "E"): 3, ("B", "A"): 1,
               ("B", "C"): 1, ("B", "D"): 1, ("B", "E"): 2, ("C", "A"): 2, ("C", "B"): 1,
               ("C", "D"): 2, ("C", "E"): 1}


def many_trips():
    return make_trips(*[(WEEKDAY, o, d, hour, 7 * i + hour)
                        for i, (o, d) in enumerate(TOY_LENGTHS) for hour in (3, 8, 17, 26)])


def expected_rider_sections():
    return sum((7 * i + hour) * length for i, length in enumerate(TOY_LENGTHS.values())
               for hour in (3, 8, 17, 26))


# --- Loading -----------------------------------------------------------------


def test_network_hash_is_the_exact_file_bytes(tmp_path):
    assert TOY.sha256 == sha256(TOY_FILE.read_bytes()).hexdigest()
    respaced = tmp_path / "network.json"
    respaced.write_bytes(TOY_FILE.read_bytes() + b"\n")
    assert load_network(respaced).sha256 == sha256(respaced.read_bytes()).hexdigest()
    assert load_network(respaced).sha256 != TOY.sha256


def test_sections_and_operating_hours():
    assert TOY.transfer_minutes == 5
    assert TOY.sections("weekday") == ("A>B", "B>A", "B>C", "B>D", "C>B", "C>E")
    assert TOY.sections("saturday") == ("A>B", "B>A", "B>C", "B>D", "C>B")
    assert TOY.operating("sunday_holiday") == {("B>D", 9)}
    assert {h for s, h in TOY.operating("weekday") if s == "A>B"} == {5, 6, 24}
    TOY.operating("saturday").clear()   # callers get their own copy
    assert TOY.operating("saturday") == {("A>B", 6)}


def test_unknown_day_type_is_rejected():
    for call in (TOY.sections, TOY.operating, lambda kind: TOY.path("A", "B", kind),
                 lambda kind: TOY.direct("A", "B", kind)):
        with pytest.raises(ValueError, match="day type"):
            call("sunday")


def change_pattern(**values):
    return lambda data: data["patterns"][0].update(values)


HUGE = 10 ** 400   # too big for a float
BAD_FILES = {
    "version": lambda d: d.update(version=2),
    "version ": lambda d: d.update(version=True),
    "version  ": lambda d: d.update(version=1.0),
    "missing transfer_minutes": lambda d: d.pop("transfer_minutes"),
    "missing feed_sha256": lambda d: d.pop("feed_sha256"),
    "missing operating": lambda d: d.pop("operating"),
    "missing offsets_min": lambda d: d["patterns"][0].pop("offsets_min"),
    "transfer_minutes": lambda d: d.update(transfer_minutes=-1),
    "transfer_minutes ": lambda d: d.update(transfer_minutes=HUGE),
    "transfer_minutes  ": lambda d: d.update(transfer_minutes=1e300),
    "transfer_minutes   ": lambda d: d.update(transfer_minutes=1440.001),
    "transfer_minutes    ": lambda d: d.update(transfer_minutes=True),
    "published_on": lambda d: d.update(published_on="unknown"),
    "valid_to": lambda d: d.update(valid_to="2026-11-30"),
    "valid_from": lambda d: d.update(valid_from=None),
    "patterns": lambda d: d.update(patterns=[]),
    "used twice": change_pattern(id="cba"),
    "start at 0": change_pattern(offsets_min=[1, 10, 30]),
    "increas": change_pattern(offsets_min=[0, 10, 10]),
    "increas ": change_pattern(offsets_min=[0, 10, 10.000001]),   # under a millisecond
    "numbers": change_pattern(offsets_min=[0, float("nan"), 30]),
    "numbers ": change_pattern(offsets_min=[0, "10", 30]),
    "numbers  ": change_pattern(offsets_min=[0, 10, HUGE]),
    "numbers   ": change_pattern(offsets_min=[0, 10, 1e300]),
    "numbers    ": change_pattern(offsets_min=[0, 10, 1440.001]),
    "3 stations but 2 offsets": change_pattern(offsets_min=[0, 10]),
    "at least 2": change_pattern(stations=["A"], offsets_min=[0]),
    "repeats a station": change_pattern(stations=["A", "B", "A"]),
    "station": change_pattern(stations=["A", "B>C", "D"]),
    "station ": change_pattern(stations=["A", 12, "D"]),
    "day type": change_pattern(day_types=["sunday"]),
    "day type ": change_pattern(day_types=[]),
    "day type  ": lambda d: d["operating"].update(sunday={}),
    "hour": lambda d: d["operating"]["weekday"].update({"A>B": [2]}),
    "hour ": lambda d: d["operating"]["weekday"].update({"A>B": [27]}),
    "hour  ": lambda d: d["operating"]["weekday"].update({"A>B": [5.5]}),
    "not in any saturday pattern": lambda d: d["operating"]["saturday"].update({"C>E": [8]}),
}


@pytest.mark.parametrize("message", BAD_FILES)
def test_unusable_network_files_are_rejected(message):
    data = json.loads(TOY_FILE.read_text())
    BAD_FILES[message](data)
    with pytest.raises(ValueError, match=message.strip()) as error:
        load_data(data)
    assert "network.json" in str(error.value)


def test_times_up_to_a_whole_day_are_allowed():
    data = json.loads(TOY_FILE.read_text())
    change_pattern(offsets_min=[0, 10, 1440])(data)
    data["transfer_minutes"] = 1440
    assert load_data(data).path("A", "C", "weekday").total_min == 1440


@pytest.mark.parametrize("content", [b"", b"{", b"[]", b"\xff\xfe\xfa", b'{"version": 1}',
                                     b'{"version": 1, "patterns": 3}'])
def test_files_that_are_not_networks_are_rejected(tmp_path, content):
    path = tmp_path / "network.json"
    path.write_bytes(content)
    with pytest.raises(ValueError, match="network.json"):
        load_network(path)


# --- Paths -------------------------------------------------------------------


def test_a_transfer_adds_five_minutes():
    assert TOY.path("A", "C", "weekday") == Path((("A>B", 0.0), ("B>C", 10.0)), 30.0)
    # 10 minutes to B, 5 to transfer, then 12 to D.
    assert TOY.path("A", "D", "weekday") == Path((("A>B", 0.0), ("B>D", 15.0)), 27.0)
    # Boarding part way along a pattern still starts at 0.
    assert TOY.path("B", "C", "weekday") == Path((("B>C", 0.0),), 20.0)


def test_transfer_time_comes_from_the_network_file():
    patterns = [("ab", "AB", [0, 10]), ("bd", "BD", [0, 12]), ("ad", "AXD", [0, 10, 28])]
    assert station_order(make(*patterns, transfer_minutes=5), "A", "D") == "ABD"
    assert station_order(make(*patterns, transfer_minutes=7.5), "A", "D") == "AXD"


def test_paths_can_need_many_transfers():
    stations = "ABCDEFGHIJ"
    chain = make(*[(a + b, a + b, [0, 2]) for a, b in zip(stations, stations[1:])])
    path = chain.path("A", "J", "weekday")
    assert len(path.sections) == 9 and path.sections[-1] == ("I>J", 56.0)
    assert path.total_min == 9 * 2 + 8 * 5


def test_equal_times_prefer_fewer_transfers():
    # Both take 25 minutes. The transfer route's stations come first in the alphabet.
    net = make(("ab", "AB", [0, 10]), ("bd", "BD", [0, 10]), ("azd", "AZD", [0, 5, 25]))
    assert station_order(net, "A", "D") == "AZD"


def test_then_the_earliest_station_codes_whatever_the_pattern_ids():
    net = make(("1", "ACD", [0, 5, 10]), ("2", "ABD", [0, 5, 10]))
    assert station_order(net, "A", "D") == "ABD"
    # Codes are compared one at a time, not as joined text: "A" comes before "A1".
    net = make(("1", ["S", "A1", "T"], [0, 5, 10]), ("2", ["S", "A", "T"], [0, 5, 10]))
    assert net.path("S", "T", "weekday").sections[0][0] == "S>A"


@pytest.mark.parametrize("reverse", [False, True])
def test_pattern_ids_break_the_last_tie(reverse):
    # Same stations and same total, so only the pattern ID can choose a start time.
    # Changing from p2 to p1 at B would take 33 minutes.
    patterns = [("p1", "ABC", [0, 12, 30]), ("p2", "ABC", [0, 10, 30])]
    net = make(*(patterns[::-1] if reverse else patterns))
    assert net.path("A", "C", "weekday").sections == (("A>B", 0.0), ("B>C", 12.0))


@pytest.mark.parametrize("reverse", [False, True])
def test_where_to_transfer_is_also_fixed_by_pattern_ids(reverse):
    # A-B-C-D with one transfer, at B or C. Both take 35 minutes on p1 then p2.
    patterns = [("p1", "ABC", [0, 10, 20]), ("p2", "BCD", [0, 10, 20])]
    net = make(*(patterns[::-1] if reverse else patterns))
    assert net.path("A", "D", "weekday").sections == (
        ("A>B", 0.0), ("B>C", 10.0), ("C>D", 25.0))


def test_floating_point_noise_does_not_break_ties():
    # C-D takes 0.1 minutes both ways, but subtracting the floats makes the first look faster.
    assert 0.7 - 0.6 < 0.1
    net = make(("1", "XCD", [0, 0.6, 0.7]), ("2", "CBD", [0, 0.05, 0.1]))
    assert station_order(net, "C", "D") == "CBD"


def test_rounded_seconds_do_not_break_ties():
    # 20 seconds is stored as 0.333333. Three of them still tie with a whole minute.
    net = make(("1", "AB", [0, 0.333333]), ("2", "BC", [0, 0.333333]),
               ("3", "CD", [0, 0.333333]), ("4", "AZD", [0, 0.5, 1]), transfer_minutes=0)
    assert station_order(net, "A", "D") == "AZD"


def test_weekday_only_patterns_do_not_run_at_weekends():
    assert TOY.path("A", "E", "weekday").total_min == 30 + 5 + 7.5
    for kind in ("saturday", "sunday_holiday"):
        with pytest.raises(NoPath, match=f"C to E.*{kind}"):
            TOY.path("C", "E", kind)
        assert TOY.direct("C", "E", kind) is None


def test_missing_paths():
    for origin, destination in [("D", "A"), ("A", "Q"), ("Q", "A")]:
        with pytest.raises(NoPath, match=f"{origin} to {destination}.*weekday"):
            TOY.path(origin, destination, "weekday")
    with pytest.raises(ValueError, match="same"):
        TOY.path("A", "A", "weekday")
    assert not issubclass(NoPath, ValueError)


def test_no_path_errors_can_leave_a_worker_process():
    with pytest.raises(NoPath) as error:
        TOY.path("D", "A", "weekday")
    assert str(pickle.loads(pickle.dumps(error.value))) == str(error.value)


def test_each_path_is_worked_out_once():
    net = load_network(TOY_FILE)
    assert net.path("A", "D", "weekday") is net.path("A", "D", "weekday")


# --- Direct legs -------------------------------------------------------------


def test_patterns_that_disagree_give_no_direct_leg():
    assert SPLIT.direct("A", "D", "weekday") is None
    assert SPLIT.direct("A", "B", "weekday") == (("A>B", 0.0),)


def test_direct_uses_minutes_from_boarding_and_median_offsets():
    assert TOY.direct("A", "C", "weekday") == (("A>B", 0.0), ("B>C", 10.0))
    assert TOY.direct("A", "D", "weekday") is None   # needs a transfer
    assert TOY.direct("C", "A", "weekday") == (("C>B", 0.0), ("B>A", 20.0))
    assert TOY.direct("A", "A", "weekday") is None
    assert TOY.direct("A", "Q", "weekday") is None
    net = make(("1", "XABC", [0, 5, 10, 30]), ("2", "ABC", [0, 8, 30]),
               ("3", "ABCY", [0, 20, 30, 40]), ("4", "ABC", [0, 99, 100], ["saturday"]))
    assert net.direct("A", "C", "weekday") == (("A>B", 0.0), ("B>C", 8.0))
    # An even number of patterns uses the middle two: 5, 8, 20 and 99 give 14.
    assert net.direct("A", "C", "saturday") == (("A>B", 0.0), ("B>C", 14.0))


# --- Assignment --------------------------------------------------------------


def test_entry_hour_moves_riders_forward():
    got = by_section_hour(assign(one_trip("A", "C", hour=8, riders=60), TOY, cfg("entry")))
    assert got == pytest.approx({("A>B", 8): 60, ("B>C", 8): 50, ("B>C", 9): 10})


def test_exit_hour_moves_riders_back():
    got = by_section_hour(assign(one_trip("A", "C", hour=8, riders=60), TOY, cfg("exit")))
    assert got == pytest.approx({("A>B", 7): 30, ("A>B", 8): 30, ("B>C", 7): 20, ("B>C", 8): 40})


def test_every_section_on_the_path_gets_every_rider():
    r = assign(many_trips(), TOY, cfg("exit"))
    assert r.unassigned == 0
    assert r.sections.riders.sum() == pytest.approx(expected_rider_sections())


def test_transfer_time_moves_riders_too():
    got = by_section_hour(assign(one_trip("A", "D"), TOY, cfg("entry")))
    assert got == pytest.approx({("A>B", 8): 60, ("B>D", 8): 45, ("B>D", 9): 15})
    got = by_section_hour(assign(one_trip("A", "D"), TOY, cfg("exit")))
    assert got == pytest.approx({("A>B", 7): 27, ("A>B", 8): 33, ("B>D", 7): 12, ("B>D", 8): 48})


def test_exact_hours_do_not_spill_into_another_hour():
    net = make(("1", "ABCD", [0, 60, 120, 180]))
    entry = assign(one_trip("A", "D", hour=5), net, cfg("entry"))
    assert by_section_hour(entry) == {("A>B", 5): 60, ("B>C", 6): 60, ("C>D", 7): 60}
    exits = assign(one_trip("A", "D", hour=8), net, cfg("exit"))
    assert by_section_hour(exits) == {("A>B", 5): 60, ("B>C", 6): 60, ("C>D", 7): 60}


def test_riders_moved_past_the_edge_hours_are_kept_and_counted():
    r = assign(one_trip("A", "C", hour=26), TOY, cfg("entry"))
    assert by_section_hour(r) == {("A>B", 26): 60, ("B>C", 26): 60}
    assert (r.clamped, r.unassigned) == (10, 0)
    # 30 riders on A>B and 20 on B>C move, so the same rider can count twice.
    r = assign(one_trip("A", "C", hour=3), TOY, cfg("exit"))
    assert by_section_hour(r) == {("A>B", 3): 60, ("B>C", 3): 60}
    assert (r.clamped, r.unassigned) == (50, 0)
    # A start exactly at the edge moves nobody.
    assert assign(one_trip("A", "B", hour=26), TOY, cfg("entry")).clamped == 0
    # A whole hour or more past the edge.
    far = make(("1", "ABC", [0, 150, 160]))
    r = assign(one_trip("A", "C", hour=25), far, cfg("entry"))
    assert by_section_hour(r) == {("A>B", 25): 60, ("B>C", 26): 60} and r.clamped == 60


def test_same_station_trips_are_counted_but_use_no_section():
    trips = make_trips((WEEKDAY, "A", "A", 8, 4), (WEEKDAY, "A", "B", 8, 6),
                       (SATURDAY, "E", "E", 8, 1))   # E has no Saturday service
    r = assign(trips, TOY, cfg("exit"))
    assert (r.same_station, r.unassigned, r.clamped) == (5, 0, 0)
    assert r.sections["riders"].sum() == 6


def test_a_zero_length_result_keeps_its_columns_and_types():
    full = assign(one_trip("A", "C"), TOY, cfg("exit")).sections
    assert full.dtypes.astype(str).to_dict() == RESULT_DTYPES
    untyped = pd.DataFrame(columns=["service_date", "origin", "destination",
                                    "service_hour", "riders"])
    for trips in (untyped, one_trip("A", "C").iloc[:0], one_trip("A", "Q", riders=0),
                  one_trip("A", "A")):
        r = assign(trips, TOY, cfg("exit"))
        assert r.sections.empty
        assert r.sections.dtypes.astype(str).to_dict() == RESULT_DTYPES
        assert list(r.sections.columns) == list(RESULT_DTYPES)
        assert r.unassigned == 0 and r.clamped == 0


def test_rows_are_sorted_unique_and_never_zero():
    trips = make_trips((SUNDAY, "A", "C", 9, 2), (WEEKDAY, "C", "A", 9, 5),
                       (WEEKDAY, "A", "C", 9, 1), (WEEKDAY, "A", "C", 8, 0),
                       (WEEKDAY, "A", "C", 9, 3))
    rows = assign(trips, TOY, cfg("exit")).sections
    keys = ["service_date", "section", "service_hour"]
    pd.testing.assert_frame_equal(rows, rows.sort_values(keys).reset_index(drop=True))
    assert not rows.duplicated(keys).any() and (rows["riders"] > 0).all()
    assert rows["riders"].sum() == pytest.approx(2 * 11)


def test_station_columns_can_be_categories_or_text():
    net = make(("1", ["EM", "MT", "12"], [0, 10, 30]))
    text = make_trips((WEEKDAY, "EM", "12", 8, 60), (WEEKDAY, "MT", "12", 9, 5))
    categories = text.astype({"origin": STATION_DTYPE, "destination": STATION_DTYPE})
    categories.index = [7, 7]   # row labels do not matter
    first, second = (assign(t, net, cfg("exit")).sections for t in (text, categories))
    pd.testing.assert_frame_equal(first, second, check_exact=True)


def test_each_service_date_uses_its_own_day_type(monkeypatch):
    calls = []

    def counted(day, settings):
        calls.append(day)
        return day_type(day, settings)

    monkeypatch.setattr(network_module, "day_type", counted)
    net = make(("wk", "ABD", [0, 5, 10], ["weekday"]), ("sa", "ACD", [0, 5, 10], ["saturday"]),
               ("su", "AED", [0, 5, 10], ["sunday_holiday"]))
    days = [CHRISTMAS, SUNDAY, SATURDAY, WEEKDAY] * 3
    r = assign(make_trips(*[(day, "A", "D", 8, 1) for day in days]), net, cfg("entry"))
    starts = r.sections[r.sections["section"].str.startswith("A>")]
    assert {(stamp.date(), name) for stamp, name in
            zip(starts["service_date"], starts["section"])} == {
        (WEEKDAY, "A>B"), (SATURDAY, "A>C"), (SUNDAY, "A>E"), (CHRISTMAS, "A>E")}
    assert sorted(calls) == [WEEKDAY, SATURDAY, SUNDAY, CHRISTMAS]
    assert all(type(day) is date for day in calls)


@pytest.mark.parametrize("trips, pair", [
    (one_trip("D", "A"), "D to A.*weekday"),
    (one_trip("A", "Q"), "A to Q.*weekday"),
    (one_trip("Q", "Q"), "Q to Q.*weekday"),
    (one_trip("A", None), "A to .*weekday"),
    (one_trip("A", "E", day=SATURDAY), "A to E.*saturday"),
    (one_trip("A", "E", day=CHRISTMAS), "A to E.*sunday_holiday"),
])
def test_riders_without_a_path_stop_the_assignment(trips, pair):
    mixed = pd.concat([one_trip("A", "C"), trips], ignore_index=True)
    with pytest.raises(NoPath, match=pair):
        assign(mixed, TOY, cfg("exit"))
    mixed.loc[1, "riders"] = 0   # nobody travelled, so no path is needed
    assert assign(mixed, TOY, cfg("exit")).sections["riders"].sum() == 120


@pytest.mark.parametrize("column, value", [
    ("riders", -1.0), ("riders", math.nan), ("riders", math.inf),
    ("service_hour", 2), ("service_hour", 27), ("service_hour", 8.5),
    ("service_hour", math.nan), ("service_hour", math.inf), ("service_date", pd.NaT),
    ("service_date", pd.Timestamp("2026-12-01 08:00")),
])
def test_bad_values_are_rejected(column, value):
    trips = pd.concat([one_trip("A", "C"), one_trip("A", "C")], ignore_index=True)
    trips[column] = pd.Series([trips[column][0], value])
    with pytest.raises(ValueError, match=column):
        assign(trips, TOY, cfg("exit"))


def test_bad_settings_are_rejected():
    for trips in (one_trip("A", "C"), one_trip("A", "C").iloc[:0]):
        with pytest.raises(ValueError, match="transfer_minutes"):
            assign(trips, TOY, cfg("exit", transfer_minutes=6))
        with pytest.raises(ValueError, match="hour_meaning"):
            assign(trips, TOY, cfg("arrival"))


def test_row_order_does_not_change_anything():
    rng = random.Random(3)
    pairs = [*TOY_LENGTHS, ("A", "A")]
    # Repeated keys with fractional riders: the order of adding would change the last digits.
    rows = [(WEEKDAY, *rng.choice(pairs), rng.choice([3, 8, 26]),
             rng.random() * 10 ** rng.randint(-3, 5)) for _ in range(400)]
    trips = make_trips(*rows)
    for meaning in ("entry", "exit"):
        want = assign(trips, TOY, cfg(meaning))
        for seed in range(5):
            got = assign(trips.sample(frac=1, random_state=seed), TOY, cfg(meaning))
            pd.testing.assert_frame_equal(got.sections, want.sections, check_exact=True)
            assert ((got.same_station, got.clamped, got.unassigned)
                    == (want.same_station, want.clamped, want.unassigned))


# 90 riders take A>B then B>C, which makes 180 rider-sections: 120 on the first date and
# 60 on the second.
NEXT_DAY = date(2026, 12, 2)
TWO_DATES = make_trips((WEEKDAY, "A", "C", 8, 60), (NEXT_DAY, "A", "C", 8, 30))


def damaged(monkeypatch, step, damage, trips=TWO_DATES, meaning="exit"):
    """`unassigned` when `damage` changes what one step of `assign` returns."""
    original = getattr(network_module, step)
    with monkeypatch.context() as patch:
        patch.setattr(network_module, step, lambda *args: damage(original(*args)))
        return assign(trips, TOY, cfg(meaning)).unassigned


def change_product(change):
    """Rows are dates and columns are (section, hour)."""
    def damage(product):
        product = product.copy()
        change(product)
        return product
    return damage


def move_to_first_date(product):
    product[0] += product[1]
    product[1] = 0


def move_within_the_second_date(product):
    """Moves one cell's riders to another hour of the same section."""
    first = np.flatnonzero(product[1])[0]
    product[1, first + 1] += product[1, first]
    product[1, first] = 0


PRODUCT_DAMAGE = {
    "second date lost": (lambda p: p[1].fill(0), 30),
    "everything lost": (lambda p: p.fill(0), 90),
    "half of every cell lost": (lambda p: p.__imul__(0.5), 45),
    "everything doubled": (lambda p: p.__imul__(2), -90),
    "lost on one date, extra on the other": (move_to_first_date, 30),
    "moved to another hour": (move_within_the_second_date, None),
    "more extra on one date than lost on the other": (
        lambda p: (p[0].__imul__(10), p[1].fill(0)), 30),
}


@pytest.mark.parametrize("meaning", ["entry", "exit"])
@pytest.mark.parametrize("name", PRODUCT_DAMAGE)
def test_riders_lost_after_the_multiplication_are_unassigned(monkeypatch, name, meaning):
    change, want = PRODUCT_DAMAGE[name]
    got = damaged(monkeypatch, "_multiply", change_product(change), meaning=meaning)
    assert got > 0 if want is None else got == pytest.approx(want)


def on_second_date(table):
    return table["service_date"] == pd.Timestamp(NEXT_DAY)


def join(*tables):
    return pd.concat(tables, ignore_index=True)


TABLE_DAMAGE = {
    "second date lost": (lambda t: t[~on_second_date(t)], 30),
    "everything lost": (lambda t: t.iloc[:0], 90),
    "half of every row lost": (lambda t: t.assign(riders=t["riders"] / 2), 45),
    "everything twice": (lambda t: join(t, t), -90),
    "one date moved onto the other": (
        lambda t: t.assign(service_date=pd.Timestamp(WEEKDAY)), 30),
    "missing riders": (lambda t: t.assign(riders=math.nan), 90),
    "infinite riders": (lambda t: t.assign(riders=math.inf), 90),
    "an unknown date": (
        lambda t: t.assign(service_date=t["service_date"] + pd.Timedelta(days=9)), 90),
    "a missing date": (lambda t: t.assign(service_date=pd.NaT), 90),
    "an unknown section": (lambda t: t.assign(section="Q>R"), 90),
    "an unknown hour": (lambda t: t.assign(service_hour=27), 90),
    "split into two rows": (lambda t: join(*[t.assign(riders=t["riders"] / 2)] * 2), 45),
    # These keep the total and every date's total the same.
    "one row dropped and another of the same size repeated": (
        lambda t: join(t.drop(index=same_size(t)[0]), t.loc[[same_size(t)[1]]]), None),
    "riders moved between rows": (
        lambda t: t.assign(riders=t["riders"] + ([1, -1] + [0] * (len(t) - 2))), None),
    "one extra row on an unknown date": (
        lambda t: join(t, t.iloc[:1].assign(service_date=pd.Timestamp(2030, 1, 1))), -30),
    # Extra rows that would add up to nothing, or that can't be added up.
    "extra rows that cancel out": (
        lambda t: join(t, *[t.iloc[:1].assign(section="Q>R", riders=r) for r in (5, -5)]),
        -5),
    "an extra row of missing riders": (
        lambda t: join(t, t.iloc[:1].assign(service_hour=20, riders=math.nan)), -0.5),
    "an extra row of infinite riders": (
        lambda t: join(t, t.iloc[:1].assign(service_hour=20, riders=math.inf)), -0.5),
}


def same_size(table):
    """Two rows on the same date with the same riders."""
    same = table[table.duplicated(["service_date", "riders"], keep=False)]
    return same.index[:2]


@pytest.mark.parametrize("name", TABLE_DAMAGE)
def test_riders_lost_from_the_final_table_are_unassigned(monkeypatch, name):
    change, want = TABLE_DAMAGE[name]
    got = damaged(monkeypatch, "_make_table", change)
    assert got > 0 if want is None else got == pytest.approx(want)


@pytest.mark.parametrize("scale", [1, 0.37])
def test_every_table_row_is_checked(monkeypatch, scale):
    trips = many_trips()
    trips["riders"] = trips["riders"] * scale + (scale != 1) / 7
    rows = len(assign(trips, TOY, cfg("exit")).sections)
    for i in range(rows):
        assert damaged(monkeypatch, "_make_table", lambda t: t.drop(index=i), trips) > 1e-3
        assert damaged(monkeypatch, "_make_table", lambda t: join(t, t.loc[[i]]), trips) < -1e-3


def test_rounding_does_not_decide_the_sign(monkeypatch):
    # Adding many fractions per key in different ways leaves tiny gaps in other cells.
    rng = random.Random(5)
    trips = make_trips(*[(day, *pair, hour, rng.random() * 50) for pair in TOY_LENGTHS
                         for day in (WEEKDAY, NEXT_DAY) for hour in range(3, 27)
                         for _ in range(20)])
    assert assign(trips, TOY, cfg("exit")).unassigned == pytest.approx(0, abs=1e-9)
    for rows in ([0], [5, 40]):
        got = damaged(monkeypatch, "_make_table", lambda t: join(t, t.iloc[rows]), trips)
        assert got < -1
    # A real loss makes the result positive, even with far more extra riders.
    got = damaged(monkeypatch, "_make_table", lambda t: join(*[t.drop(index=0)] * 2), trips)
    assert got > 0


def test_extra_riders_on_a_date_without_trips_are_noticed(monkeypatch):
    trips = join(TWO_DATES, make_trips((SATURDAY, "A", "A", 8, 5), (SUNDAY, "A", "B", 8, 0)))
    assert assign(trips, TOY, cfg("exit")).unassigned == 0
    for day in (SATURDAY, SUNDAY):
        extra = pd.DataFrame({"service_date": [pd.Timestamp(day)], "section": ["A>B"],
                              "service_hour": [8], "riders": [4.0]})
        assert damaged(monkeypatch, "_make_table", lambda t: join(t, extra), trips) == -4


@pytest.mark.parametrize("meaning", ["entry", "exit"])
def test_riders_lost_before_the_multiplication_are_unassigned(monkeypatch, meaning):
    """Damage the summed trips, one row per date, before they reach the matrix."""
    multiply = network_module._multiply
    # Two pairs with the same number of riders and sections on the first date.
    trips = join(TWO_DATES, make_trips((WEEKDAY, "C", "A", 8, 60)))

    def unassigned(change):
        def damage(by_day, weights):
            by_day = by_day.copy()
            change(by_day.data)
            return multiply(by_day, weights)
        with monkeypatch.context() as patch:
            patch.setattr(network_module, "_multiply", damage)
            return assign(trips, TOY, cfg(meaning)).unassigned

    # The values are A to C (60), C to A (60), then A to C on the second date (30).
    assert unassigned(lambda data: None) == 0
    assert unassigned(lambda data: data.__setitem__(2, 0)) == 30
    assert unassigned(lambda data: data.__imul__(2)) == -150
    assert unassigned(lambda data: data.__setitem__(slice(None), [90, 60, 0])) == 30
    # One pair lost and the other doubled, so the date's total is unchanged.
    assert unassigned(lambda data: data.__setitem__(slice(None), [0, 120, 30])) == 60


def test_the_check_uses_the_trip_rows(monkeypatch):
    check, calls = network_module._count_unassigned, []
    monkeypatch.setattr(network_module, "_count_unassigned",
                        lambda *args: calls.append(args) or check(*args))
    trips = join(TWO_DATES, make_trips((WEEKDAY, "C", "A", 8, 60)))
    assert assign(trips, TOY, cfg("exit")).unassigned == 0
    *others, row_riders, missing = calls[0]
    assert (row_riders.tolist(), missing) == ([60, 60, 30], 0)
    # Pretend the rows had more or fewer riders than the table shows.
    assert check(*others, row_riders + [0, 0, 5], missing) == pytest.approx(5)
    assert check(*others, row_riders - [0, 0, 5], missing) == pytest.approx(-5)
    assert check(*others, row_riders + [-5, 0, 5], missing) == pytest.approx(5)
    assert check(*others, row_riders + [-5, 5, 0], missing) == pytest.approx(5)
    # Pretend some riders are in neither the trip rows nor the same-station total.
    assert check(*others, row_riders, 4.0) == 4
    assert check(*others, row_riders, -4.0) == -4
    assert check(*others, row_riders - [0, 0, 5], 4.0) == 4


def test_conservation_check_notices_riders_lost_from_the_matrix():
    def unassigned(change):
        net = load_network(TOY_FILE)
        assert assign(TWO_DATES, net, cfg("entry")).unassigned == 0
        # The matrix is cached, so later calls use the damaged one.
        weights = net._matrix("weekday", "entry").weights
        row = (0 * 5 + 2) * 24 + 5   # A to C in hour 8
        change(weights.data[weights.indptr[row]:weights.indptr[row + 1]])
        return assign(TWO_DATES, net, cfg("entry")).unassigned

    # The entries are 60 minutes of A>B, then 50 and 10 of B>C.
    assert unassigned(lambda row: row.fill(0)) == 90   # each rider is only counted once
    assert unassigned(lambda row: row.__setitem__(0, 0)) == 45
    assert unassigned(lambda row: row.__imul__(2)) == -90
    # A>B gets an extra hour and B>C loses its hour, so the path's total is unchanged.
    assert unassigned(lambda row: row.__setitem__(slice(None), [2 * row[0], 0, 0])) == 45


def test_matrix_is_cached_for_each_day_type_and_hour_meaning():
    net = load_network(TOY_FILE)
    assert net._matrix("weekday", "exit") is net._matrix("weekday", "exit")
    assert net._matrix("weekday", "exit") is not net._matrix("weekday", "entry")


# --- A slow, separate calculation to compare with ----------------------------


def slow_path(data, origin, destination, kind):
    """Try every route that doesn't repeat a station, using exact fractions."""
    patterns = [(p["id"], p["stations"], [Fraction(str(m)) for m in p["offsets_min"]])
                for p in data["patterns"] if kind in p["day_types"]]
    transfer = Fraction(str(data["transfer_minutes"]))
    routes = []

    def travel(now, transfers, stations, ids, starts):
        if stations[-1] == destination:
            routes.append((now, transfers, stations, ids, starts))
            return
        for name, stops, offsets in patterns:
            if stations[-1] not in stops[:-1]:
                continue
            i = stops.index(stations[-1])
            if stops[i + 1] in stations:
                continue
            changed = bool(ids) and ids[-1] != name
            start = now + (transfer if changed else 0)
            travel(start + offsets[i + 1] - offsets[i], transfers + changed,
                   (*stations, stops[i + 1]), (*ids, name),
                   (*starts, (f"{stops[i]}>{stops[i + 1]}", start)))

    travel(Fraction(0), 0, (origin,), (), ())
    return min(routes) if routes else None


def slow_assign(trips, data, settings):
    """Row by row, straight from the rules."""
    cells, same, clamped = defaultdict(Fraction), Fraction(0), Fraction(0)
    entry = settings["source_contract"]["hour_meaning"] == "entry"
    paths = {}
    for row in trips.itertuples():
        riders = Fraction(row.riders)
        if row.origin == row.destination:
            same += riders
            continue
        if not riders:
            continue
        key = (row.origin, row.destination, day_type(row.service_date.date(), settings))
        if key not in paths:
            paths[key] = slow_path(data, *key)
        total, _, _, _, starts = paths[key]
        for section, start in starts:
            x = start if entry else total - start
            whole, part = divmod(x / 60, 1)
            step = 1 if entry else -1
            for hour, share in ((row.service_hour + step * whole, 1 - part),
                                (row.service_hour + step * (whole + 1), part)):
                if share:
                    edge = min(max(hour, 3), 26)
                    clamped += riders * share if edge != hour else 0
                    cells[row.service_date, section, int(edge)] += riders * share
    return cells, same, clamped


def random_network_data(rng):
    """Six stations. Round times make ties and exact hours common."""
    patterns = []
    for i in range(6):
        stations = rng.sample("ABCDEF", rng.randint(2, 4))
        hops = [rng.choice([1, 25, 50, 100, 300, 550, 600, 750]) for _ in stations[1:]]
        offsets = [sum(hops[:n]) / 10 for n in range(len(stations))]
        days = rng.sample(DAY_TYPES, rng.randint(2, 3))
        patterns.append((f"p{rng.randint(0, 9)}{i}", stations, offsets, days))
    return network_data(*patterns, transfer_minutes=rng.choice([0, 2.5, 5]))


def test_matches_a_slow_separate_calculation():
    seen = defaultdict(int)
    for seed in range(25):
        rng = random.Random(seed)
        data = random_network_data(rng)
        net = load_data(data)
        stations = sorted({s for p in data["patterns"] for s in p["stations"]})
        rows = []
        for day in (WEEKDAY, SATURDAY, SUNDAY, CHRISTMAS):
            kind = day_type(day, CFG)
            for o in stations:
                for d in stations:
                    if o != d:
                        want = slow_path(data, o, d, kind)
                        if want is None:
                            with pytest.raises(NoPath):
                                net.path(o, d, kind)
                            continue
                        total, transfers, _, _, starts = want
                        got = net.path(o, d, kind)
                        assert [name for name, _ in got.sections] == [name for name, _ in starts]
                        assert [m for _, m in got.sections] == pytest.approx(
                            [float(m) for _, m in starts])
                        assert got.total_min == pytest.approx(float(total))
                        seen["transfers"] += transfers > 0
                        seen["two transfers"] += transfers > 1
                        seen["exact hours"] += any(m and m % 60 == 0 for _, m in starts)
                    for hour in rng.sample([3, 4, 25, 26], 2) + [rng.randint(3, 26)]:
                        riders = rng.choice([0, rng.randint(1, 90), rng.random() * 20])
                        seen["fractional"] += riders != int(riders)
                        rows.append((day, o, d, hour, riders))
        rows += rng.sample(rows, 10)   # repeated keys add up
        rng.shuffle(rows)
        trips = make_trips(*rows)
        for meaning in ("entry", "exit"):
            settings = cfg(meaning, transfer_minutes=data["transfer_minutes"])
            got = assign(trips, net, settings)
            cells, same, clamped = slow_assign(trips, data, settings)
            table = got.sections.set_index(["service_date", "section", "service_hour"])["riders"]
            assert table.to_dict() == pytest.approx({k: float(v) for k, v in cells.items()})
            assert got.same_station == pytest.approx(float(same))
            assert got.clamped == pytest.approx(float(clamped))
            assert got.unassigned == pytest.approx(0, abs=1e-9)
            seen[f"{meaning} clamped"] += clamped > 0
            whole = trips.assign(riders=np.ceil(trips["riders"]))
            assert assign(whole, net, settings).unassigned == 0
    assert len(seen) == 6 and all(count >= 10 for count in seen.values()), dict(seen)


# --- Building the network from GTFS ------------------------------------------


@pytest.fixture
def feed():
    """The made-up GTFS files as {name: text}. Tests can change it."""
    return {p.name: p.read_text() for p in sorted((FIXTURES / "gtfs_small").glob("*.txt"))}


def write_zip(path, feed):
    """Fixed timestamps and no compression, so the bytes are the same everywhere."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:
        for name, text in feed.items():
            z.writestr(zipfile.ZipInfo(name, (2026, 12, 1, 0, 0, 0)), text)
    return path


def options(gtfs, out, *extra):
    return ["--gtfs", str(gtfs), "--source-url", "https://example.com/made-up.zip",
            "--published-on", "2026-11-20", "--out", str(out), *extra]


def build(tmp_path, feed, *extra):
    out = tmp_path / "network.json"
    assert builder.main(options(write_zip(tmp_path / "gtfs.zip", feed), out, *extra)) == 0
    return json.loads(out.read_text())


def build_error(tmp_path, capsys, feed):
    """Run a build that must fail, and check it leaves an existing network alone."""
    out = tmp_path / "out" / "network.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text("good")
    assert builder.main(options(write_zip(tmp_path / "gtfs.zip", feed), out)) == 1
    assert out.read_text() == "good" and os.listdir(out.parent) == ["network.json"]
    return capsys.readouterr().err


def add_trip(feed, trip, stops, route="NEW", direction="0", service="DAILY"):
    """`stops` is like "WOAK 8:00:00, OAKL 8:02:00", with the same arrival and departure."""
    feed["trips.txt"] += f"{route},{service},{trip},{direction}\n"
    for i, stop in enumerate(stops.split(", ")):
        stop_id, time = stop.split()
        feed["stop_times.txt"] += f"{trip},{time},{time},{stop_id},{i}\n"


def edit(name, old, new):
    def change(feed):
        assert old in feed[name]
        feed[name] = feed[name].replace(old, new)
    return change


def pattern_for(data, *stations):
    matches = [p for p in data["patterns"] if p["stations"] == list(stations)]
    assert len(matches) <= 1
    return matches[0] if matches else None


def test_gtfs_builds_the_expected_json_twice(tmp_path, feed):
    gtfs = write_zip(tmp_path / "gtfs.zip", feed)
    want = (FIXTURES / "gtfs_small_network.json").read_text().replace(
        "FEED_SHA256", sha256(gtfs.read_bytes()).hexdigest())
    for seed in ("1", "2"):
        out = tmp_path / seed / "network.json"
        # -S hides installed packages, so this also checks that it needs only Python itself.
        run = subprocess.run([sys.executable, "-S", str(BUILDER), *options(gtfs, out)],
                             env={**os.environ, "PYTHONHASHSEED": seed},
                             capture_output=True, text=True)
        assert run.returncode == 0, run.stderr
        assert out.read_bytes() == want.encode()


def test_built_network_loads_and_connects_every_station(tmp_path, feed):
    build(tmp_path, feed)
    net = load_network(tmp_path / "network.json")
    for kind in DAY_TYPES:
        for origin in CODES:
            for destination in CODES:
                if origin != destination:
                    path = net.path(origin, destination, kind)
                    ends = [name.split(">") for name, _ in path.sections]
                    assert ends[0][0] == origin and ends[-1][1] == destination
                    assert all(a[1] == b[0] for a, b in zip(ends, ends[1:]))
    # Antioch to the airport: change at MacArthur, then at Coliseum for the connector.
    path = net.path("AN", "OA", "weekday")
    assert dict(path.sections)["MA>19"] == 25 + 5
    assert path.sections[-1] == ("CL>OA", 25 + 5 + 10 + 5)
    assert path.total_min == 45 + 7.5


def test_offsets_are_medians_of_departures_and_the_last_arrival(tmp_path, feed):
    for trip, times in {"a": ("1:00", "8:20"), "b": ("1:40", "5:00"),
                        "c": ("3:20", "6:40")}.items():
        add_trip(feed, trip, f"WOAK 08:00:00, OAKL 08:0{times[0]}, RICH 08:0{times[1]}")
    for trip, times in {"d": ("1:00", "5:00"), "e": ("1:01", "5:03")}.items():
        add_trip(feed, trip, f"WOAK 8:00:00, RICH 8:0{times[0]}, OAKL 8:0{times[1]}")
    feed["stop_times.txt"] = feed["stop_times.txt"].replace(
        "b,08:05:00,08:05:00,RICH", "b,08:05:00,08:59:00,RICH")
    data = build(tmp_path, feed)
    # Medians are taken at each stop, so these two come from different trips.
    assert pattern_for(data, "OW", "OA", "RM")["offsets_min"] == [0, 1.666667, 6.666667]
    # An even count gives half seconds: 60.5 s and 301.5 s.
    assert pattern_for(data, "OW", "RM", "OA")["offsets_min"] == [0, 1.008333, 5.025]


@pytest.mark.parametrize("common, kept", [(19, True), (20, False)])
def test_patterns_need_five_percent_of_their_route_direction_and_day(
        tmp_path, feed, common, kept):
    for i in range(common):
        add_trip(feed, f"c{i}", "WOAK 08:00:00, OAKL 08:05:00")
    add_trip(feed, "rare", "WOAK 04:00:00, OAKL 04:05:00, RICH 04:10:00")
    # These trips do not count towards that total.
    for i in range(30):
        add_trip(feed, f"d{i}", "WOAK 08:00:00, RICH 08:05:00", direction="1")
        add_trip(feed, f"r{i}", "WOAK 08:00:00, RICH 08:05:00", route="OTHER")
        add_trip(feed, f"e{i}", "WOAK 08:00:00, RICH 08:05:00", service="EVENT")
    data = build(tmp_path, feed)
    assert (pattern_for(data, "OW", "OA", "RM") is not None) == kept
    for kind in DAY_TYPES:
        # Hours come from every trip, but only for sections of a kept pattern.
        assert data["operating"][kind]["OW>OA"] == [4, 8]
        assert data["operating"][kind].get("OA>RM") == ([4] if kept else None)


def test_matching_patterns_are_merged_and_ids_are_stable(tmp_path, feed):
    before = build(tmp_path, feed)
    add_trip(feed, "same", "SFIA 20:00:00, MLBR 20:03:30", service="WKD", route="COPY")
    add_trip(feed, "new", "WOAK 08:00:00, OAKL 08:05:00", service="WKD")
    # File order does not matter either.
    for name in ("trips.txt", "stop_times.txt", "stops.txt", "calendar.txt"):
        header, *rows = feed[name].splitlines()
        feed[name] = "\r\n".join(["\ufeff" + header, *rows[::-1]]) + "\r\n"
    after = build(tmp_path, feed)
    new = pattern_for(after, "OW", "OA")
    assert new["day_types"] == ["weekday"]
    assert [p for p in after["patterns"] if p != new] == before["patterns"]
    assert pattern_for(after, "SO", "MB")["day_types"] == DAY_TYPES
    assert after["operating"]["weekday"]["SO>MB"] == [12, 20]
    assert after["operating"]["saturday"]["SO>MB"] == [12]


def test_hours_after_midnight(tmp_path, feed):
    add_trip(feed, "late", "WOAK 23:50:00, OAKL 24:10:00, RICH 24:20:00")
    add_trip(feed, "early", "WOAK 01:50:00, OAKL 02:10:00, RICH 02:20:00")
    # The last hour is 26. A train can reach its last stop after it, because that's not
    # a departure.
    add_trip(feed, "last", "WOAK 26:40:00, OAKL 26:59:59, RICH 27:10:00")
    data = build(tmp_path, feed)
    assert data["operating"]["weekday"]["OW>OA"] == [23, 25, 26]
    assert data["operating"]["weekday"]["OA>RM"] == [24, 26]


@pytest.mark.parametrize("times", [
    "WOAK 26:50:00, OAKL 27:00:00, RICH 27:10:00",
    "WOAK 02:50:00, OAKL 03:00:00, RICH 03:10:00",   # really 26:50, then 27:00
])
def test_departures_after_hour_26_stop_the_build(tmp_path, capsys, feed, times):
    add_trip(feed, "late", times)
    assert "after hour 26" in build_error(tmp_path, capsys, feed)


def use_dates(feed, first, last, *exceptions):
    feed["feed_info.txt"] = f"feed_start_date,feed_end_date\n{first},{last}\n"
    feed["calendar_dates.txt"] = "\n".join(
        ["service_id,date,exception_type", *exceptions]) + "\n"


def test_the_most_common_services_choose_the_date(tmp_path, feed):
    # The first Monday and Saturday have an extra event trip at 4 AM, and Christmas runs
    # weekend service. Neither is the most common.
    data = build(tmp_path, feed)
    assert data["operating"]["weekday"]["CL>OA"] == [11]
    assert "EVENT" in feed["calendar_dates.txt"]
    # Now the event runs on three of the five weekdays.
    use_dates(feed, 20261207, 20261213, *[f"EVENT,202612{d:02d},1" for d in (8, 9, 10)])
    data = build(tmp_path, feed)
    assert data["operating"]["weekday"]["CL>OA"] == [4, 11]
    assert data["operating"]["saturday"]["CL>OA"] == [11]
    # Dates outside the feed's valid dates do not count.
    use_dates(feed, 20261207, 20261213,
              *[f"EVENT,202612{d:02d},1" for d in (1, 2, 3, 4, 7, 14, 15, 16, 17, 18)])
    assert build(tmp_path, feed)["operating"]["weekday"]["CL>OA"] == [11]


@pytest.mark.parametrize("event_days, want", [((7, 8), [4, 11]), ((9, 10), [11])])
def test_the_earliest_date_breaks_a_tie(tmp_path, feed, event_days, want):
    # Two weekdays with the event, two without it, and one with neither event nor WKD.
    use_dates(feed, 20261207, 20261213, "WKD,20261211,2",
              *[f"EVENT,202612{d:02d},1" for d in event_days])
    assert build(tmp_path, feed)["operating"]["weekday"]["CL>OA"] == want


def test_feeds_without_calendar_txt_or_feed_info(tmp_path, feed):
    want = build(tmp_path, feed)
    del feed["feed_info.txt"]
    data = build(tmp_path, feed)
    assert (data["valid_from"], data["valid_to"]) == ("2026-12-01", "2026-12-31")

    del feed["calendar.txt"]
    rows = ["service_id,date,exception_type"]
    for d in range(7, 28):
        weekend = date(2026, 12, d).weekday() >= 5
        rows += [f"DAILY,202612{d:02d},1", f"{'WKE' if weekend else 'WKD'},202612{d:02d},1"]
    feed["calendar_dates.txt"] = "\n".join(rows) + "\n"
    data = build(tmp_path, feed)
    assert (data["valid_from"], data["valid_to"]) == ("2026-12-07", "2026-12-27")
    assert (data["patterns"], data["operating"]) == (want["patterns"], want["operating"])


def test_options_are_stored(tmp_path, feed):
    data = build(tmp_path, feed, "--published-on", "unknown", "--transfer-minutes", "7.5")
    assert data["published_on"] is None and data["transfer_minutes"] == 7.5
    assert load_network(tmp_path / "network.json").transfer_minutes == 7.5
    assert build(tmp_path, feed)["transfer_minutes"] == 5
    for bad in (["--published-on", "20261120"], ["--published-on", "soon"],
                ["--transfer-minutes", "-1"], ["--transfer-minutes", "nan"]):
        with pytest.raises(SystemExit):
            builder.main(options("unused.zip", tmp_path / "unused.json", *bad))
    assert not (tmp_path / "unused.json").exists()


def unmapped_stop(feed):
    # An unmapped stop matters even on a trip that the chosen dates do not use.
    add_trip(feed, "bus", "WOAK 08:00:00, bus_1 08:05:00", service="EVENT")


def without(*names):
    return lambda feed: [feed.pop(name) for name in names]


BAD_FEEDS = {
    "bus_1": unmapped_stop,
    "missing: EM": lambda feed: feed.update({"stop_times.txt": "\n".join(
        line for line in feed["stop_times.txt"].split("\n") if ",E1," not in line)}),
    "missing: OA": lambda feed: [edit("trips.txt", f"OAC,DAILY,{t}", f"OAC,EVENT,{t}")(feed)
                                 for t in ("H1", "H2")],
    "frequencies": edit("frequencies.txt", "headway_secs\n",
                        "headway_secs\nY1,05:00:00,06:00:00,600\n"),
    "no arrival_time": edit("stop_times.txt", "Y2,08:02:00,08:02:30", "Y2,,08:02:30"),
    "no departure_time": edit("stop_times.txt", "Y2,08:02:00,08:02:30", "Y2,08:02:00,"),
    "not a time": edit("stop_times.txt", "Y2,08:02:00", "Y2,8.02"),
    "backwards": edit("stop_times.txt", "Y2,08:02:00,08:02:30", "Y2,08:02:00,07:59:00"),
    "increas": lambda feed: add_trip(feed, "x", "WOAK 08:00:00, OAKL 08:00:00, RICH 08:01:00"),
    "repeats a station": lambda feed: add_trip(
        feed, "x", "WOAK 08:00:00, OAKL 08:01:00, WOAK 08:02:00"),
    "at least 2 stops": lambda feed: add_trip(feed, "x", "WOAK 08:00:00"),
    "unknown trip": edit("trips.txt", "YEL,WKD,Y1,0\n", ""),
    "trip Y2 is listed twice": edit("trips.txt", "Y1", "Y2"),
    "stop_sequence": edit("stop_times.txt", "PCTR,2", "PCTR,1"),
    "not a date": edit("calendar_dates.txt", "20261225", "2026-12-25"),
    "exception_type": edit("calendar_dates.txt", "20261212,1", "20261212,3"),
    "calendar": without("calendar.txt", "calendar_dates.txt"),
    "stops.txt": without("stops.txt"),
    "no column stop_id": edit("stops.txt", "stop_id,", "id,"),
    "saturday": edit("feed_info.txt", "20261227", "20261211"),
    "no trips": lambda feed: [edit("trips.txt", service, ",EVENT,")(feed)
                              for service in (",DAILY,", ",WKE,")],
    "is after": edit("feed_info.txt", "20261227", "20261201"),
}


@pytest.mark.parametrize("message", BAD_FEEDS)
def test_feeds_that_cannot_be_used_stop_the_build(tmp_path, capsys, feed, message):
    BAD_FEEDS[message](feed)
    assert message in build_error(tmp_path, capsys, feed)


def test_a_missing_or_broken_zip_stops_the_build(tmp_path, capsys):
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"not a zip")
    for gtfs in (broken, tmp_path / "missing.zip"):
        assert builder.main(options(gtfs, tmp_path / "network.json")) == 1
        assert gtfs.name in capsys.readouterr().err
    assert not (tmp_path / "network.json").exists()


def test_a_failed_write_keeps_the_old_network(tmp_path, capsys, feed, monkeypatch):
    def fail(*args):
        raise OSError("disk is full")

    monkeypatch.setattr(builder.os, "replace", fail)
    assert "disk is full" in build_error(tmp_path, capsys, feed)


def test_an_empty_frequencies_file_is_fine(tmp_path, feed):
    del feed["frequencies.txt"]
    assert build(tmp_path, feed)["version"] == 1

"""Scoring, the ship rule, report guards, periods, stages, replay and the command line
for the crowding evaluation.

All ridership here is made up. Section values from trips are reconstructed, not measured.
"""
import dataclasses
import gc
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import weakref
from collections import defaultdict
from concurrent.futures.process import BrokenProcessPool
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import yaml

from crowding import evaluate as evaluate_module
from crowding import sections as section_methods
from crowding import stations as station_methods
from crowding import table as table_module
from crowding.contract import (
    UnconfirmedSource,
    cutoff_for,
    day_type,
    load_config,
    month_days,
    require_confirmed,
)
from crowding.evaluate import (
    ACTUALS_CUTOFF,
    STAGES,
    Decision,
    bias,
    code_identity,
    label_counts,
    main,
    month_totals,
    od_errors,
    outside_share,
    paired_months,
    replay,
    require_committed,
    run_identity,
    run_stage,
    scored_days,
    section_errors,
    ship_decision,
    stage_months,
    station_errors,
    untracked_code,
    wape,
    write_report,
)
from crowding.network import load_network
from crowding.sections import NoShares, baseline_sections
from crowding.source import DATE_DTYPE, STATION_DTYPE, TRIP_COLUMNS, History, write_months
from crowding.stations import STATIONS, FitFailed, StationForecast

CFG = load_config()
# Stations A..E. Weekday: A>B 5,6,24; B>C 5,6,25; C>B 26; B>A 3; B>D 7; C>E 8.
# Saturday: A>B 6. Sunday and Sunday-service holidays: B>D 9.
TOY = load_network(Path("tests/fixtures/crowding/toy_network.json"))
SECTION_COLUMNS = ["service_date", "section", "service_hour", "riders"]

MONDAY = date(2026, 11, 2)
VETERANS_DAY = date(2026, 11, 11)     # a Wednesday: weekday service, but a holiday
SATURDAY = date(2026, 11, 7)
SUNDAY = date(2026, 11, 8)
THANKSGIVING = date(2026, 11, 26)     # a Thursday with Sunday service


# --- The ship rule -----------------------------------------------------------


def months(model, base, wins=None, n=12):
    """`n` months whose pooled WAPEs are exactly `model` and `base`, with `wins` wins.

    Every month has 100 actual riders. Months that aren't wins are exact ties, so a
    rule that counts ties as wins sees more wins than `wins`.
    """
    first = "2025-08" if n == 12 else "2026-08"
    names = [str(p) for p in pd.period_range(first, periods=n, freq="M")]
    if wins is None:
        wins = n if model < base else 0
    if model >= base:
        assert wins == 0
        model_err = [float(model)] * n
    else:
        assert 0 < wins <= n
        model_err = [base - (base - model) * n / wins] * wins + [float(base)] * (n - wins)
    frame = pd.DataFrame({"month": names, "abs_err_model": model_err,
                          "abs_err_baseline": [float(base)] * n, "actual": [100.0] * n})
    # The pooled WAPEs and the wins are exact, so boundary cases don't pass by luck.
    assert 100.0 * math.fsum(frame.abs_err_model) / math.fsum(frame.actual) == model
    assert 100.0 * math.fsum(frame.abs_err_baseline) / math.fsum(frame.actual) == base
    assert (frame.abs_err_model < frame.abs_err_baseline).sum() == wins
    return frame


def test_ship_rule_settings():
    rule = load_config()["ship_rule"]
    assert rule == {"min_improvement": 0.05, "min_wins": 8, "comparison_months": 12,
                    "test_months": 3}
    assert rule["comparison_months"] == len(stage_months("comparison", CFG))
    assert rule["test_months"] == len(stage_months("test", CFG))


def test_exactly_five_percent_and_eight_wins_ships_stations():
    d = ship_decision(months(model=19, base=20, wins=8), months(model=20, base=20, n=3))
    assert d.method == "stations"
    assert d.rules == {"improvement": True, "wins": True, "test": True}
    assert (d.comparison_wape_model, d.comparison_wape_baseline) == (19.0, 20.0)
    assert d.wins == 8
    assert (d.test_wape_model, d.test_wape_baseline) == (20.0, 20.0)


@pytest.mark.parametrize("comparison,test,failed", [
    (months(model=19.01, base=20, wins=12), months(model=19, base=20, n=3), "improvement"),
    (months(model=19, base=20, wins=7), months(model=19, base=20, n=3), "wins"),
    (months(model=19, base=20, wins=8), months(model=20.01, base=20, n=3), "test"),
])
def test_any_failed_rule_ships_the_baseline(comparison, test, failed):
    d = ship_decision(comparison, test)
    assert d.method == "baseline"
    assert d.rules == {rule: rule != failed for rule in ("improvement", "wins", "test")}


def test_ties_are_not_wins():
    d = ship_decision(months(model=19, base=20, wins=7), months(model=19, base=20, n=3))
    assert d.wins == 7          # and 5 exact ties
    all_ties = ship_decision(months(model=20, base=20), months(model=19, base=20, n=3))
    assert all_ties.wins == 0
    assert all_ties.rules["wins"] is False


def test_a_month_within_rounding_of_the_baseline_is_a_tie_and_the_allowance_is_relative():
    comparison = months(model=19, base=20, wins=8)
    test = months(model=19, base=20, n=3)
    # Month 9 is a tie at 20. Within 1e-13 of it is still a tie; 1e-10 below it is a win,
    # so the allowance there is no bigger than 1e-12 * 20.
    for change, wins in [(-20 * 1e-13, 8), (-1e-10, 9)]:
        moved = comparison.copy()
        moved.loc[8, "abs_err_model"] = 20 + change
        assert ship_decision(moved, test).wins == wins
    # At a million riders, 1e-7 below is still a tie, so the allowance is relative.
    big = comparison.copy()
    big[["abs_err_model", "abs_err_baseline", "actual"]] *= 1e5
    big.loc[8, "abs_err_model"] = 2e6 - 1e-7
    assert ship_decision(big, test).wins == 8
    big.loc[8, "abs_err_model"] = 2e6 - 1e-4
    assert ship_decision(big, test).wins == 9


def frame_with_wapes(model, base, n=12):
    """Every month has the same WAPEs, so every month is a win when model < base."""
    names = [str(p) for p in pd.period_range("2025-08" if n == 12 else "2026-08",
                                             periods=n, freq="M")]
    return pd.DataFrame({"month": names, "abs_err_model": [model] * n,
                         "abs_err_baseline": [base] * n, "actual": [100.0] * n})


@pytest.mark.parametrize("model,passes", [
    (19 * (1 + 1e-13), True),     # rounding
    (19 * (1 + 1e-9), False),
    (19 + 1e-10, False),          # an absolute allowance of 1e-9 would pass this
])
def test_improvement_allows_only_relative_rounding(model, passes):
    d = ship_decision(frame_with_wapes(model, 20.0), months(model=19, base=20, n=3))
    assert d.rules["wins"] is True
    assert d.rules["improvement"] is passes


@pytest.mark.parametrize("model,passes", [
    (20 * (1 + 1e-13), True),
    (20 + 1e-10, False),
])
def test_test_rule_allows_only_relative_rounding(model, passes):
    d = ship_decision(months(model=19, base=20, wins=8), frame_with_wapes(model, 20.0, n=3))
    assert d.rules["test"] is passes


def test_rules_pool_totals_instead_of_averaging_months():
    # Month 1 is big and the model does well there. Pooled, the model passes rules 1
    # and 3. The mean of monthly WAPEs would fail both.
    comparison = pd.DataFrame({
        "month": [str(p) for p in pd.period_range("2025-08", periods=12, freq="M")],
        "abs_err_model": [100.0] + [19.9] * 7 + [20.0] * 4,
        "abs_err_baseline": [200.0] + [20.0] * 11,
        "actual": [1000.0] + [100.0] * 11})
    test = pd.DataFrame({"month": ["2026-08", "2026-09", "2026-10"],
                         "abs_err_model": [100.0, 26.0, 26.0],
                         "abs_err_baseline": [200.0, 20.0, 20.0],
                         "actual": [1000.0, 100.0, 100.0]})
    monthly = 100 * comparison.abs_err_model / comparison.actual
    assert monthly.mean() > 19
    assert (100 * test.abs_err_model / test.actual).mean() > 20
    d = ship_decision(comparison, test)
    assert d.comparison_wape_model == pytest.approx(100 * (100 + 7 * 19.9 + 80) / 2100,
                                                    rel=1e-15)
    assert d.comparison_wape_baseline == 20.0
    assert d.wins == 8
    assert d.method == "stations"


def test_the_test_rule_is_reported_after_an_earlier_rule_failed():
    d = ship_decision(months(model=19.01, base=20, wins=12), months(model=19, base=20, n=3))
    assert d.rules == {"improvement": False, "wins": True, "test": True}
    assert (d.test_wape_model, d.test_wape_baseline) == (19.0, 20.0)
    d = ship_decision(months(model=19.5, base=20, wins=1), months(model=21, base=20, n=3))
    assert d.rules == {"improvement": False, "wins": False, "test": False}
    assert d.test_wape_model == 21.0


def test_the_rule_comes_from_the_config_unless_given():
    comparison, test = months(model=19, base=20, wins=7), months(model=19, base=20, n=3)
    assert ship_decision(comparison, test).method == "baseline"
    looser = {**CFG["ship_rule"], "min_wins": 7}
    assert ship_decision(comparison, test, looser).method == "stations"
    stricter = {**CFG["ship_rule"], "min_improvement": 0.06}
    assert ship_decision(months(19, 20, wins=8), test, stricter).rules["improvement"] is False


def test_decision_is_frozen_and_holds_plain_values():
    d = ship_decision(months(model=19, base=20, wins=8), months(model=20, base=20, n=3))
    assert isinstance(d, Decision)
    with pytest.raises(dataclasses.FrozenInstanceError):
        d.method = "baseline"
    for value in (d.comparison_wape_model, d.comparison_wape_baseline, d.test_wape_model,
                  d.test_wape_baseline):
        assert type(value) is float
    assert type(d.wins) is int
    assert all(type(v) is bool for v in d.rules.values())
    json.dumps(dataclasses.asdict(d))


def _set(frame, row, column, value):
    frame = frame.copy()
    frame.loc[row, column] = value
    return frame


GOOD_COMPARISON = months(model=19, base=20, wins=8)
GOOD_TEST = months(model=19, base=20, n=3)


@pytest.mark.parametrize("comparison,test", [
    (GOOD_COMPARISON.iloc[:11], GOOD_TEST),                                  # 11 months
    (GOOD_COMPARISON, GOOD_TEST.iloc[:2]),                                   # 2 months
    (GOOD_COMPARISON, months(model=19, base=20, n=4)),                       # 4 months
    (_set(GOOD_COMPARISON, 11, "month", "2025-08"), GOOD_TEST),              # repeated
    (pd.concat([GOOD_COMPARISON, GOOD_COMPARISON.iloc[:1]], ignore_index=True), GOOD_TEST),
    (_set(GOOD_COMPARISON, 0, "abs_err_model", -1.0), GOOD_TEST),
    (GOOD_COMPARISON, _set(GOOD_TEST, 0, "abs_err_baseline", -1.0)),
    (_set(GOOD_COMPARISON, 0, "actual", -100.0), GOOD_TEST),
    (_set(GOOD_COMPARISON, 0, "abs_err_model", np.nan), GOOD_TEST),
    (GOOD_COMPARISON, _set(GOOD_TEST, 0, "actual", np.inf)),
    (GOOD_COMPARISON.assign(actual=0.0), GOOD_TEST),
    (GOOD_COMPARISON, GOOD_TEST.assign(actual=0.0)),
    (GOOD_COMPARISON.drop(columns="actual"), GOOD_TEST),
])
def test_ship_decision_refuses_bad_frames(comparison, test):
    with pytest.raises(ValueError):
        ship_decision(comparison, test)


def totals(months_, abs_err, actual):
    return pd.DataFrame({"month": months_, "abs_err": abs_err, "actual": actual})


def test_paired_months_joins_model_and_baseline_totals():
    model = totals(["2025-09", "2025-08"], [3.0, 4.0], [10.0, 20.0])
    base = totals(["2025-08", "2025-09"], [5.0, 6.0], [20.0, 10.0])
    out = paired_months(model, base)
    assert list(out.columns) == ["month", "abs_err_model", "abs_err_baseline", "actual"]
    assert out.to_dict("list") == {"month": ["2025-08", "2025-09"],
                                   "abs_err_model": [4.0, 3.0],
                                   "abs_err_baseline": [5.0, 6.0],
                                   "actual": [20.0, 10.0]}


@pytest.mark.parametrize("base", [
    totals(["2025-08", "2025-09"], [5.0, 6.0], [20.0, 10.000000000000002]),   # one bit
    totals(["2025-08"], [5.0], [20.0]),
    totals(["2025-08", "2025-10"], [5.0, 6.0], [20.0, 10.0]),
    totals(["2025-08", "2025-08", "2025-09"], [5.0, 5.0, 6.0], [20.0, 20.0, 10.0]),
])
def test_paired_months_refuses_different_actuals_or_months(base):
    model = totals(["2025-08", "2025-09"], [4.0, 3.0], [20.0, 10.0])
    with pytest.raises(ValueError):
        paired_months(model, base)


# --- Scoring -----------------------------------------------------------------


def sections(*rows):
    frame = pd.DataFrame(rows, columns=SECTION_COLUMNS)
    return frame.astype({"service_date": DATE_DTYPE, "service_hour": "int64",
                         "riders": "float64"})


FORECAST = sections(
    (MONDAY, "A>B", 5, 10.0),
    (MONDAY, "B>C", 25, 4.0),
    (MONDAY, "B>D", 9, 7.0),      # outside: B>D runs at 7 on weekdays
    (SATURDAY, "A>B", 6, 3.0),
    (SATURDAY, "A>B", 5, 2.0),    # outside: Saturday's A>B runs only at 6
)
ACTUAL = sections(
    (MONDAY, "A>B", 5, 8.0),
    (MONDAY, "C>E", 8, 5.0),
    (SATURDAY, "A>B", 6, 6.0),
    (SATURDAY, "B>C", 5, 9.0),    # outside: a weekday-only cell
)


def test_section_errors_scores_every_operating_cell_with_missing_as_zero():
    out = section_errors(FORECAST, ACTUAL, TOY, CFG)
    assert list(out.columns) == ["service_date", "day_type", "holiday", "section",
                                 "service_hour", "forecast", "actual", "abs_err"]
    weekday = sorted((s, h) for s, hours in {
        "A>B": [5, 6, 24], "B>C": [5, 6, 25], "C>B": [26], "B>A": [3], "B>D": [7],
        "C>E": [8]}.items() for h in hours)
    expected_cells = ([(pd.Timestamp(MONDAY), s, h) for s, h in weekday]
                      + [(pd.Timestamp(SATURDAY), "A>B", 6)])
    assert list(zip(out.service_date, out.section, out.service_hour)) == expected_cells
    values = {(d.date(), s, h): (f, a, e) for d, s, h, f, a, e in zip(
        out.service_date, out.section, out.service_hour, out.forecast, out.actual,
        out.abs_err)}
    assert values[MONDAY, "A>B", 5] == (10.0, 8.0, 2.0)
    assert values[MONDAY, "B>C", 25] == (4.0, 0.0, 4.0)
    assert values[MONDAY, "C>E", 8] == (0.0, 5.0, 5.0)
    assert values[MONDAY, "C>B", 26] == (0.0, 0.0, 0.0)
    assert values[SATURDAY, "A>B", 6] == (3.0, 6.0, 3.0)
    # Riders outside operating cells are not scored at all.
    assert out.forecast.sum() == 17.0
    assert out.actual.sum() == 19.0
    assert out.abs_err.sum() == 14.0
    assert out.service_date.dtype == DATE_DTYPE
    assert not out.isna().any().any()


def test_section_errors_treats_both_inputs_the_same_way():
    swapped = section_errors(ACTUAL, FORECAST, TOY, CFG)
    out = section_errors(FORECAST, ACTUAL, TOY, CFG)
    assert swapped.forecast.tolist() == out.actual.tolist()
    assert swapped.actual.tolist() == out.forecast.tolist()
    assert swapped.abs_err.tolist() == out.abs_err.tolist()


def test_section_errors_day_type_and_holiday_columns():
    days = [MONDAY, SATURDAY, SUNDAY, VETERANS_DAY, THANKSGIVING]
    forecast = sections(*[(d, "B>D", 9, 1.0) for d in days])
    out = section_errors(forecast, sections(), TOY, CFG)
    by_day = out.groupby("service_date").first()
    expected = {MONDAY: ("weekday", False), SATURDAY: ("saturday", False),
                SUNDAY: ("sunday_holiday", False), VETERANS_DAY: ("weekday", True),
                THANKSGIVING: ("sunday_holiday", True)}
    assert {d.date(): (row.day_type, bool(row.holiday))
            for d, row in by_day.iterrows()} == expected
    assert out.holiday.dtype == bool
    # On Sunday service only B>D at 9 runs, so the forecast there is scored.
    scored = out[out.forecast > 0]
    assert sorted(scored.service_date.dt.date) == [SUNDAY, THANKSGIVING]


def test_outside_share_reports_unscored_riders_for_each_input():
    assert outside_share(FORECAST, TOY, CFG) == 9 / 26
    assert outside_share(ACTUAL, TOY, CFG) == 9 / 28
    inside = sections((MONDAY, "A>B", 5, 1.0))
    assert outside_share(inside, TOY, CFG) == 0.0
    with pytest.raises(ValueError):
        outside_share(sections((MONDAY, "A>B", 5, 0.0)), TOY, CFG)


@pytest.mark.parametrize("bad", [
    sections((MONDAY, "A>B", 5, 1.0), (MONDAY, "A>B", 5, 2.0)),   # a repeated cell
    sections((MONDAY, "A>B", 5, -1.0)),
    sections((MONDAY, "A>B", 5, np.nan)),
    sections((MONDAY, "A>B", 5, np.inf)),
    sections((MONDAY, "A>B", 2, 1.0)),
    sections((MONDAY, None, 5, 1.0)),
])
def test_section_inputs_are_checked(bad):
    with pytest.raises(ValueError):
        section_errors(bad, ACTUAL, TOY, CFG)
    with pytest.raises(ValueError):
        section_errors(FORECAST, bad, TOY, CFG)
    with pytest.raises(ValueError):
        outside_share(bad, TOY, CFG)


def stations(*rows):
    frame = pd.DataFrame(rows, columns=["service_date", "station", "riders"])
    return frame.astype({"service_date": DATE_DTYPE, "station": STATION_DTYPE,
                         "riders": "float64"})


def test_station_errors():
    forecast = stations((MONDAY, "OA", 4.0), (MONDAY, "12", 10.0), (SUNDAY, "12", 1.0))
    actual = stations((SUNDAY, "12", 3.0), (MONDAY, "12", 7.5), (MONDAY, "OA", 4.0))
    out = station_errors(forecast, actual)
    assert list(out.columns) == ["service_date", "station", "forecast", "actual", "abs_err"]
    assert [(d.date(), s, f, a, e) for d, s, f, a, e in out.itertuples(index=False)] == [
        (MONDAY, "12", 10.0, 7.5, 2.5), (MONDAY, "OA", 4.0, 4.0, 0.0),
        (SUNDAY, "12", 1.0, 3.0, 2.0)]


@pytest.mark.parametrize("actual", [
    stations((MONDAY, "12", 1.0)),
    stations((MONDAY, "12", 1.0), (MONDAY, "OA", 1.0), (SUNDAY, "OA", 1.0)),
    stations((MONDAY, "12", 1.0), (MONDAY, "OA", 1.0), (MONDAY, "OA", 1.0)),
    stations((MONDAY, "12", 1.0), (MONDAY, "OA", -1.0)),
    stations((MONDAY, "12", 1.0), (MONDAY, "OA", np.nan)),
])
def test_station_errors_needs_the_same_station_days(actual):
    forecast = stations((MONDAY, "12", 1.0), (MONDAY, "OA", 1.0))
    with pytest.raises(ValueError):
        station_errors(forecast, actual)
    with pytest.raises(ValueError):
        station_errors(actual, forecast)


def trips(*rows):
    """Each row is (service date, origin, destination, service hour, riders)."""
    frame = pd.DataFrame(rows, columns=["service_date", "origin", "destination",
                                        "service_hour", "riders"])
    frame = frame.astype({"service_date": DATE_DTYPE, "origin": STATION_DTYPE,
                          "destination": STATION_DTYPE, "service_hour": "int64",
                          "riders": "float64"})
    frame["calendar_date"] = frame.service_date + pd.to_timedelta(
        frame.service_hour // 24, unit="D")
    return frame[TRIP_COLUMNS]


OD_FORECAST = trips(
    (date(2026, 10, 29), "12", "19", 8, 10.0),
    (date(2026, 10, 30), "12", "19", 9, 2.0),
    (date(2026, 10, 30), "12", "19", 9, 3.0),     # the same cell twice adds up
    (date(2026, 10, 31), "MB", "SO", 25, 4.0),    # a Saturday; calendar date Nov 1
    (date(2026, 11, 2), "12", "19", 8, 7.0),
)
OD_ACTUAL = trips(
    (date(2026, 10, 29), "12", "19", 8, 5.0),
    (date(2026, 10, 30), "12", "19", 8, 5.0),     # monthly totals match the forecast
    (date(2026, 10, 30), "12", "19", 9, 1.0),
    (date(2026, 10, 30), "OA", "CL", 9, 3.0),
    (date(2026, 10, 31), "MB", "SO", 25, 6.0),
    (date(2026, 11, 2), "12", "19", 8, 7.0),
    (date(2026, 11, 1), "CL", "OA", 10, 2.0),
)


def simple_od_wape(forecast, actual):
    """The same sums, written out with loops."""
    kinds = {date(2026, 10, 29): "weekday", date(2026, 10, 30): "weekday",
             date(2026, 10, 31): "saturday", date(2026, 11, 1): "sunday_holiday",
             date(2026, 11, 2): "weekday"}
    cells = defaultdict(lambda: [0.0, 0.0])
    for column, frame in enumerate([forecast, actual]):
        for row in frame.itertuples():
            day = row.service_date.date()
            cells[f"{day:%Y-%m}", kinds[day], str(row.origin), str(row.destination),
                  row.service_hour][column] += row.riders
    groups = defaultdict(lambda: [0.0, 0.0])
    for (month, kind, *_), (f, a) in cells.items():
        groups[month, kind][0] += abs(f - a)
        groups[month, kind][1] += a
    return {key: 100 * err / total for key, (err, total) in groups.items()}


def test_od_errors_matches_a_simple_calculation():
    out = od_errors(OD_FORECAST, OD_ACTUAL, CFG)
    got = {(m, k): w for m, k, w in zip(out.month, out.day_type, out.wape)}
    assert got == pytest.approx(simple_od_wape(OD_FORECAST, OD_ACTUAL), rel=1e-15)
    # Written out: October weekdays 12>19 at 8 match in total (10 vs 10), 12>19 at 9 is
    # 5 vs 1 and OA>CL is 0 vs 3. The Saturday trip after midnight stays in October.
    assert got == {("2026-10", "saturday"): 100 * 2 / 6,
                   ("2026-10", "weekday"): 100 * 7 / 14,
                   ("2026-11", "sunday_holiday"): 100.0,
                   ("2026-11", "weekday"): 0.0}
    assert list(out.columns) == ["month", "day_type", "abs_err", "actual", "wape"]


def test_od_errors_refuses_a_group_with_no_actual_riders():
    with pytest.raises(ValueError):
        od_errors(OD_FORECAST, OD_ACTUAL[OD_ACTUAL.origin != "MB"], CFG)


def test_wape_bias_and_month_totals_pool_sums():
    frame = pd.DataFrame({
        "service_date": pd.to_datetime(["2026-08-30", "2026-08-31", "2026-09-01"]
                                       ).astype(DATE_DTYPE),
        "forecast": [12.0, 1.0, 30.0], "actual": [10.0, 0.0, 40.0]})
    frame["abs_err"] = (frame.forecast - frame.actual).abs()
    assert wape(frame) == 100 * 13 / 50    # the mean of the months would be 27.5
    assert bias(frame) == 100 * (43 - 50) / 50
    totals_ = month_totals(frame)
    assert totals_.to_dict("list") == {"month": ["2026-08", "2026-09"],
                                       "abs_err": [3.0, 10.0], "actual": [10.0, 40.0]}
    for value in (wape(frame), bias(frame)):
        assert type(value) is float
    with pytest.raises(ValueError):
        wape(frame.assign(actual=0.0))
    with pytest.raises(ValueError):
        bias(frame.assign(actual=0.0))


def test_month_totals_of_section_errors_feed_the_ship_rule():
    model = month_totals(section_errors(FORECAST, ACTUAL, TOY, CFG))
    base = month_totals(section_errors(sections(), ACTUAL, TOY, CFG))
    paired = paired_months(model, base)
    assert paired.to_dict("list") == {"month": ["2026-11"], "abs_err_model": [14.0],
                                      "abs_err_baseline": [19.0], "actual": [19.0]}


# --- Report guards -----------------------------------------------------------


def test_write_report_writes_canonical_json_and_returns_its_hash(tmp_path):
    path = tmp_path / "selection.json"
    digest = write_report(path, {"b": 1, "a": [1, 2.5], "c": {"z": None, "y": "é"}})
    expected = (b'{\n  "a": [\n    1,\n    2.5\n  ],\n  "b": 1,\n'
                b'  "c": {\n    "y": "\\u00e9",\n    "z": null\n  }\n}\n')
    assert path.read_bytes() == expected
    assert digest == hashlib.sha256(expected).hexdigest()


def test_write_report_refuses_to_overwrite_its_report(tmp_path):
    path = tmp_path / "test.json"
    path.write_text("{}")
    with pytest.raises(FileExistsError):
        write_report(path, {"stage": "test"})
    assert path.read_bytes() == b"{}"


def test_write_report_does_not_follow_a_symlink(tmp_path):
    target = tmp_path / "elsewhere.json"
    (tmp_path / "test.json").symlink_to(target)
    with pytest.raises(FileExistsError):
        write_report(tmp_path / "test.json", {"stage": "test"})
    assert not target.exists()


def test_write_report_leaves_no_file_when_the_payload_is_not_json(tmp_path):
    path = tmp_path / "test.json"
    for payload in ({"wape": float("nan")}, {"when": date(2026, 1, 1)}):
        with pytest.raises((ValueError, TypeError)):
            write_report(path, payload)
        assert not path.exists()


# A git that ignores the user's settings, so signing or hooks can't break the fixture.
GIT_ENV = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
         "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, text=True, env=GIT_ENV).stdout.strip()


def make_repo(path, files):
    path.mkdir(parents=True)
    git(path, "init", "-q")
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "start")
    return path


@pytest.fixture
def repo(tmp_path):
    return make_repo(tmp_path / "repo", {
        "evaluation/outputs/selection.json": "{}\n", "crowding/model.py": "x = 1\n",
        "configs/crowding.yaml": "a: 1\n", "configs/other.yaml": "b: 1\n",
        "notes.txt": "hello\n"})


def test_require_committed_accepts_a_committed_file(repo, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)     # not the repository: it must find the file's own
    require_committed(repo / "evaluation/outputs/selection.json")


def test_require_committed_refuses_untracked_staged_and_changed_files(repo):
    report = repo / "evaluation/outputs/comparison.json"
    report.write_text("{}\n")
    with pytest.raises(RuntimeError):
        require_committed(report)                   # untracked
    git(repo, "add", str(report))
    with pytest.raises(RuntimeError):
        require_committed(report)                   # staged, not committed
    git(repo, "commit", "-q", "-m", "comparison")
    require_committed(report)
    report.write_text('{"changed": true}\n')
    with pytest.raises(RuntimeError):
        require_committed(report)                   # changed
    git(repo, "add", str(report))
    with pytest.raises(RuntimeError):
        require_committed(report)                   # change staged
    git(repo, "checkout", "-q", "HEAD", "--", str(report))
    require_committed(report)
    git(repo, "rm", "-q", "--cached", str(report))
    with pytest.raises(RuntimeError):
        require_committed(report)                   # removal staged: no longer tracked


def test_require_committed_is_not_fooled_by_a_hidden_change(repo):
    report = repo / "evaluation/outputs/selection.json"
    git(repo, "update-index", "--skip-worktree", "evaluation/outputs/selection.json")
    report.write_text('{"changed": true}\n')
    with pytest.raises(RuntimeError):
        require_committed(report)


def test_guards_compare_raw_bytes_not_filtered_ones(repo):
    # With autocrlf, git's filters turn CRLF back into LF, so git sees no change.
    git(repo, "config", "core.autocrlf", "true")
    for name in ("evaluation/outputs/selection.json", "crowding/model.py"):
        (repo / name).write_bytes((repo / name).read_bytes().replace(b"\n", b"\r\n"))
    assert git(repo, "diff", "HEAD", "--name-only") == ""
    with pytest.raises(RuntimeError):
        require_committed(repo / "evaluation/outputs/selection.json")
    assert code_identity(repo)["dirty"] is True


def test_require_committed_uses_the_repository_that_holds_the_file(
        repo, tmp_path, monkeypatch):
    other = make_repo(tmp_path / "other", {"notes.txt": "x\n"})
    copy = other / "evaluation/outputs/selection.json"   # committed only in `repo`
    copy.parent.mkdir(parents=True)
    copy.write_text("{}\n")
    monkeypatch.chdir(repo)
    with pytest.raises(RuntimeError):
        require_committed(copy)
    # Even if the environment points git at `repo`.
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(repo))
    with pytest.raises(RuntimeError):
        require_committed(copy)
    require_committed(repo / "evaluation/outputs/selection.json")


def test_require_committed_refuses_files_outside_a_repository_and_missing_files(
        repo, tmp_path):
    loose = tmp_path / "loose" / "selection.json"
    loose.parent.mkdir()
    loose.write_text("{}\n")
    with pytest.raises(RuntimeError):
        require_committed(loose)
    with pytest.raises(RuntimeError):
        require_committed(repo / "evaluation/outputs/missing.json")


def test_require_committed_refuses_a_symlink(repo):
    link = repo / "evaluation/outputs/link.json"
    link.symlink_to("selection.json")
    git(repo, "add", str(link))
    git(repo, "commit", "-q", "-m", "link")
    with pytest.raises(RuntimeError):
        require_committed(link)


def test_require_committed_refuses_a_symlinked_folder_inside_the_repository(repo, tmp_path):
    # Repository `a` commits evaluation/outputs as a link into repository `b`, where a
    # file of that name is committed. `a` has no record of the report.
    b = make_repo(tmp_path / "b", {"reports/selection.json": "{}\n"})
    a = make_repo(tmp_path / "a", {"notes.txt": "x\n"})
    (a / "evaluation").mkdir()
    (a / "evaluation/outputs").symlink_to(b / "reports")
    git(a, "add", "evaluation/outputs")
    git(a, "commit", "-q", "-m", "link")
    with pytest.raises(RuntimeError):
        require_committed(a / "evaluation/outputs/selection.json")
    # A linked folder within the same repository is refused too.
    (repo / "evaluation/alias").symlink_to("outputs")
    git(repo, "add", "evaluation/alias")
    git(repo, "commit", "-q", "-m", "alias")
    with pytest.raises(RuntimeError):
        require_committed(repo / "evaluation/alias/selection.json")
    # So is a path that goes up through `..`, which abspath would tidy away.
    with pytest.raises(RuntimeError):
        require_committed(repo / "evaluation/alias/../outputs/selection.json")


def test_require_committed_refuses_a_link_to_another_repositorys_top_level(tmp_path):
    # Repository `a` commits evaluation/outputs as a link to the top level of `b`, which
    # commits both reports. `a` has no record of either.
    make_repo(tmp_path / "b", {"selection.json": "{}\n", "reports/selection.json": "{}\n"})
    a = make_repo(tmp_path / "a", {"notes.txt": "x\n"})
    (a / "evaluation").mkdir()
    (a / "evaluation/outputs").symlink_to("../../b")
    git(a, "add", "evaluation/outputs")
    git(a, "commit", "-q", "-m", "link")
    for name in ("selection.json", "reports/selection.json"):
        with pytest.raises(RuntimeError):
            require_committed(a / "evaluation/outputs" / name)


def test_require_committed_allows_a_symlink_above_the_repository(repo, tmp_path):
    # Like macOS /tmp -> /private/tmp: the link is outside the repository.
    (tmp_path / "alias").symlink_to(repo)
    require_committed(tmp_path / "alias/evaluation/outputs/selection.json")


def test_code_identity_reports_dirty_crowding_code(repo, tmp_path):
    head = git(repo, "rev-parse", "HEAD")
    assert code_identity(repo) == {"commit": head, "dirty": False}

    (repo / "notes.txt").write_text("changed\n")
    (repo / "configs/other.yaml").write_text("b: 2\n")
    (repo / "crowding/notes.txt").write_text("not Python\n")
    assert code_identity(repo) == {"commit": head, "dirty": False}
    # R57: an untracked .py under crowding/ counts, because Python can import it.
    (repo / "crowding/new.py").write_text("untracked\n")
    assert code_identity(repo) == {"commit": head, "dirty": True}
    (repo / "crowding/new.py").unlink()
    assert code_identity(repo) == {"commit": head, "dirty": False}

    (repo / "configs/crowding.yaml").write_text("a: 2\n")
    assert code_identity(repo) == {"commit": head, "dirty": True}
    git(repo, "checkout", "-q", "--", "configs/crowding.yaml")

    (repo / "crowding/model.py").write_text("x = 2\n")
    git(repo, "add", "crowding/model.py")                     # staged still counts
    assert code_identity(repo) == {"commit": head, "dirty": True}
    assert code_identity(repo / "crowding") == {"commit": head, "dirty": True}
    git(repo, "reset", "-q", "--hard")
    assert code_identity(repo) == {"commit": head, "dirty": False}

    # Changes hidden from the index still count, and so does a deleted file.
    hidden = [("--skip-worktree", "crowding/model.py", "x = 3\n"),
              ("--assume-unchanged", "crowding/model.py", "x = 4\n"),
              ("--skip-worktree", "configs/crowding.yaml", "a: 3\n"),
              ("--assume-unchanged", "configs/crowding.yaml", "a: 4\n"),
              ("--skip-worktree", "crowding/model.py", None)]
    for flag, name, text in hidden:
        git(repo, "update-index", flag, name)
        if text is None:
            (repo / name).unlink()
        else:
            (repo / name).write_text(text)
        assert git(repo, "diff", "HEAD", "--name-only") == ""   # git itself sees nothing
        assert code_identity(repo) == {"commit": head, "dirty": True}, (flag, name, text)
        git(repo, "update-index", "--no-" + flag[2:], name)
        git(repo, "checkout", "-q", "--", name)
        assert code_identity(repo) == {"commit": head, "dirty": False}

    with pytest.raises(RuntimeError):
        code_identity(tmp_path / "not-a-repo")


# --- Periods and days ----------------------------------------------------------


def test_stage_months_and_their_cutoffs():
    expected = {
        "selection": ([f"2024-{m:02d}" for m in range(7, 13)]
                      + [f"2025-{m:02d}" for m in range(1, 7)]),
        "comparison": ([f"2025-{m:02d}" for m in range(8, 13)]
                       + [f"2026-{m:02d}" for m in range(1, 8)]),
        "test": ["2026-08", "2026-09", "2026-10"],
    }
    for stage, wanted in expected.items():
        assert stage_months(stage, CFG) == wanted
    cutoffs = {
        "selection": [date(2024, 5, 31), date(2025, 4, 30)],
        "comparison": [date(2025, 6, 30), date(2026, 5, 31)],
        "test": [date(2026, 6, 30), date(2026, 8, 31)],
    }
    for stage, (first, last) in cutoffs.items():
        got = [cutoff_for(m) for m in stage_months(stage, CFG)]
        assert (got[0], got[-1]) == (first, last)
        assert got == sorted(got)
    assert [cutoff_for(m) for m in stage_months("test", CFG)] == [
        date(2026, 6, 30), date(2026, 7, 31), date(2026, 8, 31)]
    for stage in expected:     # every month: the last day of M-2, worked out another way
        for month in stage_months(stage, CFG):
            assert cutoff_for(month) == (pd.Period(month, "M") - 2).end_time.date()
    assert "2025-07" not in {m for s in expected for m in stage_months(s, CFG)}


@pytest.mark.parametrize("stage", ["gap", "replay", "Test"])
def test_stage_months_refuses_other_stages(stage):
    with pytest.raises(ValueError):
        stage_months(stage, CFG)


def test_actuals_cutoff_is_the_last_day_of_the_test_period():
    assert ACTUALS_CUTOFF == date(2026, 10, 31)
    assert ACTUALS_CUTOFF == month_days(CFG["periods"]["test"][1])[-1]


def _days(first, last):
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


@pytest.fixture(scope="module")
def roots(tmp_path_factory):
    """Made-up trips for August to November 2026, one root for each date meaning."""
    rows = [(day, "12", "19", 8, 3.0) for day in _days(date(2026, 8, 1), date(2026, 11, 30))]
    frame = trips(*rows)
    out = {}
    for meaning in ("calendar", "service"):
        out[meaning] = tmp_path_factory.mktemp(meaning)
        write_months(frame, out[meaning], date_meaning=meaning)
    return out


def test_scored_days_leaves_out_only_the_open_last_day_of_the_test(roots):
    history = History.until(roots["calendar"], ACTUALS_CUTOFF)
    assert history.last_full_day == date(2026, 10, 30)
    assert scored_days("2026-10", history) == _days(date(2026, 10, 1), date(2026, 10, 30))
    assert scored_days("2026-09", history) == month_days("2026-09")
    assert scored_days("2026-08", history) == month_days("2026-08")
    service = History.until(roots["service"], ACTUALS_CUTOFF)
    assert scored_days("2026-10", service) == month_days("2026-10")


@pytest.mark.parametrize("meaning,cutoff,month", [
    ("calendar", date(2026, 10, 30), "2026-10"),   # the 30th would be missing too
    ("calendar", date(2026, 9, 30), "2026-09"),    # another month's open last day
    ("calendar", date(2026, 10, 31), "2026-11"),   # after the actuals
    ("calendar", date(2026, 10, 31), "2026-07"),   # before the first stored day
    ("service", date(2026, 10, 15), "2026-10"),
])
def test_scored_days_refuses_any_other_missing_day(roots, meaning, cutoff, month):
    with pytest.raises(ValueError):
        scored_days(month, History.until(roots[meaning], cutoff))


# --- Stages ----------------------------------------------------------------------

SMALL_NETWORK = Path("tests/fixtures/crowding/gtfs_small_network.json")
NETWORK_SHA = load_network(SMALL_NETWORK).sha256
# The only stations with riders. Every pair has a path in the small network. The other
# 45 stations have no riders, so `History` gives them 0 on every day.
RIDING = ["12", "CL", "EM", "MT", "OA"]
HOURS = (6, 8, 9, 25)              # 25 is 1 AM on the next calendar day
DATA_FIRST, DATA_LAST = date(2025, 11, 1), date(2026, 10, 31)
DATA_MONTHS = [str(p) for p in pd.period_range("2025-11", "2026-10", freq="M")]
FAILING_K = 1                      # the station candidate that is made to fail
SMALL_PERIODS = {"selection": ["2026-04", "2026-05"], "gap": ["2026-06", "2026-06"],
                 "comparison": ["2026-07", "2026-08"], "test": ["2026-09", "2026-10"]}
REPORTS = "evaluation/outputs/crowding"
STAMP = re.compile(rb'"generated_at": "[^"]*"')


def small_config():
    """The real config with tiny periods and few candidates, and the source confirmed."""
    cfg = load_config()
    cfg["source_contract"]["confirmed"] = True
    cfg["history_start"] = DATA_FIRST.isoformat()
    cfg["periods"] = SMALL_PERIODS
    cfg["ship_rule"] = {**cfg["ship_rule"], "min_wins": 1, "comparison_months": 2,
                        "test_months": 2}
    cfg["candidates"] = {
        "sarima": {"order": [[1, 0, 1]], "seasonal_order": [0, 1, 1, 7],
                   "fourier_k": [FAILING_K, 2]},
        "prophet": {"yearly_order": [], "changepoint_prior_scale": [0.05]},
        "share_weeks": [2, 4], "share_alpha": [0, 1], "baseline_days": [2, 4]}
    return cfg


def write_config(path, cfg):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(cfg, sort_keys=False))
    return path


STAGE_CONFIG = "configs/stage.yaml"    # not configs/crowding.yaml, so not the code's


def commit_config(repo, cfg):
    """Write the config into `repo` and commit it, alone, if it changed (M2)."""
    path = write_config(repo / STAGE_CONFIG, cfg)
    git(repo, "add", STAGE_CONFIG)
    if git(repo, "status", "--porcelain", "--", STAGE_CONFIG):
        git(repo, "commit", "-q", "-m", "config", "--", STAGE_CONFIG)
    return path


def stage_trips():
    """A year of made-up, calendar-dated trips between the RIDING stations."""
    days = pd.DatetimeIndex(_days(DATA_FIRST, DATA_LAST)).as_unit("us")
    weekly = np.select([days.dayofweek < 5, days.dayofweek == 5], [1.0, 0.6], 0.4)
    rng = np.random.default_rng(11)
    frames = []
    for i, origin in enumerate(RIDING):
        for destination in RIDING:
            if destination == origin:
                continue
            for hour in HOURS:
                level = (20 + 5 * i) * weekly * (1.5 if hour == 8 else 1.0)
                frames.append(pd.DataFrame({
                    "service_date": days, "origin": origin, "destination": destination,
                    "service_hour": hour, "riders": 1 + rng.poisson(level)}))
    frame = pd.concat(frames, ignore_index=True).astype({
        "origin": STATION_DTYPE, "destination": STATION_DTYPE, "service_hour": "int64",
        "riders": "int64"})
    frame["calendar_date"] = frame.service_date + pd.to_timedelta(
        frame.service_hour // 24, unit="D")
    return frame[TRIP_COLUMNS]


@pytest.fixture(scope="module")
def stage_data(tmp_path_factory):
    """2025-11 to 2026-10. October 31 is open: its 1 AM trips are dated November 1."""
    root = tmp_path_factory.mktemp("stage_data")
    write_months(stage_trips(), root, date_meaning="calendar")
    assert sorted(p.stem for p in (root / "trips").iterdir()) == DATA_MONTHS
    return root


def stage_repo(path):
    """A git repository with this project's .gitignore and some committed crowding code."""
    return make_repo(path, {".gitignore": Path(".gitignore").read_text(),
                            "crowding/model.py": "x = 1\n", "configs/crowding.yaml": "a: 1\n"})


def read_json(path):
    return json.loads(Path(path).read_text())


def file_sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fake_forecast(days, riders):
    """A StationForecast with `riders(day, station)` on every day."""
    stamps = np.repeat(np.array(sorted(days), dtype=DATE_DTYPE), len(STATIONS))
    stations = STATIONS * len(days)
    rows = pd.DataFrame({"service_date": stamps, "station": stations,
                         "riders": [float(riders(pd.Timestamp(d).date(), s))
                                    for d, s in zip(stamps, stations)]})
    return StationForecast(rows, {s: () for s in STATIONS})


class Spy:
    """Records what the stages open, read, forecast and score, by stage."""

    def __init__(self, mp, fail_k=FAILING_K):
        self.stage = None
        self.untils = defaultdict(list)       # stage -> cutoffs, in order
        self.open_before = []                 # live Histories when each one is opened
        self.most_open = 0
        self.spans = []                       # every History.trips (start, end)
        self.specs = defaultdict(list)        # stage -> (cutoff, spec) forecast
        self.scored = defaultdict(lambda: defaultdict(set))   # stage -> function -> dates
        self.actuals_before = []              # live month actuals when each one is made
        self.cuts = defaultdict(list)         # stage -> cutoffs that thresholds came from
        live = weakref.WeakSet()
        live_actuals = weakref.WeakSet()
        real_until = History.until.__func__
        real_trips = History.trips
        real_forecast = station_methods.forecast_stations
        real_actual = evaluate_module._Stage.actual
        real_thresholds = table_module.thresholds

        def thresholds(history, network, cfg):
            self.cuts[self.stage].append(history.cutoff)
            return real_thresholds(history, network, cfg)

        def actual(stage, month, sections):
            gc.collect()
            self.actuals_before.append(len(live_actuals))
            found = real_actual(stage, month, sections)
            live_actuals.add(found)
            return found

        def until(cls, root, cutoff):
            gc.collect()
            self.open_before.append(len(live))
            history = real_until(cls, root, cutoff)
            live.add(history)
            self.most_open = max(self.most_open, len(live))
            self.untils[self.stage].append(cutoff)
            return history

        def trips(history, start, end):
            self.spans.append((start, end))
            return real_trips(history, start, end)

        def forecast(history, days, spec, cfg, workers=1):
            self.specs[self.stage].append((history.cutoff, spec))
            if spec.kind == "sarima" and spec.params["fourier_k"] == fail_k:
                raise FitFailed("EM", "LinAlgError")
            return real_forecast(history, days, spec, cfg, workers)

        mp.setattr(History, "until", classmethod(until))
        mp.setattr(History, "trips", trips)
        mp.setattr(evaluate_module._Stage, "actual", actual)
        mp.setattr(station_methods, "forecast_stations", forecast)
        mp.setattr(table_module, "thresholds", thresholds)
        for name in ("section_errors", "station_errors", "od_errors"):
            def scoring(*args, _real=getattr(evaluate_module, name), _name=name, **kwargs):
                for frame in args[:2]:
                    self.scored[self.stage][_name].update(
                        pd.DatetimeIndex(frame["service_date"]).date)
                return _real(*args, **kwargs)
            mp.setattr(evaluate_module, name, scoring)


@pytest.fixture(scope="module")
def pipeline(tmp_path_factory, stage_data):
    """Selection, commit, comparison, commit, test: real SARIMA fits on made-up data.

    Selection runs twice before anything is committed, into two folders.
    """
    base = tmp_path_factory.mktemp("pipeline")
    repo = stage_repo(base / "repo")
    cfg = commit_config(repo, small_config())
    out, method = repo / REPORTS, base / "crowding_method.json"
    args = dict(data=stage_data, network=SMALL_NETWORK, out=out, workers=1, cfg=cfg,
                repo=repo, method_out=method)
    runs, commits = {}, {}
    with pytest.MonkeyPatch.context() as mp:
        spy = Spy(mp)
        for stage in STAGES:
            spy.stage = stage
            commits[stage] = git(repo, "rev-parse", "HEAD")
            runs[stage] = run_stage(stage, **args)
            if stage == "selection":
                spy.stage = "again"
                runs["again"] = run_stage(stage, **{**args, "out": base / "again"})
            git(repo, "add", f"{REPORTS}/{stage}.json")    # no -f: .gitignore allows it
            git(repo, "commit", "-q", "-m", stage)
    return SimpleNamespace(repo=repo, cfg=cfg, out=out, method=method, args=args, spy=spy,
                           runs=runs, commits=commits, base=base, data=stage_data)


def test_stages_run_in_order_and_each_writes_one_report(pipeline):
    assert sorted(p.name for p in pipeline.out.iterdir()) == [
        "comparison.json", "selection.json", "test.json"]
    for stage in STAGES:
        content = (pipeline.out / f"{stage}.json").read_bytes()
        report = json.loads(content)
        assert report == pipeline.runs[stage]
        assert (report["stage"], report["kind"]) == (stage, "evaluation")
        assert set(report["label_match"]) == {"stations", "baseline"}
        # Canonical: sorted keys, 2-space indent, a final newline.
        assert content == (json.dumps(report, sort_keys=True, indent=2) + "\n").encode()
    comparison = read_json(pipeline.out / "comparison.json")
    test = read_json(pipeline.out / "test.json")
    selection_sha = file_sha(pipeline.out / "selection.json")
    assert comparison["earlier_reports"] == {"selection": selection_sha}
    assert test["earlier_reports"] == {
        "selection": selection_sha, "comparison": file_sha(pipeline.out / "comparison.json")}


def test_each_stage_reads_its_months_at_their_cutoffs(pipeline):
    cfg = small_config()
    selection = [cutoff_for(m) for m in stage_months("selection", cfg)]
    # The actuals first, then one History per month: twice for selection's two passes.
    assert pipeline.spy.untils["selection"] == [ACTUALS_CUTOFF, *selection, *selection]
    assert pipeline.spy.untils["again"] == pipeline.spy.untils["selection"]
    for stage in ("comparison", "test"):
        assert pipeline.spy.untils[stage] == [
            ACTUALS_CUTOFF, *[cutoff_for(m) for m in stage_months(stage, cfg)]]
    for stage in STAGES:
        report = read_json(pipeline.out / f"{stage}.json")
        assert [m["month"] for m in report["months"]] == stage_months(stage, cfg)
        assert [m["cutoff"] for m in report["months"]] == [
            cutoff_for(m).isoformat() for m in stage_months(stage, cfg)]
        assert report["actuals_cutoff"] == "2026-10-31"
        # Every forecast used its own month's cutoff.
        for cutoff, spec in pipeline.spy.specs[stage]:
            assert cutoff in {cutoff_for(m) for m in stage_months(stage, cfg)}
    # Comparison and test forecast each month once, with the selected model only.
    chosen = read_json(pipeline.out / "selection.json")["chosen"]["station_spec"]
    for stage in ("comparison", "test"):
        specs = pipeline.spy.specs[stage]
        assert [c for c, _ in specs] == [cutoff_for(m) for m in stage_months(stage, cfg)]
        assert all({"kind": s.kind, "params": s.params} == chosen for _, s in specs)


def test_at_most_two_histories_are_open_and_trips_are_read_a_month_at_a_time(pipeline):
    assert max(pipeline.spy.open_before) <= 1
    assert pipeline.spy.most_open == 2
    assert pipeline.spy.spans
    assert all((end - start).days < 31 for start, end in pipeline.spy.spans)
    # M6: the last month's actual trips and sections are gone before the next month's.
    assert pipeline.spy.actuals_before and max(pipeline.spy.actuals_before) == 0


def test_a_history_is_freed_by_del_alone(stage_data):
    """M7: History holds no reference cycle, so `del` frees it at once, with no gc. The
    count of open Histories above relies on this."""
    enabled = gc.isenabled()
    gc.disable()
    try:
        for cutoff in (date(2026, 4, 30), ACTUALS_CUTOFF):
            history = History.until(stage_data, cutoff)
            history.station_days()
            history.trips(date(2026, 3, 1), date(2026, 3, 31))
            evaluate_module._past_peaks(history)
            ref = weakref.ref(history)
            del history
            assert ref() is None, cutoff
    finally:
        if enabled:
            gc.enable()


def test_the_open_last_day_of_the_test_is_never_scored(pipeline):
    test = read_json(pipeline.out / "test.json")
    september, october = test["months"]
    assert (september["scored_days"], september["left_out"]) == (30, [])
    assert (october["month"], october["scored_days"]) == ("2026-10", 30)
    assert october["left_out"] == ["2026-10-31"]
    for name in ("section_errors", "station_errors", "od_errors"):
        dates = pipeline.spy.scored["test"][name]
        assert date(2026, 10, 30) in dates and date(2026, 9, 1) in dates
        assert ACTUALS_CUTOFF not in dates, name
    for stage in STAGES:
        for dates in pipeline.spy.scored[stage].values():
            assert ACTUALS_CUTOFF not in dates


def test_a_failed_station_candidate_is_removed_with_a_warning(pipeline):
    selection = read_json(pipeline.out / "selection.json")
    failed, kept = selection["candidates"]["stations"]
    assert failed["spec"]["params"]["fourier_k"] == FAILING_K
    assert failed["removed"] == "station EM: the fit or forecast failed (LinAlgError)"
    assert failed["station_day_wape"] is None
    assert kept["removed"] is None and kept["station_day_wape"] > 0
    assert selection["chosen"]["station_spec"] == kept["spec"]
    assert any("LinAlgError" in w["warning"] for w in selection["warnings"])
    # Removed at its first failure, and never tried again.
    tried = [s.params["fourier_k"] for _, s in pipeline.spy.specs["selection"]]
    assert tried.count(FAILING_K) == 1


def test_two_runs_give_the_same_report_apart_from_generated_at(pipeline):
    one = (pipeline.out / "selection.json").read_bytes()
    two = (pipeline.base / "again" / "selection.json").read_bytes()
    assert len(STAMP.findall(one)) == 1
    assert STAMP.sub(b"", one) == STAMP.sub(b"", two)


def test_reports_record_their_inputs_and_every_score(pipeline):
    cfg = small_config()
    for stage in STAGES:
        report = read_json(pipeline.out / f"{stage}.json")
        inputs = report["inputs"]
        assert set(inputs["data_files"]) == {
            "meta.json", *[f"trips/{m}.parquet" for m in DATA_MONTHS]}
        for name, sha in inputs["data_files"].items():
            assert sha == file_sha(pipeline.data / name)
        assert inputs["network_sha256"] == NETWORK_SHA
        assert inputs["config_sha256"] == file_sha(pipeline.cfg)
        assert inputs["code_commit"] == pipeline.commits[stage]
        assert (inputs["dirty"], inputs["tracked_changes"], inputs["untracked_code"]) == (
            False, False, False)
        assert not any(str(pipeline.base) in line for line in json.dumps(report).split(","))

        scores = report["scores"]
        months = stage_months(stage, cfg)
        for method in ("stations", "baseline"):
            station_day, section = scores[method]["station_day"], scores[method]["section"]
            assert [m["month"] for m in station_day["by_month"]] == months
            assert [m["month"] for m in section["by_month"]] == months
            for block in (station_day, section):
                assert block["wape"] == pytest.approx(100 * sum(
                    m["abs_err"] for m in block["by_month"]) / sum(
                    m["actual"] for m in block["by_month"]), rel=1e-12)
                assert block["bias"] == pytest.approx(100 * sum(
                    m["forecast"] - m["actual"] for m in block["by_month"]) / sum(
                    m["actual"] for m in block["by_month"]), rel=1e-9, abs=1e-9)
            assert {g["day_type"] for g in section["by_day_type"]} == {
                "weekday", "saturday", "sunday_holiday"}
            assert {g["holiday"] for g in section["by_holiday"]} <= {False, True}
            # Every section breakdown pools the same totals.
            for name in ("by_day_type", "by_holiday"):
                assert sum(g["actual"] for g in section[name]) == pytest.approx(
                    sum(m["actual"] for m in section["by_month"]), rel=1e-12)
        assert "od_hour" not in scores["baseline"]
        od = scores["stations"]["od_hour"]
        assert {(r["month"], r["day_type"]) for r in od} == {
            (m, k) for m in months for k in ("weekday", "saturday", "sunday_holiday")}
        assert set(report["outside_share"]) == {"stations", "baseline", "actual"}
        for share in report["outside_share"].values():
            assert 0 <= share["share"] <= 1
            assert [m["month"] for m in share["by_month"]] == months
        for largest in report["largest_forecast"]:
            assert largest["station"] in RIDING
            assert largest["ratio"] == pytest.approx(largest["forecast"] / largest["past_max"])
            assert largest["service_date"][:7] in months


def test_selection_reports_each_candidate_and_its_choices(pipeline):
    selection = read_json(pipeline.out / "selection.json")
    shares_ = selection["candidates"]["shares"]
    assert [(c["share_weeks"], c["share_alpha"]) for c in shares_] == [
        (2, 0), (2, 1), (4, 0), (4, 1)]
    best = min((c for c in shares_ if c["removed"] is None), key=lambda c: c["section_wape"])
    chosen = selection["chosen"]
    assert (chosen["share_weeks"], chosen["share_alpha"]) == (
        best["share_weeks"], best["share_alpha"])
    baselines = selection["candidates"]["baseline_days"]
    assert [c["baseline_days"] for c in baselines] == [2, 4]
    assert chosen["baseline_days"] == min(
        baselines, key=lambda c: c["section_wape"])["baseline_days"]
    assert selection["scores"]["baseline"]["section"]["wape"] == min(
        c["section_wape"] for c in baselines)
    assert selection["scores"]["stations"]["section"]["wape"] == best["section_wape"]
    labels = {c["candidate"] for c in selection["largest_forecast"]}
    assert len(labels) == 1 + 2      # the kept station model and both baselines


def test_label_counts_compare_the_forecast_and_actual_levels():
    errors = pd.DataFrame({"section": ["A>B", "A>B", "A>B", "B>C", "B>C"],
                           "forecast": [10.0, 50.0, 60.0, 0.0, 0.0],
                           "actual": [20.0, 80.0, 59.0, 5.0, 0.0]})
    cuts = {"A>B": (20.0, 60.0), "B>C": (0.0, 0.0), "C>D": (1.0, 2.0)}
    # quieter/quieter, moderate/busy, moderate/moderate, quieter/busy, quieter/quieter
    assert label_counts(errors, cuts) == {"matched": 3, "cells": 5}
    with pytest.raises(ValueError, match="B>C"):
        label_counts(errors, {"A>B": (20.0, 60.0)})


@pytest.mark.parametrize("bad", [
    {"A>B": (20.0, 60.0)}, {"A>B": (20.0, 60.0), "B>C": (5.0, 1.0)},
    {"A>B": (20.0, 60.0), "B>C": (float("nan"), 1.0)},
    {"A>B": (20.0, 60.0), "B>C": (0.0, float("inf"))},
    {"A>B": (20.0, 60.0), "B>C": (0.0, 1.0, 2.0)}])
def test_label_counts_and_the_table_check_thresholds_the_same_way(bad):
    """M4: one reader of the thresholds, so the scores and the table can't drift."""
    errors = pd.DataFrame({"section": ["A>B", "B>C"], "forecast": [1.0, 2.0],
                           "actual": [1.0, 2.0]})
    with pytest.raises(ValueError) as table_error:
        table_module.read_cuts(bad, ["A>B", "B>C"])
    with pytest.raises(ValueError) as label_error:
        label_counts(errors, bad)
    assert str(label_error.value) == str(table_error.value)
    assert "B>C" in str(label_error.value)


def scored_operating_cells(month_entry, cfg):
    first = date.fromisoformat(month_entry["first_scored"])
    last = date.fromisoformat(month_entry["last_scored"])
    left_out = set(month_entry["left_out"])
    network = load_network(SMALL_NETWORK)
    return sum(len(network.operating(day_type(d, cfg))) for d in _days(first, last)
               if d.isoformat() not in left_out)


def test_label_match_counts_every_scored_operating_cell(pipeline):
    cfg = small_config()
    for stage in STAGES:
        report = read_json(pipeline.out / f"{stage}.json")
        cells = {m["month"]: scored_operating_cells(m, cfg) for m in report["months"]}
        for method in ("stations", "baseline"):
            block = report["label_match"][method]
            assert [m["month"] for m in block["by_month"]] == stage_months(stage, cfg)
            for month in block["by_month"]:
                assert month["cells"] == cells[month["month"]]
                assert 0 <= month["matched"] <= month["cells"]
                assert month["share"] == month["matched"] / month["cells"]
            assert block["cells"] == sum(m["cells"] for m in block["by_month"])
            assert block["matched"] == sum(m["matched"] for m in block["by_month"])
            assert block["share"] == block["matched"] / block["cells"]
            assert 0 < block["share"] <= 1


def test_label_match_uses_thresholds_from_each_months_cutoff(pipeline):
    """Once per month, from the month's own forecast History: selection's second pass
    only, since its first pass has no sections."""
    cfg = small_config()
    for stage in (*STAGES, "again"):
        months = stage_months("selection" if stage == "again" else stage, cfg)
        assert pipeline.spy.cuts[stage] == [cutoff_for(m) for m in months]


def test_the_decision_follows_the_ship_rule_from_both_reports(pipeline):
    comparison = read_json(pipeline.out / "comparison.json")
    test = read_json(pipeline.out / "test.json")

    def frame(rows):
        return pd.DataFrame(rows)[["month", "abs_err_model", "abs_err_baseline", "actual"]]

    d = ship_decision(frame(comparison["monthly"]), frame(test["monthly"]),
                      small_config()["ship_rule"])
    assert test["decision"] == {**dataclasses.asdict(d)}
    assert comparison["rules"] == {"improvement": d.rules["improvement"],
                                   "wins": d.rules["wins"]}
    assert comparison["comparison_wape_model"] == d.comparison_wape_model
    assert comparison["wins"] == d.wins
    for report in (comparison, test):
        for row, model, base in zip(report["monthly"],
                                    report["scores"]["stations"]["section"]["by_month"],
                                    report["scores"]["baseline"]["section"]["by_month"]):
            assert row["abs_err_model"] == model["abs_err"]
            assert row["abs_err_baseline"] == base["abs_err"]
            assert row["actual"] == model["actual"] == base["actual"]


def test_the_test_stage_writes_the_method_file(pipeline):
    content = pipeline.method.read_bytes()
    method = json.loads(content)
    assert content == (json.dumps(method, sort_keys=True, indent=2) + "\n").encode()
    selection = read_json(pipeline.out / "selection.json")
    test = read_json(pipeline.out / "test.json")
    assert set(method) == {"method", "station_spec", "share_weeks", "share_alpha",
                           "baseline_days", "network_sha256", "code_commit",
                           "reports_sha256"}
    assert method["method"] == test["decision"]["method"]
    for key in ("station_spec", "share_weeks", "share_alpha", "baseline_days"):
        assert method[key] == selection["chosen"][key]
    assert method["network_sha256"] == NETWORK_SHA
    assert method["code_commit"] == test["inputs"]["code_commit"]
    assert method["reports_sha256"] == {
        stage: file_sha(pipeline.out / f"{stage}.json") for stage in STAGES}


def test_no_stage_can_run_again(pipeline, monkeypatch):
    forecasts = []
    monkeypatch.setattr(station_methods, "forecast_stations",
                        lambda *a, **k: forecasts.append(a) or pytest.fail("forecast"))
    before = {p: p.read_bytes() for p in [*pipeline.out.iterdir(), pipeline.method]}
    for stage in STAGES:
        with pytest.raises(FileExistsError):
            run_stage(stage, **pipeline.args)
    assert forecasts == []
    assert {p: p.read_bytes() for p in before} == before


# --- Stage refusals and failures ---------------------------------------------------


class Reached(Exception):
    """Raised by a fake forecast: the stage got past all its checks."""


@pytest.fixture
def fresh(tmp_path, stage_data, monkeypatch):
    """A new repository and the small config. Forecasting raises Reached."""
    repo = stage_repo(tmp_path / "repo")
    cfg = small_config()
    forecasts = []

    def forecast(*args, **kwargs):
        forecasts.append(args)
        raise Reached

    monkeypatch.setattr(station_methods, "forecast_stations", forecast)
    opened = []
    real_until = History.until.__func__

    def until(cls, root, cutoff):
        opened.append(cutoff)
        return real_until(cls, root, cutoff)

    monkeypatch.setattr(History, "until", classmethod(until))
    return SimpleNamespace(
        repo=repo, out=repo / REPORTS, cfg=cfg, forecasts=forecasts, tmp=tmp_path,
        opened=opened,
        args=lambda **changes: {
            "data": stage_data, "network": SMALL_NETWORK, "out": repo / REPORTS,
            "workers": 1, "repo": repo, "method_out": tmp_path / "crowding_method.json",
            **changes, "cfg": changes.get("cfg") or commit_config(repo, cfg)})


def commit_report(repo, source, name):
    target = repo / REPORTS / name
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(source, target)
    git(repo, "add", f"{REPORTS}/{name}")
    git(repo, "commit", "-q", "-m", name)


def test_comparison_checks_come_in_order(fresh, pipeline):
    """Unconfirmed, earlier report not committed, a different config, report exists, a
    different network, then dirty code: each refused in that order. Every refusal before
    the dirty code comes before any History is opened (M1)."""
    out = fresh.out
    out.mkdir(parents=True)
    shutil.copy(pipeline.out / "selection.json", out / "selection.json")
    (out / "comparison.json").write_text("{}\n")
    (fresh.repo / "crowding/model.py").write_text("x = 2\n")
    fresh.cfg["source_contract"]["confirmed"] = False
    fresh.cfg["ship_rule"]["min_wins"] = 2
    with pytest.raises(UnconfirmedSource):
        run_stage("comparison", **fresh.args())
    fresh.cfg["source_contract"]["confirmed"] = True
    with pytest.raises(RuntimeError, match="not tracked"):
        run_stage("comparison", **fresh.args())
    git(fresh.repo, "add", f"{REPORTS}/selection.json")
    git(fresh.repo, "commit", "-q", "-m", "selection", "--", f"{REPORTS}/selection.json")
    with pytest.raises(ValueError, match="config"):
        run_stage("comparison", **fresh.args())
    fresh.cfg["ship_rule"]["min_wins"] = 1     # the selection's config, byte for byte
    with pytest.raises(FileExistsError):
        run_stage("comparison", **fresh.args())
    (out / "comparison.json").unlink()
    toy = Path("tests/fixtures/crowding/toy_network.json")
    with pytest.raises(ValueError, match="network"):
        run_stage("comparison", **fresh.args(network=toy))
    assert fresh.opened == []
    with pytest.raises(RuntimeError, match="dirty"):     # model.py is still changed
        run_stage("comparison", **fresh.args())
    git(fresh.repo, "checkout", "-q", "--", "crowding/model.py")
    assert fresh.forecasts == []
    assert not (out / "comparison.json").exists()
    with pytest.raises(Reached):        # every check passes
        run_stage("comparison", **fresh.args())


def test_history_start_is_checked_before_dirty_code(fresh):
    (fresh.repo / "crowding/model.py").write_text("x = 2\n")
    fresh.cfg["history_start"] = "2025-12-01"
    with pytest.raises(ValueError, match="history_start"):
        run_stage("selection", **fresh.args())
    fresh.cfg["history_start"] = DATA_FIRST.isoformat()
    with pytest.raises(RuntimeError, match="dirty"):
        run_stage("selection", **fresh.args())
    assert fresh.forecasts == []


def test_a_config_file_that_is_not_committed_is_refused_unless_allowed(fresh, pipeline):
    """M2: a config outside the repository, or not committed in it, can't be recovered."""
    loose = write_config(fresh.tmp / "loose" / "crowding.yaml", fresh.cfg)
    with pytest.raises(RuntimeError, match="config"):
        run_stage("selection", **fresh.args(cfg=loose))
    assert fresh.forecasts == []
    with pytest.raises(Reached):
        run_stage("selection", **fresh.args(cfg=loose), allow_dirty=True)
    # Inside the repository, but changed since its commit.
    inside = commit_config(fresh.repo, fresh.cfg)
    inside.write_text(inside.read_text() + "# changed\n")
    with pytest.raises(RuntimeError, match="config"):
        run_stage("selection", **fresh.args(cfg=inside))
    # Committed in another repository (the pipeline's) is fine.
    with pytest.raises(Reached):
        run_stage("selection", **fresh.args(cfg=pipeline.cfg))
    assert not (fresh.out / "selection.json").exists()


def test_comparison_refuses_selection_made_from_other_data_files(fresh, pipeline):
    """M3: every stage must read the same data files."""
    changed = read_json(pipeline.out / "selection.json")
    changed["inputs"]["data_files"]["trips/2026-01.parquet"] = "0" * 64
    (fresh.tmp / "selection.json").write_text(json.dumps(changed))
    commit_report(fresh.repo, fresh.tmp / "selection.json", "selection.json")
    with pytest.raises(ValueError, match="data files"):
        run_stage("comparison", **fresh.args(cfg=pipeline.cfg))
    assert fresh.opened == [] and fresh.forecasts == []


def test_comparison_refuses_a_different_config_from_selection(fresh, pipeline):
    commit_report(fresh.repo, pipeline.out / "selection.json", "selection.json")
    fresh.cfg["ship_rule"]["min_wins"] = 2
    with pytest.raises(ValueError, match="config"):
        run_stage("comparison", **fresh.args())
    assert fresh.forecasts == [] and fresh.opened == []


def test_test_stage_needs_committed_comparison_and_no_method_file(fresh, pipeline):
    commit_report(fresh.repo, pipeline.out / "selection.json", "selection.json")
    with pytest.raises(RuntimeError):
        run_stage("test", **fresh.args(cfg=pipeline.cfg))    # before comparison
    commit_report(fresh.repo, pipeline.out / "comparison.json", "comparison.json")
    (fresh.tmp / "crowding_method.json").write_text("{}\n")
    with pytest.raises(FileExistsError):
        run_stage("test", **fresh.args(cfg=pipeline.cfg))
    (fresh.tmp / "crowding_method.json").unlink()
    with pytest.raises(Reached):        # every check passes
        run_stage("test", **fresh.args(cfg=pipeline.cfg))
    assert not (fresh.out / "test.json").exists()
    assert not (fresh.tmp / "crowding_method.json").exists()


def test_test_stage_refuses_a_selection_report_the_comparison_did_not_use(fresh, pipeline):
    commit_report(fresh.repo, pipeline.out / "selection.json", "selection.json")
    commit_report(fresh.repo, pipeline.out / "comparison.json", "comparison.json")
    changed = read_json(pipeline.out / "selection.json")
    changed["chosen"]["baseline_days"] = 99
    (fresh.tmp / "selection.json").write_text(json.dumps(changed))
    commit_report(fresh.repo, fresh.tmp / "selection.json", "selection.json")
    with pytest.raises(ValueError, match="selection"):
        run_stage("test", **fresh.args(cfg=pipeline.cfg))
    assert fresh.forecasts == [] and fresh.opened == []


def test_the_test_stage_writes_the_method_file_after_rules_1_and_2_failed(
        fresh, pipeline, monkeypatch, actual_station_days):
    """M9 (D8): a station method three times too high fails rules 1 and 2. The test
    stage still runs and writes the method file, saying the baseline ships."""
    monkeypatch.setattr(station_methods, "forecast_stations", lambda history, days, *a, **k: (
        fake_forecast(days, lambda d, s: 3.0 * actual_station_days.get((d, s), 0))))
    commit_report(fresh.repo, pipeline.out / "selection.json", "selection.json")
    comparison = run_stage("comparison", **fresh.args(cfg=pipeline.cfg))
    assert comparison["rules"] == {"improvement": False, "wins": False}
    git(fresh.repo, "add", f"{REPORTS}/comparison.json")
    git(fresh.repo, "commit", "-q", "-m", "comparison", "--", f"{REPORTS}/comparison.json")
    test = run_stage("test", **fresh.args(cfg=pipeline.cfg))
    decision = test["decision"]
    assert decision["method"] == "baseline"
    assert (decision["rules"]["improvement"], decision["rules"]["wins"]) == (False, False)
    assert isinstance(decision["rules"]["test"], bool)      # rule 3 is still reported
    assert decision["test_wape_model"] > decision["test_wape_baseline"]
    method = read_json(fresh.tmp / "crowding_method.json")
    assert method["method"] == "baseline"
    assert method["reports_sha256"] == {
        stage: file_sha(fresh.out / f"{stage}.json") for stage in STAGES}


@pytest.mark.parametrize("problem", ["changed", "untracked", "ignored"])
def test_a_stage_refuses_dirty_code_unless_allowed(fresh, problem):
    if problem == "changed":
        (fresh.repo / "crowding/model.py").write_text("x = 2\n")
    else:
        (fresh.repo / "crowding/sub").mkdir()
        (fresh.repo / "crowding/sub/extra.py").write_text("y = 1\n")
        if problem == "ignored":
            (fresh.repo / ".git/info/exclude").write_text("crowding/sub/\n")
            assert git(fresh.repo, "status", "--porcelain") == ""
    with pytest.raises(RuntimeError, match="dirty"):
        run_stage("selection", **fresh.args())
    assert fresh.forecasts == []
    with pytest.raises(Reached):
        run_stage("selection", **fresh.args(), allow_dirty=True)
    assert not (fresh.out / "selection.json").exists()


def test_a_stage_refuses_data_that_starts_before_history_start(fresh):
    fresh.cfg["history_start"] = "2025-11-02"
    with pytest.raises(ValueError, match="history_start"):
        run_stage("selection", **fresh.args())
    assert fresh.forecasts == []
    fresh.cfg["history_start"] = "2025-10-01"     # later data is fine
    with pytest.raises(Reached):
        run_stage("selection", **fresh.args())


@pytest.mark.parametrize("stage", STAGES)
def test_a_stage_needs_at_least_one_worker(fresh, stage, monkeypatch):
    opened = []
    monkeypatch.setattr(History, "until", classmethod(lambda cls, *a: opened.append(a)))
    with pytest.raises(ValueError, match="workers"):
        run_stage(stage, **fresh.args(workers=0))
    assert opened == [] and fresh.forecasts == []


def test_a_stage_refuses_an_unconfirmed_source_and_an_existing_report(fresh):
    fresh.cfg["source_contract"]["confirmed"] = False
    with pytest.raises(UnconfirmedSource):
        run_stage("selection", **fresh.args())
    fresh.cfg["source_contract"]["confirmed"] = True
    fresh.out.mkdir(parents=True)
    (fresh.out / "selection.json").write_text("{}\n")
    with pytest.raises(FileExistsError):
        run_stage("selection", **fresh.args())
    assert (fresh.out / "selection.json").read_text() == "{}\n"
    assert fresh.forecasts == []


@pytest.mark.parametrize("error", [BrokenProcessPool("a worker died"),
                                   ImportError("no module named prophet"),
                                   ValueError("something else")], ids=type)
def test_unexpected_errors_stop_the_whole_run_and_write_nothing(fresh, monkeypatch, error):
    # The first candidate works. The second raises: it is not removed, the run stops.
    def forecast(history, days, spec, cfg, workers=1):
        if spec.params["fourier_k"] == 2:
            raise error
        return fake_forecast(days, lambda day, station: 10.0)

    monkeypatch.setattr(station_methods, "forecast_stations", forecast)
    with pytest.raises(type(error)) as raised:
        run_stage("selection", **fresh.args())
    assert raised.value is error
    assert not fresh.out.exists() or list(fresh.out.iterdir()) == []


@pytest.mark.parametrize("where", ["stations", "shares"])
def test_a_failure_in_comparison_leaves_no_candidate_and_no_report(
        fresh, pipeline, monkeypatch, where):
    commit_report(fresh.repo, pipeline.out / "selection.json", "selection.json")
    if where == "stations":
        def forecast(*args, **kwargs):
            raise FitFailed("EM", "LinAlgError")
        monkeypatch.setattr(station_methods, "forecast_stations", forecast)
    else:
        monkeypatch.setattr(station_methods, "forecast_stations",
                            lambda history, days, *a, **k: fake_forecast(days, lambda d, s: 5.0))

        def shares(*args, **kwargs):
            raise NoShares("EM")
        monkeypatch.setattr(section_methods, "shares", shares)
    with pytest.raises(RuntimeError, match="no candidate"):
        run_stage("comparison", **fresh.args(cfg=pipeline.cfg))
    assert not (fresh.out / "comparison.json").exists()


@pytest.fixture(scope="module")
def actual_station_days(stage_data):
    days = History.until(stage_data, ACTUALS_CUTOFF).station_days()
    return {(row.service_date.date(), row.station): float(row.riders)
            for row in days.itertuples()}


@pytest.mark.parametrize("factors,chosen_k", [({1: 1.2, 2: 1.0}, 2), ({1: 1.1, 2: 1.1}, 1)])
def test_selection_picks_the_lowest_station_day_wape_and_ties_go_to_the_earlier(
        fresh, monkeypatch, actual_station_days, factors, chosen_k):
    def forecast(history, days, spec, cfg, workers=1):
        factor = factors[spec.params["fourier_k"]]
        return fake_forecast(days, lambda d, s: factor * actual_station_days.get((d, s), 0))

    monkeypatch.setattr(station_methods, "forecast_stations", forecast)
    report = run_stage("selection", **fresh.args())
    assert report["chosen"]["station_spec"]["params"]["fourier_k"] == chosen_k
    wapes = [c["station_day_wape"] for c in report["candidates"]["stations"]]
    assert wapes[chosen_k - 1] == min(wapes)
    if chosen_k == 2:
        assert wapes == [pytest.approx(20.0), 0.0]


def test_selection_removes_share_candidates_without_shares_and_breaks_ties_in_order(
        fresh, monkeypatch, actual_station_days):
    monkeypatch.setattr(station_methods, "forecast_stations", lambda history, days, *a, **k: (
        fake_forecast(days, lambda d, s: actual_station_days.get((d, s), 0))))
    real = section_methods.shares

    def shares(history, weeks, alpha, cfg):
        if (weeks, alpha) == (2, 0):
            raise NoShares("EM")
        return real(history, 4, 0, cfg)     # the same shares for every other candidate

    monkeypatch.setattr(section_methods, "shares", shares)
    report = run_stage("selection", **fresh.args())
    candidates = report["candidates"]["shares"]
    assert candidates[0]["removed"] == "no shares for riders from EM"
    assert candidates[0]["section_wape"] is None
    assert len({c["section_wape"] for c in candidates[1:]}) == 1
    assert (report["chosen"]["share_weeks"], report["chosen"]["share_alpha"]) == (2, 1)
    assert any("no shares for riders from EM" in w["warning"] for w in report["warnings"])


def test_selection_stops_when_every_candidate_fails(fresh, monkeypatch):
    def forecast(*args, **kwargs):
        raise FitFailed("CL", "LinAlgError")

    monkeypatch.setattr(station_methods, "forecast_stations", forecast)
    with pytest.raises(RuntimeError, match="no station candidate"):
        run_stage("selection", **fresh.args())
    assert not fresh.out.exists() or list(fresh.out.iterdir()) == []


# --- Code identity, .gitignore -------------------------------------------------


def test_untracked_python_under_crowding_counts_as_dirty(repo):
    head = git(repo, "rev-parse", "HEAD")
    clean = {"code_commit": head, "dirty": False, "tracked_changes": False,
             "untracked_code": False}
    assert run_identity(repo) == clean
    (repo / "loose.py").write_text("z = 1\n")             # not under crowding/
    (repo / "crowding/notes.txt").write_text("hello\n")   # not Python
    assert untracked_code(repo) is False
    assert run_identity(repo) == clean
    (repo / "crowding/deeper").mkdir()
    (repo / "crowding/deeper/new.py").write_text("y = 1\n")
    assert untracked_code(repo) is True
    assert run_identity(repo) == {**clean, "dirty": True, "untracked_code": True}
    assert code_identity(repo) == {"commit": head, "dirty": True}
    (repo / ".git/info/exclude").write_text("crowding/deeper/\n")    # ignored still counts
    assert untracked_code(repo) is True
    assert code_identity(repo) == {"commit": head, "dirty": True}
    (repo / "crowding/deeper/new.py").unlink()
    (repo / "crowding/model.py").write_text("x = 2\n")
    assert run_identity(repo) == {**clean, "dirty": True, "tracked_changes": True}


def test_gitignore_lets_only_crowding_reports_be_committed(tmp_path):
    repo = make_repo(tmp_path / "repo", {".gitignore": Path(".gitignore").read_text()})
    names = ["evaluation/outputs/crowding/selection.json",
             "evaluation/outputs/crowding/replay-2026-12.json",
             "evaluation/outputs/crowding/replay-2026-12-stations.parquet",
             "evaluation/outputs/crowding/sub/a.json",
             "evaluation/outputs/benchmark.json",
             "evaluation/outputs/interval_study/cache.parquet",
             "evaluation/outputs/crowding.json"]
    for name in names:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("{}\n")
    listed = git(repo, "ls-files", "--others", "--exclude-standard").splitlines()
    assert sorted(listed) == ["evaluation/outputs/crowding/replay-2026-12.json",
                              "evaluation/outputs/crowding/selection.json"]


# --- Replay ----------------------------------------------------------------------


def replay_args(pipeline, out, **changes):
    return {"data": pipeline.data, "network": SMALL_NETWORK, "method": pipeline.method,
            "out": out, "cfg": pipeline.cfg, **changes}


def method_as(pipeline, tmp_path, kind):
    path = tmp_path / f"method-{kind}.json"
    path.write_text(json.dumps({**read_json(pipeline.method), "method": kind}))
    return path


def unexpected(name):
    def called(*args, **kwargs):
        raise AssertionError(f"{name} was called")
    return called


def config_with(pipeline, path, **changes):
    """The pipeline's config with `changes`, written to `path` (replay reads any path)."""
    return write_config(path, {**yaml.safe_load(Path(pipeline.cfg).read_text()), **changes})


@pytest.mark.parametrize("kind", ["stations", "baseline"])
def test_replay_waits_only_for_a_month_with_no_file(pipeline, tmp_path, kind):
    """Task 15: December from October's cutoff, before December's file exists."""
    out = tmp_path / "replay"
    method = method_as(pipeline, tmp_path, kind)
    assert not (pipeline.data / "trips/2026-12.parquet").exists()
    # M1: a replay waiting for data computes no thresholds, so they can't stop it.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(table_module, "thresholds", unexpected("thresholds"))
        report = replay("2026-12", date(2026, 10, 31),
                        **replay_args(pipeline, out, method=method))
    assert report["kind"] == "backtest"
    assert (report["status"], report["scores"]) == ("waiting for data", None)
    assert report["label_match"] is None
    assert report["method"] == kind
    assert sorted(p.name for p in out.iterdir()) == [
        "replay-2026-12-sections.parquet", "replay-2026-12-stations.parquet",
        "replay-2026-12.json"]
    assert read_json(out / "replay-2026-12.json") == report
    stations = pd.read_parquet(out / "replay-2026-12-stations.parquet")
    assert len(stations) == 31 * len(STATIONS)
    assert report["inputs"]["network_sha256"] == NETWORK_SHA
    assert report["inputs"]["method_sha256"] == file_sha(method)
    assert set(report["inputs"]["data_files"]) == {
        "meta.json", *[f"trips/{m}.parquet" for m in DATA_MONTHS]}
    if kind == "baseline":
        cfg = small_config()
        history = History.until(pipeline.data, date(2026, 10, 31))
        expected = baseline_sections(history, month_days("2026-12"),
                                     report["settings"]["baseline_days"],
                                     load_network(SMALL_NETWORK), cfg)
        pd.testing.assert_frame_equal(
            pd.read_parquet(out / "replay-2026-12-sections.parquet"), expected)


@pytest.mark.parametrize("kind", ["stations", "baseline"])
def test_replay_scores_a_month_from_its_own_file_like_the_test_stage(pipeline, tmp_path, kind):
    """I1 (R59): October's file is the last one, so October's open last day is left out,
    exactly as the test stage left it out. The forecast is the test stage's October."""
    out = tmp_path / "replay"
    method = method_as(pipeline, tmp_path, kind)
    assert not (pipeline.data / "trips/2026-11.parquet").exists()
    report = replay("2026-10", date(2026, 8, 31), **replay_args(pipeline, out, method=method))
    assert (report["kind"], report["status"], report["method"]) == ("backtest", "scored", kind)
    scores = report["scores"]
    assert scores["days_covered"] == 30
    assert (scores["first_day"], scores["last_day"]) == ("2026-10-01", "2026-10-30")
    assert scores["left_out"] == ["2026-10-31"]
    assert set(report["inputs"]["data_files"]) == {
        "meta.json", *[f"trips/{m}.parquet" for m in DATA_MONTHS]}
    assert ("od_hour" in scores) == (kind == "stations")
    test = read_json(pipeline.out / "test.json")
    for level in ("station_day", "section"):
        october = test["scores"][kind][level]["by_month"][1]
        assert october["month"] == "2026-10"
        for key in ("abs_err", "actual", "forecast"):
            assert scores[level][key] == october[key], (level, key)
    # Labels too: the same forecast, the same cutoff's thresholds, the same cells.
    october = test["label_match"][kind]["by_month"][1]
    assert report["label_match"] == {**{k: october[k] for k in ("matched", "cells", "share")},
                                     "by_month": [october]}
    # The forecast itself covers the whole month.
    assert (report["forecast"]["first_day"], report["forecast"]["last_day"]) == (
        "2026-10-01", "2026-10-31")


def test_a_waiting_replay_is_not_stopped_by_a_bad_disruption_entry(pipeline, tmp_path):
    """M1: thresholds are only for scoring, so a replay with nothing to score skips them."""
    cfg = config_with(pipeline, tmp_path / "bad.yaml", disruptions=[{"date": "August 4"}])
    method = method_as(pipeline, tmp_path, "baseline")
    report = replay("2026-12", date(2026, 10, 31),
                    **replay_args(pipeline, tmp_path / "replay", method=method, cfg=cfg))
    assert (report["status"], report["label_match"]) == ("waiting for data", None)


@pytest.mark.parametrize("kind", ["stations", "baseline"])
def test_a_threshold_failure_stops_a_replay_before_any_forecast(
        pipeline, tmp_path, monkeypatch, kind):
    """M1: as in the stages, thresholds come before the forecast, so a failure there
    costs no fitting and leaves no files."""
    def failing(history, network, cfg):
        raise ValueError("thresholds failed")

    monkeypatch.setattr(table_module, "thresholds", failing)
    for module, name in ((station_methods, "forecast_stations"),
                         (station_methods, "baseline_stations"),
                         (section_methods, "baseline_sections")):
        monkeypatch.setattr(module, name, unexpected(name))
    out = tmp_path / "replay"
    with pytest.raises(ValueError, match="thresholds failed"):
        replay("2026-10", date(2026, 8, 31), **replay_args(
            pipeline, out, method=method_as(pipeline, tmp_path, kind)))
    assert not out.exists()


def test_a_disruption_in_the_target_month_changes_no_replay_score(pipeline, tmp_path):
    """M3: disruptions leave days out of the thresholds only. The thresholds come from
    weeks before the cutoff, so a disrupted target day changes neither the scores nor
    the label match."""
    storm = date(2026, 10, 14)
    cfg = config_with(pipeline, tmp_path / "storm.yaml", disruptions=[
        {"date": storm, "reason": "made up", "source": "test"}])
    method = method_as(pipeline, tmp_path, "baseline")
    reports = [replay("2026-10", date(2026, 8, 31), **replay_args(
        pipeline, tmp_path / name, method=method, cfg=config))
        for name, config in (("normal", pipeline.cfg), ("storm", cfg))]
    normal, disrupted = reports
    assert normal["inputs"]["config_sha256"] != disrupted["inputs"]["config_sha256"]
    assert normal["scores"]["first_day"] <= storm.isoformat() <= normal["scores"]["last_day"]
    assert storm.isoformat() not in disrupted["scores"]["left_out"]
    assert disrupted["scores"] == normal["scores"]
    assert disrupted["label_match"] == normal["label_match"] is not None


def test_replay_never_reads_the_month_after_its_target(pipeline, tmp_path):
    """I1 (R59): September is scored from files up to September's alone, even though
    October's is stored, so its last day stays open."""
    out = tmp_path / "replay"
    method = method_as(pipeline, tmp_path, "baseline")
    report = replay("2026-09", date(2026, 7, 31), **replay_args(pipeline, out, method=method))
    scores = report["scores"]
    assert (scores["days_covered"], scores["left_out"]) == (29, ["2026-09-30"])
    assert (scores["first_day"], scores["last_day"]) == ("2026-09-01", "2026-09-29")
    assert "trips/2026-10.parquet" not in report["inputs"]["data_files"]
    assert "trips/2026-09.parquet" in report["inputs"]["data_files"]


def test_replay_days_leave_out_only_the_targets_last_day(roots):
    days_through = evaluate_module._replay_days
    calendar = History.until(roots["calendar"], date(2026, 9, 30))
    assert days_through("2026-09", calendar) == _days(date(2026, 9, 1), date(2026, 9, 29))
    service = History.until(roots["service"], date(2026, 9, 30))
    assert days_through("2026-09", service) == month_days("2026-09")
    with pytest.raises(ValueError):     # more than the last day is missing
        days_through("2026-09", History.until(roots["calendar"], date(2026, 9, 15)))
    with pytest.raises(ValueError):     # before the first stored day
        days_through("2026-07", calendar)


def test_a_replay_whose_report_fails_leaves_no_files(pipeline, tmp_path, monkeypatch):
    """M8: the report's bytes are made before any file is created."""
    out = tmp_path / "replay"
    method = method_as(pipeline, tmp_path, "baseline")
    monkeypatch.setattr(evaluate_module, "_now", lambda: float("nan"))
    with pytest.raises(ValueError):
        replay("2026-12", date(2026, 10, 31), **replay_args(pipeline, out, method=method))
    assert not out.exists() or list(out.iterdir()) == []
    monkeypatch.undo()
    replay("2026-12", date(2026, 10, 31), **replay_args(pipeline, out, method=method))
    assert len(list(out.iterdir())) == 3       # so a rerun works


def test_replay_refuses_a_wrong_cutoff_a_different_network_and_existing_files(
        pipeline, tmp_path):
    out = tmp_path / "replay"
    with pytest.raises(ValueError, match="cutoff"):
        replay("2026-12", date(2026, 11, 30), **replay_args(pipeline, out))
    toy = Path("tests/fixtures/crowding/toy_network.json")
    with pytest.raises(ValueError, match="network"):
        replay("2026-12", date(2026, 10, 31), **replay_args(pipeline, out, network=toy))
    assert not out.exists()
    out.mkdir()
    (out / "replay-2026-10-sections.parquet").write_bytes(b"x")
    with pytest.raises(FileExistsError):
        replay("2026-10", date(2026, 8, 31), **replay_args(pipeline, out))
    assert sorted(p.name for p in out.iterdir()) == ["replay-2026-10-sections.parquet"]


# --- The command line --------------------------------------------------------------


def test_the_command_line_passes_its_flags_on(monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(evaluate_module, "run_stage",
                        lambda stage, **kw: seen.update(stage=stage, **kw) or {})
    assert main(["comparison", "--data", "d", "--network", "n.json", "--out", "o",
                 "--workers", "4"]) == 0
    assert seen == {"stage": "comparison", "data": Path("d"), "network": Path("n.json"),
                    "out": Path("o"), "workers": 4, "cfg": Path("configs/crowding.yaml")}
    seen.clear()
    # R58: 4 workers unless told otherwise.
    assert main(["test", "--data", "d", "--network", "n.json", "--out", "o"]) == 0
    assert seen["workers"] == 4
    assert main(["test", "--data", "d", "--network", "n.json", "--out", "o",
                 "--workers", "2"]) == 0
    assert seen["workers"] == 2
    seen.clear()
    monkeypatch.setattr(evaluate_module, "replay",
                        lambda target, cutoff, **kw: seen.update(
                            target=target, cutoff=cutoff, **kw) or {"status": "scored"})
    assert main(["replay", "--target", "2026-12", "--cutoff", "2026-10-31", "--data", "d",
                 "--network", "n.json", "--method", "m.json", "--out", "o",
                 "--config", "c.yaml"]) == 0
    assert seen == {"target": "2026-12", "cutoff": date(2026, 10, 31), "data": Path("d"),
                    "network": Path("n.json"), "method": Path("m.json"), "out": Path("o"),
                    "cfg": Path("c.yaml")}
    for extra in (["--force"], ["--allow-dirty"]):
        with pytest.raises(SystemExit):
            main(["test", "--data", "d", "--network", "n", "--out", "o", "--workers", "1",
                  *extra])


def test_the_command_line_shows_no_tracebacks_or_library_messages(monkeypatch, capsys):
    def library_failure(stage, **kwargs):
        raise ValueError("row 7 has 1234 riders")     # raised outside crowding

    monkeypatch.setattr(evaluate_module, "run_stage", library_failure)
    args = ["selection", "--data", "d", "--network", "n", "--out", "o", "--workers", "1"]
    assert main(args) == 1
    err = capsys.readouterr().err
    assert "ValueError" in err
    assert "1234" not in err and "Traceback" not in err

    monkeypatch.setattr(evaluate_module, "run_stage",
                        lambda stage, **kwargs: require_confirmed({}))
    assert main(args) == 1
    err = capsys.readouterr().err
    assert "UnconfirmedSource" in err and "confirm the real files first" in err
    assert "Traceback" not in err


def test_the_module_runs_from_the_command_line():
    done = subprocess.run([sys.executable, "-m", "crowding.evaluate", "--help"],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0
    for name in (*STAGES, "replay"):
        assert name in done.stdout
    workers = subprocess.run([sys.executable, "-m", "crowding.evaluate", "test", "--help"],
                             capture_output=True, text=True, check=False)
    assert workers.returncode == 0
    text = " ".join(workers.stdout.split())
    assert "default 4" in text and "projected, not measured" in text

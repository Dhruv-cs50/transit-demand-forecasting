"""Scoring, the ship rule, report guards and periods for the crowding evaluation.

All ridership here is made up. Section values from trips are reconstructed, not measured.
"""
import dataclasses
import hashlib
import json
import math
import os
import subprocess
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from crowding.contract import cutoff_for, load_config, month_days
from crowding.evaluate import (
    ACTUALS_CUTOFF,
    Decision,
    bias,
    code_identity,
    month_totals,
    od_errors,
    outside_share,
    paired_months,
    require_committed,
    scored_days,
    section_errors,
    ship_decision,
    stage_months,
    station_errors,
    wape,
    write_report,
)
from crowding.network import load_network
from crowding.source import DATE_DTYPE, STATION_DTYPE, TRIP_COLUMNS, History, write_months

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
    (repo / "crowding/new.py").write_text("untracked\n")      # untracked: not counted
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

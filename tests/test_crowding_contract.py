from datetime import date, timedelta

import numpy as np
import pytest

from crowding.contract import (
    UnconfirmedSource,
    cutoff_for,
    day_type,
    is_other_holiday,
    is_sunday_service,
    load_config,
    month_days,
    other_holidays,
    require_confirmed,
    service_slot,
    wape_pct,
)


def test_service_day_starts_at_three_am():
    assert service_slot(date(2026, 12, 1), 2, "calendar") == (date(2026, 11, 30), 26)
    assert service_slot(date(2026, 12, 1), 3, "calendar") == (date(2026, 12, 1), 3)
    assert service_slot(date(2026, 12, 1), 0, "service") == (date(2026, 12, 1), 24)


def test_service_slot_rejects_bad_input():
    for hour in (-1, 24):
        for meaning in ("calendar", "service"):
            with pytest.raises(ValueError):
                service_slot(date(2026, 12, 1), hour, meaning)
    with pytest.raises(ValueError):
        service_slot(date(2026, 12, 1), 5, "local")


def test_autumn_clock_change_repeated_hour_is_one_slot():
    # 2026-11-01: 1 AM happens twice but the source has one wall-clock hour 1.
    assert service_slot(date(2026, 11, 1), 1, "calendar") == (date(2026, 10, 31), 25)
    slots = [service_slot(date(2026, 11, 1), h, "calendar") for h in range(24)]
    assert len(set(slots)) == 24


def test_spring_clock_change_missing_hour_stays_empty():
    # 2026-03-08: 2 AM does not exist, so service day 03-07 never gets hour 26.
    slots = {service_slot(date(2026, 3, 8), h, "calendar") for h in range(24) if h != 2}
    assert (date(2026, 3, 7), 26) not in slots
    assert (date(2026, 3, 7), 25) in slots and (date(2026, 3, 8), 3) in slots
    assert len(slots) == 23


def test_month_ahead_cutoffs():
    assert cutoff_for("2026-12") == date(2026, 10, 31)
    assert cutoff_for("2027-01") == date(2026, 11, 30)


def test_fixed_periods_do_not_overlap():
    p = load_config()["periods"]
    assert p == {"selection": ["2024-07", "2025-06"], "gap": ["2025-07", "2025-07"],
                 "comparison": ["2025-08", "2026-07"], "test": ["2026-08", "2026-10"]}
    assert cutoff_for("2025-08") == date(2025, 6, 30)


def test_month_days():
    days = month_days("2028-02")
    assert days[0] == date(2028, 2, 1) and days[-1] == date(2028, 2, 29)
    assert len(days) == 29


def test_wape_keeps_zero_rows():
    assert wape_pct(np.array([0.0, 100.0]), np.array([10.0, 100.0])) == 10.0


def test_wape_rejects_bad_input():
    with pytest.raises(ValueError):
        wape_pct(np.array([1.0, np.nan]), np.array([1.0, 1.0]))
    with pytest.raises(ValueError):
        wape_pct(np.array([1.0, 1.0]), np.array([1.0, np.nan]))
    with pytest.raises(ValueError):
        wape_pct(np.array([1.0, 2.0]), np.array([1.0]))
    with pytest.raises(ValueError):
        wape_pct(np.array([0.0, 0.0]), np.array([1.0, 1.0]))


def test_unconfirmed_source_is_refused():
    with pytest.raises(UnconfirmedSource):
        require_confirmed({"source_contract": {"confirmed": False}})
    require_confirmed({"source_contract": {"confirmed": True}})


def test_config_contract_is_unconfirmed_with_candidates():
    cfg = load_config()
    assert cfg["source_contract"] == {
        "confirmed": False, "hour_meaning": "exit", "date_meaning": "calendar",
        "columns": ["date", "hour", "origin", "destination", "riders"],
        "has_header": False}
    assert cfg["history_start"] == "2022-01-01"
    assert (cfg["transfer_minutes"], cfg["stale_days"], cfg["disruptions"]) == (5, 62, [])
    assert cfg["candidates"]["share_weeks"] == [8, 12, 26]


def test_christmas_is_sunday_holiday_and_veterans_day_2026_is_weekday():
    cfg = load_config()
    assert day_type(date(2026, 12, 25), cfg) == "sunday_holiday"  # a Friday
    assert is_sunday_service(date(2026, 12, 25), cfg)
    assert day_type(date(2026, 11, 11), cfg) == "weekday"
    assert not is_sunday_service(date(2026, 11, 11), cfg)
    assert is_other_holiday(date(2026, 11, 11), cfg)
    assert not is_other_holiday(date(2026, 12, 25), cfg)


def test_sunday_service_holiday_dates_for_2026():
    cfg = load_config()
    expected = {date(2026, 1, 1), date(2026, 5, 25), date(2026, 7, 4),
                date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25)}
    got = {d for d in month_days("2026-01") + month_days("2026-05") + month_days("2026-07")
           + month_days("2026-09") + month_days("2026-11") + month_days("2026-12")
           if is_sunday_service(d, cfg)}
    assert got == expected
    assert day_type(date(2026, 7, 4), cfg) == "sunday_holiday"  # a Saturday, actual date


def test_ordinary_day_types():
    cfg = load_config()
    assert day_type(date(2026, 12, 2), cfg) == "weekday"
    assert day_type(date(2026, 12, 5), cfg) == "saturday"
    assert day_type(date(2026, 12, 6), cfg) == "sunday_holiday"
    assert not is_sunday_service(date(2026, 12, 6), cfg)


def test_other_holidays_agrees_with_the_single_day_check():
    cfg = load_config()
    first, last = date(2021, 12, 1), date(2029, 1, 31)
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    assert other_holidays(first, last, cfg) == {d for d in days if is_other_holiday(d, cfg)}


def test_observed_holidays_on_a_friday_are_other_holidays():
    cfg = load_config()
    # July 4, 2026 and January 1, 2028 are Saturdays. The second is observed in the year before.
    for day in (date(2026, 7, 3), date(2027, 12, 31)):
        assert is_other_holiday(day, cfg)
        assert day in other_holidays(date(2026, 1, 1), date(2027, 12, 31), cfg)
        assert day_type(day, cfg) == "weekday"

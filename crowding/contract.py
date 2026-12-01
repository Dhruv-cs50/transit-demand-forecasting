"""Source-file contract, calendar rules and shared metrics for BART crowding estimates."""
from __future__ import annotations

import calendar
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
import yaml
from pandas.tseries.holiday import USFederalHolidayCalendar

SERVICE_DAY_START_HOUR = 3


class UnconfirmedSource(RuntimeError):
    """The source file format has not been confirmed against real files."""


def load_config(path: Path = Path("configs/crowding.yaml")) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def require_confirmed(cfg: dict) -> None:
    if cfg.get("source_contract", {}).get("confirmed") is not True:
        raise UnconfirmedSource("source_contract.confirmed is not true; confirm the real files first")


def service_slot(day: date, hour: int, date_meaning: Literal["calendar", "service"]) -> tuple[date, int]:
    """Map a source (date, wall-clock hour) to (service date, service hour 3..26).

    Hours are wall-clock, so a repeated autumn hour is one slot and a skipped
    spring hour is simply never produced.
    """
    if date_meaning not in ("calendar", "service"):
        raise ValueError(f"unknown date_meaning: {date_meaning!r}")
    if not 0 <= hour <= 23:
        raise ValueError(f"hour must be 0..23, got {hour}")
    if hour >= SERVICE_DAY_START_HOUR:
        return day, hour
    if date_meaning == "calendar":
        return day - timedelta(days=1), hour + 24
    return day, hour + 24


def _rule_date(rule: dict, year: int) -> date:
    if rule["rule"] == "fixed":
        return date(year, rule["month"], rule["day"])
    if rule["rule"] == "nth_weekday":
        last = calendar.monthrange(year, rule["month"])[1]
        days = [date(year, rule["month"], d) for d in range(1, last + 1)]
        matches = [d for d in days if d.weekday() == rule["weekday"]]
        return matches[rule["nth"] - 1] if rule["nth"] > 0 else matches[rule["nth"]]
    raise ValueError(f"unknown holiday rule: {rule['rule']!r}")


def is_sunday_service(day: date, cfg: dict) -> bool:
    """True on the listed holidays only, not on ordinary Sundays."""
    return any(_rule_date(r, day.year) == day for r in cfg["holidays"]["sunday_service"])


def other_holidays(start: date, end: date, cfg: dict) -> set[date]:
    """US federal holidays (observed dates) from `start` to `end`, inclusive, that do
    not run Sunday service. For many days, this is much faster than `is_other_holiday`."""
    federal = USFederalHolidayCalendar().holidays(start=pd.Timestamp(start),
                                                  end=pd.Timestamp(end))
    return {stamp.date() for stamp in federal if not is_sunday_service(stamp.date(), cfg)}


def is_other_holiday(day: date, cfg: dict) -> bool:
    """US federal holiday (observed date) that does not run Sunday service."""
    return day in other_holidays(day, day, cfg)


def day_type(day: date, cfg: dict) -> Literal["weekday", "saturday", "sunday_holiday"]:
    if is_sunday_service(day, cfg) or day.weekday() == 6:
        return "sunday_holiday"
    return "saturday" if day.weekday() == 5 else "weekday"


def _parse_month(month: str) -> tuple[int, int]:
    year, mon = month.split("-")
    return int(year), int(mon)


def cutoff_for(month: str) -> date:
    """Last day of month M-2: the latest data a forecast for month M may use."""
    year, mon = _parse_month(month)
    mon -= 2
    if mon < 1:
        mon += 12
        year -= 1
    return date(year, mon, calendar.monthrange(year, mon)[1])


def month_days(month: str) -> list[date]:
    year, mon = _parse_month(month)
    return [date(year, mon, d) for d in range(1, calendar.monthrange(year, mon)[1] + 1)]


def wape_pct(actual: np.ndarray, forecast: np.ndarray) -> float:
    """Weighted absolute percentage error; zero-actual rows still count."""
    actual = np.asarray(actual, dtype=float)
    forecast = np.asarray(forecast, dtype=float)
    if actual.shape != forecast.shape:
        raise ValueError(f"shape mismatch: {actual.shape} vs {forecast.shape}")
    if np.isnan(actual).any() or np.isnan(forecast).any():
        raise ValueError("NaN in actual or forecast")
    total = actual.sum()
    if total == 0:
        raise ValueError("actual total is zero")
    return float(np.abs(actual - forecast).sum() / total * 100.0)

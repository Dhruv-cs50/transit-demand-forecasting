"""
tests/test_growth_flag_check.py
───────────────────────────────
The growth-change flag (scripts/growth_flag_check.py) on synthetic stores.

    uv run pytest tests/test_growth_flag_check.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from growth_flag_check import (  # noqa: E402
    ORIGIN,
    flag_stations,
    growth_change,
    station_wape,
    yoy_growth,
)

# Same shape as the real store: 2019, then a gap, then 2022-01 .. 2025-12.
MONTHS = list(pd.date_range("2019-01-01", "2019-12-01", freq="MS")) + \
    list(pd.date_range("2022-01-01", "2025-12-01", freq="MS"))


def _store(n_stations: int = 10, fast: str | None = None) -> pd.DataFrame:
    """Every station grows 5 % a year. Station `fast` grows 5 % a year until
    2025-03 and 30 % a year from 2025-04 on (its growth speeds up)."""
    rows = []
    for i in range(n_stations):
        sid = f"S{i}"
        level = 1000.0 * (i + 1)
        for ts in MONTHS:
            years = (ts.year - 2019) + (ts.month - 1) / 12
            value = level * 1.05 ** years
            if sid == fast and ts >= pd.Timestamp("2025-04-01"):
                # 30 % above the same month a year earlier, instead of 5 %.
                year_ago = ts - pd.DateOffset(months=12)
                years_ago = (year_ago.year - 2019) + (year_ago.month - 1) / 12
                value = level * 1.05 ** years_ago * 1.30
            rows.append({"station_id": sid, "timestamp": ts, "ridership": value})
    return pd.DataFrame(rows)


def test_yoy_is_joined_by_date_not_by_row():
    g = yoy_growth(_store(n_stations=1))
    # 2022 months have no 2021 month, so no YoY for them. A row shift of 12
    # would have paired 2022-01 with 2019-01 instead.
    assert g["timestamp"].min() == pd.Timestamp("2023-01-01")
    assert np.allclose(g["yoy"], 0.05)


def test_steady_growth_has_zero_change():
    t = growth_change(_store())
    assert np.allclose(t["recent_yoy_pp"], 5.0)
    assert np.allclose(t["prior_yoy_pp"], 5.0)
    assert np.allclose(t["change_pp"], 0.0)


def test_station_whose_growth_speeds_up_is_flagged():
    t = growth_change(_store(fast="S3"))
    assert t.loc["S3", "change_pp"] == pytest.approx(25.0)  # 30 % - 5 %
    flags = flag_stations(t["change_pp"])
    assert list(flags.index[flags["flagged"]]) == ["S3"]


def test_flag_rule_is_two_sd_from_the_mean():
    changes = pd.Series([0.0] * 9 + [10.0], index=[f"S{i}" for i in range(10)])
    f = flag_stations(changes)
    expected_z = (10.0 - 1.0) / changes.std(ddof=1)
    assert f.loc["S9", "z"] == pytest.approx(expected_z)
    assert f["flagged"].sum() == 1 and f.loc["S9", "flagged"]


def test_no_data_after_the_origin_is_used():
    store = _store(fast="S3")
    before = growth_change(store)
    changed = store.copy()
    after_origin = changed["timestamp"] > ORIGIN
    changed.loc[after_origin, "ridership"] *= 7.0  # wildly different future
    pd.testing.assert_frame_equal(before, growth_change(changed))


def test_missing_month_in_a_window_raises():
    store = _store()
    store = store[~((store["station_id"] == "S1") & (store["timestamp"] == pd.Timestamp("2024-06-01")))]
    with pytest.raises(ValueError, match="S1"):
        growth_change(store)


def test_station_wape_by_hand():
    actuals = pd.DataFrame({
        "station_id": ["A", "A", "B", "B"],
        "timestamp": pd.to_datetime(["2025-07-01", "2025-08-01"] * 2),
        "ridership": [100.0, 100.0, 50.0, 50.0],
    })
    forecasts = pd.DataFrame({
        "station_id": ["A", "A", "B", "B"],
        "month": ["2025-07", "2025-08"] * 2,
        "p50": [90.0, 120.0, -5.0, 50.0],  # B's -5 clips to 0
    })
    w = station_wape(forecasts, actuals)
    assert w["A"] == pytest.approx(100 * 30 / 200)
    assert w["B"] == pytest.approx(100 * 50 / 100)

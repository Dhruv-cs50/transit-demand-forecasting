"""
scripts/growth_flag_check.py
────────────────────────────
Would a simple "growth is changing fast" flag, computed only from data up to the
forecast origin, have pointed at the stations SARIMA later missed most?

This tests the report's Recommendation 2 ("flag stations whose growth is
changing fast, such as Pittsburg Center (PC) and Downtown Berkeley (BK), for
manual review").

The rule was fixed (and committed) before it was run on the real data:

  1. YoY growth of a station in month t = ridership(t) / ridership(t - 12 months) - 1.
     The previous year's month is found by date, not by row position: the store
     jumps from 2019-12 to 2022-01, so "12 rows back" would be the wrong month.
  2. recent = mean YoY growth over the 3 months ending at the origin (Apr-Jun 2025).
     prior  = mean YoY growth over the 12 months before those (Apr 2024 - Mar 2025).
     change = recent - prior, in percentage points.
  3. Flag a station when its change is more than 2 standard deviations away
     from the mean change of all 50 stations.

Only rows with timestamp <= the origin (2025-06-01) are used to compute the flag.

Then, separately, it reads SARIMA's Jul-Dec 2025 forecasts
(website/data/forecasts_sarima.json), scores each station by its own WAPE
(sum |actual - forecast| / sum actual over the 6 months), and lists the 5
stations with the largest WAPE, so the JSON shows whether the flag would have
caught them.

Writes docs/growth_flag_check.json.

Usage (from the repo root):
    uv run python scripts/growth_flag_check.py
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
STORE = ROOT / "data" / "processed" / "feature_store.parquet"
FORECASTS = ROOT / "website" / "data" / "forecasts_sarima.json"
OUT = ROOT / "docs" / "growth_flag_check.json"

# ── The rule (fixed before looking at the result) ──────────────────────────────
ORIGIN = pd.Timestamp("2025-06-01")  # last month the forecaster could see
RECENT_MONTHS = 3
PRIOR_MONTHS = 12
N_SD = 2.0
TOP_N_ERRORS = 5
STATIONS_OF_INTEREST = ["BK", "PC"]  # named in Recommendation 2


def yoy_growth(df: pd.DataFrame) -> pd.DataFrame:
    """
    One row per (station, month) that has the same month a year earlier:
    columns station_id, timestamp, yoy (a fraction, 0.05 = +5 %).

    The year-earlier value is joined on the date (timestamp - 12 months), so a
    gap in the data (2020-2021 are missing) can never pair the wrong months.
    """
    now = df[["station_id", "timestamp", "ridership"]]
    year_ago = now.rename(columns={"ridership": "ridership_year_ago"})
    year_ago = year_ago.assign(timestamp=year_ago["timestamp"] + pd.DateOffset(months=12))
    both = now.merge(year_ago, on=["station_id", "timestamp"], how="inner")
    both["yoy"] = both["ridership"] / both["ridership_year_ago"] - 1
    return both[["station_id", "timestamp", "yoy"]]


def growth_change(df: pd.DataFrame, origin: pd.Timestamp = ORIGIN) -> pd.DataFrame:
    """
    Per station: recent and prior mean YoY growth and their difference, all in
    percentage points. Uses only rows with timestamp <= origin.
    """
    seen = df[df["timestamp"] <= origin]  # nothing after the origin is used
    g = yoy_growth(seen)

    recent_start = origin - pd.DateOffset(months=RECENT_MONTHS - 1)       # 2025-04
    prior_end = recent_start - pd.DateOffset(months=1)                     # 2025-03
    prior_start = prior_end - pd.DateOffset(months=PRIOR_MONTHS - 1)       # 2024-04

    in_recent = (g["timestamp"] >= recent_start) & (g["timestamp"] <= origin)
    in_prior = (g["timestamp"] >= prior_start) & (g["timestamp"] <= prior_end)

    recent = g[in_recent].groupby("station_id")["yoy"].agg(["mean", "size"])
    prior = g[in_prior].groupby("station_id")["yoy"].agg(["mean", "size"])

    # Every station must have every month of both windows; otherwise the
    # averages would cover different months and not be comparable.
    stations = pd.Index(sorted(seen["station_id"].unique()), name="station_id")
    recent, prior = recent.reindex(stations), prior.reindex(stations)
    short = stations[(recent["size"] != RECENT_MONTHS) | (prior["size"] != PRIOR_MONTHS)]
    if len(short):
        raise ValueError(f"missing YoY months for station(s): {list(short)}")

    out = pd.DataFrame({
        "recent_yoy_pp": 100 * recent["mean"],
        "prior_yoy_pp": 100 * prior["mean"],
    })
    out["change_pp"] = out["recent_yoy_pp"] - out["prior_yoy_pp"]
    return out


def flag_stations(changes: pd.Series, n_sd: float = N_SD) -> pd.DataFrame:
    """z = (change - mean) / SD across stations; flagged when |z| > n_sd."""
    z = (changes - changes.mean()) / changes.std(ddof=1)
    return pd.DataFrame({"z": z, "flagged": z.abs() > n_sd})


def station_wape(forecasts: pd.DataFrame, actuals: pd.DataFrame) -> pd.Series:
    """
    Each station's WAPE % over the scored months:
    100 * sum |actual - max(p50, 0)| / sum actual.
    `forecasts` has station_id, month ("YYYY-MM"), p50; `actuals` has
    station_id, timestamp, ridership.
    """
    a = actuals.assign(month=actuals["timestamp"].dt.strftime("%Y-%m"))
    m = forecasts.merge(a[["station_id", "month", "ridership"]], on=["station_id", "month"], how="left")
    if m["ridership"].isna().any():
        raise ValueError("a forecast month has no actual in the store")
    m["abs_err"] = (m["ridership"] - m["p50"].clip(lower=0)).abs()
    s = m.groupby("station_id")[["abs_err", "ridership"]].sum()
    return 100 * s["abs_err"] / s["ridership"]


def main() -> int:
    df = pd.read_parquet(STORE)
    df["timestamp"] = pd.to_datetime(df["timestamp"])

    # 1. The flag, from data up to the origin only.
    table = growth_change(df, ORIGIN)
    table = table.join(flag_stations(table["change_pp"]))
    flagged = sorted(table.index[table["flagged"]])
    rank_by_abs_z = table["z"].abs().rank(ascending=False, method="min").astype(int)

    # 2. What actually went wrong in Jul-Dec 2025 (after the origin).
    forecasts = pd.DataFrame(json.loads(FORECASTS.read_text()))
    wape = station_wape(forecasts, df)
    worst = list(wape.sort_values(ascending=False).head(TOP_N_ERRORS).index)
    table["test_wape_pct"] = wape

    result = {
        "rule": (
            f"YoY growth = ridership(t) / ridership(t - 12 months) - 1, joined by date. "
            f"recent = mean YoY over the {RECENT_MONTHS} months ending {ORIGIN:%Y-%m}; "
            f"prior = mean YoY over the {PRIOR_MONTHS} months before that; "
            f"change = recent - prior (percentage points). "
            f"Flag when |change - mean change| > {N_SD:g} SD across the 50 stations. "
            f"Only data with timestamp <= {ORIGIN:%Y-%m} is used."
        ),
        "origin": f"{ORIGIN:%Y-%m}",
        "mean_change_pp": round(float(table["change_pp"].mean()), 3),
        "sd_change_pp": round(float(table["change_pp"].std(ddof=1)), 3),
        "flagged": flagged,
        "stations_of_interest": {
            s: {
                "flagged": bool(table.loc[s, "flagged"]),
                "change_pp": round(float(table.loc[s, "change_pp"]), 2),
                "z": round(float(table.loc[s, "z"]), 2),
                "rank_by_abs_z_of_50": int(rank_by_abs_z[s]),
            }
            for s in STATIONS_OF_INTEREST
        },
        "test_window": {
            "months": "2025-07 .. 2025-12",
            "error_metric": "per-station WAPE % of SARIMA (website/data/forecasts_sarima.json)",
            f"top_{TOP_N_ERRORS}_by_wape": [
                {"station_id": s, "wape_pct": round(float(wape[s]), 2),
                 "flagged": bool(table.loc[s, "flagged"])} for s in worst
            ],
            "worst_stations_caught_by_flag": [s for s in worst if s in flagged],
            "flagged_stations_not_among_worst": [s for s in flagged if s not in worst],
        },
        "stations": [
            {"station_id": s,
             "recent_yoy_pp": round(float(r["recent_yoy_pp"]), 2),
             "prior_yoy_pp": round(float(r["prior_yoy_pp"]), 2),
             "change_pp": round(float(r["change_pp"]), 2),
             "z": round(float(r["z"]), 2),
             "flagged": bool(r["flagged"]),
             "test_wape_pct": round(float(r["test_wape_pct"]), 2)}
            for s, r in table.sort_values("z", key=np.abs, ascending=False).iterrows()
        ],
    }
    OUT.write_text(json.dumps(result, indent=2) + "\n")

    print(f"Flagged ({len(flagged)}): {flagged}")
    for s, info in result["stations_of_interest"].items():
        print(f"  {s}: flagged={info['flagged']}, change {info['change_pp']:+.2f} pp, "
              f"z {info['z']:+.2f}, rank {info['rank_by_abs_z_of_50']} of 50")
    print(f"Top {TOP_N_ERRORS} SARIMA test WAPE: "
          + ", ".join(f"{s} {wape[s]:.1f}%" for s in worst))
    print(f"Caught by the flag: {result['test_window']['worst_stations_caught_by_flag']}")
    print(f"Wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

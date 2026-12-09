#!/usr/bin/env python3
"""EDA claim table for the BART station-month dataset (CS 163, Fall 2026).

Runs top to bottom on the committed feature store and writes:
  docs/exploration/claims.md        the claim table, every number computed here
  docs/exploration/summary.json     every statistic the table uses
  docs/exploration/figures/*.png    the figures the table cites

Run from the repository root:
    uv run python scripts/eda_claims.py
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402
import yaml  # noqa: E402

STORE = Path("data/processed/feature_store.parquet")
MODEL_CFG = Path("configs/model.yaml")
OUT = Path("docs/exploration")
FIG = OUT / "figures"


def load() -> pd.DataFrame:
    df = pd.read_parquet(STORE)
    df["year"] = df["period"].dt.year
    df["ym"] = df["period"].dt.strftime("%Y-%m")
    return df


def checks(df: pd.DataFrame, split: dict) -> dict:
    s: dict = {}
    s["rows"] = len(df)
    s["stations"] = int(df["station_id"].nunique())
    s["months"] = int(df["period"].nunique())
    s["months_by_year"] = {int(k): int(v) for k, v in df.groupby("year")["period"].nunique().items()}
    s["station_counts_per_month"] = sorted(int(x) for x in df.groupby("period")["station_id"].nunique().unique())
    s["duplicate_keys"] = int(df.duplicated(["station_id", "period"]).sum())
    s["ridership_missing"] = int(df["ridership"].isna().sum())
    s["missing_by_field"] = {c: int(n) for c, n in df.isna().sum().items() if n}
    zero = df[df["ridership"] == 0]
    s["zero_rows"] = {"count": len(zero), "stations": sorted(zero["station_id"].unique()),
                      "months": sorted(zero["ym"].unique())}

    start = pd.Timestamp(split["train_start"])
    win = df[df["period"] >= start]
    s["window_rows"] = len(win)
    q = win["ridership"].quantile([0, .05, .25, .5, .75, .95, 1])
    s["window_ridership_quantiles"] = {str(k): float(v) for k, v in q.items()}
    means = win.groupby("station_id")["ridership"].mean().sort_values()
    s["station_mean"] = {"min": [means.index[0], float(means.iloc[0])],
                         "max": [means.index[-1], float(means.iloc[-1])],
                         "ratio": float(means.iloc[-1] / means.iloc[0])}
    tot = win.groupby("station_id")["ridership"].sum().sort_values(ascending=False)
    s["top5_share_pct"] = float(tot.head(5).sum() / tot.sum() * 100)
    s["top5_stations"] = list(tot.head(5).index)

    yearly = df.groupby("year")["ridership"].sum()
    s["system_by_year_millions"] = {int(k): round(float(v) / 1e6, 2) for k, v in yearly.items()}
    s["ratio_2019_to_2022"] = float(yearly[2019] / yearly[2022])

    monthly = win.groupby("period")["ridership"].sum().to_frame("trips")
    monthly["rel"] = monthly["trips"] / monthly.groupby(monthly.index.year)["trips"].transform("mean")
    s["seasonal_index"] = {int(k): round(float(v), 3)
                           for k, v in monthly.groupby(monthly.index.month)["rel"].mean().items()}
    jan = monthly[monthly.index.month == 1]["rel"]
    s["january_ratio"] = {"by_year": {int(k.year): round(float(v), 3) for k, v in jan.items()},
                          "mean": round(float(jan.mean()), 3), "median": round(float(jan.median()), 3)}

    w = win.sort_values(["station_id", "period"]).copy()
    w["last_year"] = w.groupby("station_id")["ridership"].shift(12)
    w["yoy"] = w["ridership"] / w["last_year"] - 1
    y = w.dropna(subset=["yoy"])
    s["yoy"] = {"pairs": len(y), "median": float(y["yoy"].median()),
                "p01": float(y["yoy"].quantile(.01)), "p99": float(y["yoy"].quantile(.99))}
    top = y.reindex(y["yoy"].abs().sort_values(ascending=False).index).head(10)
    s["largest_yoy"] = [{"station": r.station_id, "month": r.ym, "ridership": float(r.ridership),
                         "last_year": float(r.last_year), "yoy": round(float(r.yoy), 3)}
                        for r in top.itertuples()]
    s["largest_yoy_months"] = sorted(top["ym"].unique())
    return s


def figures(df: pd.DataFrame, split: dict) -> list[str]:
    FIG.mkdir(parents=True, exist_ok=True)
    made = []

    yearly = df.groupby("year")["ridership"].sum() / 1e6
    fig, ax = plt.subplots(figsize=(7, 4))
    ax.bar(yearly.index.astype(str), yearly.values)
    ax.set(title="BART system trips by year (all 50 stations)", xlabel="Year",
           ylabel="Trips entering stations (millions)")
    ax.text(0.01, 0.95, f"n = {len(df):,} station-months; 2020-21 not published",
            transform=ax.transAxes, va="top", fontsize=8)
    fig.tight_layout(); fig.savefig(FIG / "system_by_year.png", dpi=120); plt.close(fig)
    made.append("figures/system_by_year.png")

    win = df[df["period"] >= pd.Timestamp(split["train_start"])]
    fig, ax = plt.subplots(figsize=(7, 4))
    ax.hist(win["ridership"] / 1e3, bins=40)
    ax.set(title="Station-month ridership, 2022-2025", xlabel="Trips entering a station in a month (thousands)",
           ylabel="Station-months")
    ax.text(0.6, 0.95, f"n = {len(win):,} station-months", transform=ax.transAxes, va="top", fontsize=8)
    fig.tight_layout(); fig.savefig(FIG / "ridership_distribution.png", dpi=120); plt.close(fig)
    made.append("figures/ridership_distribution.png")

    monthly = win.groupby("period")["ridership"].sum() / 1e6
    fig, ax = plt.subplots(figsize=(8, 4))
    ax.plot(monthly.index, monthly.values, marker="o", ms=3)
    for name in ("train_end", "val_end"):
        ax.axvline(pd.Timestamp(split[name]), color="grey", ls="--", lw=1)
    ax.set(title="BART system trips by month, with the train / validation / test cutoffs",
           xlabel="Month", ylabel="Trips (millions)")
    ax.text(0.01, 0.95, f"n = {len(win):,} station-months (48 months x 50 stations)",
            transform=ax.transAxes, va="top", fontsize=8)
    fig.tight_layout(); fig.savefig(FIG / "system_by_month_split.png", dpi=120); plt.close(fig)
    made.append("figures/system_by_month_split.png")
    return made


def claim_table(s: dict, split: dict) -> str:
    sy = s["system_by_year_millions"]
    si = s["seasonal_index"]
    sm = s["station_mean"]
    jr = s["january_ratio"]
    yoy = s["yoy"]
    rows = [
        ("Is the time range continuous and fully covered?",
         f"`months_by_year` = {s['months_by_year']}; {s['stations']} stations in every month "
         f"({s['station_counts_per_month']}); figure `system_by_year.png`",
         f"60 months: 2019 and 2022-2025. 2020-21 are absent. System trips were "
         f"{sy[2019]}M in 2019 and {sy[2022]}M in 2022, {s['ratio_2019_to_2022']:.2f} times lower.",
         "Why 2020-21 are absent is a publication gap, not a check of the data.",
         "Train from January 2022 only. Don't fit across the gap."),
        ("Are there missing values, duplicates or impossible values in the outcome?",
         f"`ridership_missing` = {s['ridership_missing']}; `duplicate_keys` = {s['duplicate_keys']}; "
         f"zero-ridership rows = {s['zero_rows']['count']} ({', '.join(s['zero_rows']['stations'])}, "
         f"{s['zero_rows']['months'][0]} to {s['zero_rows']['months'][-1]})",
         "The outcome is complete and every (station, month) key is unique. The only zeros are two "
         "stations in 2019 before they opened. They're real zeros and fall outside the training window.",
         f"Other fields have gaps: {s['missing_by_field']}. These are event fields that no ranked model uses.",
         "No imputation is needed for the outcome. Event fields stay out of the models."),
        ("How different are stations in size?",
         f"Station mean, 2022-2025: {sm['min'][0]} {sm['min'][1]:,.0f} to {sm['max'][0]} {sm['max'][1]:,.0f} "
         f"({sm['ratio']:.1f} times); top 5 stations ({', '.join(s['top5_stations'])}) carry "
         f"{s['top5_share_pct']:.1f}% of trips; figure `ridership_distribution.png`",
         "The outcome is very skewed, so a few large stations dominate any pooled total.",
         "The score for each station still needs reporting, so small stations aren't hidden.",
         "Primary metric: pooled WAPE. Also report the median WAPE across stations."),
        ("Is there a trend that changes how to split?",
         f"Median year-over-year change: {yoy['median']*100:+.1f}% over {yoy['pairs']:,} station-month pairs; "
         f"system trips {sy[2022]}M (2022) to {sy[2025]}M (2025); figure `system_by_month_split.png`",
         "Ridership grew every year from 2022 to 2025. Later months differ from earlier ones, so a "
         "random split would let models see the future.",
         "Growth may slow down or reverse after 2025.",
         "Keep the time split. Expect seasonal naive to forecast too low (negative bias)."),
        ("Is there a yearly pattern?",
         f"Mean monthly trips relative to each year's average: January {si[1]} (mean of {len(jr['by_year'])} years; "
         f"median {jr['median']}; by year {jr['by_year']}), October {si[10]}, "
         f"December {si[12]}",
         "A clear yearly pattern: January is the lowest month and October the highest.",
         "Only four years of history after the gap.",
         "Seasonal naive (same month last year) is a meaningful baseline."),
        ("Are there extreme changes to investigate before excluding anything?",
         f"Year-over-year 1st/99th percentiles: {yoy['p01']*100:.1f}% / {yoy['p99']*100:.1f}%; the 10 largest "
         f"changes fall in {', '.join(s['largest_yoy_months'])}",
         "The largest jumps are January 2023 compared with an unusually low January 2022.",
         "The cause of the low January 2022 hasn't been checked against a source.",
         "Keep these rows (January 2022 is training only). Add a board issue to check the cause."),
    ]
    head = "| Question | Evidence | Finding | Limitation or next check | Project decision |\n|---|---|---|---|---|\n"
    return head + "\n".join("| " + " | ".join(r) + " |" for r in rows)


def main() -> None:
    split = yaml.safe_load(MODEL_CFG.read_text())["data"]
    df = load()
    s = checks(df, split)
    made = figures(df, split)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(json.dumps(s, indent=2, sort_keys=True) + "\n")
    split_text = (f"Train {split['train_start']} to {split['train_end']}; validation to {split['val_end']}; "
                  f"test to {split['test_end']} (from `configs/model.yaml`).")
    md = f"""# EDA claims: BART station-month ridership

Generated by `scripts/eda_claims.py` from `{STORE}` ({s['rows']:,} rows: {s['stations']} stations,
{s['months']} months). Every number below is computed by that script. Figures: {', '.join(f'`{m}`' for m in made)}.

**Question:** can monthly entries at each BART station be forecast six months ahead well enough to beat
a seasonal baseline? One row is one **station-month**, both in the source (summed over destinations)
and in this table. The outcome is `ridership`, BART's Total Trips. The data covers 50 stations
for 2019 and 2022-2025. The eventual claim is about the six months after the latest data.

## Claim table

{claim_table(s, split)}

## Checks that don't apply

- **Labels:** this is a regression on counts, not a classification. The target's meaning was
  checked against BART's own identity (the weighted average sheets add up to Total Trips); see
  `data/MANIFEST.md`.
- **Repeated people:** the data is aggregated counts with no individual riders.

## Split decision

**Time split.** {split_text}

- Stations appear in every partition **by design**. The claim is about future months at the same
  50 stations, not stations the model hasn't seen, so a group split isn't needed.
- No preprocessing step learns from the data. Model parameters are fitted only on months before
  each forecast's start. Interval calibration uses data up to the validation end only.
- July to December 2024 was used to choose model settings, so it isn't treated as a clean test.
- There's no randomness, so there's no seed.
"""
    (OUT / "claims.md").write_text(md)
    print(f"wrote {OUT / 'claims.md'}, {OUT / 'summary.json'} and {len(made)} figures")


if __name__ == "__main__":
    main()

# E001: seasonal naive vs persistence

| | |
|---|---|
| **Question** | Over a six-month horizon, does "same month last year" (seasonal naive) forecast BART station ridership better than "same as the latest month" (persistence)? |
| **Decision it informs** | Which simple rule is the baseline that any model must beat |
| **Changed decision** | The baseline rule only. Data, split, metric and procedure are the same for both. |
| **Data** | `data/processed/feature_store.parquet`, sha256 `6cde32d4…` |
| **Split** | `configs/model.yaml`: forecast origin 2025-06-30; test months July-December 2025; 50 stations × 6 months = **300 station-months** |
| **Primary metric** | Pooled WAPE, % of actual trips; lower is better. Also reported: MAE, bias, and the median WAPE across stations. |
| **Error costs** | Forecasting too low understates demand (crowding, too little service). Forecasting too high wastes service. Pooled WAPE weights big stations more, so the per-station median is reported too. |
| **Command** | `uv run python scripts/baseline_experiment.py` (code commit `bc4d16a` (now `98a1b2a`, see docs/commit-id-map.tsv); environment `uv.lock`, Python 3.14.0) |
| **Records** | `experiments/records.csv`, rows `E001-*-2026-12-09T02:24:21Z`. Those rows were written when every run appended to the log; since 2026-12-08 the script appends only with `--record`, so a reproduction leaves `records.csv` unchanged |
| **Saved outputs** | `predictions.csv`, `per_station.csv`, `per_station_wape.png` |
| **Random seed** | None; both rules are deterministic |

## Expected result and setup check

- **Setup check (defined before the run):** the seasonal-naive run must reproduce the published
  leaderboard value of 10.75% WAPE, with MAE 10,333 and 300 forecasts. If not, check the setup
  before trusting any result. It reproduced exactly, and
  `test_committed_store_reproduces_the_published_seasonal_naive_score` checks this in CI.
- **Expected winner:** seasonal naive, because the data has a strong yearly pattern (January at
  0.82 and October at 1.15 of each year's average; see `docs/exploration/claims.md`).
  *This expectation was written down after the run, so it isn't a pre-registered prediction.*

## Result

| Rule | WAPE (pooled) | MAE (trips) | Bias | Median station WAPE | n |
|---|---:|---:|---:|---:|---:|
| Seasonal naive | **10.75%** | 10,333 | −10.0% | 9.72% | 300 |
| Persistence | **7.41%** | 7,122 | −2.8% | 6.79% | 300 |

Persistence beat seasonal naive overall, and at **38 of 50 stations**.

| Month (2025) | Jul | Aug | Sep | Oct | Nov | Dec |
|---|---:|---:|---:|---:|---:|---:|
| Seasonal naive WAPE | 11.4 | 10.6 | 10.6 | 9.7 | 10.5 | 12.0 |
| Persistence WAPE | 3.1 | 5.3 | 7.4 | 12.6 | 8.4 | 7.0 |

## Interpretation (development result)

- Seasonal naive copies the 2024 level, and ridership grew about 10% a year (EDA: median
  year-over-year change +10.1%). Its 10% shortfall matches that growth.
- Persistence starts from the latest level. It does best one month ahead and worst in October,
  the peak of the yearly pattern.
- Neither rule handles both **level** and **season**. That's the gap the next model needs to
  fill.
- **Limit:** this is one test window, July-December 2025, so the ranking could change in a year
  when growth stops. It hasn't been checked on another window.

## Next experiment

E002: compare a seasonal ARIMA model, which models both trend and season (the project's SARIMA
(0,1,1)(0,1,1,12)), against **persistence**, now the stronger baseline. Use the same split and
metric, and also score a second origin (December 2024) to see whether the ranking holds.

## AI assistance

Claude drafted the script, tests and this record. Checks:
- the WAPE test uses values that can be worked out by hand;
- a test shows that changing data after the origin leaves the forecasts unchanged;
- the seasonal-naive score matches the leaderboard, which was computed independently;
- the predictions and per-month errors were read directly from `predictions.csv`.

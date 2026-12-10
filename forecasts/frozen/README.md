# Frozen forecasts

`bart_2026H1_sarima.json` is the deployed API's default forecast (`POST /forecast`, no `as_of`) as it was until 2026-12-09, written to a file. The API does not read this file: it refits SARIMA on every request. `scripts/freeze_forecast.py` built the file by calling the API's own forecast function, so while the API's store ends in Dec 2025 a request returns the same values as this file (which rounds them to 2 decimals).
SARIMA (0,1,1)(0,1,1,12) fitted per station on Jan 2022 to Dec 2025, P10/P50/P90 for Jan to Jun 2026, all 50 stations.
It was frozen on December 8 (Pacific; 05:52 UTC December 9) from data through Dec 2025, before the 2026 workbooks entered the project (BART had published them). The P10/P90 band is SARIMA's own band and is **not calibrated** (`metadata.interval`).
`metadata` records the commit of the forecast code, the feature store's sha256, and the Python and statsmodels versions.

Verify the hash: `cd forecasts/frozen && shasum -a 256 -c bart_2026H1_sarima.json.sha256` (or `sha256sum -c`).
Reproduce the file: `uv run python scripts/freeze_forecast.py --created-at 2026-12-09T05:52:20Z`. Run it at the freeze commit (`git log -1 -- forecasts/frozen/bart_2026H1_sarima.json`) and the rebuild is byte-identical on Python 3.14 / statsmodels 0.15.0. At a later commit the values are still identical. Only `code_commit` changes, if a forecast input has been edited since. Two have been: `872db62` changed a comment in `configs/model.yaml`, and `36103b3` removed dead code (the unused hourly orders and auto-ARIMA helper) from `models/baselines/arima.py`, with every forecast value unchanged. Never commit such a rerun. In other environments, values can differ by 0.01 from rounding.

From the unzipped submission ZIP (a `git archive`, so no `.git`), the same command also rebuilds the file byte-identically: with no git history to look up, the script reuses the `code_commit` recorded in the committed file (when that file was built from the same feature store), so the rebuild still matches the shipped `.sha256`. Run the verify step above before any rerun, because a rerun overwrites both files.

To score it, download BART's six 2026 workbooks by hand from <https://www.bart.gov/about/reports/ridership> into `data/raw/bart/` (git ignores that folder; `data/MANIFEST.md` lists their sha256), then run
`uv run python scripts/score_frozen_2026.py`. It checks the frozen file's hash, reads the workbooks with the pipeline's own code, checks them against BART's Grand Total rows, and writes `docs/frozen_2026_score.json`. It leaves the committed `feature_store.parquet` alone (it writes `data/processed/feature_store_2026.parquet`, which git ignores). Options: `--workbooks DIR`, `--out FILE`.
Without the workbooks (the submission ZIP has none), the script reads `data/actuals_2026.csv` instead, the same Jan–Nov 2026 station-month numbers written from the workbooks with each one's sha256, and writes the same `docs/frozen_2026_score.json`.
Never regenerate the frozen file after any 2026 month is in the store: `freeze_forecast.py` refuses a store that ends after 2025-12. (The committed store still ends in Dec 2025. Since 2026-12-09 the live API's cloud store runs through Nov 2026, so its default forecast is no longer this file; `as_of` 2025-12-31 still returns it.)

Result (`docs/frozen_2026_score.json`, 300 station-months, Jan to Jun 2026):
- P50 WAPE 4.21%, against 12.56% for seasonal naive (same month of 2025); SARIMA is better at 48 of 50 stations.
- P10 to P90 coverage 94.3% (the band is not calibrated and is too wide); overall bias -2.13%. Narrowed by the width factor k = 0.75 that the website applies, the band held 83.7% (`docs/sarima-calibration-2026.md`, `docs/sarima_calibration_2026.json`).
- Worst months are March and June, about 6.7% too low.

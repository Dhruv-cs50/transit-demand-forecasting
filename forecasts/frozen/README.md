# Frozen forecasts

`bart_2026H1_sarima.json` is the forecast the deployed API serves by default (`POST /forecast`, no `as_of`):
SARIMA (0,1,1)(0,1,1,12) fitted per station on Jan 2022 to Dec 2025, P10/P50/P90 for Jan to Jun 2026, all 50 stations.
It was frozen on 2026-12-09, before any 2026 actual was available. The P10/P90 band is SARIMA's own band and is **not calibrated** (`metadata.interval`).
`metadata` records the commit of the forecast code, the feature store's sha256, and the Python and statsmodels versions.

Verify the hash: `cd forecasts/frozen && shasum -a 256 -c bart_2026H1_sarima.json.sha256` (or `sha256sum -c`).
Reproduce the file: `uv run python scripts/freeze_forecast.py --created-at 2026-12-09T05:52:20Z`. Run it at the freeze commit (`git log -1 -- forecasts/frozen/bart_2026H1_sarima.json`) and the rebuild is byte-identical on Python 3.14 / statsmodels 0.15.0. At a later commit the values are still identical. Only `code_commit` changes, if a forecast input has been edited since: `872db62` changed a comment in `configs/model.yaml`. Never commit such a rerun. In other environments, values can differ by 0.01 from rounding.

To score it, add BART's 2026 workbooks and rebuild the feature store (see `data/MANIFEST.md`). Then run
`uv run python scripts/freeze_forecast.py --score data/processed/feature_store.parquet`. It checks the hash, then prints the P50 WAPE and P10–P90 coverage over the frozen station-months present in the store.
Never regenerate the file after any 2026 month is in the store: the script refuses a store that ends after 2025-12.

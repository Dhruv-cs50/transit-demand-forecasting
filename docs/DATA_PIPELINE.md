# Data Pipeline Runbook

This runbook documents how to rebuild the project data, models, validation outputs, and website JSON from the repository root.

## Prerequisites

Python 3.14.0 and the pinned environment from the README's [Quick start](../README.md#quick-start) section:

```bash
python3.14 -m venv ~/.venvs/tdf-py314
source ~/.venvs/tdf-py314/bin/activate
pip install -r requirements-lock.txt
```

`requirements-lock.txt` leaves out the serving stack; see the README.

Review `configs/sources.yaml` before running ingestion. Replace placeholder keys where needed.

## Source Data

| Source | Script | Notes |
| --- | --- | --- |
| BART OD ridership | `machine_learning_files/bart_od_from_xlsx.py` | Current primary target source. bart.gov answers automated requests with HTTP 403, so the Ridership workbooks are downloaded by hand (see `data/MANIFEST.md`); this script converts them into `data/raw/transit/bart/`. `legacy/fetch_bart_od.py` was meant to but cannot download them. |
| Open-Meteo weather | `machine_learning_files/fetch_weather_openmeteo.py` | No API key required. Uses station coordinates from `configs/sources.yaml`. |
| NHL schedule (Sharks home games) | `machine_learning_files/fetch_events.py` | NHL API is public. Its Ticketmaster branch needs a key the project does not have, so no other events are fetched. |

The cloud job fetches Open-Meteo weather and the Sharks schedule itself (see [Cloud ingest job](#cloud-ingest-job)); the commands below are the local path.

## Rebuild Steps

### 1. Fetch raw data

Run only the fetchers needed for your current experiment. BART's Ridership workbooks are downloaded by hand first (see `data/MANIFEST.md`); the first command converts them:

```bash
python machine_learning_files/bart_od_from_xlsx.py --zips /path/to/*.zip   # or --dir /path/to/workbooks
python machine_learning_files/fetch_weather_openmeteo.py
python machine_learning_files/fetch_events.py
```

### 2. Build feature store and splits

```bash
python machine_learning_files/merge_pipeline.py
```

Expected outputs:

- `data/processed/feature_store.parquet`
- `data/processed/splits/train.parquet` (pre-enrichment; overwritten by step 3)
- `data/processed/splits/val.parquet` (pre-enrichment; overwritten by step 3)
- `data/processed/splits/test.parquet` (pre-enrichment; overwritten by step 3)

### 3. Add engineered features

```bash
python Processing/feature_engineering.py
```

Expected output:

- `data/processed/feature_store_enriched.parquet`
- `data/processed/splits/{train,val,test}.parquet` — regenerated from the
  enriched store so downstream consumers (`evaluation/metrics.py`'s default
  `--actuals`) evaluate on the full enriched schema, not the raw one step 2
  wrote.

### 4. Validate data quality

```bash
python evaluation/validators.py --input data/processed/feature_store_enriched.parquet --mode lenient --freq MS
```

Use `--mode strict` when you want validation errors to halt automation.

### 5. Run forecasts and benchmarks

```bash
python machine_learning_files/zero_shot.py
python models/baselines/arima.py
python models/baselines/prophet_baseline.py
python models/baselines/benchmarks.py
```

Expected outputs include:

- `models/chronos2/outputs/zero_shot_forecasts_*.parquet` — written by
  `zero_shot.py`. Not what the website publishes; step 6 does not read it.
- `models/baselines/outputs/`
- `evaluation/outputs/benchmark_leaderboard.csv`
- `evaluation/outputs/chronos2_zeroshot_preds.parquet` — the Chronos
  zero-shot test-window predictions, written by `models/baselines/benchmarks.py`
  and scored on the leaderboard. Step 6 reads it for `forecasts.json`.

### 6. Export website data

```bash
python scripts/export_website_data.py --feature-store data/processed/feature_store_enriched.parquet
```

Run it from the repo root: the `evaluation/outputs/` inputs are read relative to
the working directory. Every station id in the outputs is the store's
two-letter BART workbook code (`EM`, `MT`, `12`, ...); names, website node ids
and weather locations come from `machine_learning_files/bart_stations.py`.

Expected outputs:

- `website/data/stations_ridership.json` — object keyed by station code, all
  stations: name, website node id (or null), average monthly ridership over the
  store's latest 12 months and that average on a 0–2.4 heat scale.
- `website/data/stations_meta.json` — list of all stations (`bart_id` = code)
  with API code, website node id, name, weather station and that average,
  highest average first.
- `website/data/ridership_actuals.json` — every feature-store row, keyed by
  station code and month: monthly ridership and a daily estimate.
- `website/data/forecasts.json` — keyed by station code and month: the Chronos
  zero-shot P10/P50/P90 test-month predictions that
  `models/baselines/benchmarks.py` scored on the leaderboard
  (`evaluation/outputs/chronos2_zeroshot_preds.parquet`). Needs `benchmarks.py`
  to have run with the Chronos row accepted: one overall Chronos row in
  `benchmark_leaderboard.csv`, every prediction `model_mode == "zeroshot"`,
  one prediction per station and month, and as many predictions as that row's
  `n` (and `n_expected`). Otherwise the export refuses it: an error is logged,
  nothing is published (the export stages every file and moves them into
  `website/data/` only if all succeed, so the previous set stays in place),
  and the export **exits 1**, so a calling script with `set -e` stops there.
- `website/data/model_comparison.json` — one entry per model from
  `evaluation/outputs/benchmark_leaderboard.csv`.

The export also exits 1 **before writing any file** when
`benchmark_leaderboard.csv` is missing (unless `--allow-val-fallback` is
given), or when any station in `bart_stations.py` has no feature-store rows in
the averaging window or a non-finite average.

### 7. Deploy website

```bash
firebase deploy --only hosting
```

The live site is Firebase Hosting (https://cs-163-final-project-tra-f1136.web.app),
configured in `firebase.json`, which serves the `website/` folder. An older copy of
the site on App Engine Standard
(https://cs-163-final-project-tra-f1136.wl.r.appspot.com, `website/app.yaml`) was
stopped on 2026-12-09: it served an out-of-date build (raw band, no k = 0.75). The app was
disabled (serving status `USER_DISABLED`), so the address returns 404; its ten versions and
files were kept. Its versions use automatic scaling, which `gcloud app versions stop` refuses.
Rollback, which re-serves the old copy:
`curl -X PATCH -H "Authorization: Bearer $(gcloud auth print-access-token)" -H "Content-Type: application/json" "https://appengine.googleapis.com/v1/apps/cs-163-final-project-tra-f1136?updateMask=servingStatus" -d '{"servingStatus":"SERVING"}'`
(or Console: App Engine > Settings > Enable application).

## Cloud ingest job

Everything above runs on a laptop and writes the committed store. A second path
runs in Google Cloud and writes the store the live API serves. Design:
[`cloud-ingestion-design.md`](cloud-ingestion-design.md). The two stores are
built by the same `merge_pipeline.build_feature_store`, but the cloud store is
built on Python 3.11 / pandas 2.2 against the bucket, so its bytes differ from the
committed store (sha256 `6cde32d4…`); the job's gate compares values instead.

| | |
|---|---|
| Bucket | `gs://cs-163-final-project-tra-f1136-transit-data` (us-west1) |
| Job | Cloud Run Job `transit-ingest` (us-west2), image `transit-ingest:<commit>`, entrypoint `python -m machine_learning_files.cloud_ingest` |
| Trigger | Cloud Scheduler `transit-ingest-daily`, 03:15 America/Los_Angeles |
| Settings | `configs/ingest.yaml` (bucket, `fetch_floor` 2026-01-01, `archive_lag_days` 7, the 20 pinned input sha256s, gate) |

### What one run does

1. **Fetch** closed months only (a month that ended at least 7 days ago), never before
   2026-01-01, so the hand-seeded 2019–2025 archives are never touched: Open-Meteo weather for
   the 7 locations in `configs/sources.yaml` and the Sharks home schedule, one object per source per year
   (`raw/weather/weather_all_stations_<start>_<end>.parquet`, `raw/events/events_<start>_<end>.parquet`). A newer
   same-year object replaces the older one, and an object is never replaced by one with fewer rows.
2. **Fingerprint** the `raw/` object names and generations. Equal to the served pointer's
   `input_fingerprint`: log `unchanged`, exit 0, publish nothing (`--force` overrides).
3. **Stage** the inputs into a temp directory and check the 20 pinned sha256s; a missing or different
   input fails the run before anything is built.
4. **Rebuild** with `bart_od_from_xlsx.build` and `merge_pipeline.build_feature_store()`, pointed at the temp
   directory. The committed store is never written.
5. **Gate.** All of these must pass, and `processed/runs/<run_id>/gate.json` records each (the first run's passed all 10):
   `validate_feature_store` (strict); unique `(station_id, timestamp)`; the same 50 stations in every month;
   every key of the committed store present with `ridership` exactly equal and covariates within `1e-9`;
   every month already served is still present; no month after the last closed month; SARIMA fitted on the candidate
   at `as_of=2025-06-30` scores 3.21% WAPE over the 50 stations.
6. **Publish.** Write `runs/<run_id>/feature_store.parquet` and `manifest.json` (git SHA, input generations and sha256s, store
   sha256, months, gate results), then `processed/serving.json` last, only if its generation is still the one read.
   A failed gate writes `gate.json` alone and leaves the pointer untouched.

Exit codes: `0` published or unchanged; `1` the build or the gate failed; `2` a fetch failed (the rest still ran);
`3` another execution published first.

### What this does and does not change

- The API's SARIMA reads only `ridership`. Weather and Sharks data the job fetches cannot change a forecast. A new BART
  workbook can: it adds months, so the store's last month (`/health` `store_last_month`: 2025-12-01 until 2026-12-09,
  2026-11-01 since) moves and the default forecast starts the month after it.
- **BART is manual.** bart.gov answers automated requests with HTTP 403. Download the workbook in a browser, upload it,
  and run the job (or wait for the 03:15 run). The API picks the new store up within `STORE_TTL_SECONDS` (600) or on its next cold start:

```bash
gcloud storage cp Ridership_2026MM.xlsx gs://cs-163-final-project-tra-f1136-transit-data/raw/bart/
gcloud run jobs execute transit-ingest --region us-west2 --wait
```

  The gate rejects a store with a month later than the last closed month.
  This path ran on **2026-12-09** (story S9-13 / R6-LIVE): the eleven Jan–Nov 2026 workbooks (sha256s in
  `data/MANIFEST.md`) were uploaded to `raw/bart/` and the job was run by hand (execution `transit-ingest-cltlr`).
  All 10 gate checks passed (SARIMA backtest 3.21%) and it published run `20261209T214347Z-708184`: 3,550 rows,
  50 stations, 2019-01 to 2026-11, store sha256 `30f64f85…`. Its 2019–2025 rows equal the previous served store
  in every column. The serving store now runs through **Nov 2026**, so the API's default forecast is
  **Dec 2026 – May 2027**; `as_of` 2025-06-30 and 2025-12-31 return the same values as before the upload.
- The leaderboard, `benchmarks.py`, `export_website_data.py` and the website read the committed
  `data/processed/feature_store.parquet` (through `feature_store_enriched.parquet`, which `feature_engineering.py` builds from it). Only the API reads the cloud store.

### Operating it

| Task | Command |
|---|---|
| Latest executions | `gcloud run jobs executions list --job transit-ingest --region us-west2` |
| Run the job now | `gcloud run jobs execute transit-ingest --region us-west2 --wait` |
| What is served | `curl <API>/health` → `store_source`, `store_run_id`, `store_sha256`, `store_last_month` |
| What the pointer says | `gcloud storage cat gs://…-transit-data/processed/serving.json` |
| Why a run did not publish | `gcloud storage cat gs://…-transit-data/processed/runs/<run_id>/gate.json` |
| Check everything | `API_URL=<API> scripts/smoke_cloud.sh` (read-only; 7 checks) |
| Roll back | Run directories are write-once and the bucket keeps noncurrent object versions for 30 days, so an earlier `processed/serving.json` can be restored (design §6). Pause the scheduler first (`gcloud scheduler jobs pause transit-ingest-daily --location us-west2`): the old pointer's `input_fingerprint` no longer matches `raw/**`, so the next 03:15 run would republish. Then copy the earlier generation over the pointer, e.g. `gcloud storage cp "gs://…-transit-data/processed/serving.json#1796642184388606" gs://…-transit-data/processed/serving.json` (the pre-2026 pointer, run `20261207T111518Z-4f013d`). Rehearsed on 2026-12-09 against a `file://` copy of the bucket, not on the live bucket |
| Test without GCP | `python -m machine_learning_files.cloud_ingest --bucket file:///<dir> --dry-run` |

A failed gate never publishes. If the API cannot read or verify the cloud store it logs a warning and serves
the store baked into its image, and `/health` then reports `store_source: "baked"`.

## Reproducing the published results

The commands that rebuild the leaderboard and `website/data/*.json` from the committed feature
store are in the root README's [Quick start](../README.md#quick-start). (`scripts/run_pipeline.sh`,
an older one-command script that could not reproduce the table, was removed in December 2026.)

## Feature Store Schema

The minimum columns expected by validators and downstream scripts are:

| Column | Type | Notes |
| --- | --- | --- |
| `timestamp` | datetime | Current cadence is month start. |
| `station_id` | string | Two-letter BART workbook code of the origin (entry) station, e.g. `EM`, `12`; the station table is `machine_learning_files/bart_stations.py`. |
| `ridership` | numeric | Forecast target. |

Common optional columns include:

- Station and source: `station_name`, `agency_id`, `transit_mode`
- Weather: `temp_f`, `precip_mm`, `precip_in`, `is_raining`, `windspeed_mph`, `weather_code`, `cloud_cover_pct`, `humidity_pct`
- Events: `is_game_day`, `hours_to_event`, `is_sharks_game`, `game_start_hour`, `is_playoff`
- Calendar: `hour_of_day`, `day_of_week`, `month`, `week_of_year`, `is_weekend`, `is_holiday`
- Engineered features: lags, rolling means/stds, cyclic encodings, precipitation intensity, event windows, and station static features

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `No BART OD files found` | Raw BART parquet files are missing. | bart.gov blocks automated downloads (HTTP 403): download the Ridership workbooks by hand and run `python machine_learning_files/bart_od_from_xlsx.py --zips <zips>` (see `data/MANIFEST.md`). `legacy/bart_od_from_csv.py` output is rejected by `merge_pipeline.py`. |
| `Feature store not found` | Merge pipeline has not run. | Run `python machine_learning_files/merge_pipeline.py`. |
| `feature_store_enriched.parquet` missing | Feature engineering has not run. | Run `python Processing/feature_engineering.py`. |
| Validation flags missing windows | Split cadence or source coverage changed. | Confirm `configs/model.yaml` frequency and inspect source coverage by station. |
| Chronos fails to load on `mps` | Machine is not Apple Silicon or MPS is unavailable. | Set `chronos2.device` to `cuda` or `cpu` in `configs/model.yaml`. |
| Website shows stale values | `website/data/*.json` was not regenerated. | Run `scripts/export_website_data.py` before deploy. |

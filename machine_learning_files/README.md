# Machine Learning Files

This folder holds the data ingestion, the feature store, the Chronos-1 zero-shot script, the
forecast API, the cloud ingestion job and the Caltrain store for the Bay Area transit demand
forecasting project. The target is **monthly** BART station ridership. Run every command from
the repository root, so relative paths such as `data/raw/`, `data/processed/` and `configs/`
resolve.

The whole system is described in [docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md). Retired
modules that used to live here (the bart.gov downloader, the 511 transit feed, the CSV loader)
are in [legacy/](../legacy/README.md); nothing in the current pipeline runs them.

## Files

### Data ingestion and the feature store

| File | Purpose | Main inputs | Main outputs |
| --- | --- | --- | --- |
| `bart_stations.py` | The one table of BART's 50 stations (workbook codes, names, API codes, website ids, weather locations). `--check` validates it, `--store PATH` also checks a feature store's station set. | — | — |
| `bart_od_from_xlsx.py` | Build the monthly BART origin-destination parquets from the bart.gov Ridership workbooks, downloaded by hand (bart.gov answers scripts with HTTP 403; see `data/MANIFEST.md`). | `--zips <zips>` or `--dir <workbooks>` | `data/raw/transit/bart/bart_od_*.parquet` |
| `fetch_weather_openmeteo.py` | Fetch station weather from Open-Meteo (no key needed). | station coordinates in `configs/sources.yaml` | `data/raw/weather/weather_<location>_*.parquet` and `weather_all_stations_*.parquet` |
| `fetch_events.py` | Fetch San Jose Sharks games from the NHL schedule API (no key needed). It also has a Ticketmaster client, but the project has no Ticketmaster key, so that part is skipped (the key in `configs/sources.yaml` is a placeholder). | NHL API | `data/raw/events/events_*.parquet` |
| `merge_pipeline.py` | Sum BART OD rows to station-month ridership and join month-level weather, Sharks-game and calendar columns. Writes chronological train/validation/test splits from `configs/model.yaml`. | `data/raw/*`, `configs/*.yaml` | `data/processed/feature_store.parquet`, `data/processed/splits/*.parquet` |

### Forecasting and serving

| File | Purpose | Main inputs | Main outputs |
| --- | --- | --- | --- |
| `zero_shot.py` | Chronos-1 (`amazon/chronos-t5-small`) zero-shot forecasts for one or all stations, from ridership alone. The leaderboard's Chronos-1 row uses its `run_zero_shot_forecast` through `models/chronos2/predict.py`; running this file directly is a standalone check. | `data/processed/feature_store.parquet` | `models/chronos2/outputs/zero_shot_forecasts_*.parquet` |
| `api.py` | The forecast API (FastAPI) deployed on Cloud Run. Each `/forecast` fits SARIMA for one station with `models/baselines/arima.py`. Full reference: [docs/api.md](../docs/api.md). | the feature store (the cloud store when `SERVING_STORE_DIR` is set, else the committed one) | HTTP API |

### Cloud ingestion job (Cloud Run Job `transit-ingest`)

| File | Purpose |
| --- | --- |
| `cloud_ingest.py` | Entry point (`python -m machine_learning_files.cloud_ingest`): fetch, fingerprint the inputs, rebuild the feature store, run the gate, publish. Design: [docs/cloud-ingestion-design.md](../docs/cloud-ingestion-design.md). |
| `ingest_fetch.py` | Step 1: fetch closed-month Open-Meteo weather and Sharks games into the bucket's `raw/`. |
| `ingest_gate.py` | The publish gate: a rebuilt store is published only if every check passes. |
| `cloud_store.py` | Cloud Storage behind a directory-like interface, so the job's tests run on a local directory. |

### Caltrain

| File | Purpose | Main inputs | Main outputs |
| --- | --- | --- | --- |
| `caltrain_reports.py` | Read Caltrain's monthly average weekday ridership from the board-report PDFs. | `data/caltrain/report_index.csv`, the cached PDFs | `data/caltrain/awr_monthly.csv` |
| `caltrain_store.py` | Build the Caltrain store in the BART store's shape. | `data/caltrain/awr_monthly.csv`, `configs/caltrain.yaml` | `data/processed/caltrain_store.parquet` |

## Setup

Use the environment from the root README's [Quick start](../README.md#quick-start):

```bash
uv sync
```

and run the commands below with `uv run`. `Open-Meteo` and the NHL API need no key. No other
source is fetched by the pipeline.

## Data flow

```text
BART workbooks (by hand), Open-Meteo, NHL schedule
        |
        v
data/raw/{transit,weather,events}
        |
        v
machine_learning_files/merge_pipeline.py
        |
        v
data/processed/feature_store.parquet
data/processed/splits/{train,val,test}.parquet
        |
        +----------------------------------------+
        |                                        |
        v                                        v
Processing/feature_engineering.py       zero_shot.py / api.py
        |                                read feature_store.parquet
        v                                directly (no enrichment)
data/processed/feature_store_enriched.parquet
        |
        v
benchmarks (arima.py, prophet_baseline.py, Chronos-1),
evaluation, website export
```

`merge_pipeline.py` sums the BART OD data to station-month records, joins month-level weather
summaries and monthly Sharks-game indicators, adds calendar fields, and writes chronological
train/validation/test splits from `configs/model.yaml`.

## Typical commands

The feature store is committed, so none of these is needed to reproduce the results.
Rebuilding the store needs the raw BART workbooks (see `data/MANIFEST.md`).

Check the station table against the committed store:

```bash
uv run python machine_learning_files/bart_stations.py --check --store data/processed/feature_store.parquet
```

Build the feature store and splits, or only the store:

```bash
uv run python machine_learning_files/merge_pipeline.py
uv run python machine_learning_files/merge_pipeline.py --no-split
```

Run Chronos-1 zero-shot for all stations, or for one station:

```bash
uv run python machine_learning_files/zero_shot.py
uv run python machine_learning_files/zero_shot.py --station EM --as-of 2023-06-01
```

Run the forecast API locally: it needs its own Python 3.11 environment (its pins have no
Python 3.14 wheels). The commands are in [docs/api.md](../docs/api.md#run-and-test-locally).
Then:

```bash
uvicorn machine_learning_files.api:app --reload --port 8080
```

Example request:

```bash
curl -X POST http://localhost:8080/forecast \
  -H "Content-Type: application/json" \
  -d '{"station_id": "EM", "horizon_hours": 6}'
```

`horizon_hours` counts months (at most 6 are returned). Add `"as_of": "2025-06-30"` to
fit on history up to that date instead — that cutoff reproduces the leaderboard's SARIMA forecasts.

The response carries `station_id`, `horizon_hours`, `generated_at`, `model`, `interval` and
`forecasts` (one `{timestamp, p10, p50, p90, p10_raw, p90_raw}` row per month). `interval` says
which P10/P90 band was returned. For SARIMA it is the model's own band (nominal 80%) narrowed
around P50 by the width factor k = 0.75 the website applies (`configs/model.yaml`
`interval_scale`; docs/sarima-calibration-2026.md); `p10_raw`/`p90_raw` are the model's own band:

```json
"model": "SARIMA(0, 1, 1)x(0, 1, 1, 12)",
"interval": {
  "calibrated": true,
  "method": "width_factor",
  "nominal_level": 0.8,
  "label": "width factor k = 0.75 on the model's own band, fitted on 2024-H2 to 2025-H2, validated on Jan-Jun 2026: 83.7%",
  "description": "SARIMA's own P10/P90 band (nominal 80%) with each half-width around P50 multiplied by the width factor k = 0.75, as on the website; p10_raw/p90_raw are the model's own band."
}
```

## Configuration notes

- `configs/model.yaml` controls the modeled frequency (`MS`, month start), context length,
  forecast horizon, chronological split dates and quantile levels.
- `configs/sources.yaml` holds the Open-Meteo weather locations (`weather`) and the Sharks team
  id (`nhl`) that the pipeline uses. Its `transit_511`, `bart`, `pems` and `ticketmaster`
  sections are not used: `fetch_events.py` only sees that the Ticketmaster key is still the
  placeholder and skips it, `transit_511` and `pems` are read only by the retired code in
  `legacy/`, and no code reads `bart`.
- The API does not use Chronos or any forecast cache. Each `/forecast` fits
  SARIMA(0,1,1)(0,1,1,12) for one station on months from `data.train_start` up to `as_of`
  (default: the latest month in the store), with the same code and settings `benchmarks.py`
  scores for the leaderboard.
- Tests: `uv run python -m pytest tests --ignore=tests/test_api.py --ignore=tests/assistant -q`.
  `tests/test_api.py` needs the API's Python 3.11 environment (see docs/api.md), and
  `tests/assistant` the assistant's (see the root README's Route assistant section).

## Ticketmaster and the route assistant

The data pipeline has no Ticketmaster data. The route assistant (`assistant/`) has its own
Ticketmaster code in `assistant/context_tools.py` and does not use `fetch_events.py`. That code
runs only when a `TICKETMASTER_KEY` secret is set, and the deployed assistant has none, so it
also takes Sharks games from the NHL schedule only (see [docs/assistant.md](../docs/assistant.md)).

## Troubleshooting

- `FileNotFoundError: feature_store.parquet`: run `uv run python machine_learning_files/merge_pipeline.py`.
- `No BART OD files found`: bart.gov answers automated requests with HTTP 403, so `legacy/fetch_bart_od.py` cannot fill `data/raw/transit/bart/`. Download the Ridership workbooks by hand and run `uv run python machine_learning_files/bart_od_from_xlsx.py --zips <zips>` (or `--dir <workbooks>`); see `data/MANIFEST.md`. Do not use `legacy/bart_od_from_csv.py` for the pipeline: `merge_pipeline.py` rejects the months it builds.
- Chronos device errors: `chronos2.device` in `configs/model.yaml` defaults to `cpu`; set it to `mps` on Apple Silicon or `cuda` on a GPU machine as appropriate.
- `404 Unknown station`: station IDs are the store's codes (`EM`, `MT`, `12`, …) — list them with `GET /stations`.
- `400` with "months of history": the `as_of` leaves fewer than 24 months since `data.train_start`.
- `503` mentioning a calibrator: `configs/model.yaml` names a calibration method for SARIMA, but the API has no matching fitted calibrator: it is missing or unreadable, or it is stale or mismatched (fitted for another method, level, model or training cut-off). The API refuses rather than serve the raw band under a calibrated label. SARIMA's method is `none` today, so this only follows a config change.

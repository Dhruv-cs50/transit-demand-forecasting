# Architecture

## System Diagram

```mermaid
flowchart TD
    subgraph SRC["Data Sources"]
        S1[BART OD Reports\nbart.gov]
        S2[Open-Meteo\nWeather API]
        S3[NHL schedule API\nSharks home games]
    end

    subgraph ING["Ingestion — machine_learning_files/"]
        I1[bart_od_from_xlsx.py\nhand-downloaded workbooks]
        I2[fetch_weather_openmeteo.py]
        I3[fetch_events.py\nNHL only: no Ticketmaster key]
    end

    subgraph PROC["Processing"]
        P1[merge_pipeline.py\nfeature_store.parquet]
        P2[feature_engineering.py\nfeature_store_enriched.parquet]
        P3[validators.py\nvalidation_report.csv]
    end

    subgraph TRAIN["Model Training"]
        M1["zero_shot.py\nChronos (chronos-t5-small) zero-shot"]
        M3[models/baselines/arima.py\nSARIMA]
        M4[models/baselines/prophet_baseline.py\nProphet]
    end

    subgraph OUT["Artifacts"]
        O1[models/chronos2/outputs/\n*.parquet forecasts]
        O2[website/data/\n*.json exports]
    end

    subgraph CLOUD["Google Cloud Platform"]
        subgraph BUILD["Cloud Build"]
            CB[cloudbuild.yaml, cloudbuild.ingest.yaml\nDockerfile.api, Dockerfile.ingest → images]
        end
        subgraph AR["Artifact Registry"]
            AR1[transit-repo/transit-api:commit, tag1]
            AR2[transit-repo/transit-ingest:commit]
        end
        subgraph CR["Cloud Run — inference service"]
            API[machine_learning_files/api.py\nFastAPI  /health /stations /forecast]
        end
        subgraph JOBG["Cloud Run Job — ingest"]
            JOB[machine_learning_files/cloud_ingest.py\nfetch → rebuild → gate → publish]
        end
        SCH[Cloud Scheduler\ntransit-ingest-daily\n03:15 America/Los_Angeles]
        subgraph GCS["Cloud Storage — transit-data bucket"]
            RAWB[raw/\nBART, weather, events]
            PROCB[processed/runs/run_id/\nprocessed/serving.json]
        end
        subgraph HOSTING["Firebase Hosting — website"]
            WEB[website/\nReact + Babel static site]
        end
    end

    USER[Browser]

    S1 --> I1
    S2 --> I2
    S3 --> I3

    I1 & I2 & I3 --> P1
    P1 --> P2
    P2 --> P3
    P1 --> M1
    P2 --> M3 & M4
    M1 & M3 & M4 --> O1
    O1 --> O2

    O2 -->|static JSON| WEB
    P1 -->|committed feature_store.parquet| CB
    M3 -->|arima.py| CB
    CB --> AR1 & AR2
    AR1 --> CR
    AR2 --> JOB
    CR --> API

    S2 & S3 -->|closed months only| JOB
    SCH -->|runs| JOB
    JOB -->|writes fetched files| RAWB
    RAWB -->|reads inputs| JOB
    JOB -->|publishes only if the gate passes| PROCB
    PROCB -->|read-only mount /mnt/store\nSERVING_STORE_DIR| API
    I1 -.->|hand-uploaded to raw/bart/| RAWB

    USER -->|HTTPS| WEB
    WEB -->|POST /forecast\nGET /stations| API
```

## Component Responsibilities

| Component | Location | Responsibility |
| --- | --- | --- |
| Source configuration | `configs/sources.yaml` | API endpoints, station coordinates, venue IDs, key placeholders |
| Model configuration | `configs/model.yaml` | Granularity, split dates, context length, horizon, quantiles |
| Ingestion | `machine_learning_files/fetch_weather_openmeteo.py`, `fetch_events.py`, `bart_od_from_xlsx.py` | Download source data into `data/raw/`; BART's workbooks are downloaded by hand and converted by `bart_od_from_xlsx.py` (bart.gov answers the retired `legacy/fetch_bart_od.py` with HTTP 403). `fetch_events.py` writes NHL (Sharks) games only: Ticketmaster needs a key the project does not have. The 511 transit feed is not used (`legacy/fetch_511_transit.py`) |
| Feature store | `machine_learning_files/merge_pipeline.py` | Build `data/processed/feature_store.parquet` and chronological splits |
| Feature engineering | `Processing/feature_engineering.py` | Add calendar, weather, event, lag, rolling, station covariates |
| Validation | `evaluation/validators.py` | Schema checks, missing windows, coverage, anomaly detection |
| Forecasting | `machine_learning_files/zero_shot.py`, `models/chronos2/`, `models/baselines/` | Produce forecast parquet files |
| Website export | `scripts/export_website_data.py` | Convert model artifacts into `website/data/*.json`. `forecasts.json` gets Chronos-1's bias-shifted P10/P90 band (the saved calibrator applied, never refit; 84.7% test coverage on one six-month window), the model's own bounds as `p10_raw`/`p90_raw`, and an `interval_method` label |
| API service | `machine_learning_files/api.py` | FastAPI: fits SARIMA (`models/baselines/arima.py`) for the requested station on each `/forecast` and returns P10/P50/P90, with an `interval` field saying which band P10/P90 is. Reads its feature store from the bucket's `processed/serving.json` when `SERVING_STORE_DIR` is set, else from the baked copy |
| Website | `website/` | React/Babel static frontend deployed on Firebase Hosting (`firebase.json`). React + Babel with no build step: the site deploys by copying the files, and a student can edit the JSX directly. The cost is that Babel compiles about 3,400 lines of JSX in the browser on every load (with a console warning) and that React and Babel come from a CDN, pinned with SRI hashes; a one-off esbuild precompile is the next step, and CI already parses the JSX with esbuild. An older copy on App Engine Standard (`website/app.yaml`) was stopped on 2026-12-09 (app disabled, versions kept; rollback in [DATA_PIPELINE.md](DATA_PIPELINE.md)) |
| Docker (serving) | `Dockerfile.api` | API image: `api.py`, `arima.py`, `evaluation/calibration.py` (picks and labels the band), config, the committed `feature_store.parquet` (the fallback store), and `statsmodels`. No forecast cache, no calibrator file, no `chronos-forecasting` |
| Cloud build | `cloudbuild.yaml`, `cloudbuild.ingest.yaml` (and `cloudbuild.assistant.yaml`, see Route assistant) | Build `Dockerfile.api` / `Dockerfile.ingest` for `linux/amd64` and push to Artifact Registry, tagged with the commit (`_TAG`); `transit-api` also keeps `:tag1`. Neither deploys |
| Docker (ingest) | `Dockerfile.ingest` | Job image: `Dockerfile.api`'s pins plus `openpyxl`, `requests`, `google-cloud-storage`; runs `python -m machine_learning_files.cloud_ingest` |
| Ingest job | `machine_learning_files/cloud_ingest.py`, `ingest_fetch.py`, `ingest_gate.py`, `cloud_store.py`, `configs/ingest.yaml` | Cloud Run Job `transit-ingest`: fetch closed-month Open-Meteo weather and Sharks games into `raw/`, rebuild the feature store from the bucket, gate it, publish `processed/runs/<run_id>/` and move `processed/serving.json` last. `cloud_store.py` hides Cloud Storage behind a directory-like interface so tests run on a local directory |
| Scheduler | Cloud Scheduler `transit-ingest-daily` | 03:15 America/Los_Angeles, POST to the job's `:run` endpoint as service account `transit-scheduler` |
| Data bucket | `gs://cs-163-final-project-tra-f1136-transit-data` (us-west1) | `raw/` inputs (BART uploaded by hand) and `processed/` published stores; versioning on, public access prevented, noncurrent versions deleted after 30 days |
| Live smoke check | `scripts/smoke_cloud.sh` | Read-only: checks the job's latest execution, the pointer and its `gate.json`, and the API's `/health` and `/forecast` |
| Route assistant | `assistant/`, `Dockerfile.assistant`, `cloudbuild.assistant.yaml` | Separate Cloud Run service `transit-assistant` (Python 3.11): `POST /chat` turns a rider's question into a BART/VTA/Caltrain trip with Gemini (Vertex AI) and Google Routes, adds alerts, weather, events and monthly station context (`assistant/station_data.py` reads `stations_meta.json`, `stations_ridership.json` and the SARIMA forecast from `website/data/`), and streams NDJSON. Shares nothing with `transit-api` or the ingest job. Rate limit 10 questions an hour per address. See [assistant.md](assistant.md) |
| Assistant evaluation | `eval/assistant_eval.py`, `eval/assistant_questions.yaml` | Scripted live check of the deployed assistant: 7 questions plus a warm-up, per-question checks and first-options / done timings; saved runs in `eval/results/` |
| Caltrain store | `machine_learning_files/caltrain_reports.py`, `caltrain_store.py`, `data/caltrain/`, `configs/caltrain.yaml` | Monthly systemwide average weekday ridership typed from Caltrain board reports (`data/caltrain/awr_monthly.csv`, sourced per value), built into `data/processed/caltrain_store.parquet` in the BART store's shape with step columns for counting-method changes and electrification. The ingest job rebuilds it when `raw/caltrain/awr_monthly.csv` is present; a Caltrain failure never blocks BART |
| Caltrain benchmark | `models/caltrain/benchmark.py` | The BART model functions, unchanged, on the half-year windows that pass the admission rule in `configs/caltrain.yaml`; outputs under `evaluation/outputs/caltrain/` (gitignored), exported by `export_website_data.py --caltrain` to `website/data/caltrain_*.json` |

## Data Flow

```
BART OD reports ──► bart_od_from_xlsx.py†      ──► data/raw/transit/bart/
Open-Meteo API  ──► fetch_weather_openmeteo.py ──► data/raw/weather/
NHL schedule    ──► fetch_events.py            ──► data/raw/events/
                           │
                           ▼
                  merge_pipeline.py
                           │
                  feature_store.parquet (station × month × covariates)
                     │                 │
                     │ zero_shot.py    ▼
                     │ reads this      feature_engineering.py
                     │ file directly            │
                     │ (bypasses          feature_store_enriched.parquet
                     │  enrichment)             │
                     ▼                          ▼
                zero_shot            arima.py / prophet_baseline.py
                     │                          │
                     └────────────┬─────────────┘
                                  │
                  models/*/outputs/*.parquet
                           │
                           ▼
                  export_website_data.py        Dockerfile.api*
                           │                          │
                  website/data/*.json           Cloud Run API
                           │                          │
                           └────────────┬─────────────┘
                                        ▼
                              Firebase Hosting website
                                        │
                                     Browser
```

\* `Dockerfile.api` takes no forecast outputs. It bakes in `feature_store.parquet`
(committed) and `models/baselines/arima.py`, and the API fits SARIMA per request.
It takes no fitted calibrator either: SARIMA's own band is narrowed around P50 by the
width factor k = 0.75 from `configs/model.yaml` (`interval_scale.SARIMA`), with the raw
values returned as `p10_raw`/`p90_raw`, so no calibrator file is read.

† bart.gov answers automated requests with HTTP 403, so the Ridership workbooks
are downloaded by hand (see `data/MANIFEST.md`) and converted by
`bart_od_from_xlsx.py`. `legacy/fetch_bart_od.py` was meant to download them but cannot.

### Cloud flow (serving store)

```
BART workbooks (by hand) ──► gcloud storage cp ──► raw/bart/ ─────────────┐
Open-Meteo, NHL (closed months, from 2026-01-01) ──► raw/weather, raw/events ─┤
                                                                           ▼
Cloud Scheduler 03:15 ──► Cloud Run Job transit-ingest:
        fingerprint raw/ ── equal to serving.json's input_fingerprint ──► "unchanged", exit 0
                     │
                     ▼ differs
        stage ► build_feature_store (Python 3.11 / pandas 2.2) ► gate
                     │
        gate fails ──► processed/runs/<id>/gate.json only, exit 1, pointer untouched
        gate passes ─► processed/runs/<id>/{feature_store.parquet, gate.json, manifest.json}
                       then processed/serving.json (last, generation-matched)
                                                                           │
Cloud Run service transit-api: /mnt/store (read-only mount) ◄──────────────┘
        re-reads serving.json every STORE_TTL_SECONDS (600); verifies sha256;
        on any failure serves the baked data/processed/feature_store.parquet
```

The job's fetchers read weather and Sharks data that the feature store carries as
covariate columns, but `merge_pipeline.build_feature_store` takes its rows from
the BART months, and the API's SARIMA reads only `ridership`. New weather or
Sharks data therefore cannot change a forecast; a new BART workbook can. The
benchmarks, `export_website_data.py` and the website keep reading the committed
`data/processed/feature_store.parquet` (through the enriched store built from it), not the cloud store.

**Why a daily cloud ingest at all.** Since new weather and Sharks data cannot change a forecast,
the daily job is not there to improve forecasts. The reasons given in
[cloud-ingestion-design.md](cloud-ingestion-design.md) are:
- it keeps the covariate columns complete for months BART adds later;
- it means the API serves a store that was built, validated by the gate and published in the
  cloud, and `/health` names that store;
- it is the path a new BART month takes. Today the path is: upload the workbook by hand, the job
  rebuilds and gates the store, and the API picks it up within 10 minutes. Each new closed month
  of weather and Sharks data changes the job's inputs, so the rebuild, the gate, the publish
  step and the API's store swap run about once a month, and are kept working rather than left
  untested until a BART month arrives. Most daily runs find nothing new and stop early. If bart.gov ever stops answering automated downloads with HTTP 403, a BART fetcher
  could be added to this job, and the rest of the path would not change.

The cost is real, though small in money. The design estimates $0–0.30 a month (mostly free-tier
Cloud Run runs, about 30 short no-op runs a month). The larger cost is complexity: a Cloud Run
Job, Cloud Scheduler, a versioned bucket, three service accounts, the gate, and the code and
tests for all of them. A simpler design would fit this project as it stands: add each month by
hand, rebuild the feature store locally, and publish it (or redeploy the API) once a month.

## Artifact Contracts

### Feature Store Schema (minimum required columns)

| Column | Type | Meaning |
| --- | --- | --- |
| `timestamp` | datetime | Month start (`MS` cadence) |
| `station_id` | string | BART's two-letter workbook code for the OD origin station (`EM`, `12`); names, website ids and weather locations come from `machine_learning_files/bart_stations.py` |
| `station_name` | string | Human-readable station name |
| `ridership` | int | Monthly boardings (target variable) |
| `agency_id` | string | `BA` for BART |
| `transit_mode` | string | `rail` |

### API Endpoints

| Method | Path | Input | Output |
| --- | --- | --- | --- |
| GET | `/health` | — | `{status, timestamp, model, interval, store_loaded, store_last_month, store_source, store_run_id, store_sha256}` (`interval` is the band label; `store_source` is `cloud` or `baked`; `store_run_id` is `null` for the baked store, whose `store_sha256` is the baked file's; all four store fields are `null` until a store is loaded) |
| GET | `/stations` | — | `{stations: [station_id, ...], count}` |
| POST | `/forecast` | `{station_id, horizon_hours?, as_of?}` | `{station_id, horizon_hours, generated_at, model, interval: {calibrated, method, nominal_level, label, description}, forecasts: [{timestamp, p10, p50, p90}], warnings}` |

`horizon_hours` counts **months** (the name predates the monthly target). It
defaults to 6 and accepts 1–168; at most 6 rows come back, so a larger request is
clamped to 6 with a `warnings` entry, and the response's `horizon_hours` is the
number of rows returned. `as_of` picks the history: months that have ended on or
before it (a month counts once its last day is `<= as_of`), from `data.train_start`
on; a month-end date keeps its own month, a mid-month date leaves it out. Fewer
than 24 such months is a `400`; an unknown station is a `404`. A NaN or infinite
P10/P90 is returned as `null` with a `warnings` line.

`interval` says which P10/P90 band the response carries. It is SARIMA's own band
(nominal 80%) narrowed around P50 by the width factor k = 0.75 that the website
applies to its SARIMA band ([sarima-calibration-2026.md](sarima-calibration-2026.md)):
`p10 = p50 - k (p50 - p10_raw)`, `p90 = p50 + k (p90_raw - p50)`, with
`calibrated: true`, `method: "width_factor"`, and as `label` the website's
`interval_method` string for that band. k is `interval_scale.SARIMA` in
`configs/model.yaml`. Each row also carries `p10_raw`/`p90_raw`, the model's own
band, which the leaderboard scores and labels "raw: no method passed validation"
(`calibration.models.SARIMA`). If `configs/model.yaml` names a conformal method for
SARIMA, the calibrator's band is served without k, and when no matching saved
calibrator is in the image `/forecast` returns `503` rather than serve the raw band
under a calibrated label. See
[interval-calibration.md](interval-calibration.md#serving).

### Chronological Splits

| Split | Period |
| --- | --- |
| Train | Jan 2022 – Dec 2024 |
| Validation | Jan 2025 – Jun 2025 |
| Test | Jul 2025 – Dec 2025 |

## Scalability

| Service | Scaling behaviour |
| --- | --- |
| Firebase Hosting | Serves static files; no servers to manage |
| Cloud Run | Scales 0→N replicas per request concurrency; stateless |
| Per-request SARIMA | One small fit per `/forecast`: 0.03–0.6 s in a local container on a heavily loaded laptop; the `statsmodels` import (1–17 s there) runs at startup. On Cloud Run, a whole warm `/forecast` round trip took 0.14–0.33 s (see the tradeoff below). No forecast cache |
| Cloud Run Job | A daily trigger starts one execution. The pointer is written with a generation precondition, so a second publisher that loses the race exits 3 instead of overwriting. A run whose inputs are unchanged is a no-op that exits 0 |

### Design tradeoff: refit per request vs precomputed forecasts

The API fits SARIMA again on every `/forecast` call instead of serving forecasts computed in
advance. The benefit is consistency without a batch job: each answer comes from whatever store
the API holds at that moment (the cloud store it re-reads every 10 minutes, or the baked copy),
so a new BART month reaches the forecasts within about 10 minutes of the ingest job
publishing it, and no
second job has to recompute and upload forecasts that could fall out of step with the store.
The cost is latency and CPU on every request, and the statsmodels import on each cold start.
Precomputed forecasts (one file of 50 stations × 6 months, rebuilt after each publish) would
answer faster, since the server would only read a file.

Measured on 2026-12-09 at 11:05 UTC from a laptop with `curl -w '%{time_total}'`: five
sequential `POST /forecast` calls with the body the site's "Fetch Live from API" button sends
(`{"station_id": "EM", "horizon_hours": 6}`) took 0.334, 0.239, 0.167, 0.186 and 0.141 s
(median 0.19 s). Three `GET /health` calls, which fit nothing, took 0.096–0.148 s. These are
end-to-end times (network, TLS and server together). Comparing medians (0.19 s against
0.11 s for `/health`), the refit adds about 0.08 s when the service is warm. The service was already warm: the first call was the slowest
but nowhere near a cold start, so no cold start was observed. A cold start adds the container
start and the statsmodels import; the site allows 45 s for it.

### Design tradeoff: daily ingest job vs monthly manual rebuild

The Cloud Run Job runs every day (03:15 Pacific), gated and monitored: it rebuilds the feature
store, checks it before publishing, and moves the serving pointer last. The reason is to exercise
that gated, monitored path now, because it will matter once inputs change daily (for example
station crowding). The cost is more moving parts than SARIMA needs today: SARIMA reads monthly
ridership only, BART publishes a month at a time and its workbooks are uploaded by hand, so most
daily runs find no new input and exit as no-ops. A monthly manual rebuild (after uploading the new
workbook, rebuild and publish the store by hand) would suffice today.

### Design tradeoff: one Python environment vs a pinned serving image

The benchmark and every script run in one environment, Python 3.14 with pandas 3.0.6 and
statsmodels 0.15.0 (`pyproject.toml`, `requirements-lock.txt`). The API does not: its Docker image
(`Dockerfile.api`) runs Python 3.11 with pandas 2.2.0 and statsmodels 0.14.4. The reason is a
stable, small serving image whose pins do not move when the research environment is upgraded. The
cost is that the same SARIMA fit can come out slightly differently in the two environments: the
served P50 (and P10/P90) can differ from the site's forecast by up to 2 riders (the largest
difference measured is 1.03). `tests/test_api.py`
(`test_backtest_equals_the_websites_sarima_forecasts`) enforces that bound; see
[api.md](api.md). One environment for both would remove the drift but tie the serving image to
every research upgrade.

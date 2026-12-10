# Cloud deployment

Everything runs in Google Cloud project `cs-163-final-project-tra-f1136`. Design
and rationale: [cloud-ingestion-design.md](cloud-ingestion-design.md). Overview
diagram: [README § Architecture](../README.md#architecture).

## Infrastructure

| Component | GCP service | Details |
| --- | --- | --- |
| Website | Firebase Hosting (the live site) | Static files from `website/`, configured in `firebase.json`. An older copy on App Engine Standard (`python312`, `website/app.yaml`) was stopped on 2026-12-09: app disabled, versions kept, rollback in [DATA_PIPELINE.md](DATA_PIPELINE.md) |
| Forecast API | Cloud Run service `transit-api` (us-west2) | FastAPI container; gen2, `--cpu-boost`; service account `transit-api` (`roles/storage.objectViewer` on the bucket only); the bucket is mounted read-only at `/mnt/store` with `SERVING_STORE_DIR=/mnt/store` |
| Data bucket | Cloud Storage `gs://cs-163-final-project-tra-f1136-transit-data` (us-west1) | Versioning on, public access prevented, uniform access, noncurrent versions deleted after 30 days |
| Ingest job | Cloud Run Job `transit-ingest` (us-west2) | Fetch → rebuild → gate → publish. 1 CPU, 2 GiB, 15 min timeout, no retries; service account `transit-ingest` (`roles/storage.objectUser` on the bucket only) |
| Scheduler | Cloud Scheduler `transit-ingest-daily` (us-west2) | 03:15 America/Los_Angeles; calls the job's `:run` endpoint as `transit-scheduler` (`roles/run.invoker` on the job only) |
| Route assistant | Cloud Run service `transit-assistant` (us-west2) | Separate service, own service account and Dockerfile (`Dockerfile.assistant`, built by `cloudbuild.assistant.yaml`); see [assistant.md](assistant.md) |
| Images | Artifact Registry `us-west2-docker.pkg.dev/<project>/transit-repo` | `transit-api:<commit>` (and `:tag1`), `transit-ingest:<commit>` |
| Builds | Cloud Build | `cloudbuild.yaml` builds `Dockerfile.api`; `cloudbuild.ingest.yaml` builds `Dockerfile.ingest`; both `linux/amd64`, tagged with the commit. Neither deploys |

BigQuery, Cloud Functions and Pub/Sub are not used.

## What is live, and how to check

`GET https://transit-api-308878596074.us-west2.run.app/health` names the served
model and store: `store_source` (`cloud` or `baked`), `store_run_id`,
`store_sha256` and `store_last_month`.

Verified on 2026-12-09 (13:50 PST; 21:50 UTC), after the Jan–Nov 2026 BART workbooks were
published (the store now runs through **Nov 2026**):

- The eleven workbooks were uploaded to `raw/bart/` and `gcloud run jobs execute transit-ingest
  --region us-west2 --wait` ran (execution `transit-ingest-cltlr`, image `transit-ingest:a156811`).
  All 10 gate checks passed, including the SARIMA backtest at 3.21%, and the job published run
  `20261209T214347Z-708184`: 3,550 rows, 50 stations, 2019-01 to 2026-11, store sha256 `30f64f85…`.
  Every 2026 month equals the workbook's Grand Total; the 2019–2025 rows equal the previous store's.
- `/health` reports `store_source: "cloud"`, `store_run_id: "20261209T214347Z-708184"`,
  `store_last_month: "2026-11-01"` (before: run `20261207T111518Z-4f013d`, sha256 `ee7613cb…`,
  last month 2025-12-01). The API swapped stores within its 600 s TTL; no image or service
  setting changed.
- `POST /forecast` with no `as_of` now returns **Dec 2026 – May 2027** for all 50 stations.
  With `as_of` 2025-06-30 and 2025-12-31, all 50 stations return exactly the values they returned
  before the upload (1,800 numbers, difference 0). Those agree with the published Jul–Dec 2025
  forecasts (`docs/window_forecasts.csv`) and the frozen Jan–Jun 2026 file to within 3e-6
  relative; the 2-decimal files were written on Python 3.14 / statsmodels 0.15, so some last
  digits differ, as they did before the upload.
- `scripts/smoke_cloud.sh` passed 7 of 7 checks, including 50 live forecasts at
  `as_of=2025-06-30` scoring 3.21% WAPE (3.2110) over 300 station-months.
- With the service warm (min instances 1), 150 sequential `POST /forecast` calls from a laptop
  took 0.126–0.307 s each, median about 0.15 s.

Verified on 2026-12-08 (20:50 PST; 2026-12-09 04:50 UTC), from a laptop with no gcloud session:

- `/health` reports `store_source: "cloud"`, `store_run_id: "20261207T111518Z-4f013d"`, store
  sha256 `ee7613cb…`, `store_last_month: "2025-12-01"`, model SARIMA(0,1,1)x(0,1,1,12) with the
  raw band ("no method passed validation").
- Both website hosts (Firebase and App Engine) served all 13 `website/data/*.json` files
  byte-identical to branch `final/pa5` as it was at that time. Only Firebase Hosting has been
  deployed since. The App Engine app was disabled on 2026-12-09 (its address now returns 404;
  see the table above), so the Firebase address is the one to use.
- Not re-checked that day: the deployed image digest and `scripts/smoke_cloud.sh`, which both
  need gcloud. The last full smoke run is the 2026-10-28 one below.

Verified on 2026-10-28:

- The API ran image `transit-api:a156811` (deployed by digest `sha256:2d23c42f…`; the tag is a
  pre-rewrite commit id, now `fc9457a`, see [commit-id-map.tsv](commit-id-map.tsv)) and served the
  cloud store published by run
  `20261028T084556Z-5e1329` (store sha256 `f19f6051…`, last month 2025-12).
- `scripts/smoke_cloud.sh` against the live system passed 7 of 7 checks,
  including 50 live `/forecast` calls at `as_of=2025-06-30` that score 3.21%
  WAPE over 300 station-months, matching the published leaderboard.
- The ingest job's first execution fetched Jan–Sep 2026 weather and Sharks data,
  rebuilt the store, passed all 10 gate checks and published in 1m04s. Two later
  runs logged `unchanged` and exited 0.
- Both website hosts served `main`; all six `website/data/*.json` files were
  byte-identical to the repository.

Before 2026-10-28 the live API was a May 2026 image that answered `/forecast`
with `No module named 'chronos'`.

For a live demo, keep one instance warm and turn it off afterwards:

```bash
gcloud run services update transit-api --region us-west2 --min-instances=1   # before
gcloud run services update transit-api --region us-west2 --min-instances=0   # after
```

## What the cloud pipeline does not do

- **Forecasts do not refresh nightly.** The job fetches new weather and Sharks
  data, which no forecast reads (SARIMA uses `ridership` alone), and it
  publishes a new store only when its inputs change. The API's forecast origin
  moves only when a new BART workbook is uploaded.
- **BART ingestion is manual.** bart.gov answers automated requests with HTTP
  403, so each workbook is downloaded in a browser and uploaded to `raw/bart/`.
- **The cloud store is not byte-identical to the committed one.** The job builds
  on Python 3.11 / pandas 2.2; the committed store (`6cde32d4…`) was built on
  Python 3.14 / pandas 3. The gate checks that `ridership` is exactly equal and
  covariates agree within `1e-9`. The leaderboard, charts and website read the
  committed store.

## The publish gate

Every check must pass before a store is published; `gate.json` records each one.

1. `validate_feature_store` in strict mode reports no error.
2. `(station_id, timestamp)` keys are unique.
3. Every month has the committed store's 50 stations.
4. Every key of the committed store is present, with `ridership` exactly equal
   and covariates within `1e-9` (NaN equals NaN).
5. No month the API currently serves disappears.
6. No month is later than the last closed month.
7. SARIMA fitted on the candidate at `as_of=2025-06-30` still scores 3.21% WAPE
   over the 50 stations.

(The gate reports these as 10 named checks: `validate_feature_store`,
`unique_keys`, `station_set`, `tracked_columns`, `tracked_keys_present`,
`ridership_exact`, `covariates_within_rtol`, `served_months_retained`,
`no_future_month`, `sarima_backtest`.) A failed gate exits 1 and leaves the
serving pointer untouched.

## How the API picks its store

If `SERVING_STORE_DIR` is set, the API reads `processed/serving.json`, loads the
parquet it names and checks its sha256. Any failure logs a warning and the API
serves the store baked into its image. It re-reads the pointer every
`STORE_TTL_SECONDS` (default 600) and swaps to a new `run_id`; a failed reload
keeps the current store.

## Data in the bucket

| Data | Location | Notes |
| --- | --- | --- |
| Raw inputs | `raw/bart/`, `raw/weather/`, `raw/events/` | The 20 inputs the committed store was built from (4 BART zips, 12 monthly 2025 workbooks, 2 weather and 2 events archives), checked against sha256s pinned in `configs/ingest.yaml`, plus objects the job fetches (2026 weather and Sharks) and the eleven Jan–Nov 2026 BART workbooks uploaded on 2026-12-09 (not pinned; their sha256s are in `data/MANIFEST.md` and in the run's `manifest.json`). BART workbooks are uploaded by hand. Optional `raw/caltrain/awr_monthly.csv` (uploaded by hand after each Caltrain report; checked, never blocks BART) |
| Published stores | `processed/runs/<run_id>/` | `feature_store.parquet`, `gate.json`, `manifest.json`, and `caltrain_store.parquet` when a valid Caltrain series was uploaded. Written once, never overwritten |
| Serving pointer | `processed/serving.json` | The only overwritten object: `run_id`, `store_object`, `store_sha256`, `input_fingerprint`, `published_at`. Written last, only after the gate passes |

Forecasts are not stored: each `/forecast` fits SARIMA from the store.

## Containers

- **`Dockerfile.api`** (Cloud Run service): `python:3.11-slim`; copies `api.py`,
  `models/baselines/arima.py`, `evaluation/calibration.py`, `configs/model.yaml`
  and the committed feature store (the fallback); installs `statsmodels`. No
  forecast cache and no `chronos-forecasting`.
- **`Dockerfile.ingest`** (Cloud Run Job): the same pins plus `openpyxl`,
  `requests` and `google-cloud-storage`; entrypoint
  `python -m machine_learning_files.cloud_ingest`. `--dry-run` and
  `--bucket file:///<dir>` run it against a local directory with no GCP.

## Deploy commands

Tag every build with the commit, then deploy by digest so a revision names
exactly the image it runs. The bucket, service accounts and IAM bindings are
created once, as in [cloud-ingestion-design.md](cloud-ingestion-design.md) §5.

```bash
P=cs-163-final-project-tra-f1136
R=us-west2
B=$P-transit-data
TAG=$(git rev-parse --short HEAD)
REPO=us-west2-docker.pkg.dev/$P/transit-repo

# Ingest job: build, deploy, schedule
gcloud builds submit --config=cloudbuild.ingest.yaml --substitutions=_TAG=$TAG .
gcloud run jobs deploy transit-ingest --image $REPO/transit-ingest:$TAG --region $R \
  --service-account transit-ingest@$P.iam.gserviceaccount.com --set-env-vars INGEST_BUCKET=gs://$B \
  --cpu 1 --memory 2Gi --task-timeout 15m --max-retries 0
gcloud run jobs add-iam-policy-binding transit-ingest --region $R \
  --member serviceAccount:transit-scheduler@$P.iam.gserviceaccount.com --role roles/run.invoker
gcloud scheduler jobs create http transit-ingest-daily --location $R \
  --schedule "15 3 * * *" --time-zone America/Los_Angeles \
  --uri https://run.googleapis.com/v2/projects/$P/locations/$R/jobs/transit-ingest:run --http-method POST \
  --oauth-service-account-email transit-scheduler@$P.iam.gserviceaccount.com

# API: build, then deploy by digest with the bucket mounted read-only
gcloud builds submit --config=cloudbuild.yaml --substitutions=_TAG=$TAG .
DIGEST=$(gcloud artifacts docker images describe $REPO/transit-api:$TAG \
  --format='value(image_summary.digest)')
gcloud run deploy transit-api --image $REPO/transit-api@$DIGEST --region $R \
  --service-account transit-api@$P.iam.gserviceaccount.com --execution-environment gen2 --cpu-boost \
  --add-volume name=store,type=cloud-storage,bucket=$B,readonly=true \
  --add-volume-mount volume=store,mount-path=/mnt/store --set-env-vars SERVING_STORE_DIR=/mnt/store \
  --allow-unauthenticated --port 8080

# Website (from a clean checkout): Firebase Hosting is the live site.
# App Engine (gcloud app deploy website/app.yaml) held an older copy; the app was disabled on 2026-12-09.
firebase deploy --only hosting
```

Add a BART month by hand, then check the system end to end:

```bash
gcloud storage cp Ridership_2026MM.xlsx gs://$B/raw/bart/
gcloud run jobs execute transit-ingest --region $R --wait
API_URL=https://transit-api-308878596074.us-west2.run.app scripts/smoke_cloud.sh
```

`scripts/smoke_cloud.sh --local` checks a local uvicorn and skips the `gcloud`
checks.

## Scalability

- **Firebase Hosting** serves the static files and scales with no server
  management.
- **Cloud Run** scales 0→N stateless replicas by request concurrency.
- **Per-request SARIMA** is one small fit (about 48 monthly points). In a local
  container one forecast took 0.03–0.6 s; the `statsmodels` import (1–17 s
  there) runs at startup, so it lands on the cold start. On Cloud Run, with
  the service warm, five `POST /forecast` calls with the site's request body
  took 0.141–0.334 s end to end from a laptop, median 0.19 s (2026-12-09; the
  numbers and the refit-vs-precompute tradeoff are in
  [ARCHITECTURE.md](ARCHITECTURE.md#design-tradeoff-refit-per-request-vs-precomputed-forecasts)).
  A cold start was not measured. Nothing is cached between requests.

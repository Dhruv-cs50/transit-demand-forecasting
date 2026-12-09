# Site claims audit — model and data claims vs code and runs

**User decisions (2026-10-24):** correct the copy; covariate work is a separate proposal (leaderboard untouched);
remove the `shap` and station-mix cards; remove the EDA section until its plots are regenerated; remove the
report/slides links and the report citation; keep the About bio (confirmed accurate). Items marked
"**Your call**" below were settled by these answers. The changes made after that approval (review R1 fixes, rows 8/12/14/16 notes, 22a–22f, 28a, the
`styles.css` cleanup) were shown to the user, who kept all of them (2026-10-24).

Branch `fix/site-model-claims`, cut from `origin/sprint3/pr-backlog` @ `32a75df` (now `df52bfe`, see docs/commit-id-map.tsv) (main @ `cb7da6d` (now `c19ecf5`, see docs/commit-id-map.tsv) is its
ancestor; #136 is still open, so the backlog branch is current). Line numbers are on that base.

**Evidence run.** The gate2 run from PR #139's sprint (`f606498` (now `09f0002`, see docs/commit-id-map.tsv), pinned env: Python 3.14.0, pandas 3.0.6,
chronos-forecasting 2.3.2): `bart_od_from_xlsx.py` → `merge_pipeline.py` → `feature_engineering.py` →
`models/baselines/benchmarks.py`. Its leaderboard equals the published one on every metric
(SARIMA 3.21 / Prophet 5.75 / Chronos-1 9.70 / SeasonalNaive 10.75 WAPE %, n = 300). Re-derive any row below by
rebuilding the store and running the benchmark as in PR #139's board, story S4b.5
(`bart_od_from_xlsx.py` → `merge_pipeline.py` → `Processing/feature_engineering.py` → `models/baselines/benchmarks.py`).

## The covariate question

| Fact | Evidence |
|---|---|
| Chronos-1 never sees a covariate | `zero_shot.py:162-181` calls `predict_df(…, future_df=…)` inside `try`; `except TypeError` re-runs univariate. In chronos-forecasting 2.3.2, `ChronosPipeline` (t5) inherits `BaseChronosPipeline.predict_df`, whose signature has no `future_df` ("any other columns … will be ignored"); only `Chronos2Pipeline.predict_df` accepts one. The gate2 log has 50 `Falling back to univariate mode` lines, one per station. |
| No other ranked model reads one | `arima.py:146` `SARIMAX(series, order, seasonal_order)`, no `exog`. `prophet_baseline.py:46-50,120` builds a US federal holiday calendar in code; no regressors. `benchmarks.py:63-105` seasonal naive copies last year's value. |
| The covariates are empty where it matters | Feature store (3,000 rows): every weather column is 100% NaN for 2024 and 2025 (raw archive `weather_*_2019-01-01_2023-12-31.parquet`). The event archive is 174 Sharks home games at SAP Center, 2019–2023; `is_game_day` is true on 200/400/400 rows in 2019/2022/2023 and on 0 rows in 2024–25. So the whole test window (Jul–Dec 2025) and the 2024 training year carry no weather and no events. |
| Several "covariates" are artifacts of monthly rows | `hour_of_day` is 0 on every row; `day_of_week`, `is_weekend`, `is_holiday` describe the 1st of the month (the row timestamp). |

### Re-deriving the covariate facts

Run from the repo root after rebuilding the store (any pandas ≥ 2):

```python
import pandas as pd
fs = pd.read_parquet("data/processed/feature_store.parquet")
fs["year"] = pd.to_datetime(fs["timestamp"]).dt.year
weather = ["temp_f", "precip_mm", "windspeed_mph", "is_raining", "humidity_pct", "cloud_cover_pct"]
print(fs.groupby("year")[weather].apply(lambda g: g.notna().mean()).round(3))   # share non-null
print(fs.groupby("year")[["is_game_day", "is_sharks_game"]].sum())            # rows flagged
print(fs["hour_of_day"].unique())                                               # constant
```

Output on the gate2 store (3,000 rows, 50 stations × 60 months):

| year | weather non-null | `is_game_day` rows | `hour_of_day` |
|---|---|---|---|
| 2019 | 1.000 | 200 | 0 |
| 2022 | 1.000 | 400 | 0 |
| 2023 | 1.000 | 400 | 0 |
| 2024 | 0.000 | 0 | 0 |
| 2025 | 0.000 | 0 | 0 |

The fallback count: `grep -c "Falling back to univariate" <benchmark log>` → 50.

## Claims, evidence, proposed change

`sections.jsx` unless noted. "Fixed by #139" = already corrected on PR #139's branch; not edited here.

| # | Where | Claim on the site | Evidence | Proposed change |
|---|---|---|---|---|
| 1 | :91-94 hero lede | Chronos-1 "enriched with weather and events data to capture seasonal and surge patterns" | Covariate table above | Name the four scored models; say no ranked model uses weather or event data yet |
| 2 | :87 hero h1 | "stop by stop, hour by hour" | Target is monthly station totals (`configs/model.yaml` freq `MS`) | "station by station, month by month" |
| 3 | :112 hero card | "STATION · 12TH ST — 3.2% WAPE" | 3.21% is the 300-row network WAPE; 12th St's own SARIMA WAPE is 3.52% | Label "ALL 50 STATIONS" (number unchanged) |
| 4 | :136 tile | "Point forecasts calibrated; intervals are not" | Nothing calibrates a point forecast; coverage 46–97% (leaderboard) | "Intervals not calibrated" |
| 5 | :159 Method 01 | "Open-Meteo hourly weather and a Bay Area events calendar" | Weather aggregated to months, ends 2023; events = Sharks schedule 2019–2023 | Say monthly weather + Sharks schedule, 2019–2023 only |
| 6 | :160 Method 02 | "holiday and school-calendar flags … known-future inputs"; "event covariates are currently constant zero" | No school column; events nonzero 2019–2023, zero 2024–25; nothing reads them | List what exists, the 2023 cut-off, and that no ranked model reads them |
| 7 | :171 Method h2 | "from raw APC feed to a per-stop forecast" | Data is BART monthly OD workbooks; no APC data | "from BART's monthly ridership reports to a per-station forecast" |
| 8 | :172 Method lede | "reproducible end-to-end from a single Makefile … every artifact checksummed and version-pinned" | No Makefile, no checksums anywhere in the repo (template text, f9b8585 (now `5bacf7b`, see docs/commit-id-map.tsv)) | The leaderboard comes from one seeded `benchmarks.py` run; two runs bit-identical (README, board S3.8). *Review R1:* first draft named `run_pipeline.sh`, which cannot reproduce the table (row 28a) |
| 9 | :198-203, :236-251 Dataset | "Network composition" bars 44 / 32 / 14 / 10 "% of station-months" | Hand-entered in c5f5891 (now `f397fba`, see docs/commit-id-map.tsv); no code computes them. The 4 core SF stations are 8% of station-months (29.3% of 2025 boardings) | Remove the card |
| 10 | :216 Dataset lede | "fused with Open-Meteo weather and a curated Bay Area events calendar" | As 5 | Same correction as 5 |
| 11 | :233 Dataset | "No future leakage — covariates rely only on data observable at prediction time" | No model uses covariates; future weather would be observed, not forecast | "Every model is fit only on data before the test window" (`benchmarks.py:429,461,477`, `train_cutoff=val_end`) |
| 12 | :204-208, :254-266 feature catalog | 12 "known-future covariates", incl. "Hour of day", "Is post-COVID period", "Station OD volume"; "influence ordering is illustrative" | `hour_of_day` constant; no post-COVID or OD-volume column | Show only columns that exist and vary; footnote: 2019–2023 coverage, unused by ranked models, influence not measured. *Review R1:* lags/rolling windows are row shifts (`feature_engineering.py:497-500`), so labelled "rows back", with the 2020–21 gap noted. *S4f.1:* they now count calendar months, so labelled "months back"; a lag that lands in 2020–21 is empty; a rolling window uses only the months in it that have data, and is empty when too few do. The `feature_engineering.py:497-500` reference above is the pre-fix code, now `_add_calendar_month_lags` |
| 13 | :284-293, :335-354 Results | "Top known-future covariates" bars 0.46 … 0.15, "illustrative from ablation study" | Values from template f9b8585 (now `5bacf7b`, see docs/commit-id-map.tsv) (labels "Boardings lag-24h", "Stop embedding"); relabelled 77ee1aa (now `474a122`, see docs/commit-id-map.tsv). `Processing/ablation.py` needs a fine-tuned AutoGluon predictor, which has never existed | Remove the card (and the unused `cm` constant) |
| 14 | :39, :98, :373, :375 | "Live demo", "Try the live demo", "Where is the rush, right now?" | Map shows 12-month average levels × illustrative curves (#139 lede); nothing is live | Eyebrow "Map demo", button "Try the map demo", a heading with no "right now"; nav link "Demo" (beside the existing "Map Demo ↗" link) |
| 15 | :363-381 Demo features + lede | "see how the model adjusts boardings", "updates in real time" | — | Fixed by #139 |
| 16 | :451 Rec 01 | "event covariates are currently constant zero, because the pipeline has no Ticketmaster key" | As 6 | Sharks schedule ends 2023, no Ticketmaster key, nothing reads it; extending both archives is the prerequisite. *Review R1:* title "Integrate surge alerts into operations" → "Extend event and weather data through the forecast window" (surges were never measured) |
| 17 | :453 Rec 03 | "BART's 511 API supports near-real-time OD pulls" | `fetch_511_transit.py` pulls GTFS-RT stop monitoring and historical stop observations (arrival times), not OD counts; `merge_pipeline.py:129` placeholder | Describe what 511 provides; value for this target unmeasured |
| 18 | :524-544 EDA section | 7 plots and captions ("COVID crash (2020)", "Diridon-area stations spike ~40%", "Lag features dominate", …) | All 7 PNGs made 2026-05-11 from a superseded 1,800-row store (~4× today's Total-Trips target). 04 shows game nights *lower*, all at hour 0; 01 has no 2020–21 data; 03 groups by the weekday of the 1st; 05 has only a "Dry" bucket; 10 has no lag features; 02/06 orderings hold but values are ~4× | **Your call** — see question |
| 19 | :626-628 Resources | "Repo · MIT license"; "Chronos-1 fine-tuning" | No LICENSE file; fine-tuning never run (README "AutoETS" note) | Drop "MIT license"; list what the repo runs |
| 20 | :631 Resources | Open-Meteo "used for weather covariates — hourly granularity" | Monthly aggregates, 2019–2023, unused by ranked models | Say so |
| 21 | :100, :514, :626-627 | "Project report (PDF)", "Section 6 of the project report", "Report · 38 pages", "Slides · 22 slides" — all `href="#"` | Template text (f9b8585 (now `5bacf7b`, see docs/commit-id-map.tsv)); no report or slides in the repo | Removed (user). The pull quote stays with citation "project takeaway" (user's choice) |
| 22 | :606-610 About | "Previously: data intern at a Bay Area mobility startup; TA for CS 122; two summers building inference pipelines on AWS" | Template text (f9b8585 (now `5bacf7b`, see docs/commit-id-map.tsv)) | **Your call** — personal, not edited without you |
| 22a | :160 Method 02 tool tag | "scikit-learn" | No tracked Python file imports `sklearn` (`git grep`) | Tag removed |
| 22b | :629 Resources notebook card | "COVID recovery patterns, and the case for temporal splits" | The notebook has summary stats, seasonality, missing-data, correlation plots; no temporal-split discussion; its saved plots are the superseded ones in 18 | Describe its contents; say the plots are due to be regenerated |
| 22c | :289 Results interval caption | "zero-shot forecast · Jan–Jun 2024" | — | Fixed by #139 |
| 22d | :163 Method 05 | "pre-computed outputs exported to JSON powering the website heat map" | `transit-demo.html` on this base reads no exported JSON (hard-coded multipliers) | Fixed by #139 (*Review R1*) |
| 22e | :447 Recs lede | "Three decisions … act on next quarter — derived directly from the model and its audit" | Template text; Recs 01 and 03 are data prerequisites | "Three next steps, drawn from what the benchmark and its audit show" (*Review R1*) |
| 22f | :136 tile marker | "↑" before "Intervals not calibrated yet" | Hard-coded up-arrow on bad news | `dn` set: renders "↓" in the danger colour (*Review R1*) |
| 23 | README:15 | "trains statistical and machine-learning forecasting models" | Chronos runs zero-shot; AutoGluon never ran | "fits statistical models and runs a pretrained foundation model zero-shot" |
| 24 | README:22 | "External covariates from Open-Meteo weather and NHL/Ticketmaster event schedules" | As covariate table | Add coverage (2019–2023) and "no ranked model uses them yet" |
| 25 | README:23 | Model comparison includes "AutoGluon time-series models" | README:55-58 itself: no AutoGluon row has ever been produced | Drop AutoGluon from the comparison list |
| 26 | README:137 | "AutoGluon and Chronos require Python 3.11" | The published benchmark ran Chronos on Python 3.14.0 | "AutoGluon needs Python < 3.14" |
| 27 | README:162 | BART OD data "is fetched directly" | README:394 and `data/MANIFEST.md`: bart.gov returns 403; workbooks are downloaded by hand | Point to the manual download |
| 28a | README:43, :165-184 | "Reproduce with `bash scripts/run_pipeline.sh`" | `set -e`; step 6 `finetune.py` raises `ImportError` without AutoGluon (`finetune.py:107-110`), stopping before `benchmarks.py`; with AutoGluon, the benchmark adds an `AutoGluon_Ensemble` row (`benchmarks.py:535-551`) | Name the four steps that produced the table; say why the script does not (*Review R1*) |
| 28 | README:383 | "Weather and event data are currently aggregated to the monthly modeling cadence" | True, incomplete | Add the 2023 cut-off and that no ranked model reads them |

## Checked and supported (unchanged)

Leaderboard figures everywhere (3.2 / 5.8 / 9.7 / 10.8 %, MAE 3,086 / 5,526, n = 300), coverage 46–97%,
3,000 station-months (2019 + 2022–2025), splits 1,800 / 300 / 300 with train Jan 2022–Dec 2024, 6-month horizon
(all models fit through `val_end` 2025-06), Embarcadero highest volume, SARIMA (0,1,1)(0,1,1,12), Rec 02's
"runs univariate", README's Chronos caveat (:60-67), "All OD pairs" (the target sums every OD pair by origin,
`merge_pipeline.py:213`), README's unseeded-run figures (Chronos 8.06–9.70% WAPE, Prophet coverage 44–46%:
recorded in commit `83b9f3b` (now `07c9e12`, see docs/commit-id-map.tsv) and in `configs/model.yaml:42`, `prophet_baseline.py:126`; unseeded runs cannot be
re-run to the same number by nature), README's validation list (`evaluation/validators.py`:
`check_required_columns`, `check_missing_windows`, `check_station_coverage`, `check_ridership_anomalies`). `index.html`: no model claims; it changes only the `?v=` cache-buster (to v=11: #139 ships v=9 and #140 v=10) and drops `<EDAViz />`. Dead code from the removals (`I.download`, `.shap*` CSS) is deleted.

## Cloud pipeline claims (S9-12, 2026-10-28)

Claims the README, `docs/ARCHITECTURE.md`, `docs/DATA_PIPELINE.md` and `data/MANIFEST.md` make about the cloud
pipeline, with the evidence for each. Board rows are in `docs/sprint-board.md`; "design" is
`docs/cloud-ingestion-design.md`. Live facts were verified by the orchestrator on 2026-10-28 unless the evidence
column says it can be re-run; **re-run** means anyone with read access can repeat it. The site's own copy
(`sections.jsx`) is story S9-15 and is held to the same list.

| # | Claim | Evidence | Status |
|---|---|---|---|
| C1 | A daily Cloud Run Job on Cloud Scheduler fetches Open-Meteo weather and the Sharks schedule into Cloud Storage | Board S9-10: execution `transit-ingest-gmhg4` fetched Jan–Sep 2026 weather and Sharks data into `raw/`. Board S9-11: scheduler `transit-ingest-daily`, 03:15 America/Los_Angeles. **Re-run:** `gcloud scheduler jobs describe transit-ingest-daily --location us-west2`; `gcloud storage ls gs://cs-163-final-project-tra-f1136-transit-data/raw/weather/` | Supported. Wording is "scheduled daily"; the two runs so far were triggered through Scheduler, so no unattended 03:15 firing is claimed |
| C2 | The job rebuilds the feature store from the bucket, validates it, and publishes only if the gate passes | `machine_learning_files/cloud_ingest.py` (docstring, steps 1–6) and `ingest_gate.py` `run_gate`; `tests/test_cloud_ingest.py` (a failed gate leaves the pointer untouched), `tests/test_ingest_gate.py` (each tampering fails). Live: board S9-10, run `20261028T084556Z-5e1329` passed all 10 checks. **Re-run:** `gcloud storage cat …/processed/runs/20261028T084556Z-5e1329/gate.json` | Supported |
| C3 | The API runs SARIMA on Cloud Run from the latest published store, and `/health` names it | `/health` on 2026-10-28: `store_source` `cloud`, `store_run_id` `20261028T084556Z-5e1329`, `store_sha256` `f19f6051…` equal to the pointer. Board S9-11: revision `transit-api-00003-rfb`, `SERVING_STORE_DIR=/mnt/store`. **Re-run:** `curl https://transit-api-308878596074.us-west2.run.app/health`; `scripts/smoke_cloud.sh` | Supported |
| C4 | The API verifies the store's sha256 and falls back to the baked store on any failure | `api.py` module docstring and `_load_cloud_store`; `tests/test_api_serving_store.py` (sha mismatch, missing pointer, missing directory, bad JSON, missing object, escaping path → baked, with a warning). Not exercised against the live bucket | Supported by tests, not by a live fault |
| C5 | A new published run is picked up within `STORE_TTL_SECONDS` (600) | `tests/test_api_serving_store.py` (TTL reload on a new `run_id`; failed reload keeps the store). No second run has been published live | Supported by tests only |
| C6 | The live API at `as_of=2025-06-30` reproduces the published SARIMA 3.21% WAPE | Board S9-11: `scripts/smoke_cloud.sh` 7/7 PASS, 50 live forecasts, WAPE 3.21 over 300 station-months. **Re-run:** `API_URL=https://transit-api-308878596074.us-west2.run.app scripts/smoke_cloud.sh` | Supported |
| C7 | The bucket has versioning, public access prevented, noncurrent versions deleted after 30 days; the raw prefix holds 22 objects | Orchestrator's check, 2026-10-28. **Re-run:** `gcloud storage buckets describe gs://cs-163-final-project-tra-f1136-transit-data`; `gcloud storage ls gs://…/raw/**` | Supported (live fact, not in git) |
| C8 | Least-privilege IAM: ingest SA `objectUser` on the bucket only; API SA `objectViewer` on the bucket only; scheduler SA `run.invoker` on the job only | Board S9-10, S9-11; design §6. **Re-run:** `gcloud storage buckets get-iam-policy`, `gcloud run jobs get-iam-policy transit-ingest --region us-west2` | Supported (live fact, not in git) |
| C9 | BART workbooks are downloaded by hand and uploaded to `raw/bart/`; BART ingestion is not automated | bart.gov answers automated downloads with HTTP 403 (`data/MANIFEST.md`, `bart_od_from_xlsx.py`). The job fetches only weather and Sharks (`ingest_fetch.py`: `fetch_weather`, `fetch_sharks`) | Supported |
| C10 | Weather and Sharks data do not change forecasts | `merge_pipeline.build_feature_store` takes its rows from the BART months (design, first section); the API's SARIMA reads only `ridership` (`api.py` `_run_forecast`, `arima.py` `SARIMAX(series, order, seasonal_order)`, no `exog`). `/health` `store_last_month` is 2025-12-01 although 2026 weather and events are in the bucket | Supported |
| C11 | The cloud store is not byte-identical to the committed store (`6cde32d4…`); the gate compares ridership exactly and covariates within `1e-9` | Hashes: `f19f6051…` vs `6cde32d4…` (`/health`, `data/MANIFEST.md`). Different build environments (Python 3.11 / pandas 2.2 vs 3.14 / pandas 3). Gate: `configs/ingest.yaml` `gate`, `ingest_gate.py`; first run passed (board S9-10) | Supported |
| C12 | The leaderboard, charts and website read the committed store | `models/baselines/benchmarks.py` and `scripts/export_website_data.py` read `data/processed/feature_store_enriched.parquet` (built by `feature_engineering.py` from the committed `feature_store.parquet`) and fall back to the committed store; neither opens the bucket (`git grep -n "storage\|gs://" -- models/baselines/benchmarks.py scripts/export_website_data.py` finds nothing) | Supported |
| C13 | The cloud job is a gated, scheduled copy step for the API, not a nightly forecast refresh | Run logs: both Scheduler-triggered runs logged "unchanged: the 22 raw objects match run …" and exited 0 (board S9-11). Forecast origin moves only with a BART workbook (C9, C10) | Supported |

**Must not be claimed** (each is false or unevidenced; `docs/cloud-ingestion-design.md` §4 lists the same):

| Claim | Why not |
|---|---|
| Forecasts refresh nightly | Nightly runs are no-ops unless inputs change, and fetched weather/events do not move a forecast (C10, C13) |
| BART ingestion is automated | bart.gov returns 403 (C9) |
| Weather or events affect forecasts | No ranked model or the API reads them (C10) |
| BigQuery is used | It is not; design "Dropped" list |
| The cloud store equals the committed store (`6cde32d4…`) byte for byte | The hashes differ (C11) |
| The pipeline picks up new BART months by itself, or a 2026 month has been served | No 2026 workbook has been uploaded; `store_last_month` is 2025-12-01. Story S9-13 |
| The API call latency on Cloud Run is a measured figure | Not measured (README Scalability) |

## Not covered here

`charts.jsx` captions (data-driven, checked), `transit-demo.html`, `api-demo.html`, README API/Docker text (PR #137),
the coverage tile (PR #138), and the forecast section (#139 and the website-freshness session).

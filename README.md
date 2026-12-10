# Bay Area Transit Demand Forecasting

**CS 163 Data Science Senior Project — Dhruv Shah**

Forecasts monthly ridership for all 50 BART stations, six months ahead, with
P10/P50/P90 uncertainty bands. Data ingestion and model inference both run on
Google Cloud.

| | |
| --- | --- |
| 🌐 **Website** | https://cs-163-final-project-tra-f1136.web.app (Firebase Hosting) |
| 🗺 **Live map demo** | https://cs-163-final-project-tra-f1136.web.app/transit-demo.html |
| ⚡ **API playground** | https://cs-163-final-project-tra-f1136.web.app/api-demo.html |
| 🔌 **Forecast API** | https://transit-api-308878596074.us-west2.run.app/docs |
| 🧭 **Route assistant** | https://transit-assistant-308878596074.us-west2.run.app (`POST /chat`; see [docs/assistant.md](docs/assistant.md)) |

---

## CS 163 final submission (Fall 2026, Team 15)

| | |
| --- | --- |
| Repository | https://github.com/Dhruv-cs50/transit-demand-forecasting (public; this is the canonical copy of the project) |
| Public site | https://cs-163-final-project-tra-f1136.web.app |
| Forecast API | https://transit-api-308878596074.us-west2.run.app/docs |
| Snapshot | branch `final/pa5`; the exact commit is in `SNAPSHOT.txt` in the submitted ZIP |

Reproduce the results the report relies on:

```bash
uv sync
uv run pytest -q                               # 815 passed, 2 skipped (80 subtests)
uv run python scripts/eda_claims.py            # docs/exploration/: claim table, summary, figures
uv run python scripts/baseline_experiment.py   # experiments/E001-baseline-rule/: 10.75% vs 7.41% WAPE (--record also logs to experiments/records.csv)
uv run python scripts/significance.py          # docs/significance.json: Wilcoxon tests, per-origin baselines; SARIMA vs Prophet, station level: p = 3.0e-13
```

Or run every reproduce command in this README in one go, and check the outputs:

```bash
bash scripts/reproduce_all.sh          # EDA, E001, Additional evidence, the Jan–Jun 2026 scoring and calibration, significance (about 3-6 min)
bash scripts/reproduce_all.sh --full   # also the benchmark chain and Caltrain first (about 5-11 min more)
```

It copies `docs/`, `experiments/`, `website/data/` and `forecasts/frozen/` to a temporary folder
before running, then compares every output with that copy (`diff -r`) and with
`docs/covariate_experiment.csv` (`cmp`). It needs no `.git`, so it also works from the unzipped
ZIP. One file is allowed the known SARIMA refit difference explained below:
`website/data/forecasts_sarima.json` is compared by `scripts/compare_json_within.py`, which prints
every value that moved and accepts a number only if it moved by at most 1 trip (everything else in
the file must be identical). It exits 0 when every other output is byte-identical and that file is
within 1 trip, and 1 otherwise; then it keeps the temporary copy and prints its path, so the
difference can be inspected.

**Reproduce check.** The copy is taken from the tree as it is, so on its own it would also pass on
an edited tree. The last step therefore checks the outputs against `docs/outputs.sha256`, a
committed `shasum -a 256` manifest of the 25 tracked files the fast set writes (the `docs/` JSON
and CSV results, `docs/exploration/`, `experiments/E001-baseline-rule/` and
`docs/covariate_experiment.csv`), with `shasum -a 256 -c`. It is checked in both modes; it leaves
out `forecasts_sarima.json`, which the fast set does not write and `--full` may move by 1 trip.
`tests/test_outputs_manifest.py` fails if a listed file is missing or no longer matches. When an
output changes on purpose, rerun the script that writes it, commit the new output, and regenerate
the manifest from its own path list (written to a temporary file first, because redirecting
straight into `docs/outputs.sha256` would empty the list before it is read):

```bash
tmp=$(mktemp) && shasum -a 256 $(awk '{print $2}' docs/outputs.sha256) > "$tmp" && mv "$tmp" docs/outputs.sha256
```

Add a path to the list by hand if a new script writes a new tracked output.

Timings, on a laptop, each run from a fresh `git archive` (no `.git`, no 2026 workbooks, so the
2026 scripts read `data/actuals_2026.csv`): on 2026-12-09, commit `30861da`, the fast set took
3 min 13 s, every output was byte-identical and the manifest check passed. `--full` was last timed
on commit `465badc` (2026-12-09): 7 min 31 s; every other output was byte-identical, and in
`forecasts_sarima.json` 14 values moved by 1 trip, so it exited 0.

`uv run pytest` runs the main suite on Python 3.14. It skips `tests/test_api.py` and
`tests/assistant/` (`tests/conftest.py`), because the API and route-assistant tests need their
own Python 3.11 environments, as in CI: the API job runs 86 tests (`tests/test_api.py`,
`tests/test_api_serving_store.py`, `tests/test_ingest_gate.py`) plus 1 in
`tests/test_cloud_ingest.py`, and the assistant job runs 492 (see Tests below).

Saved results: the leaderboard's WAPE and MAE are the `2025-H2` rows of
`website/data/backtest_windows.json` (two decimals), which also holds the other two origins. Its
coverage column is `Coverage_pct` in `website/data/model_comparison.json` (the published P10–P90
bands), except SARIMA's row, which is its own band (`Coverage_raw_pct`); that file's WAPE is
rounded to one decimal for the site. Prophet's,
Chronos-1's and seasonal naive's bands are conformal-calibrated (methods in
[docs/interval-calibration.md](docs/interval-calibration.md)). SARIMA's own band, nominally 80%,
covered 96.7% on the test window because it is too wide. The site publishes it calibrated with one
width factor (k = 0.75, fitted on 2024-H2–2025-H2, validated on Jan–Jun 2026: 83.7%, 95%
station-bootstrap interval 78.0–89.0%; [docs/sarima-calibration-2026.md](docs/sarima-calibration-2026.md);
85.2% on Jul–Nov 2026, scored after the data arrived, k not refit, `docs/score_2026_h2.json`).
Because 2025-H2 is one of the windows k was fitted on, SARIMA's 93.7% there is in-sample. The Results
table below shows the own band's 96.7%. The API serves the same narrowed band (k from
`configs/model.yaml` `interval_scale`), with the own band as `p10_raw`/`p90_raw`. The significance
tests and the persistence baseline at all three origins are in `docs/significance.json`. EDA output
is in `docs/exploration/`, and experiment E001 in `experiments/`. Data rules are in
`docs/data-pipeline-checklist.md`, `data/README.md` and `data/MANIFEST.md`.

## Collaborators and AI use

- **Dhruv Punit Shah**: author and owner of the project, its decisions and its results.
- **Claude (Anthropic), through Claude Code**: AI collaborator. It helped plan, write and review
  code, tests and documentation; most of the tests were written with it.
- Results are checked by automated tests and CI, by the publish gate, by rebuilds that reproduce
  the published metrics, by review passes run in separate Claude sessions, and by live checks of
  the deployed services.

In December 2026 the commit history was rewritten. Only commit messages changed; every file is
identical. Commit IDs written in older documents refer
to the earlier history. [docs/commit-id-map.tsv](docs/commit-id-map.tsv) maps each old ID to its
new one.

## Results

Scored on **Jul–Dec 2025**, the test window: 300 station-months (50 stations × 6
months ahead), the same 300 for every model. No model setting was tuned on it (SARIMA's
order and Prophet's Fourier order were fixed on 2026-10-21, before the 2025 workbooks were
read), but it was partly used for model selection: the API switched to SARIMA on
2026-10-22 (`3d105ea`), after the first test leaderboard (`ba6082f`). The clean test is the
frozen Jan–Jun 2026 forecast below.
WAPE is the main metric because stations differ in size by about 27× (mean
monthly trips 2022–25, Embarcadero against Pittsburg Center;
`docs/exploration/claims.md`).

| Model | WAPE | MAE (trips/month) | P10–P90 coverage (target 80%) |
| --- | ---: | ---: | ---: |
| **SARIMA (0,1,1)(0,1,1,12)** | **3.21%** | **3,086** | 96.7% |
| Prophet (per station) | 5.75% | 5,526 | 74.0% |
| Chronos-1 zero-shot (`chronos-t5-small`) | 9.70% | 9,321 | 84.7% |
| Seasonal naive ("same month last year") | 10.75% | 10,333 | 83.7% |

- **Clean test on Jan–Jun 2026.** The Jan–Jun 2026 SARIMA forecast was frozen on
  December 8 (Pacific; 05:52 UTC December 9) from data through Dec 2025, before the 2026 workbooks entered the project
  (BART had already published them). Scored afterwards: WAPE 4.21% against 12.56% for
  seasonal naive, SARIMA better at 48 of 50 stations, P10–P90 coverage 94.3% for SARIMA's own band
  (83.7% with the published width factor k = 0.75). Worst months
  are March and June, about 6.7% too low. Reproduce with
  `uv run python scripts/score_frozen_2026.py` (result: `docs/frozen_2026_score.json`). It reads
  the six workbooks from `data/raw/bart/` if they are there (downloaded through a web browser from
  bart.gov's ridership page; git ignores the folder), and otherwise `data/actuals_2026.csv`, the same
  station-month numbers written from them; either way the JSON is the same. Their sha256 hashes
  are in `data/MANIFEST.md`, in the CSV and in `workbooks_sha256` in the JSON.
  `score_2026_alternatives.py`, `calibrate_sarima_2026.py` and `weekday_adjustment.py` read the
  2026 actuals the same way, so they also run from the ZIP, which has no workbooks.
  - After the fact (run Dec 9 after the 2026 workbooks entered the project, data through Dec 2025 only, no settings chosen on 2026; only SARIMA was frozen in advance), the other models on the same months: pooled 4.43% (SARIMA better at 29/50 stations, Wilcoxon p = 0.11), ETS 5.04% (31/50, p = 0.057), Prophet 6.41% (42/50, p = 1.4e-8); the SARIMA+pooled average, 4.10%, beats SARIMA at 36/50 (p = 0.12, not significant). See `docs/alternatives_2026_score.json` (`uv run python scripts/score_2026_alternatives.py`).
  - Three more checks, scored after the data arrived (Dec 9); not frozen in advance; settings unchanged from the Dec 2025 configuration. **Jul–Nov 2026** from a June 2026 origin (every method refit on data through Jun 2026; 250 station-months): SARIMA 3.21% (bias +1.8%), pooled 2.73% (SARIMA better at 20/50 stations, Wilcoxon p = 0.19), ETS 4.06% (37/50, p = 0.0005), Prophet 5.02% (43/50, p = 4.6e-7), persistence 7.02% (47/50), seasonal naive 12.74% (49/50); the SARIMA+pooled average, 2.52%, beats SARIMA at 33/50 (p = 0.0008). SARIMA's band covers 93.2% raw and 85.2% with k = 0.75 (not refit); its worst station is Milpitas (18.9%); Milpitas was second-worst on Jan–Jun 2026 and worst on Jul–Nov. **Persistence on Jan–Jun 2026** (Dec 2025 carried forward): 14.07%, SARIMA better at 49/50 (p = 5.3e-15). **Growth flag at the Dec 2025 origin** (`growth_flag_check.py`'s rule, unchanged): flags Millbrae (MB) and Pittsburg Center (PC), 11th and 41st of 50 by Jan–Jun 2026 SARIMA WAPE, so it misses the three worst (SO, ML, OA). See `docs/score_2026_h2.json`, `docs/persistence_2026h1.json` and `docs/growth_flag_2026.json` (`uv run python scripts/score_2026_h2.py`, about 20 s).
  - **What 2026 changes.** SARIMA is the lowest single method on Jan–Jun 2026 (six scored, persistence included), and only there: on Jul–Nov 2026 pooled was lower (a tie, p = 0.19). SARIMA stays the recommended and deployed model because it is the only method frozen before the 2026 data and, unlike the pooled model and the average, it has a P10–P90 band; not because it is the best point forecast: the SARIMA+pooled average was lower on every window from Jul 2025 on (3.12% vs 3.21% on the test window, p = 0.07; 4.10% vs 4.21% on Jan–Jun 2026, p = 0.12; 2.52% vs 3.21% on Jul–Nov 2026, p = 0.0008). The average is the lead candidate for the next frozen test, where both are frozen and scored once. Caveats: the average and pooled were added after the test window; Jul–Nov was scored after the data arrived; the station-level p-values are optimistic, because the 50 stations share monthly shocks.
  - Weekday-count test (after the fact: designed once the March and June misses were seen; nothing deployed changed): SARIMA fitted on trips per working weekday (Mon–Fri minus federal holidays) and scaled back cuts March 6.90% → 5.16% and June 6.84% → 4.10%, the two months with one more weekday than in 2025, but January and May, with one fewer, get worse (2.40% → 6.16%, 2.90% → 7.88%), so Jan–Jun WAPE rises 4.21% → 4.83% (worse at 34 of 50 stations, Wilcoxon p = 0.006), and it is worse in all three backtest windows too. See `docs/weekday_adjustment.json` (`uv run python scripts/weekday_adjustment.py`).
- **SARIMA is the lowest single method on the test window.** It beats Prophet at 46, persistence at
  48 and seasonal naive at 48 of 50 stations. Against Prophet, a two-sided
  Wilcoxon signed-rank test with the station as the unit (n = 50) gives
  p = 3.0e-13; the row-level test (n = 300 dependent station-months) gives
  8.0e-21 and overstates the evidence. See `docs/significance.json`.
- **How sure are the WAPE gaps?** A station-cluster bootstrap (2,000 resamples of the 50 stations, seed 163) gives 95% intervals on SARIMA's pooled WAPE minus each comparator's, which weights stations by trips (the Wilcoxon test weights them equally). On the test window every gap excludes zero: pooled −0.79 pp [−1.34, −0.22], ETS −0.85 [−1.23, −0.46], Prophet −2.54 [−2.95, −2.01], seasonal naive −7.54 [−8.67, −6.31]. On Jan–Jun 2025 only ETS and seasonal naive exclude zero; on the tuning window SARIMA is worse than pooled, ETS and Prophet. No 2026 interval: the other methods' 2026 per-station forecasts are not saved. See `docs/wape_difference_ci.json` (`uv run python scripts/wape_difference_ci.py`).
- **No clear growth of error with the horizon** on this one window: under 4.5%
  at every step (2.6 / 2.5 / 3.3 / 3.5 / 4.4 / 2.9% for months 1–6).
- **All four models, three half-years.** Each model refit at each origin and
  scored on the same 300 station-months (WAPE, lower is better):

  | Model | Jul–Dec 2024 ¹ | Jan–Jun 2025 | Jul–Dec 2025 (test) |
  | --- | ---: | ---: | ---: |
  | SARIMA | 6.36% | **4.27%** | **3.21%** |
  | Prophet | **5.36%** | 4.58% | 5.75% |
  | Chronos-1 zero-shot | 8.92% | 9.60% | 9.70% |
  | Seasonal naive | 6.62% | 8.17% | 10.75% |
  | Persistence ² | 9.06% | 13.93% | 7.41% |

  ¹ Prophet's Fourier order and SARIMA's airline order were both chosen by
  looking at Jul–Dec 2024, so it is not a clean holdout. SARIMA has the lowest
  WAPE of the models in this table on both untuned windows; Prophet edges it on the tuned one. On Jan–Jun
  2025 SARIMA (4.27%) beats Prophet (4.58%) at only 25 of 50 stations.

  ² The last observed month carried forward, computed from the actuals by
  `scripts/significance.py`. Which simple rule is better depends on the
  forecast origin: seasonal naive from Jun 2024 and Dec 2024, persistence from
  Jun 2025.
- **Read it as 3.2–6.4%, not 3.2%.** 3.21% is SARIMA's best of the three half-years.
- **A small statistical model beat a foundation model.** With about 40 monthly
  points per station and strong yearly seasonality, the "airline" SARIMA
  (one trend difference, one seasonal difference, two parameters) outperforms
  Chronos-1, which runs zero-shot and without covariates.
- **Weather and Sharks games do not help at monthly resolution.** In a
  pre-registered experiment, adding observed weather to SARIMA raised WAPE to
  3.79% (worse at 42 of 50 stations); Sharks home games gave 3.19%,
  indistinguishable from noise (p = 0.54).
- **Reproducible.** Two runs of the benchmark are byte-identical; Prophet and
  Chronos are seeded.
- **Honest about intervals.** Point forecasts were never tuned on the test
  window; the interval calibration methods were revised after looking at it,
  so treat the coverage column with care. SARIMA's own band is over-wide; the
  site and the API narrow it by a width factor k = 0.75 chosen by a rule committed before
  the check, and checked out of sample on Jan–Jun 2026 (83.7%, target 75–85%) and Jul–Nov 2026 (85.2%, horizons 1–5, k not refit).
  Reproduce with `uv run python scripts/calibrate_sarima_2026.py`.

Full detail — calibration methods, Chronos caveats, the largest misses, and
superseded figures: [docs/results.md](docs/results.md).

## Data

- **Target:** monthly trips entering each BART station (BART's "Total Trips"
  origin–destination workbooks, summed over destinations). 50 stations ×
  60 months: 2019 and 2022–2025. 2020–21 is excluded because the pandemic broke
  every seasonal pattern.
- **Splits (chronological):** train Jan 2022 – Dec 2024, validation Jan – Jun
  2025, test Jul – Dec 2025.
- **Covariates:** Open-Meteo weather (hourly, aggregated to months) and San Jose
  Sharks home games (NHL API), joined by month. Months no archive covers are
  stored as unknown, not as zero.
- **What the data shows** (`uv run python scripts/eda_claims.py`, which writes
  `docs/exploration/`): ridership is still recovering — yearly totals were
  35.0%, 40.5%, 43.1% and 47.3% of 2019 for 2022–2025 — and demand is
  concentrated: Embarcadero, Powell and Montgomery lead, and the four busiest
  stations carry 29.2% of all 2022–25 trips (the five busiest 32.7%).
- **The site's EDA figures** (`website/data/eda_plots/*.png`) come from
  `transit_eda/notebooks/eda_complete.ipynb`. It reads the committed feature store and the two
  Sharks-schedule files committed in `transit_eda/events/` (hashes in `data/MANIFEST.md`).
  Jupyter is not in the locked environment, so add it for one run:
  `uv run --with nbconvert==7.17.2 --with ipykernel==7.4.0 jupyter nbconvert --to notebook --execute transit_eda/notebooks/eda_complete.ipynb --output-dir /tmp/eda_run`.
  It rewrites the four PNGs (byte-identical to the committed ones on 2026-12-09, from a clone
  with no `data/raw/`) and writes the executed notebook to `/tmp/eda_run/`.

bart.gov blocks automated downloads (HTTP 403), so the BART workbooks are
downloaded by hand; their hashes are pinned in [data/MANIFEST.md](data/MANIFEST.md).
The merged feature store is committed (`data/processed/feature_store.parquet`).

## Architecture

```mermaid
flowchart LR
    subgraph Offline["Offline pipeline (local / CI)"]
        FS[feature_store.parquet\ncommitted] --> FE[feature engineering] --> BM[benchmarks.py\n4 models] --> EX[export\nwebsite/data/*.json]
    end

    subgraph GCP["Google Cloud"]
        SCH[Cloud Scheduler\n03:15 daily] --> JOB[Cloud Run Job\ntransit-ingest]
        JOB -->|fetch weather + Sharks\nrebuild, gate, publish| GCS[(Cloud Storage\nraw/ + processed/)]
        GCS -->|read-only mount| API[Cloud Run\nFastAPI · SARIMA]
        WEB[Firebase Hosting\nstatic website]
    end

    BART([BART workbooks\nuploaded by hand]) --> GCS
    EX --> WEB
    USER([Browser]) --> WEB
    WEB -->|POST /forecast| API
```

- **Inference on Cloud Run.** A FastAPI service fits SARIMA per request and
  returns P10/P50/P90 for any station. It reads the latest store the ingest job
  published, checks its sha256, and falls back to the store baked into its
  image if anything is wrong. `GET /health` names the model and the store run it
  is serving.
- **Ingestion on Cloud Run Jobs.** Each day Cloud Scheduler starts a job that
  fetches new weather and Sharks data into Cloud Storage, rebuilds the feature
  store from the bucket, and publishes it only if a 10-check gate passes —
  including "ridership exactly equals the committed store" and "SARIMA still
  scores 3.21% on the holdout".
- **Least privilege.** Each component has its own service account with one role
  on one resource; the bucket is private and versioned.
- **Verified live.** On 2026-12-09 BART's Jan–Nov 2026 workbooks were uploaded and the
  ingest job published run `20261209T214347Z-708184` (all 10 gate checks passed), so the
  API's store now runs through **Nov 2026** and its default forecast is **Dec 2026 – May 2027**.
  `scripts/smoke_cloud.sh` then passed 7 of 7 checks against the deployed system, including
  50 live forecasts at `as_of=2025-06-30` that reproduce 3.21% WAPE
  ([docs/deployment.md](docs/deployment.md#what-is-live-and-how-to-check)). The leaderboard and
  the website's charts still use the committed store, which ends in Dec 2025.

What it does **not** do: forecasts do not refresh nightly (new weather cannot
change a SARIMA forecast, which uses ridership only), and BART ingestion is
manual. A new month reaches the API once its workbook is uploaded to the bucket.

Infrastructure, deploy commands, the gate, and the bucket layout:
[docs/deployment.md](docs/deployment.md). API reference:
[docs/api.md](docs/api.md). Design rationale:
[docs/cloud-ingestion-design.md](docs/cloud-ingestion-design.md).

## Website and demos

A static React site in `website/` (no build step), served by Firebase Hosting. (An older copy
on App Engine was stopped on 2026-12-09, with its versions kept; use the Firebase address,
https://cs-163-final-project-tra-f1136.web.app. Rollback: `docs/DATA_PIPELINE.md`.) It reads JSON exported from the benchmark run, so every number on the
page comes from the data.

- **Results page:** the leaderboard, every model's forecasts with their bands
  (a four-way switch: SARIMA, Prophet, Chronos-1, seasonal naive), a "Why
  SARIMA" panel with the three-window backtest, and the EDA. Click a model
  anywhere to highlight it across tables and charts; table columns sort; the
  Method steps, stat tiles, data splits and recommendations open to show how
  each figure is computed and where it comes from.
- **Map demo:** all 50 BART stations on their real routes over Google Maps
  (falls back to OpenStreetMap if Google fails). "Forecast on Cloud Run" fetches
  a live forecast for the clicked station. The hour, day and weather sliders are
  illustrative and labelled so; the model is monthly.
- **API playground:** call the live API, or replay the Jul–Dec 2025 holdout to
  see forecasts against what actually happened.

## Quick start

Requires Git and [uv](https://docs.astral.sh/uv/). uv installs Python 3.14.0 (pinned in
`.python-version`) and the exact library versions in `pyproject.toml` and `uv.lock`.

```bash
git clone --branch final/pa5 https://github.com/Dhruv-cs50/transit-demand-forecasting
cd transit-demand-forecasting
uv sync
```

Check the setup:

```bash
uv run python -c "import sys; print(sys.version)"
uv run python machine_learning_files/bart_stations.py --check --store data/processed/feature_store.parquet
```

The first command prints Python 3.14.0. The second checks the 50-station table against the
committed feature store and exits without errors. Run the commands below with `uv run`, or
activate `.venv` first.

Without uv, the same versions install with pip from `requirements-lock.txt`:

```bash
python3.14 -m venv ~/.venvs/tdf-py314
source ~/.venvs/tdf-py314/bin/activate
pip install -r requirements-lock.txt
# On Linux add the CPU torch index, as CI does (PyPI's torch wheel pulls CUDA packages the lock does not list):
# pip install -r requirements-lock.txt --extra-index-url https://download.pytorch.org/whl/cpu
```

The data plan (what is committed, where raw data and credentials are kept) is in
[data/README.md](data/README.md).

Reproduce the leaderboard from the committed feature store:

```bash
uv run python Processing/feature_engineering.py      # enriched store + splits
uv run python models/baselines/benchmarks.py         # 4 models -> evaluation/outputs/ (most of the chain's time)
uv run python models/baselines/backtest_windows.py   # 4 models x 3 origins -> evaluation/outputs/
uv run python scripts/export_website_data.py --feature-store data/processed/feature_store_enriched.parquet
uv run python scripts/significance.py                # docs/significance.json from website/data
```

The whole chain takes about 5-11 minutes, depending on the machine and how busy it is (10.7
minutes in one run on a loaded laptop). The first Chronos-1 run downloads the `amazon/chronos-t5-small` weights from Hugging Face into
the local Hugging Face cache, so it needs network access once.

`benchmarks.py` writes `evaluation/outputs/benchmark_leaderboard.csv`.
`backtest_windows.py` checks its Jul–Dec 2025 rows against that leaderboard and writes
`evaluation/outputs/backtest_windows.csv`. The export reads both and regenerates
`website/data/*.json`. Every other file comes out byte-identical to the committed one.
`forecasts_sarima.json` can differ by ±1 trip in a handful of values between fits: in a clean-clone
run on 2026-12-08, 14 values in 6 rows (Orinda and San Leandro) changed, while every metric stayed
identical to two decimals and `scripts/significance.py` produced the same `docs/significance.json`. The export is all-or-nothing: if any file fails, none is
replaced. Rebuilding the feature store itself needs the raw BART workbooks
(`machine_learning_files/bart_od_from_xlsx.py`, then `merge_pipeline.py`; see
[data/MANIFEST.md](data/MANIFEST.md)).

Caltrain (systemwide monthly ridership; run after the commands above, because the `--caltrain`
export regenerates every `website/data/*.json` and needs the BART leaderboard too):

```bash
uv run python -m models.caltrain.benchmark           # -> evaluation/outputs/caltrain/ (about 1.5 min)
uv run python scripts/export_website_data.py --feature-store data/processed/feature_store_enriched.parquet --caltrain
```

The benchmark is deterministic (two runs on 2026-12-08 wrote identical files). Test window
(Jan–Jun 2026) WAPE: SARIMA 5.54%, Prophet 6.49%, seasonal naive 20.16%, Chronos-1 38.33%;
development window (Jul–Dec 2025): SARIMA 2.42%.

### Additional evidence

```bash
uv run python models/baselines/covariate_experiment.py   # evaluation/outputs/covariate_experiment.csv (about 30 s), byte-identical to docs/covariate_experiment.csv (sha256 9363e996…): weather 3.79%, Sharks 3.19% (p = 0.54); relative-error columns: weather −0.53 pp (paired t p = 3.6e-7)
uv run python scripts/window_forecasts.py --feature-store data/processed/feature_store.parquet   # docs/window_forecasts.csv: 4,500 per-station-month forecasts at all 3 origins (about 1-3 min); then rerun scripts/significance.py
uv run python scripts/ets_baseline.py --feature-store data/processed/feature_store.parquet   # docs/ets_baseline.json: ETS test WAPE 4.06%, SARIMA better at 39 of 50 stations
uv run python scripts/pooled_baseline.py --feature-store data/processed/feature_store.parquet   # docs/pooled_baseline.json and docs/pooled_forecasts.csv (900 per-station-month forecasts): pooled regression test WAPE 4.00%, SARIMA better at 31 of 50; then rerun scripts/significance.py
uv run python scripts/band_scaling.py   # docs/band_scaling.json (evaluation only): SARIMA k = 0.87 chosen on 2024-H2 + 2025-H1, test coverage 96.67% -> 95.33%
uv run python scripts/growth_flag_check.py   # docs/growth_flag_check.json: flags CL, OA and PC from data to Jun 2025; all three are among SARIMA's 5 worst test stations
uv run python scripts/ensemble_check.py   # docs/ensemble_check.json (after-the-fact, equal weights, nothing tuned): (SARIMA + pooled) / 2 has test WAPE 3.12% vs SARIMA 3.21%, better at 29 of 50 stations, Wilcoxon p = 0.072
(cd forecasts/frozen && shasum -a 256 -c bart_2026H1_sarima.json.sha256)       # verify the frozen Jan–Jun 2026 forecast: "OK" (run this before any rerun)
uv run python scripts/freeze_forecast.py --created-at 2026-12-09T05:52:20Z   # rebuilds forecasts/frozen/ (overwrites both files; do not commit a rerun)
uv run python scripts/score_frozen_2026.py   # score it against BART's 2026 workbooks (download through a web browser into data/raw/bart/; hashes in data/MANIFEST.md), or data/actuals_2026.csv without them -> docs/frozen_2026_score.json: WAPE 4.21%, seasonal naive 12.56%
```

The covariate experiment reads the enriched store, so run `Processing/feature_engineering.py`
first; [docs/covariate-experiment.md](docs/covariate-experiment.md) gives the expected figures
(3.79% with weather, 3.19% with Sharks games, p = 0.54) and the table's sha256. ETS reruns write the
same bytes. A freeze rerun at a later commit gives identical forecast values; only
`metadata.code_commit` changes, so the committed file's hash no longer matches the rerun. From
the unzipped submission ZIP (no `.git`) the rerun is byte-identical to the committed file and its
`.sha256` still checks, because with no git history the script reuses the `code_commit` recorded
in the committed file (details and scoring: [forecasts/frozen/README.md](forecasts/frozen/README.md)).
On 2026-12-09 the covariate experiment and the six `scripts/` commands above were each run once
from the committed store, and each wrote a file byte-identical to the committed one (the
covariate table compared with `docs/covariate_experiment.csv`).

Tests:

```bash
uv run pytest -q   # pipeline, models, ingest, export: 815 passed, 2 skipped (80 subtests)
```

This skips the API and route-assistant suites, which need their own Python 3.11 environments.
CI (`.github/workflows/ci.yml`) runs the same set on Python 3.14 (as
`python -m pytest tests --ignore=tests/test_api.py --ignore=tests/assistant`, installing
`requirements-lock.txt` with pip), and the two excluded suites in separate Python 3.11 jobs:
- `tests/test_api.py` with `Dockerfile.api`'s pins; see
  [docs/api.md](docs/api.md#run-and-test-locally);
- `tests/assistant` with the route assistant's pins; see [Route assistant](#route-assistant)
  below.

## Route assistant

A trip planner for BART, VTA and Caltrain riders: "Mountain View Caltrain to SAP Center
tonight". It runs as its own Cloud Run service at
https://transit-assistant-308878596074.us-west2.run.app (`POST /chat`, streamed NDJSON) and
uses Gemini, Google Routes and the same station data as the forecasts. Code is in `assistant/`,
and the scripted live evaluation is in `eval/`. Deployment, limits (10 questions an hour per
address) and the saved evaluation are in [docs/assistant.md](docs/assistant.md).

Its tests need Python 3.11 and the assistant's own pins, as in CI:

```bash
python3.11 -m venv .venv311
.venv311/bin/python -m pip install -r assistant/requirements.txt -r assistant/requirements-dev.txt
.venv311/bin/python -m pytest tests/assistant -q   # 492 passed
```

## Repository layout

```text
assistant/               route assistant service (Cloud Run, Python 3.11)
configs/                 model.yaml (splits, horizon, quantiles), ingest.yaml (cloud job), sources.yaml
data/                    MANIFEST.md, processed/feature_store.parquet (committed)
eval/                    live evaluation of the route assistant (questions, runner, saved results)
experiments/             experiment E001 (seasonal naive vs persistence) and records.csv
machine_learning_files/  ingestion, merge pipeline, FastAPI service, cloud ingest job + gate
Processing/              feature engineering
models/baselines/        SARIMA, Prophet, seasonal naive, benchmark runner, backtest windows, covariate experiment
models/chronos2/         Chronos-1 zero-shot prediction
evaluation/              metrics, interval calibration, data validation
scripts/                 website export, EDA claims, E001, significance tests, reproduce_all.sh, live cloud smoke test
website/                 static site, map demo, API playground
transit_eda/             EDA notebook and its two Sharks-schedule files in events/ (transit_eda/legacy/ holds a superseded script, whose old figures and CSV are on GitHub but not in the ZIP; the old CSVs were removed, see data/README.md)
legacy/                  retired modules nothing imports or runs (see legacy/README.md)
tests/                   pytest suite (tests/assistant runs on Python 3.11)
docs/                    results, deployment, API, design and audit documents
updates/                 dated progress notes, June–October 2026
```

### Names that mislead

These names are older than what they now hold. They were kept, not renamed, so that commit
history, deployed services and older documents still match.

- `models/chronos2/` runs **Chronos-1** (`amazon/chronos-t5-small`), not Chronos-2.
- `machine_learning_files/` is mostly not model code: besides the Chronos-1 zero-shot runner
  (`zero_shot.py`) it holds the data ingestion and merge pipeline, the **forecast API**
  (`api.py`) and the **cloud ingest job** and its gate (`cloud_ingest.py`, `ingest_gate.py`).
- The config key `chronos2` in `configs/model.yaml` also names Chronos-1.
- `horizon_hours` (the API's request field) counts **months**: the model is monthly and at most
  6 months come back (see [docs/api.md](docs/api.md)).

## Documentation

| Document | Contents |
| --- | --- |
| [docs/results.md](docs/results.md) | Full results, three half-years, interval calibration, Chronos caveats |
| [docs/deployment.md](docs/deployment.md) | Cloud infrastructure, deploy commands, publish gate, bucket layout |
| [docs/api.md](docs/api.md) | Forecast API reference |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Components and artifact contracts |
| [docs/DATA_PIPELINE.md](docs/DATA_PIPELINE.md) | Sources, rebuild steps, schema |
| [data/MANIFEST.md](data/MANIFEST.md) | Raw inputs, hashes, coverage |
| [docs/interval-calibration.md](docs/interval-calibration.md) | How each P10/P90 band was chosen |
| [docs/covariate-experiment.md](docs/covariate-experiment.md) | Do weather and events help? |
| [docs/cloud-ingestion-design.md](docs/cloud-ingestion-design.md) | Design of the cloud ingest job |
| [docs/review-2026-10-28.md](docs/review-2026-10-28.md) | Whole-project review and its findings |
| [docs/site-claims-audit.md](docs/site-claims-audit.md) | Every website claim traced to data |
| [docs/sprint-board.md](docs/sprint-board.md) | Delivery log |

## Limitations

- The model is monthly. Weather and events average out at that resolution; they
  would likely matter at hourly or daily resolution, which BART's public data
  does not provide here.
- BART workbooks are downloaded by hand, so new months arrive only when someone
  uploads them.
- The test holdout is a single six-month window (the three-window backtest
  above adds two more, one of them tuned on; the frozen Jan–Jun 2026 forecast adds a
  clean one for SARIMA only), and the interval methods were
  revised after looking at it; coverage figures are less reliable than the
  point-forecast figures.
- SARIMA's largest miss (Coliseum, 17.9%) comes from a one-off 2024 spike; an
  event indicator would address it, not a different model family.
- Chronos-1 runs univariate: its pipeline accepts no covariates.

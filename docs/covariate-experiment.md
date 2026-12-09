# Do weather and event covariates improve the monthly BART forecast?

**No.** Adding weather, Sharks home games, or both to the leaderboard's SARIMA did not improve the
forecast on either window. On the test window, observed weather made it measurably worse.

The plan, with the decision rule, is in `docs/covariate-experiment-plan.md`. The rule was committed
in `81b2089` (now `08064e1`, see docs/commit-id-map.tsv) (2026-10-24T11:01:10Z); the code that scored the arms is `d39e2fb` (now `2a0e9d1`, see docs/commit-id-map.tsv)
(2026-10-24T11:29:19Z); the first run on the 2024–25 data started at 2026-10-24T11:29:42Z. One
smoke run preceded it (11:24:35Z, after the rule), on a store whose 2024–25 weather was missing and
whose event counts were zero-filled; its numbers were not interpreted. No arm was scored before the
rule existed, and nothing was tuned after.

## Result

Each arm is SARIMA (0,1,1)(0,1,1,12) per station, the 3.21 % leaderboard model, with the listed
store columns as `exog`, standardised with each station's training-window mean and SD. Nothing else
differs. n = 300 station-months in every row (50 stations × 6 months).

**Test** (fit Jan 2022 – Jun 2025, scored Jul – Dec 2025, the leaderboard's split):

| Model | Covariates | WAPE % | MAE | Raw 80 % band coverage % | Paired test vs SARIMA: mean d, p | Stations better / worse | Row-level DM p | Verdict |
|---|---|---:|---:|---:|---|---|---:|---|
| SARIMA (control) | none | 3.21 | 3,086 | 96.7 | — | — | — | — |
| SARIMAX + weather (observed) | `temp_f`, `precip_mm` | 3.79 | 3,645 | 94.7 | −559, **0.0005** | 8 / 42 | 0.0000 | no measurable improvement |
| SARIMAX + Sharks games | `hours_to_event` | 3.19 | 3,063 | 96.7 | +23, 0.54 | 28 / 22 | 0.55 | no measurable improvement |
| SARIMAX + weather (observed) + Sharks games | all three | 4.12 | 3,957 | 92.0 | −871, **0.00001** | 9 / 41 | 0.0000 | no measurable improvement |

**Validation** (fit Jan 2022 – Dec 2024, scored Jan – Jun 2025):

| Model | WAPE % | MAE | Raw 80 % band coverage % | Paired test vs SARIMA: mean d, p | Stations better / worse | Row-level DM p |
|---|---:|---:|---:|---|---|---:|
| SARIMA (control) | 4.27 | 3,809 | 91.0 | — | — | — |
| SARIMAX + weather (observed) | 4.67 | 4,170 | 86.3 | −361, 0.13 | 7 / 43 | 0.024 |
| SARIMAX + Sharks games | 4.63 | 4,134 | 88.0 | −326, 0.20 | 17 / 33 | 0.047 |
| SARIMAX + weather (observed) + Sharks games | 5.27 | 4,706 | 81.3 | −898, 0.015 | 9 / 41 | 0.0001 |

*Paired test* is the pre-registered decision statistic. For each station, d is the mean over its 6
months of (|SARIMA error| − |arm error|), in riders. Then a one-sample t-test runs on the 50
stations. Positive d means the arm is better. *Row-level DM* is `benchmarks.py`'s Diebold–Mariano
test on the 300 rows. It treats rows that share months and stations as independent, so its p-value
is optimistic; it is reported, not used to decide. "0.0000" is `benchmarks.py`'s 4-decimal rounding:
read it as < 0.0001. Coverage is each model's own SARIMAX band, uncalibrated.

## Against the rule

An arm "improves" only if (1) its test WAPE is below SARIMA's, (2) the paired test gives p < 0.05
with d > 0, and (3) its validation WAPE is below SARIMA's.

Two notes on how the code applies it. The plan as committed in `81b2089` (now `08064e1`, see docs/commit-id-map.tsv) says only "p < 0.05" for
(2); the code also requires d > 0, i.e. that the arm is the better one, which is the only reading
under which a significant difference counts as an improvement. Under the literal text the weather
arms, significantly *worse*, would meet (2), and they still fail (1) and (3). And (1) and (3) compare
WAPE rounded to 2 decimals, as `compute_metrics` reports it, so a tie at 2 decimals is not "below";
the closest pair here is Sharks on test (3.19 against 3.21), which fails (2) regardless.

- **Weather (observed):** fails all three. It is worse on test at 42 of 50 stations (p = 0.0005), and
  worse on validation.
- **Sharks games:** meets (1) by 0.02 points (3.19 against 3.21), fails (2) (p = 0.54, 28 stations
  better and 22 worse), and fails (3) (4.63 against 4.27).
- **Both:** fails all three, and is the worst row on both windows.

## Check on relative errors (post-hoc)

The paired test above is in riders, so a station with 60,000 riders a month moves it far more than
one with 5,000. Added on 2026-12-09, after the result above was known, this check asks the same
question with every station weighted the same. It is reported only. It is not part of the
pre-registered rule and does not change any verdict.

For each station, its own WAPE over the window, 100 × Σ|error| / Σ riders, for SARIMA and for the arm
(forecasts clipped at 0, as above). d = SARIMA's WAPE − the arm's WAPE, in percentage points;
positive d means the arm is better. Then two tests on the 50 pairs: a paired t-test, and a Wilcoxon
signed-rank test, which uses only the ranks of d so that no single station can dominate it. Code:
`station_relative_test` in `models/baselines/covariate_experiment.py`; columns
`relative_mean_d_pp`, `relative_t_p`, `relative_wilcoxon_p` of the saved table.

| Window | Model | Mean d (pp) | Paired t p | Wilcoxon p |
|---|---|---:|---:|---:|
| test | SARIMAX + weather (observed) | −0.53 | **< 0.0001** (3.6e-7) | **< 0.0001** (1.4e-6) |
| test | SARIMAX + Sharks games | −0.00 | 0.98 | 0.80 |
| test | SARIMAX + weather (observed) + Sharks games | −0.98 | **< 0.0001** (5.5e-6) | **< 0.0001** (1.3e-9) |
| validation | SARIMAX + weather (observed) | −0.51 | 0.12 | **< 0.0001** (1.1e-6) |
| validation | SARIMAX + Sharks games | −0.38 | 0.22 | **0.024** |
| validation | SARIMAX + weather (observed) + Sharks games | −1.09 | **0.007** | **< 0.0001** (1.2e-6) |

Which decision this supports: **the same one, no improvement.** The mean d is negative in all six
rows, so no arm is better on relative error either. Weather is worse on both tests on the test
window, as in riders. The Sharks arm's +23-rider gain on the test window disappears once stations
weigh the same (−0.001 points, p = 0.98 and 0.80). On validation the Wilcoxon test finds every arm
worse, Sharks included (p = 0.024); for the weather and the Sharks arms alone the riders-based
test did not (p = 0.13 and 0.20). The count of stations where
the arm is better is the same as in the first table, because a station's WAPE difference is its
riders difference divided by its mean ridership, which never changes the sign.

## What this does and does not show

- **The weather rows are a best case and still lose.** They use the weather later observed in each
  forecast month, which no forecast made on 30 June 2025 could have known. A real weather forecast
  would not be expected to do better.
- **Shown:** for this target (monthly station totals) and this model (per-station SARIMA with 36–42
  training months), these covariates in this form do not help, on two 6-month windows. The plan
  expected Jul–Dec to be the dry one; it was not. Mean hourly `precip_mm` summed over the six months
  is 0.39 for Jan–Jun 2025 and 0.35 for Jul–Dec 2025, with Nov–Dec (0.135, 0.154) as wet as
  Feb–Mar (0.213, 0.127).
- **Not shown:**
  - whether weather or events matter at a daily or hourly grain;
  - whether a model that pools one effect across stations would gain;
  - whether events other than Sharks games matter. No other events are in the archive: Ticketmaster
    needs a key this project does not have.
- **Why the weather arms are worse was not measured.** One candidate is that 2–3 extra coefficients
  per station, estimated from so few months, mostly fit noise.
- **A zero-filled event count looked like data.** `merge_pipeline.py` used to write 0 games for a
  month with no event archive, so a store rebuilt without the 2024–25 Sharks file would still have
  produced a Sharks row. This run's store has non-zero counts in every game month (2024-09..2025-04,
  2025-09..12) and 0 in May–Aug. The coverage guard (S8-09, `c7fbad1` (now `d295f83`, see docs/commit-id-map.tsv)) now gives NaN for a month no
  events file covers; a Sharks arm whose training window holds one is rejected, not scored (tested
  by injecting NaN). The tracked store was rebuilt with it (S8-15): only Jan–Aug 2019 event cells
  changed, outside every arm's training window (`train_start` 2022-01), and a rerun on it gave
  byte-identical `covariate_experiment.csv` and `covariate_experiment_stations.csv`.
- **Weather locations.** 6 stations (EM, MB, FM, BE, SO, 19) take weather from their own location;
  the other 44 take the 7-location regional mean (PR #139's station table).

## Where it is published

- **Leaderboard and site best-model pick: unchanged.** At the user's decision (2026-10-24), the arms
  are a separate experiment table (`evaluation/outputs/covariate_experiment.csv`), never leaderboard
  rows. `export_website_data.py` copies every leaderboard row to the site, which labels the lowest
  WAPE "best model". The leaderboard CSV from this run is byte-identical to the one before the
  covariates existed.
- **SARIMA control matches the leaderboard.** Its 300 forecasts equal the leaderboard SARIMA's
  forecasts from the same run exactly.

## Reproduce

Inputs:
- BART workbooks per `data/MANIFEST.md`.
- Covariate archives 2019–2023 and 2024–2025 per `data/MANIFEST.md` ("Covariate archives").
- Python env: Python 3.14.0 with the gate env's 66 pins as recorded on 2026-10-24 (plus pip and
  setuptools; `docs/sprint-board.md`). That pin list was not committed. The closest committed
  equivalent is `requirements-lock.txt`, added the next day (71 `==` lines then, including pip and
  setuptools; 72 now, after `pypdf` was added for Caltrain).

```bash
python machine_learning_files/bart_od_from_xlsx.py --dir <workbooks>
python machine_learning_files/merge_pipeline.py
python Processing/feature_engineering.py
python models/baselines/covariate_experiment.py      # this table
python models/baselines/benchmarks.py                # the unchanged leaderboard
```

| Artifact | SHA-256 |
|---|---|
| `data/processed/feature_store.parquet` | `aa02436d44b5de83d77fab87036c046d0ca02983b9d8cbe807c37f9ad714f241` (the store this run used; the tracked store is now `6cde32d4…`, see `data/MANIFEST.md`) |
| `data/processed/feature_store_enriched.parquet` | `03e160d5f3cfea55e10dfdd0b43be41c76ee20d8e3977391a988f101906d2504` |
| `evaluation/outputs/covariate_experiment.csv` | `0bf4ab0ce8f3035902774045b6becc9945d3b37bf8997e51e17a210612a60a19` |
| `evaluation/outputs/covariate_experiment_stations.csv` | `57894d4ef6a01f2f8f598f5883a2a886ecb0458328ed1dcc3403becb6296f702` |

**Saved copy of the result table: [`docs/covariate_experiment.csv`](covariate_experiment.csv)**,
sha256 `9363e996c4f387bde3a14bba79e6ef17d303c52eb1c674fb45b89cdef28fee2e`. It is
`evaluation/outputs/covariate_experiment.csv` (gitignored) from a run on 2026-12-09, with the three
relative-error columns added at the end; its first 23 columns are byte-identical to the 2026-12-08
copy (sha256 `f113fbec…`). Both runs used the committed store (`6cde32d4…`), enriched by `Processing/feature_engineering.py`
(`feature_store_enriched.parquet` sha256 `978e6072af8ccdbe211e2053e5d085d5015a8c91ed0b09b0cecdd69dfd3b9b26`),
in the locked environment (`uv.lock`, Python 3.14.0). It needs no workbooks and takes about half a
minute:

```bash
uv sync
uv run python Processing/feature_engineering.py
uv run python models/baselines/covariate_experiment.py
shasum -a 256 evaluation/outputs/covariate_experiment.csv   # 9363e996…
```

Every figure in the tables above is the same in that run (test: SARIMA 3.21, weather 3.79, Sharks
3.19 with p = 0.54, both 4.12; validation 4.27 / 4.67 / 4.63 / 5.27). Its hash differs from the
October one in the table above; the October run used a different store (`aa02436d…`) and
environment, and no score in the tables moved.

Two consecutive runs of `covariate_experiment.py` on that store wrote byte-identical CSVs. SARIMA's
maximum-likelihood fit has no random step. Open-Meteo's archive is a reanalysis that can be revised,
so a later re-fetch of the weather may not match these hashes byte for byte.

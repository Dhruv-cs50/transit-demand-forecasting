# SARIMA interval calibration, validated on Jan–Jun 2026 — plan

Status: **plan, written and committed before any calibrated number was computed.** The results
section at the end is added afterwards, by a later commit, and the plan above it is not edited.

## In two sentences

For every backtest station-month we stretch or shrink SARIMA's own P10–P90 band around its P50 by
one factor k, and choose the smallest k (in steps of 0.01) for which the band contains 80% of the
actuals in the three backtest windows pooled together. We then apply that same k, unchanged, to the
frozen Jan–Jun 2026 forecast and check once whether its band holds 75–85% of BART's real 2026
ridership.

## What is already known (disclosure)

- SARIMA's own (raw, k = 1) band covered 80.33% of actuals in 2024-H2, 91.00% in 2025-H1 and
  96.67% in 2025-H2 (`website/data/backtest_windows.json`, `docs/band_scaling.json`).
- The raw band of the frozen Jan–Jun 2026 forecast has already been scored against 2026 actuals:
  94.3% overall, and per month and per station in `docs/frozen_2026_score.json` (for example 84%
  in March 2026 and 50% at Berryessa). The frozen file (`forecasts/frozen/bart_2026H1_sarima.json`,
  sha256 pinned in `scripts/score_frozen_2026.py`) cannot change.
- `scripts/band_scaling.py` already studied this same factor with k fitted on 2024-H2 + 2025-H1:
  k = 0.87, which covered 95.3% on 2025-H2 and so failed the 75–85% rule.
- So we know the raw 2026 band is too wide. **No scaled 2026 coverage has been computed** at the
  time this plan is committed, and **the three-window k has not been computed** either
  (`band_scaling.py` fits on two windows only).

Nothing used to choose k comes from 2026: k depends only on `docs/window_forecasts.csv`.

## The method (one method, fixed here)

Scaling (the same as `scripts/band_scaling.py`, whose functions are reused):

    lower' = P50 - k (P50 - P10)        upper' = P50 + k (P90 - P50)

k < 1 narrows the band, k > 1 widens it, and an asymmetric band stays asymmetric. P50 is never
changed, so WAPE does not change.

**Fitting k.**
- Rows: the 900 SARIMA station-months of `docs/window_forecasts.csv` in 2024-H2, 2025-H1 and
  2025-H2 (50 stations × 6 months × 3 windows), pooled. These are the same forecasts
  `band_scaling.py` uses.
- Grid: k = 0.30, 0.31, …, 2.00.
- Rule: **k = the smallest grid value whose coverage on the 900 rows is at least 80%**
  (`band_scaling.choose_k`). Coverage only grows with k, so this is well defined.
- This is the same idea as `evaluation/calibration.py`'s split-conformal `scaled` method with one
  pooled quantile (there, k is the exact 80% quantile of each row's "how many half-widths away"
  score; here it is rounded up to the 0.01 grid). Only the grid rule is run.
- If no grid value reaches 80%, the result is "no k", and the run reports a fail.

**Validation, once.**
- Rows: the 300 station-months of the frozen Jan–Jun 2026 forecast, with its own P10/P50/P90,
  scaled by k around its own P50. Actuals: BART's 2026 workbooks, read and checked exactly as
  `scripts/score_frozen_2026.py` does (sha256 of the frozen file, station set, BART's Grand Total
  row).
- Coverage: share of station-months with lower' ≤ actual ≤ upper' (`evaluation.metrics.coverage`),
  as a percentage, on all 300 rows.

**Pass rule (the project's existing target).** Pass if and only if the 2026 coverage point
estimate is between 75% and 85% inclusive. The bootstrap interval below is reported next to it and
is not part of the pass test.

**Uncertainty (reported, not tested).** A station-cluster bootstrap, the same as
`band_scaling.py`: draw the 50 stations with replacement, keep all of a drawn station's rows
together (6 months per window or for 2026, 18 for the pooled fitting rows), recompute coverage,
2,000 resamples, seed 163, one shared table of draws; the interval is the 2.5th–97.5th percentile.
k is held fixed in every resample, and a shock that hits every station in the same month is not
captured, so the interval is the least uncertainty there is.

**Also reported:** coverage at k on each of the three fitting windows (in-sample), and the raw and
scaled mean band width, so the reader can see how much narrower the band gets.

## What happens after the result

- **Pass:** the website's SARIMA band (`website/data/forecasts_sarima.json` and its coverage
  figures) is scaled by k and labelled "calibrated (width factor k = …, fitted on 2024-H2–2025-H2,
  validated on Jan–Jun 2026: X%)". Because 2025-H2 is one of the fitting windows, the scaled
  band's coverage on 2025-H2 is in-sample and is labelled that way; the out-of-sample number is the
  2026 one. The per-window "own band" coverage figures stay raw, because they describe the model's
  own band.
- **Fail:** k is not applied anywhere. No other method, no other k, no other grid and no other
  fitting windows are tried; the numbers are reported as they are, and the site describes SARIMA's
  band as wider than nominal in the present tense.

Either way the result is written to `docs/sarima_calibration_2026.json` by
`uv run python scripts/calibrate_sarima_2026.py` (no timestamps, so reruns give the same bytes).

#!/usr/bin/env bash
# One command to rerun the README's reproduce commands and check that the outputs did not change.
#
#   bash scripts/reproduce_all.sh          # the fast set: EDA, E001, the evidence scripts, the
#                                          # Jan-Jun 2026 scoring and band calibration, the
#                                          # significance tests (about 3-6 min; window_forecasts.py
#                                          # is most of it)
#   bash scripts/reproduce_all.sh --full   # also the long benchmark chain first: feature
#                                          # engineering, benchmarks.py, backtest_windows.py, the
#                                          # website export and Caltrain (about 5-11 min more)
#
# It works from a git clone and from the unzipped submission ZIP (which has no .git): before
# running anything it copies the folders the commands write into a temporary directory, and at
# the end it compares the new files with that copy (diff -r) instead of using git.
# Exit status: 0 if every output matches the copy and docs/outputs.sha256, 1 if anything changed
# or a command failed.
#
# One file is allowed a known, documented difference (README): with --full,
# website/data/forecasts_sarima.json can differ by 1 trip in a handful of values between SARIMA
# fits. That file is compared with scripts/compare_json_within.py, which prints every value that
# moved and passes only if each number is within 1 trip and everything else is identical. Every
# other file must be byte-identical. If anything differs, the copy is kept and its path printed.
#
# The copy is taken from the tree as it is, so on its own it only shows that a rerun reproduces
# whatever is on disk, edited or not. The last check pins the outputs to the committed ones:
# docs/outputs.sha256 lists the sha256 of every tracked file the fast set writes, and
# `shasum -a 256 -c` must pass. README ("Reproduce check") says how to regenerate it.
set -euo pipefail

# Run from the repository root, wherever the script is called from.
cd "$(dirname "$0")/.."

FULL=0
if [[ "${1:-}" == "--full" ]]; then FULL=1; elif [[ -n "${1:-}" ]]; then
  echo "usage: bash scripts/reproduce_all.sh [--full]" >&2; exit 2
fi

# Folders the commands below write to (tracked outputs only).
OUTPUT_DIRS=(docs experiments website/data forecasts/frozen)

# 1. Copy the committed outputs before anything runs.
SNAP="$(mktemp -d)"
# Delete the copy at the end only if everything matched; otherwise keep it for inspection.
status=1
trap 'if [[ $status == 0 ]]; then rm -rf "$SNAP"; else echo "Copy kept for inspection: $SNAP"; fi' EXIT
for d in "${OUTPUT_DIRS[@]}"; do
  mkdir -p "$SNAP/$(dirname "$d")"
  cp -R "$d" "$SNAP/$d"
done
echo "Copied ${OUTPUT_DIRS[*]} to $SNAP for the comparison at the end."

# Print each command, then run it.
run() { echo; echo ">>> $*"; "$@"; }

# 2. Check the frozen Jan-Jun 2026 forecast's hash first (before anything could touch it).
(cd forecasts/frozen && shasum -a 256 -c bart_2026H1_sarima.json.sha256)

# 3. (--full only) The long benchmark chain, in the README's order.
if [[ $FULL == 1 ]]; then
  run uv run python Processing/feature_engineering.py
  run uv run python models/baselines/benchmarks.py
  run uv run python models/baselines/backtest_windows.py
  run uv run python scripts/export_website_data.py --feature-store data/processed/feature_store_enriched.parquet
  # Caltrain after BART: its export regenerates every website/data/*.json and needs the BART leaderboard.
  run uv run python -m models.caltrain.benchmark
  run uv run python scripts/export_website_data.py --feature-store data/processed/feature_store_enriched.parquet --caltrain
fi

# 4. The README's reproduce commands.
run uv run python scripts/eda_claims.py
run uv run python scripts/baseline_experiment.py
# The covariate experiment reads the enriched store, so build it first (fast; --full already did).
if [[ $FULL == 0 ]]; then run uv run python Processing/feature_engineering.py; fi
run uv run python models/baselines/covariate_experiment.py
STORE=data/processed/feature_store.parquet
run uv run python scripts/window_forecasts.py --feature-store "$STORE"
run uv run python scripts/ets_baseline.py --feature-store "$STORE"
run uv run python scripts/pooled_baseline.py --feature-store "$STORE"
run uv run python scripts/band_scaling.py
run uv run python scripts/growth_flag_check.py
# Jan-Jun 2026: score the frozen forecast, the alternatives and the band calibration. They read
# BART's 2026 workbooks from data/raw/bart/ if present, otherwise data/actuals_2026.csv (the ZIP
# has no workbooks). weekday_adjustment.py refits SARIMA on 50 stations (about 20 s).
run uv run python scripts/score_frozen_2026.py
run uv run python scripts/score_2026_alternatives.py
# Jul-Nov 2026 from a June 2026 origin, persistence on Jan-Jun 2026, the growth flag at Dec 2025
# (about 20 s; reads the two files above).
run uv run python scripts/score_2026_h2.py
run uv run python scripts/calibrate_sarima_2026.py
run uv run python scripts/weekday_adjustment.py
# These three only read the files written above, so they run last.
run uv run python scripts/significance.py
run uv run python scripts/ensemble_check.py
run uv run python scripts/wape_difference_ci.py

# 5. Compare. The covariate table is written outside the tracked folders, so compare it directly.
echo; echo "=== Comparing outputs with the copy taken before the run ==="
status=0
if cmp evaluation/outputs/covariate_experiment.csv docs/covariate_experiment.csv; then
  echo "same: evaluation/outputs/covariate_experiment.csv = docs/covariate_experiment.csv"
else
  status=1
fi
# forecasts_sarima.json is left out of diff -r and compared with a 1-trip tolerance below.
SARIMA_JSON=forecasts_sarima.json
for d in "${OUTPUT_DIRS[@]}"; do
  if diff -rq -x "$SARIMA_JSON" "$SNAP/$d" "$d"; then echo "same: $d/"; else status=1; fi
done
if uv run python scripts/compare_json_within.py --tolerance 1 \
     "$SNAP/website/data/$SARIMA_JSON" "website/data/$SARIMA_JSON"; then
  echo "within 1 trip: website/data/$SARIMA_JSON"
else
  status=1
fi
# Check the outputs against the committed manifest, so an edited output or an edited script that
# changes an output fails even though the copy above was taken from the edited tree.
# The manifest covers the files the fast set writes, and the fast set also runs in --full, so it
# is checked in both modes. It does not list website/data/forecasts_sarima.json: the fast set does
# not write it, and --full may move it by 1 trip (the tolerance above). Every file it does list
# must already be byte-identical in --full too (diff -r above), so checking it there adds no new
# way to fail.
echo; echo "=== Checking outputs against docs/outputs.sha256 (committed manifest) ==="
if shasum -a 256 --quiet -c docs/outputs.sha256; then
  echo "manifest: all $(wc -l < docs/outputs.sha256 | tr -d ' ') files match docs/outputs.sha256"
else
  status=1
fi
if [[ $status == 0 ]]; then
  echo "All outputs match the committed ones (byte-identical, or within 1 trip for $SARIMA_JSON)."
else
  echo "Some outputs differ (listed above)."
fi
exit $status

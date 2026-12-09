#!/usr/bin/env bash
# One command to rerun the README's reproduce commands and check that the outputs did not change.
#
#   bash scripts/reproduce_all.sh          # the fast set: EDA, E001, the evidence scripts, the
#                                          # significance tests (about 3-6 min; window_forecasts.py
#                                          # is most of it)
#   bash scripts/reproduce_all.sh --full   # also the long benchmark chain first: feature
#                                          # engineering, benchmarks.py, backtest_windows.py, the
#                                          # website export and Caltrain (about 5-11 min more)
#
# It works from a git clone and from the unzipped submission ZIP (which has no .git): before
# running anything it copies the folders the commands write into a temporary directory, and at
# the end it compares the new files with that copy (diff -r) instead of using git.
# Exit status: 0 if every output matches the copy, 1 if anything changed or a command failed.
#
# Known, documented difference (README): with --full, website/data/forecasts_sarima.json can
# differ by about 1 trip in a handful of values between SARIMA fits, and docs/window_forecasts.csv
# can likewise move in a few digits. Every metric stays the same; the diff below will name the file.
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
trap 'rm -rf "$SNAP"' EXIT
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
# These two only read the files written above, so they run last.
run uv run python scripts/significance.py
run uv run python scripts/ensemble_check.py

# 5. Compare. The covariate table is written outside the tracked folders, so compare it directly.
echo; echo "=== Comparing outputs with the copy taken before the run ==="
status=0
if cmp evaluation/outputs/covariate_experiment.csv docs/covariate_experiment.csv; then
  echo "same: evaluation/outputs/covariate_experiment.csv = docs/covariate_experiment.csv"
else
  status=1
fi
for d in "${OUTPUT_DIRS[@]}"; do
  if diff -rq "$SNAP/$d" "$d"; then echo "same: $d/"; else status=1; fi
done
if [[ $status == 0 ]]; then
  echo "All outputs are byte-identical to the committed ones."
else
  echo "Some outputs differ (listed above). See the README for the known SARIMA +/-1 trip case."
fi
exit $status

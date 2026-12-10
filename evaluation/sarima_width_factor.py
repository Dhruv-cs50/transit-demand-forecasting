"""
evaluation/sarima_width_factor.py
─────────────────────────────────
SARIMA's published P10–P90 band, narrowed by one width factor k.

k comes from docs/sarima_calibration_2026.json (scripts/calibrate_sarima_2026.py; plan and result
in docs/sarima-calibration-2026.md): the smallest k on 0.30, 0.31, ..., 2.00 whose scaled band
held at least 80% of actuals in the three backtest windows pooled (2024-H2, 2025-H1, 2025-H2),
validated once on the frozen Jan–Jun 2026 forecast. Each half-width around P50 is multiplied by k:

    p10' = p50 - k (p50 - p10_raw)        p90' = p50 + k (p90_raw - p50)

P50 is never changed. k is used only if that result file says the validation passed.

Used by scripts/export_website_data.py (forecasts_sarima.json and SARIMA's row of
model_comparison.json) and by `scripts/calibrate_sarima_2026.py --apply-website`, which applies the
same functions to the committed website/data files. The API (machine_learning_files/api.py)
applies the same formula, unrounded, with k from configs/model.yaml `interval_scale.SARIMA`;
tests/test_api.py checks that k and label against this module's load().
"""
from __future__ import annotations

import json
from pathlib import Path

RESULT = Path(__file__).resolve().parents[1] / "docs" / "sarima_calibration_2026.json"
TEST_WINDOW = "2025-H2"          # the window forecasts_sarima.json and model_comparison.json hold
LABEL_PREFIX = "width factor k = "


def label(k: float, validation_pct: float) -> str:
    """The Interval_method string for the scaled band (read by website/sections.jsx bandKind)."""
    return (f"{LABEL_PREFIX}{k:.2f} on the model's own band, fitted on 2024-H2 to 2025-H2, "
            f"validated on Jan-Jun 2026: {validation_pct:.1f}%")


def load(path: Path | str = RESULT) -> dict | None:
    """{"k", "label", "test_window_coverage_pct", "validation_coverage_pct"} if the result file
    exists and its validation passed; otherwise None (the model's own band is published)."""
    path = Path(path)
    if not path.exists():
        return None
    result = json.loads(path.read_text(encoding="utf-8"))
    if result.get("pass") is not True or result.get("k") is None:
        return None
    k = float(result["k"])
    validation = float(result["validation_2026"]["scaled"]["coverage_pct"])
    test = next(w for w in result["fit"]["by_window"] if w["window"] == TEST_WINDOW)
    return {
        "k": k,
        "label": label(k, validation),
        # In-sample: 2025-H2 is one of the windows k was fitted on.
        "test_window_coverage_pct": round(float(test["scaled"]["coverage_pct"]), 1),
        "validation_coverage_pct": round(validation, 1),
    }


def scale(p10: float, p50: float, p90: float, k: float) -> tuple[float, float]:
    """(p10', p90'): each half-width around p50 times k, rounded to whole riders like the export."""
    return round(p50 - k * (p50 - p10), 0), round(p50 + k * (p90 - p50), 0)


def scale_records(records: list[dict], wf: dict) -> list[dict]:
    """forecasts_sarima.json records with p10/p90 rebuilt from p10_raw/p90_raw (so applying it
    twice gives the same result) and interval_method set to the width-factor label."""
    out = []
    for r in records:
        lo, hi = scale(r["p10_raw"], r["p50"], r["p90_raw"], wf["k"])
        out.append({**r, "p10": lo, "p90": hi, "interval_method": wf["label"]})
    return out


def scale_comparison(rows: list[dict], wf: dict) -> list[dict]:
    """model_comparison.json rows with SARIMA's Coverage_pct (the scaled band on the 2025-H2
    window, in-sample for k) and Interval_method replaced. Coverage_raw_pct and every other row
    are unchanged."""
    sarima = [r for r in rows if r.get("model") == "SARIMA"]
    if len(sarima) != 1:
        raise ValueError(f"expected one SARIMA row in model_comparison, found {len(sarima)}")
    return [{**r, "Coverage_pct": wf["test_window_coverage_pct"], "Interval_method": wf["label"]}
            if r.get("model") == "SARIMA" else r for r in rows]

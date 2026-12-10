"""Tests for evaluation/sarima_width_factor.py and the committed website files it produced:
forecasts_sarima.json's band is exactly SARIMA's own band narrowed by the validated k, and
model_comparison.json's SARIMA row scores that band."""
import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from evaluation import sarima_width_factor as swf  # noqa: E402
from evaluation.metrics import coverage  # noqa: E402
DATA = ROOT / "website" / "data"


def test_scale_keeps_p50_and_multiplies_each_half_width_by_k():
    assert swf.scale(80.0, 100.0, 130.0, 0.5) == (90.0, 115.0)
    assert swf.scale(80.0, 100.0, 130.0, 1.0) == (80.0, 130.0)


def test_scale_records_is_idempotent_because_it_reads_the_raw_band():
    wf = {"k": 0.5, "label": "L"}
    recs = [{"p10": 80.0, "p50": 100.0, "p90": 130.0, "p10_raw": 80.0, "p90_raw": 130.0, "interval_method": "raw"}]
    once = swf.scale_records(recs, wf)
    assert once == swf.scale_records(once, wf)
    assert once[0]["p10"] == 90.0 and once[0]["p10_raw"] == 80.0 and once[0]["interval_method"] == "L"


def test_scale_comparison_changes_only_sarimas_band_fields():
    rows = [{"model": "SARIMA", "Coverage_pct": 96.7, "Coverage_raw_pct": 96.7, "Interval_method": "raw", "WAPE_pct": 3.2},
            {"model": "Prophet", "Coverage_pct": 74.0, "Interval_method": "x"}]
    out = swf.scale_comparison(rows, {"label": "L", "test_window_coverage_pct": 93.7})
    assert out[0] == {**rows[0], "Coverage_pct": 93.7, "Interval_method": "L"}
    assert out[1] == rows[1]
    with pytest.raises(ValueError):
        swf.scale_comparison(rows[1:], {"label": "L", "test_window_coverage_pct": 1.0})


def test_load_returns_none_unless_the_validation_passed(tmp_path):
    assert swf.load(tmp_path / "missing.json") is None
    failed = tmp_path / "failed.json"
    failed.write_text(json.dumps({"k": 0.75, "pass": False}))
    assert swf.load(failed) is None


def test_label_matches_the_websites_parser():
    # website/sections.jsx WIDTH_FACTOR_RE reads k and the 2026 coverage from this exact wording.
    assert swf.label(0.75, 83.67) == ("width factor k = 0.75 on the model's own band, fitted on 2024-H2 "
                                      "to 2025-H2, validated on Jan-Jun 2026: 83.7%")
    jsx = (ROOT / "website" / "sections.jsx").read_text(encoding="utf-8")
    assert ("/^width factor k = ([0-9.]+) on the model's own band, fitted on 2024-H2 to 2025-H2, "
            "validated on Jan-Jun 2026: ([0-9.]+)%$/") in jsx


# ── The committed website files ───────────────────────────────────────────────

@pytest.fixture(scope="module")
def wf():
    loaded = swf.load()
    assert loaded is not None, "docs/sarima_calibration_2026.json should hold a passed validation"
    return loaded


def test_committed_forecasts_carry_the_scaled_band(wf):
    recs = json.loads((DATA / "forecasts_sarima.json").read_text())
    assert len(recs) == 300
    assert recs == swf.scale_records(recs, wf)          # p10/p90 = raw band narrowed by k
    assert {r["interval_method"] for r in recs} == {wf["label"]}


def test_committed_comparison_row_scores_the_published_band(wf):
    recs = json.loads((DATA / "forecasts_sarima.json").read_text())
    actual = {(r["station_id"], r["month"]): r["ridership"]
              for r in json.loads((DATA / "ridership_actuals.json").read_text())}
    y = np.array([actual[(r["station_id"], r["month"])] for r in recs], dtype=float)
    col = lambda name: np.array([r[name] for r in recs], dtype=float)
    got = coverage(y, col("p10"), col("p90"))
    raw = coverage(y, col("p10_raw"), col("p90_raw"))
    row = next(r for r in json.loads((DATA / "model_comparison.json").read_text()) if r["model"] == "SARIMA")
    assert row["Interval_method"] == wf["label"]
    assert row["Coverage_pct"] == round(got, 1) == wf["test_window_coverage_pct"]
    assert row["Coverage_raw_pct"] == round(raw, 1)

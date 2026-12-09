"""Tests for scripts/band_scaling.py: the scaling formula, the choice of k on hand-built rows, that
the test window never moves k, and the committed docs/band_scaling.json's internal consistency."""
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("band_scaling", ROOT / "scripts" / "band_scaling.py")
bs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bs)


def _rows(misses, window="2025-H1", model="SARIMA") -> pd.DataFrame:
    """100 rows with forecast 100 and band [90, 110]. misses[i] is how far row i's actual sits
    from the forecast, so a row is covered at factor k exactly when misses[i] <= 10 * k."""
    misses = np.asarray(misses, dtype=float)
    n = len(misses)
    return pd.DataFrame({"window": window, "station": [str(i) for i in range(n)], "month": "2025-01",
                         "model": model, "forecast": 100.0, "actual": 100.0 + misses,
                         "lower": 90.0, "upper": 110.0})


# ── The scaling formula ───────────────────────────────────────────────────────

def test_k_equal_to_one_gives_back_the_raw_band():
    lo, hi = bs.scale_band([100.0, 50.0], [80.0, 45.0], [130.0, 70.0], 1.0)
    assert lo.tolist() == [80.0, 45.0] and hi.tolist() == [130.0, 70.0]


def test_width_scales_by_exactly_k():
    f, lo, hi = np.array([100.0, 50.0]), np.array([80.0, 45.0]), np.array([130.0, 70.0])
    for k in (0.5, 0.87, 1.7):
        new_lo, new_hi = bs.scale_band(f, lo, hi, k)
        assert np.allclose(new_hi - new_lo, k * (hi - lo))


def test_asymmetric_band_keeps_its_shape():
    # 20 below and 30 above the forecast: after k = 0.5 it is 10 below and 15 above.
    lo, hi = bs.scale_band([100.0], [80.0], [130.0], 0.5)
    assert lo.tolist() == [90.0] and hi.tolist() == [115.0]


def test_band_stats_known_answer():
    rows = _rows([0, 5, 10, 20])          # covered at k = 1: misses 0, 5, 10 (inclusive), not 20
    s = bs.band_stats(rows, 1.0)
    assert s["coverage_pct"] == pytest.approx(75.0)
    assert s["mean_width"] == pytest.approx(20.0)
    assert s["mean_width_pct_of_forecast"] == pytest.approx(20.0)
    assert bs.band_stats(rows, 2.0)["coverage_pct"] == pytest.approx(100.0)


# ── Choosing k ────────────────────────────────────────────────────────────────

def test_chosen_k_is_the_smallest_reaching_80_percent():
    # Misses 1..100 (as tenths of the half-width): coverage at k is the share of misses <= 10k.
    # 80% needs misses up to 8.0, i.e. k = 0.80 exactly.
    rows = _rows(np.arange(1, 101) / 10)
    pick = bs.choose_k(rows)
    assert pick["chosen_k"] == 0.80
    assert pick["chosen_k_coverage_pct"] == pytest.approx(80.0)
    assert pick["closest_k"] == 0.80


def test_closest_k_can_sit_below_the_target():
    # 99 rows: 78 covered at k = 0.50, the 79th needs k = 1.50. Coverage is 78.8% for k in
    # 0.50..1.49 (closest to 80), then 79.8% at 1.50 (closer still) - smallest reaching 80% is 1.51.
    misses = [0.0] * 78 + [15.0] + [15.1] + [30.0] * 19
    rows = _rows(misses)
    pick = bs.choose_k(rows)
    assert pick["chosen_k"] == 1.51
    assert pick["closest_k"] == 1.50
    assert pick["closest_k_coverage_pct"] < 80.0


def test_unreachable_target_returns_null():
    rows = _rows([50.0] * 10)             # needs k = 5, beyond the grid's 2.00
    pick = bs.choose_k(rows)
    assert pick["chosen_k"] is None and pick["chosen_k_coverage_pct"] is None


def test_test_window_rows_never_change_k():
    fit = pd.concat([_rows(np.arange(1, 101) / 10, window="2024-H2"),
                     _rows(np.arange(1, 101) / 10, window="2025-H1")])
    calm = _rows([0.0] * 100, window="2025-H2")
    wild = _rows([30.0] * 100, window="2025-H2")
    a = bs.evaluate_model(pd.concat([fit, calm]), "SARIMA")
    b = bs.evaluate_model(pd.concat([fit, wild]), "SARIMA")
    for name in bs.VARIANTS:
        assert a[name]["chosen_k"] == b[name]["chosen_k"] == 0.80
        test_a = next(w for w in a[name]["by_window"] if w["window"] == "2025-H2")
        test_b = next(w for w in b[name]["by_window"] if w["window"] == "2025-H2")
        assert test_a["after"]["coverage_pct"] == 100.0 and test_b["after"]["coverage_pct"] == 0.0
        assert test_a["role"] == "held out (test)"


def test_no_variant_fits_on_the_test_window():
    assert all(bs.TEST_WINDOW not in ws for ws in bs.VARIANTS.values())


def test_forecast_outside_its_band_is_refused(tmp_path):
    rows = _rows([0.0, 1.0])
    rows.loc[0, "lower"] = 101.0          # the band no longer contains the forecast
    path = tmp_path / "wf.csv"
    rows.to_csv(path, index=False)
    with pytest.raises(ValueError, match="outside their own band"):
        bs.load_rows(path)


# ── The committed output ──────────────────────────────────────────────────────

def test_committed_json_is_consistent():
    path = ROOT / "docs" / "band_scaling.json"
    if not path.exists():
        pytest.skip("docs/band_scaling.json not generated")
    d = json.loads(path.read_text(encoding="utf-8"))
    assert set(d["models"]) == {"SARIMA", "Prophet"}
    backtest = json.loads((ROOT / "website" / "data" / "backtest_windows.json").read_text(encoding="utf-8"))
    published = {(r["window"], r["model"]): r["coverage_own_band"] for r in backtest["rows"]}
    for model, variants in d["models"].items():
        for name, v in variants.items():
            assert v["fit_windows"] == bs.VARIANTS[name]
            assert v["chosen_k_fit_coverage_pct"] >= 80.0
            for w in v["by_window"]:
                # "before" is the raw band, which must be the published coverage.
                assert w["before"]["coverage_pct"] == published[(w["window"], model)]
                # Widths scale by exactly k (up to the 2-decimal rounding of the JSON).
                assert w["after"]["mean_width"] == pytest.approx(
                    v["chosen_k"] * w["before"]["mean_width"], abs=0.02)
                assert w["after"]["within_75_85"] == (75.0 <= w["after"]["coverage_pct"] <= 85.0)

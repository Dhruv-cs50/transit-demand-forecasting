"""Tests for scripts/ensemble_check.py: a known-answer toy case and the committed JSON."""
import importlib.util
import json
import os
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ensemble_check", ROOT / "scripts" / "ensemble_check.py")
ens = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ens)


def _toy(model_forecasts):
    """Two stations x one month in one window, with the given forecasts."""
    return pd.DataFrame({
        "window": ["W", "W"], "station": ["A", "B"], "month": ["2025-07", "2025-07"],
        "forecast": model_forecasts, "actual": [100.0, 200.0],
    })


def test_average_is_the_plain_mean_of_the_two_forecasts():
    rows = ens.average_forecasts(_toy([110.0, 180.0]), _toy([90.0, 220.0]))
    assert list(rows["ensemble"]) == [100.0, 200.0]   # errors cancel: a perfect average
    assert list(rows["actual"]) == [100.0, 200.0]


def test_average_rejects_mismatched_rows_or_actuals():
    with pytest.raises(ValueError):
        ens.average_forecasts(_toy([1.0, 2.0]), _toy([1.0, 2.0]).iloc[:1])
    other = _toy([1.0, 2.0]).assign(actual=[100.0, 201.0])
    with pytest.raises(ValueError):
        ens.average_forecasts(_toy([1.0, 2.0]), other)


def test_committed_json_is_what_the_script_writes():
    cwd = os.getcwd()
    os.chdir(ROOT)
    try:
        result = ens.build()
    finally:
        os.chdir(cwd)
    committed = json.loads((ROOT / "docs" / "ensemble_check.json").read_text(encoding="utf-8"))
    assert committed == json.loads(json.dumps(result))
    assert committed["after_the_fact"] is True
    by_window = {r["window"]: r for r in committed["by_window"]}
    # SARIMA's and the pooled regression's WAPEs are the published ones.
    assert by_window["2025-H2"]["sarima_wape_pct"] == 3.21
    assert by_window["2025-H2"]["pooled_wape_pct"] == 4.00
    for r in committed["by_window"]:
        w = r["wilcoxon_vs_sarima"]
        assert w["n"] == 50 and w["method"] == "exact"
        assert r["stations_ensemble_beats_sarima"] + r["stations_sarima_beats_ensemble"] + w["ties"] == 50

"""scripts/freeze_forecast.py: the frozen Jan-Jun 2026 SARIMA forecast."""

import hashlib
import importlib.util
import json
from pathlib import Path

import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("freeze_forecast", REPO / "scripts" / "freeze_forecast.py")
ff = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ff)

CREATED_AT = "2026-12-09T05:52:20Z"

# Once 2026 months are added to the store, the frozen forecast can no longer be refit
# from it (build_payload refuses, by design); the hash and shape tests still run.
_STORE_LAST = pd.read_parquet(REPO / ff.STORE, columns=["timestamp"])["timestamp"].max()
needs_2025_store = pytest.mark.skipif(
    pd.Timestamp(_STORE_LAST).strftime("%Y-%m") != ff.EXPECTED_LAST_MONTH,
    reason="feature store has months after 2025-12; the frozen forecast is not refittable from it",
)


@pytest.fixture(scope="module")
def frozen() -> dict:
    return json.loads(ff.OUT_JSON.read_text())


@needs_2025_store
def test_build_is_deterministic_on_a_subset(monkeypatch):
    """Two builds of the same stations render to identical bytes."""
    monkeypatch.chdir(REPO)
    first = ff.render(ff.build_payload(["EM", "PC"], CREATED_AT, "abc123"))
    second = ff.render(ff.build_payload(["PC", "EM"], CREATED_AT, "abc123"))
    assert first == second
    payload = json.loads(first)
    assert sorted(payload["forecasts"]) == ["EM", "PC"]
    assert payload["metadata"]["created_at"] == CREATED_AT


@needs_2025_store
def test_subset_matches_the_frozen_file(monkeypatch, frozen):
    """A fresh fit gives the committed values (to the 2-decimal rounding, within 0.01)."""
    monkeypatch.chdir(REPO)
    fresh = ff.build_payload(["EM"], CREATED_AT, "abc123")["forecasts"]["EM"]
    for month, q in fresh.items():
        for k in ("p10", "p50", "p90"):
            assert q[k] == pytest.approx(frozen["forecasts"]["EM"][month][k], abs=0.011)


def test_saved_file_matches_its_hash():
    line = ff.OUT_SHA.read_text()
    digest, name = line.split()
    assert line == f"{digest}  {name}\n"  # sha256sum format: two spaces, one line
    assert name == ff.OUT_JSON.name
    assert hashlib.sha256(ff.OUT_JSON.read_bytes()).hexdigest() == digest
    assert ff.verify() == digest


def test_saved_file_is_rendered_canonically(frozen):
    """The committed bytes are what render() writes, so a rerun can reproduce them."""
    assert ff.render(frozen) == ff.OUT_JSON.read_bytes()


def test_frozen_file_shape(frozen):
    meta = frozen["metadata"]
    assert meta["data_last_month"] == "2025-12"
    assert meta["model_order"] == {"order": [0, 1, 1], "seasonal_order": [0, 1, 1, 12]}
    assert meta["interval"]["calibrated"] is False
    assert meta["created_at"].endswith("Z")
    assert len(frozen["forecasts"]) == 50
    for station, months in frozen["forecasts"].items():
        assert list(months) == ff.EXPECTED_MONTHS, station
        for q in months.values():
            assert q["p10"] <= q["p50"] <= q["p90"], station


def test_score_counts_only_months_present():
    payload = {"forecasts": {"EM": {"2026-01": {"p10": 90.0, "p50": 100.0, "p90": 110.0},
                                    "2026-02": {"p10": 90.0, "p50": 100.0, "p90": 110.0}}}}
    actuals = pd.DataFrame({"timestamp": pd.to_datetime(["2025-12-01", "2026-01-01"]),
                            "station_id": ["EM", "EM"], "ridership": [500.0, 120.0]})
    assert ff.score(payload, actuals) == {"n": 1, "wape_pct": 16.67, "coverage_pct": 0.0}


def test_created_at_needs_a_utc_offset():
    assert ff._utc_iso("2026-12-08T21:52:20-08:00") == "2026-12-09T05:52:20Z"
    with pytest.raises(Exception):
        ff._utc_iso("2026-12-09T05:52:20")

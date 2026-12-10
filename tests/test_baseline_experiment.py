"""Known-answer and split tests for scripts/baseline_experiment.py (experiment E001)."""
import importlib.util
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("baseline_experiment", ROOT / "scripts" / "baseline_experiment.py")
be = importlib.util.module_from_spec(spec)
spec.loader.exec_module(be)


def test_wape_known_answer():
    # |110 - 100| + |180 - 200| = 30, out of 300 actual trips: 10%
    assert be.wape([100, 200], [110, 180]) == pytest.approx(10.0)


def test_wape_is_pooled_not_averaged():
    # Per-row errors are 100% and 1%; the pooled WAPE weights by volume: 101 / 1100 = 9.18%
    assert be.wape([100, 1000], [200, 1001]) == pytest.approx(101 / 1100 * 100)


@pytest.mark.parametrize("actual,forecast", [([0, 0], [1, 1]), ([], []), ([1], [1, 2]), ([1], [float("nan")])])
def test_wape_rejects_bad_input(actual, forecast):
    with pytest.raises(ValueError):
        be.wape(actual, forecast)


def _toy():
    months = pd.date_range("2024-01-01", "2025-12-01", freq="MS")
    rows = [(s, m, float(base + i)) for s, base in (("AA", 1000), ("BB", 50)) for i, m in enumerate(months)]
    return pd.DataFrame(rows, columns=["station_id", "period", "ridership"])


def test_seasonal_naive_uses_the_same_month_last_year():
    store = _toy()
    hist = be.history_until(store, pd.Timestamp("2025-06-30"))
    got = be.seasonal_naive(hist, [pd.Timestamp("2025-07-01"), pd.Timestamp("2025-12-01")])
    aa = got[got.station_id == "AA"].set_index("period")["forecast"]
    assert aa[pd.Timestamp("2025-07-01")] == 1006.0   # July 2024 is month index 6
    assert aa[pd.Timestamp("2025-12-01")] == 1011.0   # December 2024 is month index 11


def test_persistence_uses_the_last_observed_month():
    hist = be.history_until(_toy(), pd.Timestamp("2025-06-30"))
    got = be.persistence(hist, [pd.Timestamp("2025-07-01"), pd.Timestamp("2025-12-01")])
    assert set(got[got.station_id == "BB"]["forecast"]) == {67.0}   # June 2025 is month index 17


def test_forecasts_ignore_everything_after_the_origin():
    store = _toy()
    split = {"val_end": "2025-06-30", "test_end": "2025-12-31"}
    before, _ = be.evaluate(store, split)
    changed = store.copy()
    after_origin = changed["period"] > pd.Timestamp("2025-06-30")
    changed.loc[after_origin, "ridership"] *= 7   # only actuals may change
    after, _ = be.evaluate(changed, split)
    pd.testing.assert_series_equal(before["seasonal_naive"], after["seasonal_naive"])
    pd.testing.assert_series_equal(before["persistence"], after["persistence"])


def test_committed_store_reproduces_the_published_seasonal_naive_score():
    import yaml
    store = pd.read_parquet(ROOT / "data/processed/feature_store.parquet")
    split = yaml.safe_load((ROOT / "configs/model.yaml").read_text())["data"]
    _, results = be.evaluate(store, split)
    sn = results["seasonal_naive"]
    assert sn["n"] == 300
    assert sn["wape_pct"] == pytest.approx(10.75, abs=0.005)
    assert sn["mae"] == pytest.approx(10333, abs=0.5)


def test_code_version_works_outside_a_git_checkout(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(be, "_git", lambda *a: None)
    assert be.code_version() == ("unknown (not a git checkout)", "unknown")
    (tmp_path / "SNAPSHOT.txt").write_text("Branch: final/pa5\nCommit:     abc123\n")
    assert be.code_version() == ("abc123 (from SNAPSHOT.txt)", "unknown")


def _run_main(tmp_path, monkeypatch, argv):
    """main() on the committed store, with every output redirected under tmp_path."""
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(be, "OUT", tmp_path / "E001")
    monkeypatch.setattr(be, "RECORDS", tmp_path / "records.csv")
    be.main(argv)
    return tmp_path / "records.csv"


def test_a_default_run_appends_no_record(tmp_path, monkeypatch, capsys):
    records = _run_main(tmp_path, monkeypatch, [])
    assert not records.exists()
    assert sorted(p.name for p in (tmp_path / "E001").iterdir()) == [
        "per_station.csv", "per_station_wape.png", "predictions.csv"]
    assert '"seasonal_naive"' in capsys.readouterr().out


def test_record_appends_one_row_per_rule(tmp_path, monkeypatch):
    records = _run_main(tmp_path, monkeypatch, ["--record"])
    rows = pd.read_csv(records)
    assert list(rows["config"].map(lambda c: c.split('"rule": "')[1].split('"')[0])) == [
        "seasonal_naive", "persistence"]
    assert set(rows["command"]) == {"uv run python scripts/baseline_experiment.py --record"}
    assert rows.loc[0, "value"] == pytest.approx(10.75, abs=0.005)
    _run_main(tmp_path, monkeypatch, ["--record"])
    assert len(pd.read_csv(records)) == 4   # appends; the header is written once

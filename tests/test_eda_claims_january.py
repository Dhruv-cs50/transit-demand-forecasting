"""The January seasonal factor the report quotes: mean 0.82, median 0.87, January 2022 at 0.64."""
import importlib.util
import statistics
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("eda_claims", ROOT / "scripts" / "eda_claims.py")
eda = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eda)


@pytest.fixture(scope="module")
def summary():
    import os
    cwd = os.getcwd()
    os.chdir(ROOT)
    try:
        split = yaml.safe_load(eda.MODEL_CFG.read_text())["data"]
        return eda.checks(eda.load(), split)
    finally:
        os.chdir(cwd)


def test_january_mean_is_the_old_seasonal_index(summary):
    assert summary["january_ratio"]["mean"] == 0.82
    assert summary["seasonal_index"][1] == 0.82


def test_january_per_year_ratios_and_median(summary):
    jr = summary["january_ratio"]
    assert jr["by_year"] == {2022: 0.638, 2023: 0.835, 2024: 0.911, 2025: 0.896}
    assert jr["median"] == 0.866
    assert statistics.median(jr["by_year"].values()) == pytest.approx(jr["median"], abs=0.001)


def test_claim_table_gives_mean_and_median(summary):
    split = yaml.safe_load((ROOT / eda.MODEL_CFG).read_text())["data"]
    table = eda.claim_table(summary, split)
    assert "January 0.82" in table and "median 0.866" in table

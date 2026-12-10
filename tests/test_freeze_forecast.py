"""scripts/freeze_forecast.py: the frozen Jan-Jun 2026 SARIMA forecast."""

import hashlib
import importlib.util
import json
import subprocess
import sys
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


# --- Outside a git checkout (graders unzip a `git archive`, which has no .git) ---

def _no_git(error):
    """A stand-in for ff._git that fails the way git does outside a repository."""
    def fake(*args):
        raise error
    return fake


@pytest.mark.parametrize("error", [subprocess.CalledProcessError(128, "git"),  # not a repository
                                   OSError("git not installed")])
def test_no_git_is_detected(monkeypatch, error):
    monkeypatch.setattr(ff, "_git", _no_git(error))
    assert ff.in_git_checkout() is False


def test_zip_unpacked_inside_another_repo_is_not_a_checkout(monkeypatch, tmp_path):
    """git answers for the enclosing repository, whose top is not REPO."""
    monkeypatch.setattr(ff, "_git", lambda *args: str(tmp_path))
    assert ff.in_git_checkout() is False


def test_outside_git_reuses_the_committed_files_commit(monkeypatch, frozen, capsys):
    """With the real frozen file and store, the commit is the one the file records, so a
    rebuild from the ZIP renders the same bytes. The dirty check is skipped, with a note."""
    monkeypatch.setattr(ff, "_git", _no_git(subprocess.CalledProcessError(128, "git")))
    assert ff.inputs_commit() == frozen["metadata"]["code_commit"]
    assert "Not a git checkout" in capsys.readouterr().err


def _fake_repo(monkeypatch, tmp_path, store=b"store", recorded_store=b"store", snapshot=None):
    """Point ff at a tmp copy: a store file, a frozen file recording commit 'frozen123'
    built from `recorded_store`, and optionally a SNAPSHOT.txt."""
    (tmp_path / ff.STORE).parent.mkdir(parents=True)
    (tmp_path / ff.STORE).write_bytes(store)
    out = tmp_path / "frozen.json"
    out.write_text(json.dumps({"metadata": {
        "code_commit": "frozen123",
        "feature_store": {"sha256": hashlib.sha256(recorded_store).hexdigest()}}}))
    monkeypatch.setattr(ff, "REPO", tmp_path)
    monkeypatch.setattr(ff, "OUT_JSON", out)
    monkeypatch.setattr(ff, "SNAPSHOT", tmp_path / "SNAPSHOT.txt")
    if snapshot is not None:
        ff.SNAPSHOT.write_text(snapshot)
    return out


def test_commit_without_git_prefers_the_frozen_file(monkeypatch, tmp_path):
    _fake_repo(monkeypatch, tmp_path, snapshot="Commit:     snap456\n")
    assert ff.commit_without_git()[0] == "frozen123"


def test_commit_without_git_falls_back_to_snapshot(monkeypatch, tmp_path):
    """A frozen file built from a different store does not vouch for this one."""
    _fake_repo(monkeypatch, tmp_path, recorded_store=b"other", snapshot="Branch: final/pa5\nCommit:     snap456\n")
    assert ff.commit_without_git() == ("snap456", "SNAPSHOT.txt")


def test_commit_without_git_with_nothing_to_go_on(monkeypatch, tmp_path):
    _fake_repo(monkeypatch, tmp_path).unlink()   # no frozen file, no SNAPSHOT.txt
    assert ff.commit_without_git()[0] == "unknown"


@needs_2025_store
def test_no_fastapi_hint_on_stderr():
    """Importing api.py logs "FastAPI not installed ..." when FastAPI is missing; this script
    never serves HTTP, so it drops that one message. Run in a fresh process, because another
    test may already have imported api.py (the message is logged once, at import)."""
    code = (
        "import importlib.util, sys\n"
        f"s = importlib.util.spec_from_file_location('ff', {str(REPO / 'scripts' / 'freeze_forecast.py')!r})\n"
        "ff = importlib.util.module_from_spec(s); s.loader.exec_module(ff)\n"
        "ff.build_payload(['EM'], '2026-12-09T05:52:20Z', 'abc123')\n"
    )
    run = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert "FastAPI not installed" not in run.stderr

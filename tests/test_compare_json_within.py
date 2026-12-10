"""scripts/compare_json_within.py: JSON comparison that lets numbers move by a tolerance."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from compare_json_within import differences, main  # noqa: E402

ROW = {"station_id": "12", "month": "2025-07", "p50": 143987.0, "model": "SARIMA", "ok": True, "x": None}


def test_identical_files_have_no_differences():
    assert differences([ROW], [dict(ROW)], 1) == []


def test_one_trip_is_within_tolerance():
    assert differences([ROW], [{**ROW, "p50": 143988.0}], 1) == [("$[0].p50", 143987.0, 143988.0, True)]


def test_two_trips_is_outside_tolerance():
    assert differences([ROW], [{**ROW, "p50": 143989.0}], 1) == [("$[0].p50", 143987.0, 143989.0, False)]


def test_strings_bools_nulls_and_keys_must_match_exactly():
    for changed in ({**ROW, "model": "Prophet"}, {**ROW, "ok": False}, {**ROW, "x": 0},
                    {k: v for k, v in ROW.items() if k != "x"}):
        assert [ok for *_, ok in differences([ROW], [changed], 1)] == [False]
    # A bool is not a number, so True -> 1 is a change even though 1 == True in Python.
    assert differences({"a": True}, {"a": 1}, 1) == [("$.a", True, 1, False)]
    assert differences([ROW], [ROW, ROW], 1)[0][3] is False


def test_exit_status(tmp_path):
    old, near, far = tmp_path / "old.json", tmp_path / "near.json", tmp_path / "far.json"
    old.write_text(json.dumps([ROW]))
    near.write_text(json.dumps([{**ROW, "p50": 143986.0}]))
    far.write_text(json.dumps([{**ROW, "p50": 143900.0}]))
    assert main([str(old), str(old)]) == 0
    assert main([str(old), str(near)]) == 0
    assert main([str(old), str(far)]) == 1

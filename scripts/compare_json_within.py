#!/usr/bin/env python3
"""Compare two JSON files, allowing numbers to differ by a small amount.

Used by scripts/reproduce_all.sh for website/data/forecasts_sarima.json, where a SARIMA
refit can move a handful of values by 1 trip (see the README). Everything else must be
identical: the same keys, the same list lengths, the same strings, booleans and nulls.

    uv run python scripts/compare_json_within.py OLD.json NEW.json [--tolerance 1]

Prints every value that differs, with its path. Exit status: 0 if all numbers are within
the tolerance and everything else is identical, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import math
import sys


def is_number(value) -> bool:
    # bool is a subclass of int in Python, so True and False are not numbers here.
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def differences(old, new, tolerance: float, path: str = "$") -> list[tuple[str, object, object, bool]]:
    """Every place where old and new differ, as (path, old, new, within_tolerance)."""
    if is_number(old) and is_number(new):
        if old == new or (math.isnan(old) and math.isnan(new)):
            return []
        return [(path, old, new, abs(new - old) <= tolerance + 1e-9)]
    if isinstance(old, dict) and isinstance(new, dict):
        if old.keys() != new.keys():
            return [(path, sorted(old), sorted(new), False)]
        out = []
        for key in old:
            out += differences(old[key], new[key], tolerance, f"{path}.{key}")
        return out
    if isinstance(old, list) and isinstance(new, list):
        if len(old) != len(new):
            return [(path + " (length)", len(old), len(new), False)]
        out = []
        for i, (a, b) in enumerate(zip(old, new)):
            out += differences(a, b, tolerance, f"{path}[{i}]")
        return out
    # Strings, booleans, null, or a change of type: must be identical.
    if type(old) is type(new) and old == new:
        return []
    return [(path, old, new, False)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("old")
    parser.add_argument("new")
    parser.add_argument("--tolerance", type=float, default=1.0, help="largest allowed |new - old| (default 1)")
    args = parser.parse_args(argv)

    with open(args.old) as f:
        old = json.load(f)
    with open(args.new) as f:
        new = json.load(f)

    diffs = differences(old, new, args.tolerance)
    for path, a, b, ok in diffs:
        print(f"  {'within' if ok else 'OUTSIDE'} tolerance: {path}: {a} -> {b}")
    bad = sum(not ok for *_, ok in diffs)
    print(f"{args.new}: {len(diffs)} values differ, {bad} by more than {args.tolerance:g}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

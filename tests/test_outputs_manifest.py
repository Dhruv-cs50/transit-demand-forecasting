"""docs/outputs.sha256, the manifest scripts/reproduce_all.sh checks its outputs against, matches
the committed files.

The manifest is `shasum -a 256` output ("<sha256>  <path>", one file per line) for every tracked
file the fast reproduce set writes. If an output is regenerated or edited without regenerating
the manifest (README, "Reproduce check"), this test fails in CI instead of the reproduce run
failing later. hashlib computes the same digest as `shasum -a 256`, so the test needs no shell tool.
"""
import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "docs" / "outputs.sha256"
LINE = re.compile(r"^([0-9a-f]{64})  (\S.*)$")


def _entries():
    lines = MANIFEST.read_text(encoding="utf-8").splitlines()
    entries = []
    for line in lines:
        m = LINE.match(line)
        assert m, f"not a 'shasum -a 256' line: {line!r}"
        entries.append((m.group(1), m.group(2)))
    return entries


def test_manifest_is_well_formed_and_not_empty():
    entries = _entries()
    assert len(entries) > 10
    paths = [p for _, p in entries]
    assert len(paths) == len(set(paths)), "a path is listed twice"
    for p in paths:
        assert not p.startswith("/") and ".." not in Path(p).parts, p


def test_every_manifest_path_exists():
    missing = [p for _, p in _entries() if not (ROOT / p).is_file()]
    assert not missing, f"listed in docs/outputs.sha256 but not in the repository: {missing}"


def test_manifest_matches_the_committed_files():
    stale = [p for digest, p in _entries()
             if hashlib.sha256((ROOT / p).read_bytes()).hexdigest() != digest]
    assert not stale, f"docs/outputs.sha256 is out of date for: {stale}"


def test_manifest_leaves_out_the_tolerated_sarima_file_and_itself():
    paths = {p for _, p in _entries()}
    # --full may move forecasts_sarima.json by 1 trip (compared with a tolerance instead), and
    # the fast set does not write it.
    assert "website/data/forecasts_sarima.json" not in paths
    assert "docs/outputs.sha256" not in paths

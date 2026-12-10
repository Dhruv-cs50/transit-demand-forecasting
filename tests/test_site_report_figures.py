"""The report figures typed into website/sections.jsx agree with the docs/*.json they cite.

The site's exports carry only the four site models, so the Jan-Jun 2026 result, the trip-weighted
SARIMA-minus-pooled gap and persistence's test WAPE are typed in sections.jsx as constants. These
tests read the constants back and compare them with the JSON files, so a re-run of a script that
moves a number fails here instead of leaving the site out of date.
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JSX = (ROOT / "website" / "sections.jsx").read_text(encoding="utf-8")


def _doc(name):
    return json.loads((ROOT / "docs" / name).read_text(encoding="utf-8"))


def _num(text):
    """'−0.79' / '+0.58' / '4.21%' -> float (the site uses the Unicode minus sign)."""
    return float(text.replace("−", "-").replace("%", ""))


def test_clean_2026_matches_alternatives_score():
    m = re.search(r"const CLEAN_2026 = \{ sarima: '([^']+)', pooled: '([^']+)', sarimaBetter: (\d+), p: '([^']+)' \};", JSX)
    assert m, "CLEAN_2026 not found in sections.jsx"
    res = _doc("alternatives_2026_score.json")["results"]
    assert _num(m.group(1)) == res["SARIMA"]["wape_pct"]
    assert _num(m.group(2)) == res["Pooled"]["wape_pct"]
    assert int(m.group(3)) == res["Pooled"]["wilcoxon_sarima_vs_this"]["sarima_better"]
    assert m.group(4) == f"{res['Pooled']['wilcoxon_sarima_vs_this']['p_value']:.2f}"
    # "lowest of the five single methods": SARIMA beats every other single method on 2026.
    singles = ["Pooled", "ETS", "Prophet", "SeasonalNaive"]
    assert all(res["SARIMA"]["wape_pct"] < res[s]["wape_pct"] for s in singles)


def test_pooled_gap_matches_bootstrap_ci():
    rows = {r["window"]: r for r in _doc("wape_difference_ci.json")["results"]
            if r["comparator"] == "pooled regression"}
    for key, window in [("test", "2025-H2"), ("h1_2025", "2025-H1")]:
        m = re.search(rf"{key}:\s*\{{ pp: '([^']+)', ci: '\[([^,]+), ([^\]]+)\]' \}}", JSX)
        assert m, f"POOLED_GAP.{key} not found in sections.jsx"
        assert _num(m.group(1)) == rows[window]["difference_pp"]
        assert [_num(m.group(2)), _num(m.group(3))] == rows[window]["ci95_pp"]
    # "favours SARIMA on the test window only": the interval excludes zero there, not on 2025-H1.
    assert rows["2025-H2"]["interval_excludes_zero"] and not rows["2025-H1"]["interval_excludes_zero"]


def test_persistence_test_wape_matches_significance():
    m = re.search(r"const PERSISTENCE_TEST_WAPE = ([0-9.]+);", JSX)
    assert m, "PERSISTENCE_TEST_WAPE not found in sections.jsx"
    row = next(r for r in _doc("significance.json")["baselines_by_origin"] if r["window"] == "2025-H2")
    assert float(m.group(1)) == row["persistence_wape_pct"]

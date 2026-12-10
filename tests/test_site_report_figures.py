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
    # "lowest single method on Jan-Jun 2026": SARIMA beats every other single method scored there,
    # persistence (docs/persistence_2026h1.json) included.
    singles = ["Pooled", "ETS", "Prophet", "SeasonalNaive"]
    assert all(res["SARIMA"]["wape_pct"] < res[s]["wape_pct"] for s in singles)
    persistence = _doc("persistence_2026h1.json")["results"]
    assert persistence["SARIMA"]["wape_pct"] == res["SARIMA"]["wape_pct"]
    assert res["SARIMA"]["wape_pct"] < persistence["Persistence"]["wape_pct"]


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


def test_h2_2026_matches_score_2026_h2():
    m = re.search(r"const H2_2026 = \{ sarima: '([^']+)', pooled: '([^']+)', pooledP: '([^']+)', "
                  r"average: '([^']+)', averageP: '([^']+)' \};", JSX)
    assert m, "H2_2026 not found in sections.jsx"
    res = _doc("score_2026_h2.json")["results"]
    pooled_p = res["Pooled"]["wilcoxon_sarima_vs_this"]["p_value"]
    average_p = res["Ensemble"]["wilcoxon_sarima_vs_this"]["p_value"]
    assert _num(m.group(1)) == res["SARIMA"]["wape_pct"]
    assert _num(m.group(2)) == res["Pooled"]["wape_pct"]
    assert m.group(3) == f"{pooled_p:.2f}"
    assert _num(m.group(4)) == res["Ensemble"]["wape_pct"]
    assert m.group(5) == f"{average_p:.1g}"
    # The words around the numbers: "a tie" (pooled p >= 0.05) and the average "better than
    # SARIMA" (lower WAPE, p < 0.05).
    assert pooled_p >= 0.05
    assert res["Ensemble"]["wape_pct"] < res["SARIMA"]["wape_pct"] and average_p < 0.05


def test_lowest_single_method_is_always_jan_jun_2026():
    # SARIMA is the lowest single method on Jan-Jun 2026 only (pooled was lower on Jul-Nov 2026),
    # and six single methods were scored there (persistence too), so the site says "lowest single
    # method on Jan-Jun 2026" and never "of the five".
    assert not re.search(r"lowest of (the )?five", JSX)
    claims = re.findall(r"lowest single method(.{0,16})", JSX)
    assert claims, "no 'lowest single method' sentence found"
    assert all(c.startswith(" on Jan–Jun 2026") for c in claims), claims


def test_every_mae_on_the_page_uses_the_same_rounding():
    # MAE is printed in thousands with one decimal (fmtK: Prophet's 5,526 -> '5.5k') or in full
    # (fmtInt: 5,526); a whole-thousands formatter printed it as '6k' in two tables.
    calls = re.findall(r"(\w+)\((?:r|hs\.\w+)\.MAE\)", JSX)
    assert calls.count("fmtK") >= 4 and set(calls) <= {"fmtK", "fmtInt"}, calls
    prophet = next(r for r in json.loads((ROOT / "website" / "data" / "model_comparison.json")
                   .read_text(encoding="utf-8")) if r["model"] == "Prophet")
    assert f"{prophet['MAE'] / 1000:.1f}k" == "5.5k"


def test_band_h2_2026_matches_score_2026_h2():
    # The site's second out-of-sample band check (Jul-Nov 2026, k = 0.75 not refit) is typed as a
    # constant because the API /health label carries only the Jan-Jun 2026 figure.
    m = re.search(r"const BAND_H2_2026_COV = '([0-9.]+)';", JSX)
    assert m, "BAND_H2_2026_COV not found in sections.jsx"
    band = _doc("score_2026_h2.json")["sarima_band"]["width_factor"]
    assert float(m.group(1)) == band["coverage_pct"]
    assert band["k"] == 0.75
    # The band text no longer calls the 2026 check "one window".
    assert "one window" not in JSX


def test_coliseum_h2_2026_matches_score_2026_h2():
    m = re.search(r"const COLISEUM_H2_2026 = '([0-9.]+)%';", JSX)
    assert m, "COLISEUM_H2_2026 not found in sections.jsx"
    worst = {r["station_id"]: r for r in _doc("score_2026_h2.json")["sarima_worst_5_stations"]}
    assert "CL" in worst, "Coliseum is no longer among the five worst Jul-Nov 2026 stations"
    assert m.group(1) == f"{worst['CL']['sarima_wape_pct']:.1f}"

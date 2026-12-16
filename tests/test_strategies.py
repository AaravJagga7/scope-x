"""Strategy pages in the Lab (storefront/strategies.py): numbers come from the result files."""

from __future__ import annotations

import json

import pytest

from storefront import strategies as S

AGG = S.RESULTS / "aggregated_stats.json"
pytestmark = pytest.mark.skipif(not AGG.exists(), reason="results/aggregated_stats.json not generated")


def _mean(strategy: str, profile: str, metric: str) -> float:
    entry = next(e for e in json.loads(AGG.read_text()) if e["strategy"] == strategy and e["profile"] == profile)
    return entry["stats"][metric]["mean"]


def test_comparison_uses_same_profile_on_both_sides() -> None:
    d = S.comparison("flash_sale")
    assert d["available"] and d["profile"] == "flash_sale"
    fixed = next(p for p in d["pairs"] if p["baseline"] == "Fixed")
    lat = next(t for t in fixed["tests"] if t["metric"] == "avg_p95_latency_ms")
    assert lat["before"] == pytest.approx(_mean("Fixed", "flash_sale", "avg_p95_latency_ms"), abs=1e-3)
    assert lat["after"] == pytest.approx(_mean("SCOPE-X", "flash_sale", "avg_p95_latency_ms"), abs=1e-3)
    assert lat["mean_diff"] == pytest.approx(lat["after"] - lat["before"], abs=1e-3)
    assert lat["significance"] is not None


def test_comparison_all_profiles_has_no_t_test_and_unknown_profile_falls_back() -> None:
    d = S.comparison("all")
    assert all(t["p_value"] is None for p in d["pairs"] for t in p["tests"])
    assert S.comparison("no_such_profile")["profile"] in d["profiles"]


def test_failures_matrix_shape() -> None:
    d = S.failures()
    assert len(d["violation_pct"]) == len(d["strategies"])
    assert all(len(row) == len(d["profiles"]) for row in d["violation_pct"])
    assert d["recovery_s"]["SCOPE-X"]["n"] > 0


def test_experiments_and_search_study() -> None:
    d = S.experiments(limit=5)
    if d["available"]:
        assert d["total"] >= len(d["rows"]) and len(d["rows"]) <= 5
    if "search" in d:
        assert {m["id"] for m in d["search"]["methods"]} >= {"bo"}


def test_recommend_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        S.recommend({"workload_rps": "abc"})

"""Tests for relearning, prediction, the advisor and cross-app transfer."""

from __future__ import annotations

import numpy as np
import pytest

from scopex.discovery import relearn
from storefront import insights, transfer


def test_held_out_points_are_never_candidates() -> None:
    pool = {tuple(np.round(p, 6)) for p in relearn.POOL}
    assert not pool & {tuple(np.round(p, 6)) for p in relearn.HELD_OUT}


def test_learner_is_reproducible_and_never_repeats_a_point() -> None:
    old = relearn.old_knowledge(0)
    picks = []
    for _ in range(2):
        learner = relearn.Learner("reuse", relearn.CHANGES["slow_payment"][1], 0, old)
        picks.append([learner.step()[0] for _ in range(6)])
    assert picks[0] == picks[1] and len(set(picks[0])) == 6


def test_balanced_accuracy_penalises_one_class_guess() -> None:
    actual = np.array([True] * 9 + [False])
    assert relearn.accuracy(np.ones(10), actual) == 0.5


def _sweep(started: float, p95: float) -> dict:
    steps = [{"offered_rps": r, "checkout_p95_ms": p95, "client_saturated": False} for r in (10, 20, 40)]
    return {"id": f"s{started}", "config": {}, "steps": steps, "started_at": started}


def test_scorecard_never_uses_the_future(monkeypatch: pytest.MonkeyPatch) -> None:
    sweeps = [_sweep(t, 100.0) for t in range(1, 5)]
    monkeypatch.setattr(insights.rr, "load_sweeps", lambda: sweeps)
    before = insights.scorecard()["points"]
    monkeypatch.setattr(insights.rr, "load_sweeps", lambda: [*sweeps, _sweep(9, 9000.0)])
    after = insights.scorecard()["points"]
    assert [p["p95_ms"] for p in after[: len(before)]] == [p["p95_ms"] for p in before]


def test_advisor_uses_worst_repeat_and_refuses_to_extrapolate(monkeypatch: pytest.MonkeyPatch) -> None:
    measured = [{"config": {}, "repeats": 2, "repeat_intervals": [[50.0, 100.0], [200.0, 250.0]]}]
    monkeypatch.setattr(insights.rr, "measured_constraints", lambda _s: measured)
    assert insights.advise(100)["recommendation"] is None
    assert insights.advise(40)["recommendation"]["worst_ok_rps"] == 50.0


def test_z3_finds_the_traffic_that_fires_a_rule() -> None:
    hit = insights.z3_check({"checkout_workers": 8, "db_pool_size": 5, "cache_enabled": False}, 800)
    assert hit["violations"] and all(0 <= v["counterexample_rps"] <= 800 for v in hit["violations"])
    assert not insights.z3_check({}, 1)["violations"]


@pytest.mark.parametrize(
    "source,target,expected",
    [
        ((100, 150), (100, 150), "holds"),
        ((100, 150), (200, 300), "shifted up"),
        ((100, 150), (25, 50), "shifted down"),
        ((100, 150), (400, None), "does not transfer"),
        ((100, 150), (50, None), "inconclusive"),
        ((400, None), (100, 150), "not testable"),
    ],
)
def test_transfer_verdicts(source: tuple, target: tuple, expected: str) -> None:
    def b(pair: tuple) -> dict:
        return {"last_ok": pair[0], "first_bad": pair[1], "tested_max": pair[1] or pair[0]}

    assert transfer.verdict(b(source), b(target))[0] == expected


def test_no_valid_step_is_inconclusive() -> None:
    none = {"last_ok": None, "first_bad": None, "tested_max": None}
    some = {"last_ok": 100, "first_bad": 150, "tested_max": 150}
    assert transfer.verdict(none, some)[0] == transfer.verdict(some, none)[0] == "inconclusive"


def test_saturated_steps_do_not_set_a_boundary() -> None:
    steps = [
        {"offered_rps": 100, "meets_slo": True, "client_saturated": False},
        {"offered_rps": 200, "meets_slo": False, "client_saturated": True},
    ]
    assert transfer.bound(steps) == {"last_ok": 100, "first_bad": None, "tested_max": 100}

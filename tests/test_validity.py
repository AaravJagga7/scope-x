"""Unit tests for the boundary statistical-validity layer (feature #3)."""

from __future__ import annotations

from storefront import validity


def _constraint(intervals, *, baseline=False):
    return {
        "key": "k", "is_baseline": baseline, "config": {}, "constraint": "offered_rps > X",
        "repeat_intervals": intervals, "repeats": len(intervals),
        "evidence": [{"git_commit": "abc12345"} for _ in intervals],
    }


def test_unreplicated_has_no_ci() -> None:
    row = validity._row(_constraint([[150.0, 200.0]]))
    assert row["repeats"] == 1
    assert row["ci95_rps"] is None and row["sd_rps"] == 0.0
    assert row["verdict"] == "unreplicated"


def test_identical_repeats_are_stable_with_zero_width_ci() -> None:
    row = validity._row(_constraint([[150.0, 200.0], [150.0, 250.0]]))
    assert row["samples_rps"] == [150.0, 150.0]
    assert row["mean_rps"] == 150.0 and row["sd_rps"] == 0.0
    assert row["ci95_rps"] == [150.0, 150.0]
    assert row["verdict"] == "stable"


def test_noisy_boundary_flagged_and_ci_widens() -> None:
    # The real 5-repeat baseline: capacity 50,150,150,150,250 -> mean 150, sd ~70.7.
    row = validity._row(_constraint([[50.0, 100.0], [150.0, 200.0], [150.0, 200.0],
                                     [150.0, 200.0], [250.0, 300.0]], baseline=True))
    assert row["mean_rps"] == 150.0
    assert 70.0 <= row["sd_rps"] <= 71.0
    assert row["cv"] is not None and row["cv"] > validity.STABLE_CV
    assert row["verdict"] == "noisy"
    lo, hi = row["ci95_rps"]
    assert lo < 150.0 < hi and (hi - lo) > 100  # a real interval, not a point
    assert row["is_baseline"] is True


def test_left_censored_repeat_counts_as_zero_capacity() -> None:
    # One repeat violated at every tested level (last_ok None) -> capacity 0, flagged.
    row = validity._row(_constraint([[300.0, 450.0], [None, 25.0], [300.0, 450.0]]))
    assert row["samples_rps"] == [300.0, 0.0, 300.0]
    assert row["left_censored"] == 1
    assert row["verdict"] == "noisy"


def test_right_censored_repeat_recorded() -> None:
    # A repeat that never violated in range: capacity >= last_ok, under-counted.
    row = validity._row(_constraint([[350.0, None], [350.0, 400.0]]))
    assert row["right_censored"] == 1
    assert row["samples_rps"] == [350.0, 350.0]


def test_build_validity_on_real_data_is_consistent() -> None:
    v = validity.build_validity()
    s = v["summary"]
    assert s["configs"] == s["replicated"] + s["unreplicated"]
    assert s["replicated"] == s["stable"] + s["noisy"]
    for r in v["rows"]:
        if r["repeats"] >= 2 and r["ci95_rps"]:
            assert r["ci95_rps"][0] <= r["mean_rps"] <= r["ci95_rps"][1]

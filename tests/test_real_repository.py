"""Tests for the constraint repository built from real testbed records."""

import json

import pytest

from storefront.real_repository import build, compile_rule


def _step(rps, p95, sat=False):
    return {"offered_rps": rps, "checkout_p95_ms": p95, "meets_slo": p95 <= 500, "client_saturated": sat}


def _write_sweep(d, sid, cfg, steps, t):
    (d / f"live_sweep_20261113_000000_{sid}.json").write_text(
        json.dumps({"test_id": sid, "testbed_config": cfg, "steps": steps, "started_at": t, "params": {}})
    )


@pytest.fixture
def records(tmp_path):
    base_steps = [_step(50, 60), _step(100, 80), _step(150, 110), _step(200, 150), _step(300, 900)]
    _write_sweep(tmp_path, "b1", {}, base_steps, 1.0)
    _write_sweep(tmp_path, "b2", {}, base_steps, 2.0)  # repeat, same bound
    _write_sweep(tmp_path, "w2", {"checkout_workers": 2}, [_step(100, 70), _step(300, 120), _step(400, 300, sat=True)], 3.0)
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps({"threshold": 500, "top_constraints": [
        {"inequality": "target_rps > 250 and checkout_replicas <= 1.5", "method": "decision_tree"},
        {"inequality": "target_rps > 5000", "method": "decision_tree"},
    ]}))
    return tmp_path, rules


def test_measured_constraints_group_by_config_and_track_repeats(records):
    d, rules = records
    r = build(d, rules)
    assert r["sweeps"] == 3
    base = next(c for c in r["constraints"] if c["is_baseline"])
    assert (base["last_rps_meeting_slo"], base["first_rps_violating_slo"]) == (200, 300)
    assert base["repeats"] == 2 and base["stable"]
    w2 = next(c for c in r["constraints"] if not c["is_baseline"])
    assert w2["status"] == "not observed" and w2["tested_rps"] == [100, 400]


def _write_scaling(d, eid, factor, points):
    (d / f"scaling_{factor}_20261113_000000_{eid}.json").write_text(json.dumps({
        "test_id": eid, "started_at": 4.0, "params": {"factor": factor, "base": {}},
        "result": {"points": [{"value": v, "sweep_id": sid, "curve": []} for v, sid in points]},
    }))


def test_transfer_is_paired_within_experiment_and_keeps_region(records):
    d, rules = records
    _write_scaling(d, "e1", "checkout_workers", [(1, "b2"), (2, "w2")])
    (row,) = build(d, rules)["transfer"]
    assert row["experiment"] == "e1" and row["value"] == 2
    assert "not observed within tested region" in row["classification"]
    assert row["baseline_spread"] == [200, 200]  # b1 and b2 agree


def test_transfer_flags_shift_within_baseline_noise(tmp_path):
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps({"top_constraints": []}))
    noisy = [_step(100, 80), _step(200, 900)]
    calm = [_step(100, 80), _step(200, 150), _step(300, 900)]
    _write_sweep(tmp_path, "a", {}, noisy, 1.0)        # baseline (100, 200]
    _write_sweep(tmp_path, "b", {}, calm, 2.0)         # baseline repeat (200, 300]
    _write_sweep(tmp_path, "c", {"cache_enabled": False}, calm, 3.0)
    _write_scaling(tmp_path, "e2", "cache_enabled", [(1, "a"), (0, "c")])
    (row,) = build(tmp_path, rules)["transfer"]
    assert row["classification"].startswith("shifted") and row["within_noise"]


def test_learned_rules_scored_on_real_steps_excluding_saturated(records):
    d, rules = records
    learned = build(d, rules)["learned"]
    assert learned["excluded_saturated"] == 1
    assert learned["samples"] == 12
    c1, c2 = learned["rules"]
    assert c1["testbed"]["precision"] == 1.0 and c1["testbed"]["recall"] == 1.0
    assert c1["verdict"] == "consistent with testbed"
    assert c2["verdict"] == "condition never met in tested region"


def test_compile_rule_rejects_code():
    with pytest.raises(ValueError):
        compile_rule("__import__('os').system('x')")

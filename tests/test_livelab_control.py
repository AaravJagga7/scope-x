"""Unit tests for the Live Lab control plane (Task F4)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from livelab.control.actuators import RecordingActuator
from livelab.control.app import create_app
from livelab.control.params import PARAMS
from livelab.control.state import ControlError, ControlState
from livelab.control.store import EventStore

TOKEN = "t" * 32
AUTH = {"X-Scopex-Admin-Token": TOKEN}


class FakeTimers:
    """Deterministic timer factory: fire() runs expiries manually."""

    def __init__(self) -> None:
        self.pending: list[tuple[float, Callable[[], None], FakeTimers.Handle]] = []

    class Handle:
        def __init__(self) -> None:
            self.cancelled = False

        def cancel(self) -> None:
            self.cancelled = True

    def __call__(self, delay: float, fn: Callable[[], None]) -> FakeTimers.Handle:
        h = FakeTimers.Handle()
        self.pending.append((delay, fn, h))
        return h

    def fire_all(self) -> int:
        n = 0
        for _, fn, h in list(self.pending):
            if not h.cancelled:
                fn()
                n += 1
        self.pending.clear()
        return n


@pytest.fixture
def timers() -> FakeTimers:
    return FakeTimers()


@pytest.fixture
def state(timers: FakeTimers) -> ControlState:
    return ControlState(EventStore(":memory:"), RecordingActuator(unavailable=("backend_cpu_limit",)),
                        timer_factory=timers, baseline_overrides={"replicas": 3})


@pytest.fixture
def client(timers: FakeTimers) -> TestClient:
    app = create_app(token=TOKEN, store=EventStore(":memory:"), actuator=RecordingActuator(),
                     timer_factory=timers)
    return TestClient(app)


# ── bounds & validation ──────────────────────────────────────────────────────
@pytest.mark.parametrize("param,value", [
    ("latency_ms", -1), ("latency_ms", 5001), ("latency_ms", 1.5), ("error_rate_pct", 100.1),
    ("error_type", "418"), ("dependency_outage", "maybe"), ("db_max_pool_size", 0), ("replicas", 9),
    ("latency_ms", float("nan")), ("latency_ms", "abc"),
])
def test_rejects_out_of_bounds(state: ControlState, param: str, value: Any) -> None:
    with pytest.raises(ControlError) as ei:
        state.set(param, value, duration_s=10, actor="test")
    assert ei.value.status == 422
    assert state.config()["params"] == {}
    assert ei.value.event and ei.value.event["outcome"] == "rejected"


def test_every_param_has_consistent_bounds() -> None:
    for p in PARAMS.values():
        if p.type in ("int", "float"):
            assert p.min is not None and p.max is not None, p.name
            assert p.min <= p.default <= p.max, p.name
            if p.safe_max is not None:
                assert p.min <= p.safe_max <= p.max, p.name


def test_safe_mode_ceiling_and_hard_max(state: ControlState) -> None:
    with pytest.raises(ControlError, match="safe-mode ceiling"):
        state.set("latency_ms", 3000, "checkout", 10)
    state.set_safe_mode(False, actor="test", reason="stress test")
    state.set("latency_ms", 3000, "checkout", 10)
    assert state.config()["params"]["latency_ms"]["checkout"] == 3000
    with pytest.raises(ControlError, match="hard maximum"):
        state.set("latency_ms", 5001, "checkout", 10)
    # Re-enabling safe mode reverts values above the ceiling.
    state.set_safe_mode(True, actor="test")
    assert "latency_ms" not in state.config()["params"]


def test_targets_validated(state: ControlState) -> None:
    state.set("latency_ms", 100, "/api/products/search/:name", 10)
    state.set("latency_ms", 100, "checkout", 10)
    with pytest.raises(ControlError, match="unknown target"):
        state.set("latency_ms", 100, "/api/nope", 10)
    with pytest.raises(ControlError, match="must be one of"):
        state.set("dependency_outage", True, "redis", 10)
    with pytest.raises(ControlError, match="must be one of"):
        state.set("db_extra_latency_ms", 10, "payment", 10)


def test_faults_must_auto_revert(state: ControlState) -> None:
    with pytest.raises(ControlError, match="auto-revert"):
        state.set("latency_ms", 300, "checkout", duration_s=0)
    with pytest.raises(ControlError, match="duration_s"):
        state.set("latency_ms", 300, "checkout", duration_s=99999)
    ev = state.set("latency_ms", 300, "checkout")  # default duration
    assert ev["details"]["duration_s"] == 120
    ev = state.set("db_max_pool_size", 5, "db")  # config persists by default
    assert ev["details"]["duration_s"] == 0


# ── auto-revert & reset ──────────────────────────────────────────────────────
def test_auto_revert(state: ControlState, timers: FakeTimers) -> None:
    state.set("latency_ms", 300, "checkout", 30, actor="alice", reason="demo")
    assert state.config()["params"] == {"latency_ms": {"checkout": 300}}
    assert timers.fire_all() == 1
    assert state.config()["params"] == {}
    evs = state.store.list()
    assert [e["kind"] for e in evs] == ["set", "revert"]
    assert evs[1]["actor"] == "auto-revert" and evs[1]["old"] == 300 and evs[1]["new"] == 0


def test_newer_set_supersedes_timer(state: ControlState, timers: FakeTimers) -> None:
    state.set("latency_ms", 300, "checkout", 30)
    state.set("latency_ms", 500, "checkout", 60)
    timers.fire_all()  # first timer was cancelled; second fires
    assert state.config()["params"] == {}
    assert sum(1 for e in state.store.list() if e["kind"] == "revert") == 1


def test_reset_restores_baseline_and_logs(state: ControlState) -> None:
    state.set("latency_ms", 300, "checkout", 30)
    state.set("dependency_outage", True, "payment", 30)
    state.set("cache_enabled", True)
    out = state.reset(actor="bob", reason="done")
    assert state.config()["params"] == {}
    assert len(out["changed"]) == 3
    kinds = [e["kind"] for e in state.store.list()]
    assert kinds.count("reset") == 1 and kinds.count("revert") == 3


def test_event_fields(state: ControlState) -> None:
    ev = state.set("latency_ms", 300, "checkout", 30, actor="alice", reason="F4 acceptance")
    for k in ("timestamp", "param", "old", "new", "actor", "reason"):
        assert k in ev
    assert (ev["param"], ev["old"], ev["new"], ev["actor"], ev["reason"]) == \
        ("latency_ms", 0, 300, "alice", "F4 acceptance")


# ── infra ────────────────────────────────────────────────────────────────────
def test_infra_uses_actuator_and_observed_baseline(state: ControlState) -> None:
    assert state.current("replicas") == 3
    state.set("replicas", 2)
    assert state.actuator.calls == [("replicas", 2)]  # type: ignore[attr-defined]
    state.reset()
    assert state.actuator.calls[-1] == ("replicas", 3)  # type: ignore[attr-defined]


def test_infra_not_available_is_honest(state: ControlState) -> None:
    with pytest.raises(ControlError) as ei:
        state.set("backend_cpu_limit", 1.0)
    assert ei.value.status == 501
    assert ei.value.event["outcome"] == "not_available"
    assert state.current("backend_cpu_limit") == 4.0


# ── HTTP layer: auth ─────────────────────────────────────────────────────────
def test_writes_and_config_require_token(client: TestClient) -> None:
    body = {"param": "latency_ms", "value": 300, "target": "checkout", "duration_s": 30}
    assert client.post("/control/set", json=body).status_code == 401
    assert client.post("/control/set", json=body, headers={"X-Scopex-Admin-Token": "wrong" * 8}).status_code == 401
    assert client.post("/control/reset").status_code == 401
    assert client.post("/control/safe-mode", json={"enabled": False}).status_code == 401
    assert client.get("/control/config").status_code == 401
    assert client.get("/control/config", headers=AUTH).json()["params"] == {}
    # Failed auth is audited without the payload.
    evs = client.get("/control/events").json()["events"]
    assert evs and all(e["kind"] == "auth_failure" and e["new"] is None for e in evs)


def test_http_set_reset_events_roundtrip(client: TestClient) -> None:
    r = client.post("/control/set", headers=AUTH, json={"param": "latency_ms", "value": 300, "target": "checkout",
                                                        "duration_s": 60, "reason": "slow checkout",
                                                        "actor": "aarav"})
    assert r.status_code == 200, r.text
    assert client.get("/control/config", headers=AUTH).json()["params"] == {"latency_ms": {"checkout": 300}}
    view = client.get("/control/params").json()
    lat = next(p for p in view["params"] if p["name"] == "latency_ms")
    assert lat["overrides"][0]["target"] == "checkout" and 0 < lat["overrides"][0]["revert_in_s"] <= 60
    bad = client.post("/control/set", headers=AUTH, json={"param": "latency_ms", "value": 99999})
    assert bad.status_code == 422 and "hard maximum" in bad.json()["error"]
    assert client.post("/control/reset", headers=AUTH, json={"reason": "done"}).status_code == 200
    assert client.get("/control/config", headers=AUTH).json()["params"] == {}
    kinds = [(e["kind"], e["outcome"]) for e in client.get("/control/events").json()["events"]]
    assert kinds == [("set", "applied"), ("set", "rejected"), ("reset", "applied"), ("revert", "applied")]


def test_short_token_refused() -> None:
    with pytest.raises(ValueError):
        create_app(token="short", store=EventStore(":memory:"), actuator=RecordingActuator())


def test_local_cpu_quota_caps_busy_and_spares_idle(monkeypatch: pytest.MonkeyPatch) -> None:
    """Like a CFS quota: a busy process limited to 0.25 core uses ~0.25 core; an idle one is never
    paused; lifting the limit leaves nothing stopped."""
    import subprocess
    import sys
    import time as _t

    import psutil

    from livelab.control import actuators

    busy = subprocess.Popen([sys.executable, "-c", "while True: pass"])
    idle = subprocess.Popen([sys.executable, "-c", "import time\nwhile True: time.sleep(0.01)"])
    try:
        monkeypatch.setattr(actuators, "backend_pids", lambda: [busy.pid, idle.pid])
        pb = psutil.Process(busy.pid)
        cpu = lambda: sum(pb.cpu_times()[:2])  # noqa: E731
        thr = actuators.LocalCpuThrottler()
        thr.set_limit(0.25)
        _t.sleep(0.5)
        c0, t0 = cpu(), _t.monotonic()
        stopped_idle = 0
        for _ in range(30):
            _t.sleep(0.1)
            stopped_idle += psutil.Process(idle.pid).status() == psutil.STATUS_STOPPED
        used = (cpu() - c0) / (_t.monotonic() - t0)
        assert 0.15 <= used <= 0.35, f"busy process used {used:.2f} cores under a 0.25 quota"
        assert stopped_idle == 0, "a process under its quota must never be paused"
        thr.set_limit(4.0)
        _t.sleep(0.3)
        assert pb.status() != psutil.STATUS_STOPPED
        thr.stop()
    finally:
        busy.kill()
        idle.kill()


def test_chaos_endpoint_requires_token_and_validates(client: TestClient) -> None:
    assert client.post("/control/chaos", json={"action": "kill_one"}).status_code == 401
    # With no local pid file in the test env, kill is a safe no-op but still gated + logged.
    r = client.post("/control/chaos", json={"action": "kill_one"}, headers=AUTH)
    assert r.status_code == 200 and "killed" in r.json()
    assert client.post("/control/chaos", json={"action": "nope"}, headers=AUTH).status_code == 422
    kinds = [e["kind"] for e in client.get("/control/events").json()["events"]]
    assert "chaos_kill" in kinds


def test_chaos_kill_terminates_backend_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    import sys
    import time as _t

    from livelab.control import chaos

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setattr(chaos, "backend_pids", lambda: [child.pid])
    out = chaos.kill("kill_all")
    assert out["killed"] == [child.pid]
    for _ in range(20):
        if child.poll() is not None:
            break
        _t.sleep(0.1)
    assert child.poll() is not None  # process was actually killed

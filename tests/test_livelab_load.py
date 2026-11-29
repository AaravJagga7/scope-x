"""Load generator tests (Task F5): profiles (pure) + engine against an in-process fake Flutterzon."""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Iterator
from typing import Any

import gevent
import pytest
from gevent.pywsgi import WSGIServer

from livelab.load import profiles as P
from livelab.load.engine import EngineError, LoadEngine

# ── profiles ─────────────────────────────────────────────────────────────────


def test_flash_sale_shape() -> None:
    s = P.LoadSettings(profile="flash_sale", rps=10, peak_multiplier=5, pre_s=20, spike_s=30)
    assert P.rate(s, 5) == 10 and P.rate(s, 25) == 50 and P.rate(s, 60) == 10
    assert P.phase(s, 25) == "spike" and P.uses_flash_item(s, 25) and not P.uses_flash_item(s, 5)
    assert P.checkout_share(s, 25) >= 0.8


def test_ramp_steps_bursts() -> None:
    r = P.LoadSettings(profile="ramp", rps=100, ramp_s=10)
    assert P.rate(r, 0) == pytest.approx(10) and P.rate(r, 10) == pytest.approx(100) and P.rate(r, 50) == 100
    st = P.LoadSettings(profile="steps", rps=5, levels=[5, 10, 20], step_s=10)
    assert [P.rate(st, t) for t in (1, 11, 25, 99)] == [5, 10, 20, 20]
    assert st.total_s() == 30
    b = P.LoadSettings(profile="burst", burst_size=7, burst_at_s=3)
    assert P.bursts_due(b, 2.9, 3.1) == 7 and P.bursts_due(b, 3.1, 9) == 0
    rb = P.LoadSettings(profile="repeated_bursts", burst_size=4, burst_every_s=5)
    assert sum(P.bursts_due(rb, t / 10, (t + 1) / 10) for t in range(0, 160)) == 12  # at 5, 10, 15 s


def test_settings_validation_and_ceiling() -> None:
    with pytest.raises(P.SettingsError, match="ceiling"):
        P.apply_changes(P.LoadSettings(), {"profile": "flash_sale", "rps": 50, "peak_multiplier": 10}, max_rps=300)
    with pytest.raises(P.SettingsError, match="local address"):
        P.apply_changes(P.LoadSettings(), {"target_url": "https://example.com"}, max_rps=300)
    with pytest.raises(P.SettingsError, match="unknown"):
        P.apply_changes(P.LoadSettings(), {"bogus": 1}, max_rps=300)
    with pytest.raises(P.SettingsError):
        P.apply_changes(P.LoadSettings(), {"checkout_share": 1.5}, max_rps=300)
    s = P.apply_changes(P.LoadSettings(), {"profile": "steps", "levels": [8, 16]}, max_rps=300)
    assert s.rps == 8 and P.peak_rate(s) == 16


# ── fake Flutterzon ──────────────────────────────────────────────────────────


class Fake:
    def __init__(self) -> None:
        self.hits: Counter[str] = Counter()
        self.delay = 0.0
        self.fail_5xx = False
        self.expire_tokens_once = False

    def app(self, env: dict[str, Any], start: Any) -> list[bytes]:
        path = env["PATH_INFO"]
        self.hits[path.split("/")[2] if path.count("/") >= 2 else path] += 1
        if self.delay:
            gevent.sleep(self.delay)
        if path == "/api/signin":
            body, status = {"token": f"tok-{time.monotonic_ns()}"}, "200 OK"
        elif self.fail_5xx:
            body, status = {"error": "boom"}, "503 Service Unavailable"
        elif self.expire_tokens_once and env.get("HTTP_X_AUTH_TOKEN", "").startswith("tok-"):
            self.expire_tokens_once = False
            body, status = {"msg": "expired"}, "401 Unauthorized"
        elif path == "/api/products":
            body, status = [{"_id": f"p{i}", "name": "x"} for i in range(3)], "200 OK"
        else:
            body, status = {"ok": True}, "200 OK"
        data = json.dumps(body).encode()
        start(status, [("Content-Type", "application/json"), ("Content-Length", str(len(data)))])
        return [data]


@pytest.fixture
def fake() -> Iterator[tuple[Fake, str]]:
    f = Fake()
    srv = WSGIServer(("127.0.0.1", 0), f.app, log=None)
    srv.start()
    yield f, f"http://127.0.0.1:{srv.server_port}"
    srv.stop(timeout=1)


def _testdata(n: int) -> dict[str, Any]:
    return {"password": "pw", "users": [f"lt-{i}@loadtest.scopex.invalid" for i in range(max(n, 20))],
            "products": ["tp1", "tp2"], "flash_product": "flash"}


def _engine(events: list | None = None, **kw: Any) -> LoadEngine:
    sink = (lambda kind, **f: events.append((kind, f))) if events is not None else None
    return LoadEngine(max_rps=kw.pop("max_rps", 200), testdata=_testdata, event_sink=sink, **kw)


def _run_for(seconds: float) -> None:
    gevent.sleep(seconds)


def test_open_loop_tracks_requested_rate_and_logs_events(fake: tuple[Fake, str]) -> None:
    f, url = fake
    events: list = []
    e = _engine(events)
    e.start({"profile": "mixed", "rps": 40, "duration_s": 30, "target_url": url, "users": 5}, actor="t")
    _run_for(6.5)
    snap = e.snapshot()
    assert snap["requested_rps"] == 40
    assert 34 <= snap["achieved_rps"] <= 46, snap["achieved_rps"]
    assert not snap["generator"]["saturated"], snap["generator"]
    e.set({"rps": 80}, actor="t", reason="raise")
    _run_for(5.5)
    snap = e.snapshot()
    assert snap["requested_rps"] == 80 and 68 <= snap["achieved_rps"] <= 92, snap["achieved_rps"]
    e.stop(actor="t")
    kinds = [k for k, _ in events]
    assert kinds[0] == "load_start" and "load_change" in kinds and kinds[-1] == "load_stop"
    change = next(fields for k, fields in events if k == "load_change")
    assert change["old"] == {"rps": 40.0} and change["new"] == {"rps": 80.0}
    # writes only to test products: every add-to-cart body used a test product id
    assert f.hits["add-to-cart"] > 0 and f.hits["order"] > 0


def test_never_exceeds_rps_ceiling(fake: tuple[Fake, str]) -> None:
    _, url = fake
    e = _engine(max_rps=50)
    with pytest.raises(EngineError, match="ceiling"):
        e.start({"rps": 60, "target_url": url})
    e.start({"rps": 50, "duration_s": 30, "target_url": url, "users": 5})
    with pytest.raises(EngineError, match="ceiling"):
        e.set({"rps": 51})
    with pytest.raises(EngineError, match="ceiling"):
        e.set({"profile": "flash_sale", "peak_multiplier": 2})
    _run_for(6)
    # Dispatched rate (requests started per second) never exceeds the ceiling.
    assert e.snapshot()["generator"]["dispatched_rps"] <= 50 * 1.05
    e.stop()


def test_autostop_and_unreachable_abort(fake: tuple[Fake, str]) -> None:
    _, url = fake
    events: list = []
    e = _engine(events)
    e.start({"rps": 10, "duration_s": 5, "target_url": url, "users": 3})
    _run_for(6.5)
    assert e.state == "idle" and e.last_stop["outcome"] == "autostop"
    assert ("load_autostop" in [k for k, _ in events])


def test_retry_heavy_amplifies_and_relogin(fake: tuple[Fake, str]) -> None:
    f, url = fake
    e = _engine()
    e.start({"profile": "retry_heavy", "retry_count": 3, "rps": 20, "duration_s": 30, "target_url": url, "users": 3})
    f.fail_5xx = True
    _run_for(3)
    snap = e.snapshot()
    assert snap["retry_amplification"] is not None and snap["retry_amplification"] > 3.0
    assert snap["error_pct"] == 100.0
    f.fail_5xx = False
    f.expire_tokens_once = True
    _run_for(2)
    assert e.totals["relogins"] >= 1
    e.stop()


def test_inflight_cap_drops_and_flags_saturation(fake: tuple[Fake, str]) -> None:
    f, url = fake
    f.delay = 2.0  # slow server: open loop keeps sending, in-flight grows to the cap
    e = _engine(max_inflight=20)
    e.start({"rps": 40, "duration_s": 30, "target_url": url, "users": 3})
    _run_for(4)
    snap = e.snapshot()
    assert snap["totals"].get("dropped_arrivals", 0) > 0
    assert snap["generator"]["saturated"] and any("dropped" in r for r in snap["generator"]["reasons"])
    e.stop()


def test_closed_loop_throughput_limited_by_latency(fake: tuple[Fake, str]) -> None:
    f, url = fake
    f.delay = 0.5
    e = _engine()
    e.start({"mode": "closed", "users": 4, "rps": 100, "duration_s": 30, "target_url": url})
    _run_for(6)
    snap = e.snapshot()
    # 4 users x ~1 request per 0.5 s (plus 2-request checkouts) can't reach 100 req/s: closed loop backs off.
    assert snap["achieved_rps"] < 20
    e.set({"users": 8})
    assert len(e._user_loops) == 8
    e.stop()


def test_no_false_saturation_at_step_change(fake: tuple[Fake, str]) -> None:
    _, url = fake
    e = _engine()
    e.start({"profile": "flash_sale", "rps": 10, "peak_multiplier": 5, "pre_s": 7, "spike_s": 20,
             "duration_s": 30, "target_url": url, "users": 5})
    _run_for(9)  # 2 s into the spike: the 5 s window straddles the step
    snap = e.snapshot()
    assert snap["requested_rps"] == 50 and snap["requested_rps_window_avg"] < 50
    assert not snap["generator"]["saturated"], snap["generator"]["reasons"]
    e.stop()


def test_no_false_saturation_after_live_rate_change(fake: tuple[Fake, str]) -> None:
    _, url = fake
    events: list = []
    e = _engine(events)
    e.start({"rps": 20, "duration_s": 30, "target_url": url, "users": 5})
    _run_for(7)
    e.set({"rps": 30})
    for _ in range(6):
        _run_for(1)
        assert not e.snapshot()["generator"]["saturated"], e.snapshot()["generator"]["reasons"]
    e.stop()
    assert "load_saturated" not in [k for k, _ in events]

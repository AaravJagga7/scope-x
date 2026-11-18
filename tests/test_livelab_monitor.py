"""Live Lab monitor tests (Task F6): maths, status, no-data handling, bottleneck heuristic, SSE."""

from __future__ import annotations

import json
import math
import re
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from livelab.control.params import FEATURE_ROUTES
from livelab.monitor import core
from livelab.monitor.app import create_app

ROOT = Path(__file__).resolve().parents[1]


# ── maths & classification ───────────────────────────────────────────────────
def test_hist_quantile_matches_prometheus_semantics() -> None:
    b = {0.1: 50.0, 0.5: 90.0, 1.0: 100.0, math.inf: 100.0}
    assert core.hist_quantile(0.5, b) == pytest.approx(0.1)          # exactly at a bucket edge
    assert core.hist_quantile(0.7, b) == pytest.approx(0.1 + 0.4 * (70 - 50) / 40)
    assert core.hist_quantile(0.95, b) == pytest.approx(0.5 + 0.5 * 5 / 10)
    assert core.hist_quantile(0.99, {0.1: 1.0, math.inf: 10.0}) == 0.1  # in +Inf -> highest finite bound
    assert core.hist_quantile(0.95, {0.1: 0.0, math.inf: 0.0}) is None  # no observations = no data
    assert core.hist_quantile(0.95, {}) is None


def test_classify_distinguishes_idle_and_no_data() -> None:
    slo = core.SLO(p95_ms=500, error_pct=1)
    assert core.classify(None, None, None, slo) == "no data"
    assert core.classify(None, None, 0.0, slo) == "idle"
    assert core.classify(100, 0, 5, slo) == "ok"
    assert core.classify(450, 0, 5, slo) == "warning"
    assert core.classify(501, 0, 5, slo) == "violated"
    assert core.classify(100, 1.5, 5, slo) == "violated"


def test_feature_map_matches_backend_hook() -> None:
    js = (ROOT / "amazon-clone/flutterzon_bloc/server/scopex/control.js").read_text()
    block = js[js.index("const FEATURES = {"): js.index("};", js.index("const FEATURES = {"))]
    parsed = {m.group(1): tuple(re.findall(r"'([^']+)'", m.group(2)))
              for m in re.finditer(r"(\w+): \[([^\]]*)\]", block)}
    assert parsed == FEATURE_ROUTES


# ── fake Prometheus ──────────────────────────────────────────────────────────
def _vec(rows: list[tuple[dict[str, str], float | str]]) -> dict[str, Any]:
    now = time.time()
    return {"status": "success", "data": {"resultType": "vector",
                                          "result": [{"metric": m, "value": [now, str(v)]} for m, v in rows]}}


def _buckets(label: str, val: str, counts: dict[str, float]) -> list[tuple[dict[str, str], float]]:
    return [({label: val, "le": le}, c) for le, c in counts.items()]


class FakeProm:
    """Answers the monitor's instant queries from a scenario dict keyed by a substring of the query."""

    def __init__(self, scenario: dict[str, list]) -> None:
        self.scenario = scenario
        self.down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused")
        q = request.url.params.get("query", "")
        if request.url.path.endswith("query_range"):
            return httpx.Response(200, json={"status": "success", "data": {"resultType": "matrix", "result": []}})
        for key, rows in sorted(self.scenario.items(), key=lambda kv: -len(kv[0])):  # most specific key first
            if key in q:
                return httpx.Response(200, json=_vec(rows))
        return httpx.Response(200, json=_vec([]))


A, B = "127.0.0.1:8105", "127.0.0.1:8106"
FAST = {"0.05": 90.0, "0.1": 100.0, "0.5": 100.0, "+Inf": 100.0}
SLOW = {"0.05": 0.0, "0.5": 10.0, "1": 100.0, "+Inf": 100.0}


def scenario(**over: Any) -> dict[str, list]:
    base = {
        "up{": [({"instance": A}, 1), ({"instance": B}, 1)],
        "time() - timestamp(up": [({"instance": A}, 2.0), ({"instance": B}, 2.0)],
        "sum by (route, le) (rate(http_request_duration_seconds_bucket": _buckets("route", "/api/order", SLOW)
        + _buckets("route", "/api/products", FAST),
        "sum by (instance, le) (rate(http_request_duration_seconds_bucket": _buckets("instance", A, FAST),
        "sum by (route) (rate(http_requests_total": [({"route": "/api/order"}, 10.0), ({"route": "/api/products"}, 40.0)],
        "sum by (instance) (rate(http_requests_total": [({"instance": A}, 25.0), ({"instance": B}, 25.0)],
        "sum by (route) (rate(http_request_errors_total": [({"route": "/api/order"}, 0.0)],
        "nodejs_eventloop_lag_p99": [({"instance": A}, 0.011), ({"instance": B}, 0.012)],
        "process_cpu_seconds_total": [({"instance": A}, 0.05), ({"instance": B}, 0.04)],
        "db_pool_max_size": [({"instance": A}, 10.0), ({"instance": B}, 10.0)],
        "db_pool_connections_active": [({"instance": A}, 1.0), ({"instance": B}, 0.0)],
        "db_pool_wait_queue_size": [({"instance": A}, 0.0), ({"instance": B}, 0.0)],
        "rate(db_operation_duration_seconds_sum": [({"instance": A}, 0.9)],
        "rate(http_request_duration_seconds_sum": [({"instance": A}, 1.0)],
    }
    base.update(over)
    return base


def _snap(fake: FakeProm, slo: core.SLO | None = None) -> dict[str, Any]:
    import asyncio
    prom = core.Prom("http://prom.test", client=httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)))
    return asyncio.run(core.snapshot(prom, slo or core.SLO()))


def test_snapshot_groups_routes_and_slo() -> None:
    s = _snap(FakeProm(scenario()))
    g = {x["group"]: x for x in s["groups"]}
    assert g["checkout"]["status"] == "violated" and g["checkout"]["p95_ms"] > 500  # /api/order is slow
    assert g["products"]["status"] == "ok"
    assert g["orders"]["status"] == "idle" and g["orders"]["p95_ms"] is None    # no traffic != no data
    assert s["overall"]["status"] == "violated" and s["overall"]["rps"] == 50.0
    assert s["overall"]["cache_hit_ratio"] is None and "not present" in s["overall"]["cache_note"]


def test_stale_and_down_targets_report_no_data() -> None:
    sc = scenario(**{"time() - timestamp(up": [({"instance": A}, 2.0), ({"instance": B}, 40.0)],
                     "up{": [({"instance": A}, 1), ({"instance": B}, 1)]})
    s = _snap(FakeProm(sc))
    inst = {i["instance"]: i for i in s["instances"]}
    assert inst[A]["fresh"] and inst[A]["cpu_cores"] == 0.05
    assert not inst[B]["fresh"] and inst[B]["status"].startswith("stale")
    assert inst[B]["cpu_cores"] is None and inst[B]["eventloop_lag_p99_ms"] is None  # not carried forward
    all_down = _snap(FakeProm(scenario(**{"up{": [({"instance": A}, 0), ({"instance": B}, 0)]})))
    assert all_down["overall"]["status"] == "no data"
    assert all(g["status"] == "no data" for g in all_down["groups"])


def test_prometheus_unreachable_is_no_data_not_zero() -> None:
    fake = FakeProm(scenario())
    fake.down = True
    s = _snap(fake)
    assert s["prometheus"]["ok"] is False and s["overall"]["status"] == "no data"
    assert s["groups"] == [] and s["bottleneck"]["suspect"] is None


def test_nan_values_are_dropped() -> None:
    s = _snap(FakeProm(scenario(**{"process_cpu_seconds_total": [({"instance": A}, "NaN")]})))
    assert next(i for i in s["instances"] if i["instance"] == A)["cpu_cores"] is None


# ── bottleneck heuristic ─────────────────────────────────────────────────────
def _inst(**kw: Any) -> dict[str, Any]:
    d = {"instance": A, "fresh": True, "rps": 10.0, "cpu_cores": 0.05, "eventloop_lag_p99_ms": 11.0,
         "db_time_share": 0.2, "db_pool": {"active": 1.0, "max": 10.0, "waiting": 0.0, "open": 2.0}}
    d.update(kw)
    return d


def _g(status: str) -> list[dict[str, Any]]:
    return [{"group": "checkout", "status": status}]


def test_bottleneck_pool_queueing_wins() -> None:
    b = core.bottleneck([_inst(db_pool={"active": 2.0, "max": 2.0, "waiting": 6.0, "open": 2.0})], {}, _g("violated"),
                        [], 0, 10)
    assert b["suspect"] == "db" and "waiting" in b["explanation"] and "heuristic" in b["label"]


def test_bottleneck_event_loop_and_cpu() -> None:
    b = core.bottleneck([_inst(eventloop_lag_p99_ms=180.0, cpu_cores=0.95)], {}, _g("violated"), [], 0, 10)
    assert b["suspect"] == "event_loop" and b["scores"]["backend_cpu"] > 1


def test_no_false_db_suspect_when_latency_is_fine() -> None:
    b = core.bottleneck([_inst()], {"db_time_share": 0.9}, _g("ok"), [], 0, 10)
    assert b["suspect"] is None  # DB-bound requests at low load are not a DB bottleneck
    b = core.bottleneck([_inst()], {"db_time_share": 0.9}, _g("violated"), [], 0, 10)
    assert b["suspect"] == "db"


def test_db_share_is_service_wide_not_per_instance() -> None:
    # One instance serves fast DB-bound reads (90% DB) while slow injected-delay checkouts drag the
    # service-wide share down to 10%: the DB must not be blamed for the checkout violation.
    b = core.bottleneck([_inst(db_time_share=0.9)], {"db_time_share": 0.1}, _g("violated"),
                        [{"param": "latency_ms", "target": "checkout", "value": 300}], 0, 10)
    assert b["suspect"] is None


def test_violation_without_resource_pressure_is_not_blamed_on_anything() -> None:
    b = core.bottleneck([_inst(db_time_share=0.1)], {"db_time_share": 0.1}, _g("violated"),
                        [{"param": "latency_ms", "target": "checkout", "value": 300}], 0, 10)
    assert b["suspect"] is None and "not proven" in b["explanation"]
    assert b["active_faults"][0]["param"] == "latency_ms"


# ── HTTP / SSE ───────────────────────────────────────────────────────────────
def test_stream_and_history_endpoints() -> None:
    fake = FakeProm(scenario())
    prom = core.Prom("http://prom.test", client=httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)))
    app = create_app(prom=prom, sync_targets=False)
    with TestClient(app) as c:
        with c.stream("GET", "/stream") as r:
            assert r.headers["content-type"].startswith("text/event-stream")
            for line in r.iter_lines():
                if line.startswith("data: "):
                    snap = json.loads(line[6:])
                    break
        assert snap["overall"]["status"] == "violated" and "load_generator" in snap
        h = c.get("/api/history", params={"window": "5m"}).json()
        assert h["ok"] and len(h["t"]) > 100 and all(v is None for v in h["series"]["p95_ms"])  # no data -> nulls
        assert c.get("/api/history", params={"window": "1d"}).status_code == 422
        assert c.post("/api/slo", json={"p95_ms": 300}).status_code == 401


def test_moderate_signal_is_elevated_not_blamed() -> None:
    # 34 ms event-loop p99 under load with an injected 700 ms delay: below the 50 ms reference.
    b = core.bottleneck([_inst(eventloop_lag_p99_ms=34.0)], {}, _g("violated"),
                        [{"param": "latency_ms", "target": "products", "value": 700}], 0, 10)
    assert b["suspect"] is None and b["elevated"] == ["event_loop"]
    assert "not proven" in b["explanation"]


def test_cpu_limit_lowers_the_cpu_ceiling() -> None:
    # 0.19 cores is nothing for an unlimited Node process, but saturation under a 0.2-core limit.
    free = core.bottleneck([_inst(cpu_cores=0.19)], {}, _g("violated"), [], 0, 10)
    capped = core.bottleneck([_inst(cpu_cores=0.19)], {}, _g("violated"),
                             [{"param": "backend_cpu_limit", "target": "all", "value": 0.2}], 0, 10)
    assert free["suspect"] is None and capped["suspect"] == "backend_cpu"


def test_cpu_limit_named_over_its_event_loop_symptom() -> None:
    b = core.bottleneck([_inst(cpu_cores=0.23, eventloop_lag_p99_ms=180.0)], {}, _g("violated"),
                        [{"param": "backend_cpu_limit", "target": "all", "value": 0.2}], 0, 10)
    assert b["suspect"] == "backend_cpu" and "quota" in b["explanation"]
    # Without a CPU limit the same lag is an event-loop problem (e.g. a CPU-heavy handler).
    b = core.bottleneck([_inst(cpu_cores=0.5, eventloop_lag_p99_ms=180.0)], {}, _g("violated"), [], 0, 10)
    assert b["suspect"] == "event_loop"

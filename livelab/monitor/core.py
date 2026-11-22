"""Live Lab monitor core (Task F6): Prometheus -> snapshot / history / health / bottleneck.

Rules:
- Every number comes from Prometheus. A value that Prometheus doesn't have — target down,
  last scrape too old, series missing, Prometheus unreachable — is reported as null with a
  reason, never estimated or carried forward.
- "idle" (data present, zero traffic) is distinct from "no data".
- The bottleneck indicator is a heuristic over utilisation/queueing signals and is
  labelled as such. It never names a cause that was not measured.
"""

from __future__ import annotations

import asyncio
import math
import os
import time
from dataclasses import asdict, dataclass
from typing import Any

import httpx

from livelab.control.params import FEATURE_ROUTES, feature_of

PROM_URL = os.getenv("SCOPEX_PROM_URL", "http://127.0.0.1:9091").rstrip("/")
JOB = os.getenv("SCOPEX_PROM_JOB_RE", "flutterzon-backend.*")
SEL = f'job=~"{JOB}"'

#: Monitored websites -> Prometheus job regex + display label. "flutterzon" is the Amazon clone.
SERVICES: dict[str, dict[str, str]] = {
    "flutterzon": {"job": "flutterzon-backend.*", "label": "Flutterzon (Amazon clone)"},
    "myntra": {"job": "myntra-backend.*", "label": "Myntra clone"},
}
DEFAULT_SERVICE = "flutterzon"


def service_sel(service: str) -> str:
    job = SERVICES.get(service, SERVICES[DEFAULT_SERVICE])["job"]
    return f'job=~"{job}"'
SCRAPE_INTERVAL_S = 5.0
STALE_AFTER_S = 3 * SCRAPE_INTERVAL_S
GROUPS = (*FEATURE_ROUTES.keys(), "admin", "other")
HEURISTIC_LABEL = ("heuristic: the resource with the highest utilisation or queueing signal right now; "
                   "a correlation to investigate, not a proven cause")


class PromUnavailable(RuntimeError):
    pass


@dataclass
class SLO:
    p95_ms: float = float(os.getenv("SCOPEX_SLO_P95_MS", "500"))
    error_pct: float = float(os.getenv("SCOPEX_SLO_ERROR_PCT", "1"))
    warn_fraction: float = 0.8  # warning when p95 > warn_fraction * p95_ms (or errors > warn_fraction * error_pct)

    def validate(self) -> None:
        if not 1 <= self.p95_ms <= 60000:
            raise ValueError("p95_ms must be 1-60000")
        if not 0 <= self.error_pct <= 100:
            raise ValueError("error_pct must be 0-100")
        if not 0.1 <= self.warn_fraction <= 1.0:
            raise ValueError("warn_fraction must be 0.1-1.0")


# ── Prometheus access ────────────────────────────────────────────────────────
class Prom:
    def __init__(self, url: str = PROM_URL, client: httpx.AsyncClient | None = None) -> None:
        self.url = url
        self.client = client or httpx.AsyncClient(timeout=4.0)

    async def query(self, expr: str, at: float | None = None) -> list[tuple[dict[str, str], float]]:
        params = {"query": expr}
        if at is not None:
            params["time"] = f"{at:.3f}"
        data = await self._get("/api/v1/query", params)
        out = []
        for r in data.get("result", []):
            v = _num(r["value"][1])
            if v is not None:
                out.append((r["metric"], v))
        return out

    async def query_range(self, expr: str, start: float, end: float, step: float) -> list[tuple[dict[str, str], dict[float, float]]]:
        data = await self._get("/api/v1/query_range", {"query": expr, "start": f"{start:.3f}", "end": f"{end:.3f}",
                                                      "step": f"{step:g}"})
        out = []
        for r in data.get("result", []):
            pts = {round(float(t), 3): v for t, raw in r["values"] if (v := _num(raw)) is not None}
            out.append((r["metric"], pts))
        return out

    async def _get(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        try:
            r = await self.client.get(self.url + path, params=params)
        except httpx.HTTPError as e:
            raise PromUnavailable(f"Prometheus unreachable at {self.url} ({type(e).__name__})") from e
        try:
            body = r.json()
        except ValueError as e:
            raise PromUnavailable(f"Prometheus returned non-JSON ({r.status_code})") from e
        if body.get("status") != "success":
            raise PromUnavailable(f"Prometheus query failed: {body.get('error', r.status_code)}")
        return body["data"]


def _num(raw: Any) -> float | None:
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None  # NaN (0/0) and Inf are "no data", not numbers


# ── maths ────────────────────────────────────────────────────────────────────
def hist_quantile(q: float, buckets: dict[float, float]) -> float | None:
    """Prometheus histogram_quantile on cumulative buckets {le: count}; None when empty."""
    if not buckets:
        return None
    items = sorted(buckets.items())
    if items[-1][0] != math.inf:
        return None
    total = items[-1][1]
    if total <= 0:
        return None
    rank = q * total
    prev_le, prev_c = 0.0, 0.0
    for le, c in items:
        if c >= rank:
            if le == math.inf:
                return items[-2][0] if len(items) > 1 else None  # Prometheus returns the highest finite bound
            if c == prev_c:
                return le
            return prev_le + (le - prev_le) * (rank - prev_c) / (c - prev_c)
        prev_le, prev_c = le, c
    return items[-2][0] if len(items) > 1 else None


def _le(v: str) -> float:
    return math.inf if v == "+Inf" else float(v)


def _group_buckets(rows: list[tuple[dict[str, str], float]], key: str) -> dict[str, dict[float, float]]:
    out: dict[str, dict[float, float]] = {}
    for m, v in rows:
        b = out.setdefault(m.get(key, ""), {})
        le = _le(m["le"])
        b[le] = b.get(le, 0.0) + v
    return out


def _by(rows: list[tuple[dict[str, str], float]], key: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for m, v in rows:
        out[m.get(key, "")] = out.get(m.get(key, ""), 0.0) + v
    return out


def _ms(v: float | None) -> float | None:
    return None if v is None else round(v * 1000, 2)


def classify(p95_ms: float | None, err_pct: float | None, rps: float | None, slo: SLO) -> str:
    if rps is None:
        return "no data"
    if rps == 0:
        return "idle"
    if (p95_ms is not None and p95_ms > slo.p95_ms) or (err_pct is not None and err_pct > slo.error_pct):
        return "violated"
    if (p95_ms is not None and p95_ms > slo.warn_fraction * slo.p95_ms) or \
            (err_pct is not None and err_pct > slo.warn_fraction * slo.error_pct):
        return "warning"
    return "ok"


STATUS_RANK = {"no data": -1, "idle": 0, "ok": 1, "warning": 2, "violated": 3}


# ── snapshot ─────────────────────────────────────────────────────────────────
async def snapshot(prom: Prom, slo: SLO, window: str = "15s", service: str = DEFAULT_SERVICE) -> dict[str, Any]:
    now = time.time()
    W = window
    SEL = service_sel(service)
    q = {
        "route_buckets": f"sum by (route, le) (rate(http_request_duration_seconds_bucket{{{SEL}}}[{W}]))",
        "inst_buckets": f"sum by (instance, le) (rate(http_request_duration_seconds_bucket{{{SEL}}}[{W}]))",
        "route_rps": f"sum by (route) (rate(http_requests_total{{{SEL}}}[{W}]))",
        "inst_rps": f"sum by (instance) (rate(http_requests_total{{{SEL}}}[{W}]))",
        "route_err": f"sum by (route) (rate(http_request_errors_total{{{SEL}}}[{W}]))",
        "inst_err": f"sum by (instance) (rate(http_request_errors_total{{{SEL}}}[{W}]))",
        "route_inflight": f"sum by (route) (http_requests_in_flight{{{SEL}}})",
        "inst_inflight": f"sum by (instance) (http_requests_in_flight{{{SEL}}})",
        "loop_p99": f"max by (instance) (nodejs_eventloop_lag_p99_seconds{{{SEL}}})",
        "loop_mean": f"max by (instance) (nodejs_eventloop_lag_mean_seconds{{{SEL}}})",
        "db_inst_buckets": f"sum by (instance, le) (rate(db_operation_duration_seconds_bucket{{{SEL}}}[{W}]))",
        "db_op_buckets": f"sum by (model, op, le) (rate(db_operation_duration_seconds_bucket{{{SEL}}}[{W}]))",
        "db_ops": f"sum by (instance) (rate(db_operation_duration_seconds_count{{{SEL}}}[{W}]))",
        "db_errs": f"sum by (instance) (rate(db_operation_errors_total{{{SEL}}}[{W}]))",
        "db_time": f"sum by (instance) (rate(db_operation_duration_seconds_sum{{{SEL}}}[{W}]))",
        "http_time": f"sum by (instance) (rate(http_request_duration_seconds_sum{{{SEL}}}[{W}]))",
        "pool_active": f"max by (instance) (db_pool_connections_active{{{SEL}}})",
        "pool_max": f"max by (instance) (db_pool_max_size{{{SEL}}})",
        "pool_wait": f"max by (instance) (db_pool_wait_queue_size{{{SEL}}})",
        "pool_open": f"max by (instance) (db_pool_connections{{{SEL}}})",
        "cache": f"sum by (result) (rate(scopex_cache_requests_total{{{SEL}}}[{W}]))",
        "cpu": f"sum by (instance) (rate(process_cpu_seconds_total{{{SEL}}}[{W}]))",
        "rss": f"max by (instance) (process_resident_memory_bytes{{{SEL}}})",
        "up": f"up{{{SEL}}}",
        "age": f"time() - timestamp(up{{{SEL}}})",
        "knobs": f"max by (param, target) (scopex_knob_value{{{SEL}}})",
        "control": f"max by (instance) (scopex_control_connected{{{SEL}}})",
    }
    try:
        keys = list(q)
        results = await asyncio.gather(*(prom.query(q[k], at=now) for k in keys))
    except PromUnavailable as e:
        return {"ts": now, "prometheus": {"ok": False, "error": str(e), "url": prom.url}, "slo": asdict(slo),
                "overall": {"status": "no data", "reason": str(e)}, "groups": [], "routes": [], "instances": [],
                "bottleneck": {"label": HEURISTIC_LABEL, "suspect": None, "explanation": "no data from Prometheus"}}
    r = dict(zip(keys, results, strict=True))

    # Instances: which are fresh? (scrape gaps / down targets -> no data)
    up = _by(r["up"], "instance")
    age = _by(r["age"], "instance")
    fresh = {i for i, v in up.items() if v == 1 and age.get(i, math.inf) <= STALE_AFTER_S}

    def inst_val(key: str, inst: str) -> float | None:
        v = _by(r[key], "instance").get(inst)
        return v if inst in fresh else None

    inst_b = _group_buckets(r["inst_buckets"], "instance")
    db_b = _group_buckets(r["db_inst_buckets"], "instance")
    instances = []
    for inst in sorted(up):
        ok = inst in fresh
        rps = inst_val("inst_rps", inst)
        errs = inst_val("inst_err", inst)
        http_t, db_t = inst_val("http_time", inst), inst_val("db_time", inst)
        pmax = inst_val("pool_max", inst)
        instances.append({
            "instance": inst, "up": up[inst] == 1, "fresh": ok,
            "last_scrape_age_s": round(age[inst], 1) if inst in age else None,
            "status": "ok" if ok else ("down" if up[inst] != 1 else "stale (scrape gap)"),
            "rps": _r(rps), "error_pct": _pct(errs, rps),
            "p50_ms": _ms(hist_quantile(0.5, inst_b.get(inst, {}))) if ok else None,
            "p95_ms": _ms(hist_quantile(0.95, inst_b.get(inst, {}))) if ok else None,
            "p99_ms": _ms(hist_quantile(0.99, inst_b.get(inst, {}))) if ok else None,
            "in_flight": inst_val("inst_inflight", inst),
            "eventloop_lag_p99_ms": _ms(inst_val("loop_p99", inst)),
            "eventloop_lag_mean_ms": _ms(inst_val("loop_mean", inst)),
            "db_p95_ms": _ms(hist_quantile(0.95, db_b.get(inst, {}))) if ok else None,
            "db_ops_per_s": _r(inst_val("db_ops", inst)),
            "db_errors_per_s": _r(inst_val("db_errs", inst)),
            "db_time_share": round(min(1.0, db_t / http_t), 3) if ok and http_t and db_t is not None else None,
            "db_pool": {"active": inst_val("pool_active", inst), "open": inst_val("pool_open", inst),
                        "max": pmax, "waiting": inst_val("pool_wait", inst)},
            "cpu_cores": _r(inst_val("cpu", inst), 3),
            "rss_mb": round(v / 1048576, 1) if (v := inst_val("rss", inst)) is not None else None,
            "control_connected": (_by(r["control"], "instance").get(inst) == 1) if ok else None,
        })

    # Routes and groups (summed over fresh and stale instances alike: Prometheus rates already
    # exclude what wasn't scraped; a down instance simply contributes nothing).
    rb = _group_buckets(r["route_buckets"], "route")
    rrps, rerr, rinf = _by(r["route_rps"], "route"), _by(r["route_err"], "route"), _by(r["route_inflight"], "route")
    have_data = bool(fresh)
    routes = []
    for route in sorted(set(rrps) | set(rb)):
        rps = rrps.get(route)
        p95 = _ms(hist_quantile(0.95, rb.get(route, {})))
        err = _pct(rerr.get(route, 0.0), rps)
        routes.append({"route": route, "group": feature_of(route), "rps": _r(rps), "error_pct": err,
                       "p50_ms": _ms(hist_quantile(0.5, rb.get(route, {}))), "p95_ms": p95,
                       "p99_ms": _ms(hist_quantile(0.99, rb.get(route, {}))), "in_flight": rinf.get(route),
                       "status": classify(p95, err, rps, slo) if have_data else "no data"})
    groups = []
    for g in GROUPS:
        members = [x for x in routes if x["group"] == g]
        buckets: dict[float, float] = {}
        for x in members:
            for le, c in rb.get(x["route"], {}).items():
                buckets[le] = buckets.get(le, 0.0) + c
        rps = sum(rrps.get(x["route"], 0.0) for x in members) if members else (0.0 if have_data else None)
        errs = sum(rerr.get(x["route"], 0.0) for x in members)
        p95 = _ms(hist_quantile(0.95, buckets))
        err = _pct(errs, rps)
        groups.append({"group": g, "rps": _r(rps), "error_pct": err, "p50_ms": _ms(hist_quantile(0.5, buckets)),
                       "p95_ms": p95, "p99_ms": _ms(hist_quantile(0.99, buckets)),
                       "status": classify(p95, err, rps, slo) if have_data else "no data",
                       "routes": [x["route"] for x in members]})

    all_b: dict[float, float] = {}
    for b in rb.values():
        for le, c in b.items():
            all_b[le] = all_b.get(le, 0.0) + c
    tot_rps = sum(rrps.values()) if have_data else None
    tot_err = _pct(sum(rerr.values()), tot_rps)
    worst = max((g["status"] for g in groups), key=lambda s: STATUS_RANK[s], default="no data")
    cache = _by(r["cache"], "result")
    cache_total = sum(cache.values())
    knobs = [{"param": m.get("param"), "target": m.get("target"), "value": v} for m, v in r["knobs"]]
    overall = {
        "status": worst if have_data else "no data",
        "reason": None if have_data else "no Flutterzon target has a fresh scrape",
        "rps": _r(tot_rps), "error_pct": tot_err,
        "p50_ms": _ms(hist_quantile(0.5, all_b)), "p95_ms": _ms(hist_quantile(0.95, all_b)),
        "p99_ms": _ms(hist_quantile(0.99, all_b)),
        "in_flight": sum(_by(r["inst_inflight"], "instance").values()) if have_data else None,
        "cache_hit_ratio": round(cache.get("hit", 0.0) / cache_total, 3) if cache_total > 0 else None,
        "cache_note": None if cache_total > 0 else "cache off or no cacheable traffic (not present)",
        "instances_up": len(fresh), "instances_total": len(up),
        # Service-wide share of request time spent in DB operations (approx.; see README).
        "db_time_share": (round(min(1.0, sum(_by(r["db_time"], "instance").get(i, 0.0) for i in fresh)
                                    / sum(_by(r["http_time"], "instance").get(i, 0.0) for i in fresh)), 3)
                          if fresh and sum(_by(r["http_time"], "instance").get(i, 0.0) for i in fresh) > 0 else None),
    }
    db_ops = _group_buckets([(dict(m, key=f"{m.get('model')}.{m.get('op')}"), v) for m, v in r["db_op_buckets"]], "key")
    top_db = sorted(({"op": k, "p95_ms": _ms(hist_quantile(0.95, b)), "ops_per_s": _r(b.get(math.inf))}
                     for k, b in db_ops.items() if b.get(math.inf, 0) > 0), key=lambda x: -(x["ops_per_s"] or 0))[:8]
    return {
        "ts": now, "window": W, "service": service, "prometheus": {"ok": True, "url": prom.url}, "slo": asdict(slo),
        "overall": overall, "groups": groups, "routes": routes, "instances": instances, "db_ops": top_db,
        "active_knobs": knobs,
        "bottleneck": bottleneck(instances, overall, groups, knobs, cache_total, tot_rps),
    }


def _r(v: float | None, nd: int = 2) -> float | None:
    return None if v is None else round(v, nd)


def _pct(num: float | None, den: float | None) -> float | None:
    if den is None or num is None:
        return None
    return round(100.0 * num / den, 2) if den > 0 else None


# ── bottleneck heuristic ─────────────────────────────────────────────────────
def bottleneck(instances: list[dict[str, Any]], overall: dict[str, Any], groups: list[dict[str, Any]],  # noqa: C901
               knobs: list[dict[str, Any]], cache_lookups: float, total_rps: float | None) -> dict[str, Any]:
    """Score each resource 0..∞ (1.0 = at its saturation reference). The highest score >= 1.0 is the
    suspect; scores in [0.6, 1.0) are listed as elevated (worth watching) but not named."""
    fresh = [i for i in instances if i["fresh"]]
    latency_elevated = any(g["status"] in ("warning", "violated") for g in groups)
    base = {"label": HEURISTIC_LABEL}
    if not fresh:
        return {**base, "suspect": None, "scores": {}, "explanation": "no data: no instance has a fresh scrape"}
    scores: dict[str, float] = {}
    evidence: dict[str, Any] = {}

    def worst(key: str, f: Any) -> tuple[float, dict[str, Any] | None]:
        vals = [(f(i), i) for i in fresh if f(i) is not None]
        return max(vals, key=lambda x: x[0]) if vals else (0.0, None)

    # Backend CPU: Node runs JS on one thread, so ~1 core is the ceiling; a CPU limit lowers it.
    cap = next((float(k["value"]) for k in knobs if k["param"] == "backend_cpu_limit"), None)
    ceiling = min(1.0, cap) if cap else 1.0
    s, i = worst("cpu", lambda x: x["cpu_cores"])
    if i is not None:
        scores["backend_cpu"] = round(s / (0.85 * ceiling), 2)
        evidence["backend_cpu"] = (f"{i['instance']} using {s:.2f} cores of its {ceiling:g}-core "
                                   f"{'CPU limit' if cap and cap < 1 else 'single-threaded ceiling'} (reference 85%)")
    # Event loop: p99 lag of 50 ms means handlers are queueing behind blocked JS.
    s, i = worst("loop", lambda x: x["eventloop_lag_p99_ms"])
    if i is not None:
        scores["event_loop"] = round(s / 50.0, 2)
        evidence["event_loop"] = f"{i['instance']} event-loop lag p99 {s:.1f} ms (reference 50 ms)"
    # DB: pool queueing beats everything; then pool utilisation; then share of request time in DB.
    db_best, db_ev = 0.0, None
    for x in fresh:
        p = x["db_pool"]
        if p["waiting"] and p["max"]:
            v = 1.0 + p["waiting"] / p["max"]
            if v > db_best:
                db_best, db_ev = v, f"{x['instance']} has {p['waiting']:g} operations waiting for a pool connection (max {p['max']:g})"
        if p["active"] is not None and p["max"]:
            v = (p["active"] / p["max"]) / 0.8
            if v > db_best:
                db_best, db_ev = v, f"{x['instance']} pool {p['active']:g}/{p['max']:g} connections in use"

    # Share of request time in DB says where time goes, not that DB is saturated: use it only to
    # attribute latency that is actually elevated, and service-wide (a per-instance maximum can pick
    # an instance that only serves fast DB-bound reads while the slow route lives elsewhere).
    share = overall.get("db_time_share")
    if latency_elevated and share is not None:
        v = share / 0.6
        if v > db_best:
            db_best, db_ev = v, f"~{100 * share:.0f}% of all request time is spent in DB operations (approx.)"
    scores["db"] = round(db_best, 2)
    if db_ev:
        evidence["db"] = db_ev
    # Cache: only when the SCOPE-X cache is on and serves traffic: many misses on a large share
    # of traffic means the cache isn't relieving the DB. Weakest signal of the four.
    hr = overall.get("cache_hit_ratio")
    if hr is not None and total_rps:
        share = min(1.0, cache_lookups / total_rps)
        scores["cache"] = round((1 - hr) * share / 0.5, 2)
        evidence["cache"] = f"cache hit ratio {100 * hr:.0f}% on {100 * share:.0f}% of requests"
    suspect = max(scores, key=lambda k: scores[k]) if scores else None
    # Under a CPU limit the quota pauses show up as event-loop lag: that lag is the symptom, the
    # CPU limit is the constraint. Name CPU when it is at its (limited) ceiling.
    if cap and cap < 1 and scores.get("backend_cpu", 0) >= 1.0 and suspect == "event_loop":
        suspect = "backend_cpu"
        evidence["backend_cpu"] += "; the event-loop lag is the quota pausing the process"
    elevated = sorted((k for k, v in scores.items() if 0.6 <= v < 1.0), key=lambda k: -scores[k])
    violated = [g["group"] for g in groups if g["status"] == "violated"]
    faults = [k for k in knobs if k["param"] in ("latency_ms", "latency_jitter_ms", "db_extra_latency_ms",
                                                   "payment_latency_ms", "cpu_burn_ms", "error_rate_pct",
                                                   "dependency_outage", "db_heavy_query_factor", "backend_cpu_limit",
                                                   "backend_memory_limit_mb", "db_max_pool_size")]
    if suspect is None or scores[suspect] < 1.0:
        expl = "no resource is at its saturation reference"
        if elevated:
            expl += f" (elevated, worth watching: {', '.join(evidence[k] for k in elevated)})"
        if violated:
            expl += (f"; yet {', '.join(violated)} violate the SLO. Consistent with added delay that does not "
                     "consume resources (an injected fault, a slow external dependency, or the proxy), not proven.")
        return {**base, "suspect": None, "elevated": elevated, "scores": scores, "evidence": evidence,
                "explanation": expl, "violated_groups": violated, "active_faults": faults}
    return {**base, "suspect": suspect, "score": scores[suspect], "elevated": [k for k in elevated if k != suspect],
            "scores": scores, "evidence": evidence,
            "explanation": evidence.get(suspect, ""), "violated_groups": violated, "active_faults": faults}


# ── history ──────────────────────────────────────────────────────────────────
def parse_window(w: str) -> float:
    units = {"s": 1, "m": 60, "h": 3600}
    try:
        v = float(w[:-1]) * units[w[-1]]
    except (KeyError, ValueError, IndexError) as e:
        raise ValueError("window must look like 90s, 5m or 1h") from e
    if not 30 <= v <= 6 * 3600:
        raise ValueError("window must be between 30s and 6h")
    return v


async def history(prom: Prom, window: str = "5m", rate_window: str = "30s", service: str = DEFAULT_SERVICE) -> dict[str, Any]:
    span = parse_window(window)
    SEL = service_sel(service)
    end = time.time()
    step = max(2.0, round(span / 240))
    start = end - span
    W = rate_window
    grid = [round(start + i * step, 3) for i in range(int(span // step) + 1)]
    qs = {
        "p50_ms": (f"histogram_quantile(0.5, sum by (le) (rate(http_request_duration_seconds_bucket{{{SEL}}}[{W}]))) * 1000", None),
        "p95_ms": (f"histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket{{{SEL}}}[{W}]))) * 1000", None),
        "p99_ms": (f"histogram_quantile(0.99, sum by (le) (rate(http_request_duration_seconds_bucket{{{SEL}}}[{W}]))) * 1000", None),
        "rps": (f"sum(rate(http_requests_total{{{SEL}}}[{W}]))", None),
        "error_pct": (f"100 * sum(rate(http_request_errors_total{{{SEL}}}[{W}])) / sum(rate(http_requests_total{{{SEL}}}[{W}]))", None),
        "in_flight": (f"sum(http_requests_in_flight{{{SEL}}})", None),
        "db_p95_ms": (f"histogram_quantile(0.95, sum by (le) (rate(db_operation_duration_seconds_bucket{{{SEL}}}[{W}]))) * 1000", None),
        "db_pool_active": (f"sum(db_pool_connections_active{{{SEL}}})", None),
        "db_pool_waiting": (f"sum(db_pool_wait_queue_size{{{SEL}}})", None),
        "cache_hit_ratio": (f'sum(rate(scopex_cache_requests_total{{{SEL},result="hit"}}[{W}])) / sum(rate(scopex_cache_requests_total{{{SEL}}}[{W}]))', None),
        "eventloop_lag_p99_ms": (f"max by (instance) (nodejs_eventloop_lag_p99_seconds{{{SEL}}}) * 1000", "instance"),
        "cpu_cores": (f"sum by (instance) (rate(process_cpu_seconds_total{{{SEL}}}[{W}]))", "instance"),
        "rss_mb": (f"max by (instance) (process_resident_memory_bytes{{{SEL}}}) / 1048576", "instance"),
        "up": (f"up{{{SEL}}}", "instance"),
        "group_rps": (f"sum by (route) (rate(http_requests_total{{{SEL}}}[{W}]))", "route"),
        "group_buckets": (f"sum by (route, le) (rate(http_request_duration_seconds_bucket{{{SEL}}}[{W}]))", "route_le"),
    }
    try:
        keys = list(qs)
        res = await asyncio.gather(*(prom.query_range(qs[k][0], start, end, step) for k in keys))
    except PromUnavailable as e:
        return {"ok": False, "error": str(e), "window_s": span, "step_s": step, "t": grid, "series": {}}

    def align(pts: dict[float, float]) -> list[float | None]:
        return [_r(pts.get(t), 3) for t in grid]

    series: dict[str, Any] = {}
    per_instance: dict[str, dict[str, list[float | None]]] = {}
    for k, rows in zip(keys, res, strict=True):
        mode = qs[k][1]
        if mode is None:
            series[k] = align(rows[0][1]) if rows else [None] * len(grid)
        elif mode == "instance":
            for m, pts in rows:
                per_instance.setdefault(m.get("instance", "?"), {})[k] = align(pts)
    # Per group throughput and p95 (aggregate route series per time step).
    g_rps: dict[str, list[float | None]] = {g: [None] * len(grid) for g in GROUPS}
    for m, pts in res[keys.index("group_rps")]:
        g = feature_of(m.get("route", ""))
        for i, t in enumerate(grid):
            if t in pts:
                g_rps[g][i] = (g_rps[g][i] or 0.0) + pts[t]
    g_b: dict[str, list[dict[float, float]]] = {g: [{} for _ in grid] for g in GROUPS}
    for m, pts in res[keys.index("group_buckets")]:
        g, le = feature_of(m.get("route", "")), _le(m["le"])
        for i, t in enumerate(grid):
            if t in pts:
                g_b[g][i][le] = g_b[g][i].get(le, 0.0) + pts[t]
    groups = {g: {"rps": [_r(v) for v in g_rps[g]],
                  "p95_ms": [_ms(hist_quantile(0.95, b)) if b else None for b in g_b[g]]}
              for g in GROUPS if any(v is not None for v in g_rps[g])}
    # Scrape gaps: steps where an instance was missing or down.
    gaps = {inst: sum(1 for v in s.get("up", []) if v != 1) for inst, s in per_instance.items()}
    return {"ok": True, "window_s": span, "step_s": step, "rate_window": W, "t": grid, "series": series,
            "instances": per_instance, "groups": groups, "scrape_gaps_steps": gaps,
            "note": "null = no data at that step (scrape gap, target down, or no traffic for ratios)"}

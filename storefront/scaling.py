"""Real-testbed what-if: vary one infrastructure knob and re-measure the SLO bound.

For each value of the chosen factor the testbed is reset to a clean baseline with that
config (``Testbed.apply``), then a real boundary sweep is run through the same load
generator as the Live tests page. Nothing here is modelled: every number comes from HTTP
requests against the six local services.

Scope, stated plainly: the testbed is local processes on one machine. "Workers" are
uvicorn worker processes, not Kubernetes pods, and CPU/memory limits cannot be enforced,
so those knobs are not offered. The load generator shares the machine with the services.

Rules followed (SCOPE-X research rules):
* every value starts from a reset baseline; the original config is restored at the end,
  whether the experiment finishes, is cancelled or fails;
* a bound that is not observed is reported as "not observed up to <max tested> rps",
  never as "no constraint"; the tested region and closest tested points are kept;
* config, params, timestamps and git commit are saved to ``data/experiments``.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path
from typing import Any

from scopex.storage.repository import get_current_git_commit
from storefront.lab import SLO, TESTBED_LABEL, LoadRunner, LoadTest
from storefront.testbed import Testbed, TestbedConfig

RESULTS_DIR = Path(__file__).resolve().parent.parent / "data" / "experiments"

#: Knobs the local testbed can really change, with the allowed range for each value.
FACTORS: dict[str, dict[str, Any]] = {
    "checkout_workers": {"label": "Checkout workers", "min": 1, "max": 8, "cast": int},
    "inventory_workers": {"label": "Inventory workers", "min": 1, "max": 4, "cast": int},
    "payment_latency_ms": {"label": "Payment latency (ms)", "min": 0, "max": 1000, "cast": float},
    "payment_failure_rate": {"label": "Payment failure rate", "min": 0, "max": 0.5, "cast": float},
    "order_delay_ms": {"label": "Order delay (ms)", "min": 0, "max": 1000, "cast": float},
    "cache_enabled": {"label": "Product cache", "min": 0, "max": 1, "cast": int},
    "db_pool_size": {"label": "DB pool size", "min": 1, "max": 200, "cast": int},
}
MAX_VALUES = 6
#: Strong references to running experiments: asyncio only keeps weak refs to tasks.
_TASKS: set[asyncio.Task[None]] = set()


def start(coro: Any) -> None:
    """Schedules an experiment coroutine and keeps it alive until it finishes."""
    task = asyncio.create_task(coro)
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def validate_params(p: dict[str, Any], sweep: dict[str, Any]) -> dict[str, Any]:
    """Checks a scaling request; ``sweep`` is the already-validated sweep params."""
    factor = str(p.get("factor", ""))
    if factor not in FACTORS:
        raise ValueError(f"factor must be one of {', '.join(FACTORS)}")
    spec = FACTORS[factor]
    values: list[Any] = []
    for raw in p.get("values", []):
        v = spec["cast"](float(raw))
        if not spec["min"] <= v <= spec["max"]:
            raise ValueError(f"{factor} values must be between {spec['min']} and {spec['max']}")
        if v not in values:
            values.append(v)
    if not 2 <= len(values) <= MAX_VALUES:
        raise ValueError(f"give between 2 and {MAX_VALUES} distinct values")
    base = TestbedConfig.from_dict(dict(p.get("base", {}))).__dict__.copy()
    return {"factor": factor, "values": values, "base": base, "sweep": sweep}


def _config_for(base: dict[str, Any], factor: str, value: Any) -> TestbedConfig:
    cfg = dict(base)
    cfg[factor] = bool(value) if factor == "cache_enabled" else value
    return TestbedConfig.from_dict(cfg)


def _point(value: Any, sweep: LoadTest, ready: dict[str, Any]) -> dict[str, Any]:
    """One measured value: its bound, tested region and per-level curve."""
    bound = sweep.result.get("observed_bound") or {}
    steps = sweep.steps
    return {
        "value": value,
        "sweep_id": sweep.id,
        "status": sweep.status,
        "last_rps_meeting_slo": bound.get("last_rps_meeting_slo"),
        "first_rps_violating_slo": bound.get("first_rps_violating_slo"),
        "constraint": bound.get("constraint"),
        "tested_rps": [min(s["offered_rps"] for s in steps), max(s["offered_rps"] for s in steps)]
        if steps
        else None,
        "client_saturated_steps": bound.get("client_saturated_steps", []),
        "aborted": sweep.result.get("aborted"),
        "worst_p95_ms": max((s["checkout_p95_ms"] for s in steps), default=None),
        "curve": [
            {
                "offered_rps": s["offered_rps"],
                "achieved_rps": s["achieved_rps"],
                "checkout_p95_ms": s["checkout_p95_ms"],
                "error_pct": s["error_pct"],
                "meets_slo": s.get("meets_slo"),
                "client_saturated": s.get("client_saturated", False),
            }
            for s in steps
        ],
        "services_ready_s": {
            s["service"]: s["ready_seconds"] for s in ready.get("services", [])
        },
    }


def compare_to_baseline(base: dict[str, Any], other: dict[str, Any]) -> str:
    """How ``other``'s bound relates to the first value's bound (wording keeps the region)."""
    b_ok, b_bad = base["last_rps_meeting_slo"], base["first_rps_violating_slo"]
    o_ok, o_bad = other["last_rps_meeting_slo"], other["first_rps_violating_slo"]
    top = other["tested_rps"][1] if other["tested_rps"] else None
    if o_bad is None:
        if b_bad is None:
            return f"not observed in either run (tested up to {top:g} rps)"
        return f"not observed within tested region (up to {top:g} rps; baseline broke at {b_bad:g})"
    if o_ok is None:
        return f"violated at every tested level (from {other['tested_rps'][0]:g} rps)"
    if b_ok is None:
        return f"bound appeared: ({o_ok:g}, {o_bad:g}] rps; baseline violated at every level"
    if (o_ok, o_bad) == (b_ok, b_bad):
        return f"unchanged: ({o_ok:g}, {o_bad:g}] rps"
    shift = 100 * (o_ok - b_ok) / b_ok if b_ok else 0.0
    return f"shifted {shift:+.0f}%: ({b_ok:g}, {b_bad:g}] → ({o_ok:g}, {o_bad:g}] rps"


def _save(test: LoadTest) -> str:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(test.started_at))
    path = RESULTS_DIR / f"scaling_{test.params['factor']}_{stamp}_{test.id}.json"
    record = {
        "experiment": "testbed_scaling_whatif",
        "label": TESTBED_LABEL,
        "test_id": test.id,
        "status": test.status,
        "started_at": test.started_at,
        "finished_at": test.finished_at,
        "git_commit": get_current_git_commit(),
        "params": test.params,
        "result": test.result,
    }
    path.write_text(json.dumps(record, indent=1, default=str))
    return str(path.relative_to(RESULTS_DIR.parent.parent))


async def run_scaling(test: LoadTest, runner: LoadRunner, testbed: Testbed, slo: SLO) -> None:
    """Runs one real sweep per factor value, then restores the starting testbed config."""
    p = test.params
    original = TestbedConfig.from_dict(testbed.status()["config"])
    test.status, test.started_at = "running", time.time()
    test.result = {"label": TESTBED_LABEL, "factor": p["factor"], "points": [], "slo": slo.__dict__}
    offset = 0.0
    final = "error"  # overwritten on success or cancellation
    try:
        for value in p["values"]:
            if test.cancel:
                break
            test.result["current"] = {"value": value, "phase": "resetting testbed"}
            cfg = _config_for(p["base"], p["factor"], value)
            ready = await asyncio.to_thread(testbed.apply, cfg)
            if ready.get("state") != "running":
                raise RuntimeError(f"testbed failed to start at {p['factor']}={value}: {ready.get('error')}")
            test.result["current"] = {"value": value, "phase": "sweeping"}
            sweep = LoadTest(id=uuid.uuid4().hex[:8], kind="sweep", params=dict(p["sweep"]))
            sweep.params["parent"] = test.id
            runner.tests[sweep.id] = sweep
            task = asyncio.create_task(runner.run(sweep, cfg.__dict__.copy(), SLO(slo.p95_ms, slo.error_pct)))
            seen = 0
            while not task.done():
                if test.cancel:
                    sweep.cancel = True
                new = sweep.seconds[seen:]
                seen += len(new)
                test.seconds.extend({**s, "t": s["t"] + offset, "value": value} for s in new)
                await asyncio.sleep(0.5)
            await task
            test.seconds.extend({**s, "t": s["t"] + offset, "value": value} for s in sweep.seconds[seen:])
            runner.current = test  # keep other tests out while the next value is applied
            offset = (test.seconds[-1]["t"] + 2) if test.seconds else offset
            if sweep.status == "error":
                raise RuntimeError(f"sweep at {p['factor']}={value} failed: {sweep.error}")
            if sweep.steps:
                point = _point(value, sweep, ready)
                test.steps.append(point)
                test.result["points"].append(point)
        pts = test.result["points"]
        for pt in pts[1:]:
            pt["vs_first"] = compare_to_baseline(pts[0], pt)
        final = "cancelled" if test.cancel else "done"
    except Exception as exc:  # noqa: BLE001 - surfaced in the UI
        final, test.error = "error", f"{type(exc).__name__}: {exc}"
    finally:
        # Stay "running" until the starting config is back, so no other test can start
        # against a testbed that is mid-reset.
        test.result["current"] = {"value": None, "phase": "restoring starting config"}
        test.result["restored_config"] = original.__dict__.copy()
        try:
            await asyncio.to_thread(testbed.apply, original)
        except Exception as exc:  # noqa: BLE001
            test.result["restore_error"] = f"{type(exc).__name__}: {exc}"
        test.result.pop("current", None)
        test.status = final
        test.finished_at = time.time()
        try:
            test.result["saved_to"] = _save(test)
        except OSError as exc:
            test.result["save_error"] = str(exc)
        runner.history.appendleft(
            {
                "id": test.id,
                "kind": "scaling",
                "status": test.status,
                "config": p["base"],
                "result": test.result,
                "finished_at": test.finished_at,
            }
        )
        runner.current = None

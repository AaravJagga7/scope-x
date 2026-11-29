"""Capacity advisor (#3) and prediction-vs-reality (#4) over real testbed sweeps.

Predictions use only sweeps that *started before* the one being predicted, so every
point on the scorecard was forecast before it was observed.
"""

from __future__ import annotations

import ast
import json
import math
import operator
import warnings
from typing import Any

import numpy as np
import z3
from sklearn.exceptions import ConvergenceWarning
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import ConstantKernel, Matern, WhiteKernel

from storefront import real_repository as rr

MIN_HISTORY_SWEEPS = 3
MIN_HISTORY_STEPS = 8


# ---------------------------------------------------------------------------
# #4 prediction vs reality
# ---------------------------------------------------------------------------


def _x(config: dict[str, Any], rps: float) -> list[float]:
    c = rr._norm_config(config)
    return [
        math.log(max(rps, 1.0)),
        float(c["checkout_workers"]),
        float(c["inventory_workers"]),
        float(c["payment_latency_ms"]) / 500.0,
        float(c["payment_failure_rate"]) * 10.0,
        float(c["order_delay_ms"]) / 500.0,
        1.0 if c["cache_enabled"] else 0.0,
        math.log(max(c["db_pool_size"], 1)),
    ]


def _usable(sweep: dict[str, Any]) -> list[dict[str, Any]]:
    """Steps whose numbers describe the server (load-generator saturated steps are excluded)."""
    return [s for s in sweep["steps"] if s.get("checkout_p95_ms", 0) > 0 and not s.get("client_saturated")]


def _fit(history: list[dict[str, Any]]) -> tuple[Any, float] | None:
    rows = [(_x(s["config"], st["offered_rps"]), math.log(st["checkout_p95_ms"])) for s in history for st in _usable(s)]
    if len(history) < MIN_HISTORY_SWEEPS or len(rows) < MIN_HISTORY_STEPS:
        return None
    x = np.array([r[0] for r in rows])
    y = np.array([r[1] for r in rows])
    kernel = ConstantKernel(1.0, (1e-2, 1e2)) * Matern([1.0] * x.shape[1], (0.1, 50.0), nu=1.5) + WhiteKernel(
        0.2, (1e-2, 2.0)
    )
    gp = GaussianProcessRegressor(kernel=kernel, random_state=0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ConvergenceWarning)
        gp.fit(x, y - y.mean())
    return gp, float(y.mean())


def _forecast(model: tuple[Any, float], config: dict[str, Any], rps: float) -> dict[str, float]:
    gp, mean = model
    mu, sd = gp.predict(np.array([_x(config, rps)]), return_std=True)
    m, s = float(mu[0]) + mean, float(sd[0])
    return {"p95_ms": math.exp(m), "lo_ms": math.exp(m - 1.96 * s), "hi_ms": math.exp(m + 1.96 * s)}


def forecast(config: dict[str, Any], rps: float, slo_ms: float = 500.0) -> dict[str, Any]:
    """Prediction for a test that has not been run yet, from every sweep on disk."""
    history = rr.load_sweeps()
    model = _fit(history)
    if model is None:
        return {"available": False, "reason": f"need at least {MIN_HISTORY_SWEEPS} sweeps on disk"}
    f = {k: round(v, 1) for k, v in _forecast(model, config, rps).items()}
    same = [s for s in history if rr.config_key(s["config"]) == rr.config_key(config)]
    return {
        "available": True,
        "rps": rps,
        **f,
        "predicts_violation": f["p95_ms"] > slo_ms,
        "slo_ms": slo_ms,
        "history_sweeps": len(history),
        "sweeps_with_this_config": len(same),
    }


def scorecard(slo_ms: float = 500.0) -> dict[str, Any]:
    """Replay history in time order: predict each sweep from earlier ones, then compare."""
    sweeps = sorted(rr.load_sweeps(), key=lambda s: s["started_at"] or 0)
    points = []
    for k, sweep in enumerate(sweeps):
        history = sweeps[:k]
        model = _fit(history)
        if model is None:
            continue
        past = [st["checkout_p95_ms"] > slo_ms for s in history for st in _usable(s)]
        majority = sum(past) > len(past) / 2  # naive baseline: always guess the commoner outcome
        seen = {rr.config_key(s["config"]) for s in history}
        for st in _usable(sweep):
            f = _forecast(model, sweep["config"], st["offered_rps"])
            actual = float(st["checkout_p95_ms"])
            points.append(
                {
                    "sweep_id": sweep["id"],
                    "rps": st["offered_rps"],
                    "actual_ms": round(actual, 1),
                    **{key: round(v, 1) for key, v in f.items()},
                    "inside_interval": f["lo_ms"] <= actual <= f["hi_ms"],
                    "slo_correct": (f["p95_ms"] > slo_ms) == (actual > slo_ms),
                    "baseline_correct": majority == (actual > slo_ms),
                    "new_config": rr.config_key(sweep["config"]) not in seen,
                }
            )
    n = len(points)

    def share(key: str, rows: list[dict[str, Any]]) -> float | None:
        return round(sum(r[key] for r in rows) / len(rows), 3) if rows else None

    new = [p for p in points if p["new_config"]]
    violations = [p for p in points if p["actual_ms"] > slo_ms]
    return {
        "label": "validated on testbed: each forecast used only earlier sweeps",
        "slo_ms": slo_ms,
        "points": points,
        "summary": {
            "n": n,
            "slo_correct": share("slo_correct", points),
            "baseline_correct": share("baseline_correct", points),
            "interval_coverage": share("inside_interval", points),
            "median_ratio_error": round(
                float(np.median([max(p["p95_ms"], p["actual_ms"]) / min(p["p95_ms"], p["actual_ms"]) for p in points])), 2
            )
            if n
            else None,
            "violations": len(violations),
            "violations_caught": sum(p["p95_ms"] > slo_ms for p in violations),
            "new_config_n": len(new),
            "new_config_slo_correct": share("slo_correct", new),
        },
    }


# ---------------------------------------------------------------------------
# #3 capacity advisor
# ---------------------------------------------------------------------------


_COMPARE = {
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
}


def _to_z3(node: ast.AST, env: dict[str, Any]) -> Any:
    if isinstance(node, ast.Expression):
        return _to_z3(node.body, env)
    if isinstance(node, ast.BoolOp):
        parts = [_to_z3(v, env) for v in node.values]
        return z3.And(*parts) if isinstance(node.op, ast.And) else z3.Or(*parts)
    if isinstance(node, ast.UnaryOp):
        v = _to_z3(node.operand, env)
        return z3.Not(v) if isinstance(node.op, ast.Not) else -v
    if isinstance(node, ast.BinOp):
        a, b = _to_z3(node.left, env), _to_z3(node.right, env)
        ops = {ast.Add: lambda: a + b, ast.Sub: lambda: a - b, ast.Mult: lambda: a * b, ast.Div: lambda: a / b}
        return ops[type(node.op)]()
    if isinstance(node, ast.Compare):
        left, parts = _to_z3(node.left, env), []
        for op, right_node in zip(node.ops, node.comparators, strict=True):
            right = _to_z3(right_node, env)
            parts.append(_COMPARE[type(op)](left, right))
            left = right
        return z3.And(*parts)
    if isinstance(node, ast.Name):
        return env[node.id]
    if isinstance(node, ast.Constant):
        return z3.RealVal(str(node.value))
    raise ValueError(f"unsupported syntax in rule: {type(node).__name__}")


def z3_check(config: dict[str, Any], rps: float) -> dict[str, Any]:
    """Is there any traffic level up to *rps* at which a learned rule fires for *config*?"""
    try:
        rules = json.loads(rr.LEARNED_RULES.read_text()).get("top_constraints", [])
    except (OSError, ValueError):
        rules = []
    fixed = rr._features(rr._norm_config(config), {"offered_rps": 0})
    traffic = z3.Real("target_rps")
    env: dict[str, Any] = {k: z3.RealVal(str(v)) for k, v in fixed.items()}
    env["target_rps"] = traffic
    checked, skipped, hits = 0, [], []
    for item in rules:
        tree = ast.parse(item["inequality"], mode="eval")
        missing = sorted({n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} - set(env))
        if missing:
            skipped.append({"rule": item["inequality"], "missing": missing})
            continue
        solver = z3.Solver()
        solver.add(traffic >= 0, traffic <= z3.RealVal(str(rps)), _to_z3(tree, env))
        checked += 1
        if solver.check() == z3.sat:
            value = solver.model()[traffic]
            hits.append({"rule": item["inequality"], "counterexample_rps": float(value.as_fraction())})
    return {
        "label": "verified in model (rules learned on simulated data)",
        "rules_checked": checked,
        "rules_skipped": skipped,
        "violations": hits,
        "result": "no rules to check" if not checked else "counterexample found" if hits else "unsat: no rule fires",
    }


def advise(rps: float) -> dict[str, Any]:
    """Cheapest *measured* configuration whose worst repeat still met the SLO at >= *rps*."""
    options = []
    for c in rr.measured_constraints(rr.load_sweeps()):
        # A repeat that violated at every level counts as zero capacity.
        worst = min((pair[0] or 0.0) for pair in c["repeat_intervals"])
        best = max((pair[0] or 0.0) for pair in c["repeat_intervals"])
        cfg = rr._norm_config(c["config"])
        options.append(
            {
                "config": cfg,
                "cost_units": cfg["checkout_workers"] + cfg["inventory_workers"],
                "worst_ok_rps": worst,
                "best_ok_rps": best,
                "repeats": c["repeats"],
                "covers": worst >= rps,
                "headroom_rps": round(worst - rps, 1),
            }
        )
    good = sorted(
        (o for o in options if o["covers"]), key=lambda o: (o["cost_units"], -o["repeats"], -o["worst_ok_rps"])
    )
    pick = good[0] if good else None
    return {
        "rps": rps,
        "recommendation": pick,
        "z3": z3_check(pick["config"], rps) if pick else None,
        "alternatives": good[1:5],
        "closest": None if pick else max(options, key=lambda o: o["worst_ok_rps"], default=None),
        "configs_measured": len(options),
        "note": "Cost = checkout + inventory worker processes. Only configurations actually measured are considered.",
    }

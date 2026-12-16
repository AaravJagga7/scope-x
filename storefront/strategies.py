"""Strategy evaluation, failure view, experiment tracker and policy engine for the Lab.

Everything here is read from the result files on disk (no hard-coded numbers):
  results/aggregated_stats.json     per strategy x profile: mean/std/95% CI (10 runs each)
  results/raw_runs.json             one row per simulated run
  results/significance_tests.json   Welch's two-tailed t-test, each baseline vs SCOPE-X
  data/experiments.parquet          recorded experiments (train / held-out)
  data/active_learning_summary.json BO vs random vs grid search
The strategy runs come from the simulator (scripts/compare_strategies.py), not the live testbed.
"""

from __future__ import annotations

import json
import os
import statistics
import threading
from pathlib import Path
from typing import Any

# Importing scopex pulls in locust, whose gevent monkey-patching breaks asyncio on macOS
# (select.kevent disappears). The Lab never runs locust itself, so skip that patch.
os.environ.setdefault("LOCUST_SKIP_MONKEY_PATCH", "1")

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"
DATA = ROOT / "data"

SCOPEX = "SCOPE-X"
BASELINES = ["Fixed", "HPA", "QueueBacklog"]
STRATEGIES = BASELINES + [SCOPEX]
LABELS = {"Fixed": "Fixed replicas", "HPA": "Kubernetes HPA", "QueueBacklog": "Queue backlog", SCOPEX: "SCOPE-X"}
METRICS = {
    "avg_p95_latency_ms": "p95 latency (ms)",
    "slo_violation_pct": "SLO violations (%)",
    "avg_error_rate_pct": "Error rate (%)",
    "hourly_cost_runrate": "Cost ($/hr)",
}


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _change_pct(before: float, after: float) -> float | None:
    """Relative change from before to after, in percent (negative = lower)."""
    return None if not before else round((after - before) / before * 100, 1)


def comparison(profile: str = "flash_sale") -> dict[str, Any]:
    """Each baseline against SCOPE-X on the same workload profile ("all" = mean of profiles)."""
    agg = _read(RESULTS / "aggregated_stats.json") or []
    sig = _read(RESULTS / "significance_tests.json") or {}
    if not agg:
        return {"available": False, "reason": "results/aggregated_stats.json not found (run scripts/run_evaluation.py)"}
    profiles = sorted({e["profile"] for e in agg}, key=lambda p: (p != "flash_sale", p))
    if profile != "all" and profile not in profiles:
        profile = profiles[0]

    def mean(strategy: str, metric: str) -> float | None:
        vals = [e["stats"][metric]["mean"] for e in agg
                if e["strategy"] == strategy and (profile == "all" or e["profile"] == profile) and metric in e["stats"]]
        return round(statistics.fmean(vals), 4) if vals else None

    def ci(strategy: str, metric: str) -> list[float] | None:
        if profile == "all":
            return None
        e = next((e for e in agg if e["strategy"] == strategy and e["profile"] == profile), None)
        s = e and e["stats"].get(metric)
        return [round(s["ci_lo"], 4), round(s["ci_hi"], 4)] if s else None

    stats = {s: {m: {"mean": mean(s, m), "ci95": ci(s, m)} for m in METRICS} for s in STRATEGIES}
    n_reps = sorted({e.get("n_reps") for e in agg if e.get("n_reps")})
    pairs = []
    for b in BASELINES:
        tests = []
        for m, label in METRICS.items():
            before, after = stats[b][m]["mean"], stats[SCOPEX][m]["mean"]
            t = (sig.get(profile) or {}).get(b, {}).get(m) if profile != "all" else None
            tests.append({
                "metric": m, "label": label, "before": before, "after": after,
                "mean_diff": None if before is None or after is None else round(after - before, 4),
                "change_pct": None if before is None or after is None else _change_pct(before, after),
                "t_stat": t and t.get("t_stat"), "p_value": t and t.get("p_value"), "significance": (t or {}).get("significance"),
            })
        pairs.append({"baseline": b, "label": LABELS[b], "tests": tests})
    return {
        "available": True, "profile": profile, "profiles": profiles, "labels": LABELS,
        "strategies": STRATEGIES, "metrics": METRICS, "n_reps": n_reps, "stats": stats, "pairs": pairs,
        "source": "simulated", "slo": {"p95_ms": 500, "error_pct": 1.0},
    }


def failures() -> dict[str, Any]:
    """SLO-violation heatmap (strategy x profile) and recovery / time-in-violation per run."""
    agg = _read(RESULTS / "aggregated_stats.json") or []
    raw = _read(RESULTS / "raw_runs.json") or []
    if not agg:
        return {"available": False, "reason": "results/aggregated_stats.json not found"}
    profiles = sorted({e["profile"] for e in agg}, key=lambda p: (p != "flash_sale", p))

    def cell(s: str, p: str, metric: str) -> float | None:
        e = next((e for e in agg if e["strategy"] == s and e["profile"] == p), None)
        v = e and e["stats"].get(metric)
        return round(v["mean"], 2) if v else None

    def spread(rows: list[dict], key: str) -> dict[str, Any]:
        vals = sorted(float(r[key]) for r in rows if r.get(key) is not None)
        if not vals:
            return {"n": 0}
        return {"n": len(vals), "mean": round(statistics.fmean(vals), 1), "min": round(vals[0], 1),
                "median": round(statistics.median(vals), 1), "max": round(vals[-1], 1)}

    return {
        "available": True, "strategies": STRATEGIES, "profiles": profiles, "labels": LABELS, "source": "simulated",
        "violation_pct": [[cell(s, p, "slo_violation_pct") for p in profiles] for s in STRATEGIES],
        "error_pct": [[cell(s, p, "avg_error_rate_pct") for p in profiles] for s in STRATEGIES],
        "recovery_s": {s: spread([r for r in raw if r["strategy"] == s], "recovery_time_s") for s in STRATEGIES},
        "violation_s": {s: spread([r for r in raw if r["strategy"] == s], "slo_violation_duration_s") for s in STRATEGIES},
        "runs": len(raw),
    }


_EXP_COLS = ["experiment_id", "split", "workload_profile", "target_rps", "checkout_replicas", "db_pool_size",
             "cache_enabled", "consumers", "throughput_rps", "p95_latency_ms", "error_rate_pct", "status", "created_at"]


def experiments(limit: int = 60) -> dict[str, Any]:
    """Recorded experiments plus the search-efficiency study (BO vs random vs grid)."""
    out: dict[str, Any] = {"available": False}
    path = DATA / "experiments.parquet"
    if path.exists():
        try:
            import pandas as pd

            df = pd.read_parquet(path)
            threshold = 500.0
            cols = [c for c in _EXP_COLS if c in df.columns]
            recent = df.sort_values("created_at", ascending=False).head(limit)[cols]
            out.update({
                "available": True, "total": int(len(df)),
                "by_split": {str(k): int(v) for k, v in df["split"].value_counts().items()},
                "by_status": {str(k): int(v) for k, v in df["status"].value_counts().items()},
                "by_profile": {str(k): int(v) for k, v in df["workload_profile"].value_counts().items()},
                "violating": int((df["p95_latency_ms"] > threshold).sum()), "threshold_ms": threshold,
                "first": str(df["created_at"].min()), "last": str(df["created_at"].max()),
                "rows": json.loads(recent.to_json(orient="records")),
            })
        except Exception as exc:  # noqa: BLE001 - surface the reason in the UI
            out["reason"] = f"could not read experiments.parquet: {exc}"
    else:
        out["reason"] = "data/experiments.parquet not found"

    al = _read(DATA / "active_learning_summary.json")
    if al and al.get("results"):
        out["search"] = {
            "target": al.get("target"), "threshold": al.get("threshold"), "target_accuracy": al.get("target_accuracy"),
            "n_init": al.get("n_init"), "n_steps": al.get("n_steps"),
            "methods": [{
                "id": k, "experiments_to_target": v.get("experiments_to_target"),
                "final_accuracy": v.get("final_accuracy"), "final_r2": v.get("final_r2"), "final_rmse": v.get("final_rmse"),
                "curve": [[h["n_experiments"], h["accuracy"]] for h in v.get("history", [])],
            } for k, v in al["results"].items()],
        }
    return out


# The decision engine trains two GP surrogates on first use (a few seconds), so it is built once, lazily.
_engine: Any = None
_engine_lock = threading.Lock()


def _get_engine() -> Any:
    global _engine
    with _engine_lock:
        if _engine is None:
            from scopex.decision.engine import AdaptiveDecisionEngine

            _engine = AdaptiveDecisionEngine()
        return _engine


_POLICY_FIELDS = {
    "workload_rps": (float, 1, 5000), "cpu_utilization_pct": (float, 0, 100), "p95_latency_ms": (float, 1, 60000),
    "error_rate_pct": (float, 0, 100), "current_replicas": (int, 1, 64), "current_db_pool_size": (int, 1, 1000),
    "db_connection_limit": (int, 1, 10000),
}
PROFILES = ["flash_sale", "ramp", "viral_product", "slow_payment_api", "normal"]


def recommend(body: dict[str, Any]) -> dict[str, Any]:
    """Run the AdaptiveDecisionEngine (GP prediction + SafetyGuard) on the given live metrics."""
    kw: dict[str, Any] = {}
    for name, (typ, lo, hi) in _POLICY_FIELDS.items():
        if name in body:
            try:
                kw[name] = min(hi, max(lo, typ(body[name])))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{name} must be a number") from exc
    missing = [n for n in ("workload_rps", "cpu_utilization_pct", "p95_latency_ms", "error_rate_pct",
                           "current_replicas", "current_db_pool_size") if n not in kw]
    if missing:
        raise ValueError("missing: " + ", ".join(missing))
    profile = str(body.get("profile") or "flash_sale")
    kw["profile"] = profile if profile in PROFILES else "flash_sale"
    if "cache_enabled" in body:
        kw["cache_enabled"] = bool(body["cache_enabled"])
    engine = _get_engine()  # validated first: building the engine trains its GP models
    from scopex.decision.engine import LiveMetrics  # noqa: PLC0415 - heavy import, only on first use

    return engine.evaluate_and_recommend(LiveMetrics(**kw)).to_dict()

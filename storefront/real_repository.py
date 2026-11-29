"""Constraint repository built only from real local-testbed runs.

Sources are the records the lab writes after every real run in ``data/experiments``:
``live_sweep_*.json`` (Live tests and the sweeps inside what-if experiments) and
``scaling_*.json`` (what-if experiments, used for sweeps recorded before live sweeps
were saved). Nothing here comes from the queuing model.

Three views:

* **Measured constraints** - one per testbed config: ``offered_rps > X => SLO violation``
  with the bound interval, the tested region, every repeat and its evidence.
* **Transfer** - paired: each what-if value vs the first value of the same experiment
  ("unchanged", "shifted", "not observed within the tested region", "violated at every
  tested level"), flagged when the shift is within the first value's run-to-run spread.
* **Learned rules on real data** - each rule the discovery pipeline learned from the
  simulated dataset ("verified in model") is evaluated on every real sweep step
  ("validated on testbed"): precision, recall and coverage. Client-saturated steps are
  excluded because they measure the load generator as much as the services.

HPA and vertical scaling cannot be measured on local processes (no autoscaler, no CPU
limits), so they are reported as not measured rather than borrowed from the model.
"""

from __future__ import annotations

import ast
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from storefront.scaling import FACTORS, compare_to_baseline
from storefront.testbed import TestbedConfig

BASE_DIR = Path(__file__).resolve().parent.parent
RESULTS_DIR = BASE_DIR / "data" / "experiments"
LEARNED_RULES = BASE_DIR / "data" / "constraints_summary.json"
KNOBS = list(TestbedConfig.__dataclass_fields__)
#: Rule thresholds for the learned-rule verdicts; stated on the page.
CONSISTENT = 0.8
MIN_STEPS = 10


# ---------------------------------------------------------------------------
# loading real runs
# ---------------------------------------------------------------------------


def _norm_config(cfg: dict[str, Any]) -> dict[str, Any]:
    full = asdict(TestbedConfig())
    full.update({k: v for k, v in cfg.items() if k in full})
    return asdict(TestbedConfig.from_dict(full))


def config_key(cfg: dict[str, Any]) -> str:
    c = _norm_config(cfg)
    return "|".join(f"{k}={c[k]}" for k in KNOBS)


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(BASE_DIR))
    except ValueError:
        return str(path)


def load_sweeps(results_dir: Path = RESULTS_DIR) -> list[dict[str, Any]]:
    """Every real sweep on disk, newest first, as {id, config, steps, started_at, source}."""
    sweeps: dict[str, dict[str, Any]] = {}
    for path in sorted(results_dir.glob("live_sweep_*.json")):
        rec = json.loads(path.read_text())
        if not rec.get("steps"):
            continue
        sweeps[rec["test_id"]] = {
            "id": rec["test_id"],
            "config": _norm_config(rec["testbed_config"]),
            "steps": rec["steps"],
            "started_at": rec.get("started_at"),
            "git_commit": rec.get("git_commit"),
            "parent": (rec.get("params") or {}).get("parent"),
            "source": _rel(path),
        }
    for path in sorted(results_dir.glob("scaling_*.json")):
        rec = json.loads(path.read_text())
        p = rec.get("params", {})
        for pt in (rec.get("result") or {}).get("points", []):
            if pt["sweep_id"] in sweeps or not pt.get("curve"):
                continue
            cfg = dict(p.get("base", {}))
            cfg[p["factor"]] = bool(pt["value"]) if p["factor"] == "cache_enabled" else pt["value"]
            sweeps[pt["sweep_id"]] = {
                "id": pt["sweep_id"],
                "config": _norm_config(cfg),
                "steps": pt["curve"],
                "started_at": rec.get("started_at"),
                "git_commit": rec.get("git_commit"),
                "parent": rec.get("test_id"),
                "source": _rel(path),
            }
    return sorted(sweeps.values(), key=lambda s: s["started_at"] or 0, reverse=True)


def _bound(steps: list[dict[str, Any]]) -> dict[str, Any]:
    """Same bound definition as the live sweep summary (lab.LoadRunner._summarise)."""
    ok = [s["offered_rps"] for s in steps if s.get("meets_slo")]
    last_ok = max(ok, default=None)
    first_bad = min(
        (s["offered_rps"] for s in steps if not s.get("meets_slo") and s["offered_rps"] > (last_ok or 0)),
        default=None,
    )
    rps = [s["offered_rps"] for s in steps]
    return {
        "last_rps_meeting_slo": last_ok,
        "first_rps_violating_slo": first_bad,
        "tested_rps": [min(rps), max(rps)],
        "client_saturated_steps": [s["offered_rps"] for s in steps if s.get("client_saturated")],
    }


# ---------------------------------------------------------------------------
# views
# ---------------------------------------------------------------------------


def _constraint_text(b: dict[str, Any]) -> tuple[str, str]:
    ok, bad, (low, top) = b["last_rps_meeting_slo"], b["first_rps_violating_slo"], b["tested_rps"]
    if bad is None:
        return "not observed", f"no SLO violation observed up to {top:g} rps"
    if ok is None:
        return "violated everywhere", f"SLO violated at every tested level (bound below {low:g} rps)"
    return "observed", f"offered_rps > {ok:g} => SLO violation (bound in ({ok:g}, {bad:g}])"


def measured_constraints(sweeps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for s in sweeps:
        groups.setdefault(config_key(s["config"]), []).append(s)
    baseline_key = config_key({})
    out = []
    for key, runs in groups.items():
        bounds = [_bound(r["steps"]) for r in runs]
        latest = bounds[0]
        status, text = _constraint_text(latest)
        intervals = {(b["last_rps_meeting_slo"], b["first_rps_violating_slo"]) for b in bounds}
        out.append(
            {
                "key": key,
                "is_baseline": key == baseline_key,
                "config": runs[0]["config"],
                "status": status,
                "constraint": text,
                **latest,
                "repeats": len(runs),
                "stable": len(intervals) == 1,
                "repeat_intervals": [
                    [b["last_rps_meeting_slo"], b["first_rps_violating_slo"]] for b in bounds
                ],
                "evidence": [
                    {"sweep_id": r["id"], "started_at": r["started_at"], "git_commit": r["git_commit"], "source": r["source"]}
                    for r in runs
                ],
            }
        )
    out.sort(key=lambda c: (not c["is_baseline"], c["key"]))
    return out


def _spread(constraints: list[dict[str, Any]], cfg: dict[str, Any]) -> list[float] | None:
    """Range of 'last rps meeting SLO' across repeats of one config (run-to-run noise)."""
    c = next((c for c in constraints if c["key"] == config_key(cfg)), None)
    if c is None or c["repeats"] < 2:
        return None
    oks = [i[0] for i in c["repeat_intervals"]]
    oks = [0.0 if v is None else v for v in oks]
    return [min(oks), max(oks)]


def transfer(
    constraints: list[dict[str, Any]], sweeps: list[dict[str, Any]], results_dir: Path = RESULTS_DIR
) -> list[dict[str, Any]]:
    """Paired comparisons: each what-if value vs the first value measured in the same experiment.

    Pairing within one experiment (run back to back, same machine state) controls for the
    drift seen between repeats of the same config. A shift whose new bound lies inside the
    first value's run-to-run spread is flagged as within noise.
    """
    by_id = {s["id"]: s for s in sweeps}
    rows = []
    for path in sorted(results_dir.glob("scaling_*.json")):
        rec = json.loads(path.read_text())
        p, pts = rec.get("params", {}), (rec.get("result") or {}).get("points", [])
        pts = [pt for pt in pts if pt["sweep_id"] in by_id]
        if len(pts) < 2:
            continue
        first = by_id[pts[0]["sweep_id"]]
        b0 = _bound(first["steps"])
        spread = _spread(constraints, first["config"])
        for pt in pts[1:]:
            b = _bound(by_id[pt["sweep_id"]]["steps"])
            cls = compare_to_baseline(b0, b)
            noise = (
                spread is not None
                and cls.startswith("shifted")
                and b["last_rps_meeting_slo"] is not None
                and spread[0] <= b["last_rps_meeting_slo"] <= spread[1]
            )
            rows.append(
                {
                    "experiment": rec.get("test_id"),
                    "started_at": rec.get("started_at"),
                    "factor": p["factor"],
                    "label": FACTORS.get(p["factor"], {}).get("label", p["factor"]),
                    "baseline_value": pts[0]["value"],
                    "value": pt["value"],
                    "held_fixed": {k: v for k, v in first["config"].items() if k != p["factor"]},
                    "base_is_default": all(
                        first["config"][k] == v for k, v in asdict(TestbedConfig()).items() if k != p["factor"]
                    ),
                    "classification": cls,
                    "within_noise": noise,
                    "baseline_spread": spread,
                    "baseline_interval": [b0["last_rps_meeting_slo"], b0["first_rps_violating_slo"]],
                    "interval": [b["last_rps_meeting_slo"], b["first_rps_violating_slo"]],
                    "tested_rps": b["tested_rps"],
                    "client_saturated_steps": b["client_saturated_steps"],
                }
            )
    rows.sort(key=lambda r: (r["factor"], -(r["started_at"] or 0)))
    return rows


# ---------------------------------------------------------------------------
# learned rules evaluated on real data
# ---------------------------------------------------------------------------

_ALLOWED = (
    ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.BinOp, ast.Add, ast.Sub, ast.Mult,
    ast.UnaryOp, ast.USub, ast.UAdd, ast.Compare, ast.Gt, ast.GtE, ast.Lt, ast.LtE,
    ast.Name, ast.Load, ast.Constant,
)


def compile_rule(rule: str) -> Any:
    """Parses a learned inequality into a code object; raises on anything unexpected."""
    tree = ast.parse(rule, mode="eval")
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED):
            raise ValueError(f"unsupported syntax in rule: {type(node).__name__}")
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)):
            raise ValueError("only numeric constants allowed")
    return compile(tree, "<rule>", "eval")


def _features(cfg: dict[str, Any], step: dict[str, Any]) -> dict[str, float]:
    """Maps a real sweep step onto the learned rules' variable names."""
    return {
        "target_rps": float(step["offered_rps"]),
        "checkout_replicas": float(cfg["checkout_workers"]),
        "db_pool_size": float(cfg["db_pool_size"]),
        "cache_enabled": 1.0 if cfg["cache_enabled"] else 0.0,
    }


def learned_rules_on_testbed(sweeps: list[dict[str, Any]], rules_path: Path = LEARNED_RULES) -> dict[str, Any]:
    if not rules_path.exists():
        return {"rules": [], "samples": 0, "excluded_saturated": 0}
    summary = json.loads(rules_path.read_text())
    threshold = float(summary.get("threshold", 500.0))
    samples, excluded = [], 0
    for s in sweeps:
        for st in s["steps"]:
            if st.get("client_saturated"):
                excluded += 1
                continue
            samples.append((_features(s["config"], st), st["checkout_p95_ms"] > threshold))
    region: dict[str, list[float]] = {}
    for feats, _ in samples:
        for k, v in feats.items():
            lo, hi = region.get(k, [v, v])
            region[k] = [min(lo, v), max(hi, v)]
    available = set(_features({"checkout_workers": 0, "db_pool_size": 0, "cache_enabled": 0}, {"offered_rps": 0}))
    rules = []
    for idx, item in enumerate(summary.get("top_constraints", []), start=1):
        code = compile_rule(item["inequality"])
        # A learned rule may use a knob the live testbed does not expose (e.g. consumers);
        # such a rule cannot be re-checked here, so report it honestly instead of crashing.
        used = {n.id for n in ast.walk(ast.parse(item["inequality"], mode="eval")) if isinstance(n, ast.Name)}
        missing = sorted(used - available)
        tp = fp = fn = tn = 0
        if not missing:
            for feats, actual in samples:
                fires = bool(eval(code, {"__builtins__": {}}, feats))  # noqa: S307 - AST-whitelisted
                tp += fires and actual
                fp += fires and not actual
                fn += actual and not fires
                tn += not fires and not actual
        precision = tp / (tp + fp) if tp + fp else None
        recall = tp / (tp + fn) if tp + fn else None
        if missing:
            verdict = f"not evaluable on testbed (uses {', '.join(missing)})"
        elif len(samples) < MIN_STEPS:
            verdict = "insufficient data"
        elif tp + fp == 0:
            verdict = "condition never met in tested region"
        elif precision is not None and recall is not None and precision >= CONSISTENT and recall >= CONSISTENT:
            verdict = "consistent with testbed"
        elif (precision or 0) < 0.5 and (recall or 0) < 0.5:
            verdict = "contradicted by testbed"
        else:
            verdict = "partially consistent"
        rules.append(
            {
                "id": f"C{idx:02d}",
                "rule": item["inequality"],
                "method": item.get("method", ""),
                "model": {"precision": item.get("heldout_precision"), "recall": item.get("heldout_recall")},
                "testbed": {
                    "n": len(samples), "fires": tp + fp, "tp": tp, "fp": fp, "fn": fn, "tn": tn,
                    "precision": None if precision is None else round(precision, 3),
                    "recall": None if recall is None else round(recall, 3),
                },
                "verdict": verdict,
            }
        )
    return {
        "rules": rules,
        "samples": len(samples),
        "violations": sum(a for _, a in samples),
        "excluded_saturated": excluded,
        "region": region,
        "threshold_ms": threshold,
        "thresholds": {"consistent": CONSISTENT, "min_steps": MIN_STEPS},
    }


def build(results_dir: Path = RESULTS_DIR, rules_path: Path = LEARNED_RULES) -> dict[str, Any]:
    sweeps = load_sweeps(results_dir)
    constraints = measured_constraints(sweeps)
    return {
        "label": "validated on local testbed",
        "sweeps": len(sweeps),
        "baseline_config": asdict(TestbedConfig()),
        "constraints": constraints,
        "transfer": transfer(constraints, sweeps, results_dir),
        "learned": learned_rules_on_testbed(sweeps, rules_path),
        "not_measurable": [
            {"mode": "HPA", "why": "no autoscaler on local processes; needs a Kubernetes cluster"},
            {"mode": "vertical", "why": "CPU/memory limits cannot be enforced on local processes"},
        ],
    }

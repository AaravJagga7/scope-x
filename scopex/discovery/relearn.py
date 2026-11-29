"""Relearning an SLO boundary after an infrastructure change (SIMULATED testbed).

Question: after a change, does reusing the pre-change surrogate need fewer new
experiments than rediscovering the boundary from scratch?

Every "experiment" is one call to :func:`simulate_system_metrics`, so all results
here are **simulated**. Methods compared on the post-change system:

* ``random``   - from scratch, points chosen uniformly at random;
* ``scratch``  - from scratch, GP surrogate + straddle (boundary-seeking) selection;
* ``reuse``    - same, but the GP models only the *difference* from a surrogate
  fitted on ``N_OLD`` pre-change experiments (those were already paid for).

The candidate pool and the held-out set use disjoint traffic levels, fixed before
any run, so held-out points are never queried or trained on.
"""

from __future__ import annotations

import warnings
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
from scipy import stats
from sklearn.exceptions import ConvergenceWarning
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import ConstantKernel, Matern, WhiteKernel

from scopex.discovery.vertical_transfer import cpu_capacity
from scopex.storage.config import ExperimentConfig, WorkloadSpec
from scopex.storage.dataset import simulate_system_metrics

SLO_P95_MS = 500.0
SLO_ERROR_PCT = 1.0
RPS_RANGE = (20.0, 1000.0)
POOL_RANGE = (4.0, 60.0)
N_OLD = 40
LABEL = "simulated testbed (scopex.storage.dataset.simulate_system_metrics)"
METHODS = ("random", "scratch", "reuse")


@dataclass(frozen=True)
class System:
    """The knobs an operator changes between 'before' and 'after'."""

    cache: bool = True
    replicas: int = 10
    cpu_cores: float = 0.5
    profile: str = "normal"


BASELINE = System()
CHANGES: dict[str, tuple[str, System]] = {
    "cache_off": ("Cache switched off", System(cache=False)),
    "fewer_replicas": ("Replicas 10 → 6", System(replicas=6)),
    "bigger_cpu": ("CPU limit 0.5 → 1 core", System(cpu_cores=1.0)),
    "slow_payment": ("Payment API becomes slow", System(profile="slow_payment_api")),
}


def run_experiment(system: System, rps: float, pool: float, seed: int) -> tuple[float, bool]:
    """One simulated experiment: returns (p95 ms, SLO violated)."""
    cfg = ExperimentConfig(
        workload=WorkloadSpec(rps=int(round(rps)), profile=system.profile, duration=1),
        checkout_replicas=system.replicas,
        db_pool_size=int(round(pool)),
        cache_enabled=system.cache,
        consumers=2,
        cpu_limit="500m",
        seed=seed,
    )
    capacity = None if system.cpu_cores == 0.5 else cpu_capacity(system.cpu_cores)
    m = simulate_system_metrics(cfg, seed=seed, frontend_rps_per_replica=capacity)
    p95 = float(m["client_side_latency_percentiles"]["p95"])
    return p95, p95 > SLO_P95_MS or float(m["error_rate_percent"]) > SLO_ERROR_PCT


def _grid(rps: np.ndarray, pool: np.ndarray) -> np.ndarray:
    r, p = np.meshgrid(rps, pool)
    return np.column_stack([r.ravel(), p.ravel()])


#: Candidate pool (queryable) and held-out set (never queried): disjoint levels.
POOL = _grid(np.linspace(*RPS_RANGE, 40), np.linspace(*POOL_RANGE, 15))
HELD_OUT = _grid(np.linspace(32, 988, 29), np.linspace(5, 59, 12) + 0.4)


def _scale(x: np.ndarray) -> np.ndarray:
    lo = np.array([RPS_RANGE[0], POOL_RANGE[0]])
    hi = np.array([RPS_RANGE[1], POOL_RANGE[1]])
    return (x - lo) / (hi - lo)


def _fit(x: np.ndarray, y: np.ndarray, mean: float) -> tuple[GaussianProcessRegressor, float]:
    kernel = ConstantKernel(1.0, (1e-2, 1e2)) * Matern([0.3, 0.3], (0.03, 5.0), nu=1.5) + WhiteKernel(
        0.02, (1e-4, 0.5)
    )
    gp = GaussianProcessRegressor(kernel=kernel, normalize_y=False, random_state=0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ConvergenceWarning)
        gp.fit(_scale(x), y - mean)
    return gp, mean


def _target(p95: float, violated: bool) -> float:
    """Signed log-distance to the SLO: > 0 means violating."""
    y = float(np.log(max(p95, 1.0) / SLO_P95_MS))
    return max(y, 0.05) if violated else min(y, -0.05)


class Learner:
    """Sequential boundary learner on one post-change system."""

    def __init__(self, method: str, system: System, seed: int, old: GaussianProcessRegressor | None) -> None:
        if method not in METHODS:
            raise ValueError(f"unknown method {method!r}")
        self.method, self.system, self.seed = method, system, seed
        self.old = old if method == "reuse" else None
        self.rng = np.random.default_rng([seed, METHODS.index(method)])
        self.chosen: list[int] = []
        self.y: list[float] = []

    def _prior(self, x: np.ndarray) -> np.ndarray:
        return np.zeros(len(x)) if self.old is None else self.old.predict(_scale(x))

    def predict(self, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Posterior mean and sd of the signed distance to the SLO at *x*."""
        prior = self._prior(x)
        if not self.chosen:
            return prior, np.ones(len(x))
        xs = POOL[self.chosen]
        resid = np.asarray(self.y) - self._prior(xs)
        # From scratch the constant mean is the data mean; with reuse the old model is the mean.
        gp, mean = _fit(xs, resid, 0.0 if self.old is not None else float(resid.mean()))
        mu, sd = gp.predict(_scale(x), return_std=True)
        return prior + mu + mean, sd

    def step(self) -> tuple[int, bool]:
        """Pick one new experiment, run it, return (pool index, violated)."""
        free = np.setdiff1d(np.arange(len(POOL)), self.chosen)
        # Scratch methods have nothing to model yet, so their first two picks are random.
        if self.method == "random" or (self.old is None and len(self.chosen) < 2):
            idx = int(self.rng.choice(free))
        else:
            mu, sd = self.predict(POOL[free])
            score = 1.96 * sd - np.abs(mu) + self.rng.uniform(0, 1e-6, len(free))
            idx = int(free[int(np.argmax(score))])
        p95, bad = run_experiment(self.system, *POOL[idx], seed=self.seed * 10_000 + idx)
        self.chosen.append(idx)
        self.y.append(_target(p95, bad))
        return idx, bad


def old_knowledge(seed: int, n: int = N_OLD) -> GaussianProcessRegressor:
    """Surrogate fitted on *n* random experiments run before the change."""
    rng = np.random.default_rng([seed, 99])
    idx = rng.choice(len(POOL), size=n, replace=False)
    y = [_target(*run_experiment(BASELINE, *POOL[i], seed=seed * 10_000 + int(i) + 7)) for i in idx]
    return _fit(POOL[idx], np.asarray(y), 0.0)[0]


def truth(system: System, x: np.ndarray, repeats: int = 5) -> np.ndarray:
    """Majority-vote violation label per point over *repeats* seeded runs."""
    return np.array(
        [sum(run_experiment(system, r, p, seed=900_000 + k)[1] for k in range(repeats)) > repeats / 2 for r, p in x]
    )


def accuracy(mu: np.ndarray, actual: np.ndarray) -> float:
    """Balanced accuracy, so an all-one-class guess scores 0.5 rather than the base rate."""
    pred = mu > 0
    parts = [float((pred[actual == c] == c).mean()) for c in (True, False) if (actual == c).any()]
    return float(np.mean(parts))


def run_study(seeds: int = 25, budget: int = 30, target: float = 0.95, progress: Any = None) -> dict[str, Any]:
    """Repeat every change x method over *seeds* and summarise with 95 % intervals."""
    before = truth(BASELINE, HELD_OUT)
    changes = []
    olds = [old_knowledge(s) for s in range(seeds)]
    for key, (title, system) in CHANGES.items():
        actual = truth(system, HELD_OUT)
        methods: dict[str, Any] = {}
        # Doing nothing: keep using the old model after the change (0 new experiments).
        stale = [accuracy(o.predict(_scale(HELD_OUT)), actual) for o in olds]
        for method in METHODS:
            curves = np.zeros((seeds, budget))
            for s in range(seeds):
                learner = Learner(method, system, s, olds[s])
                for n in range(budget):
                    learner.step()
                    curves[s, n] = accuracy(learner.predict(HELD_OUT)[0], actual)
                if progress:
                    progress(key, method, s)
            mean = curves.mean(axis=0)
            half = stats.t.ppf(0.975, seeds - 1) * curves.std(axis=0, ddof=1) / np.sqrt(seeds)
            # First experiment count from which a seed stays at or above the target.
            stays = np.logical_and.accumulate((curves >= target)[:, ::-1], axis=1)[:, ::-1]
            first = [int(np.argmax(row)) + 1 if row.any() else None for row in stays]
            censored = sorted(budget + 1 if f is None else f for f in first)
            median = float(np.median(censored))
            methods[method] = {
                "mean": [round(float(v), 4) for v in mean],
                "lo": [round(float(v), 4) for v in mean - half],
                "hi": [round(float(v), 4) for v in np.minimum(mean + half, 1.0)],
                "to_target": first,
                "median_to_target": None if median > budget else median,
                "reached": sum(f is not None for f in first),
            }
        pairs = [
            (budget + 1 if a is None else a, budget + 1 if b is None else b)
            for a, b in zip(methods["reuse"]["to_target"], methods["scratch"]["to_target"], strict=True)
        ]
        diff = [a - b for a, b in pairs]
        p_value = float(stats.wilcoxon(diff).pvalue) if any(diff) else 1.0
        changes.append(
            {
                "key": key,
                "title": title,
                "system": asdict(system),
                "boundary_moved_pct": round(100 * float((actual != before).mean()), 1),
                "stale_accuracy": round(float(np.mean(stale)), 4),
                "methods": methods,
                "paired": {
                    "reuse_wins": sum(d < 0 for d in diff),
                    "ties": sum(d == 0 for d in diff),
                    "scratch_wins": sum(d > 0 for d in diff),
                    "wilcoxon_p": round(p_value, 5),
                },
            }
        )
    return {
        "label": LABEL,
        "seeds": seeds,
        "budget": budget,
        "target_accuracy": target,
        "n_old": N_OLD,
        "full_grid": len(POOL),
        "held_out": len(HELD_OUT),
        "slo": {"p95_ms": SLO_P95_MS, "error_pct": SLO_ERROR_PCT},
        "baseline": asdict(BASELINE),
        "changes": changes,
    }


def trace_map(change: str, seed: int = 0, budget: int = 25, nx: int = 36, ny: int = 22) -> dict[str, Any]:
    """Step-by-step boundary maps (traffic x DB pool) for the live map animation."""
    if change not in CHANGES:
        raise ValueError(f"unknown change {change!r}")
    title, system = CHANGES[change]
    xs = np.linspace(*RPS_RANGE, nx)
    ys = np.linspace(*POOL_RANGE, ny)
    cells = _grid(xs, ys)
    actual = truth(system, cells)
    held = truth(system, HELD_OUT)
    old = old_knowledge(seed)

    def snapshot(learner: Learner) -> dict[str, Any]:
        mu, sd = learner.predict(cells)
        p_bad = stats.norm.cdf(mu / np.maximum(sd, 1e-6))
        # s = confidently safe, v = confidently violating, u = unknown
        state = "".join("v" if p > 0.8 else "s" if p < 0.2 else "u" for p in p_bad)
        return {
            "cells": state,
            "accuracy": round(accuracy(learner.predict(HELD_OUT)[0], held), 4),
            "unknown_pct": round(100 * state.count("u") / len(state), 1),
        }

    tracks = {}
    for method in ("scratch", "reuse"):
        learner = Learner(method, system, seed, old)
        frames = [{**snapshot(learner), "point": None}]
        for _ in range(budget):
            idx, bad = learner.step()
            frames.append(
                {**snapshot(learner), "point": {"rps": float(POOL[idx][0]), "pool": float(POOL[idx][1]), "violated": bad}}
            )
        tracks[method] = frames
    before = truth(BASELINE, cells)
    return {
        "label": LABEL,
        "change": change,
        "title": title,
        "seed": seed,
        "nx": nx,
        "ny": ny,
        "rps_range": list(RPS_RANGE),
        "pool_range": list(POOL_RANGE),
        "truth_before": "".join("v" if b else "s" for b in before),
        "truth_after": "".join("v" if b else "s" for b in actual),
        "tracks": tracks,
    }

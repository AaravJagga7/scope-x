"""Statistical-validity layer for measured SLO boundaries (feature #3).

A single boundary number such as ``offered_rps > 150 => SLO violation`` is only as
trustworthy as its run-to-run reproducibility. This module turns every *repeated*
testbed configuration into a measured distribution of the capacity boundary (the
highest offered rps that still met the SLO, per repeat) and reports:

* the ``n`` repeats and the raw per-repeat samples,
* the sample mean and standard deviation of the boundary,
* a 95 % confidence interval for the mean (Student-t, so small ``n`` widens it),
* the coefficient of variation, and
* a ``stable`` / ``noisy`` verdict with the reason.

It reuses :mod:`storefront.real_repository` so the inputs are the same real runs the
rest of the Lab reads from ``data/experiments`` — no synthetic numbers. Configs run
only once are reported honestly as *unreplicated* (no variance can be estimated).
"""

from __future__ import annotations

import math
import statistics
from typing import Any

from scipy import stats

from storefront import real_repository as rr
from storefront.testbed import TestbedConfig

#: Coefficient of variation below which a replicated boundary is called "stable".
STABLE_CV = 0.15
#: Knobs that differ from the default baseline are what name a config on the page.
_DEFAULTS = {k: getattr(TestbedConfig(), k) for k in rr.KNOBS}


def _config_label(cfg: dict[str, Any]) -> str:
    """Human label: only the knobs that differ from the baseline (or 'baseline')."""
    norm = rr._norm_config(cfg)
    diff = [f"{k}={norm[k]}" for k in rr.KNOBS if norm.get(k) != _DEFAULTS.get(k)]
    return ", ".join(diff) if diff else "baseline config"


def _samples(constraint: dict[str, Any]) -> tuple[list[float], int, int]:
    """Per-repeat capacity samples (highest rps still meeting the SLO).

    Returns (samples, n_right_censored, n_left_censored). A right-censored repeat
    never violated the SLO in range (capacity under-counted at the top tested rps);
    a left-censored repeat violated at every level (capacity recorded as 0).
    """
    samples: list[float] = []
    right = left = 0
    for last_ok, first_bad in constraint["repeat_intervals"]:
        if last_ok is None:  # SLO violated at every tested level
            samples.append(0.0)
            left += 1
        else:
            samples.append(float(last_ok))
            if first_bad is None:  # never violated in range: capacity >= last_ok
                right += 1
    return samples, right, left


def _verdict(n: int, samples: list[float], cv: float | None, censored: bool) -> tuple[str, str]:
    if n < 2:
        return "unreplicated", "run once — no run-to-run variance can be estimated"
    if len(set(samples)) == 1:
        return "stable", "every repeat landed on the same boundary"
    if cv is not None and cv <= STABLE_CV:
        note = "boundary reproducible within noise"
        return "stable", note + (" (some repeats censored)" if censored else "")
    return "noisy", "boundary moves run-to-run beyond the stable threshold"


def _row(constraint: dict[str, Any]) -> dict[str, Any]:
    samples, right, left = _samples(constraint)
    n = len(samples)
    mean = statistics.fmean(samples) if samples else None
    sd = statistics.stdev(samples) if n >= 2 else (0.0 if n == 1 else None)
    cv = (sd / mean) if (mean and sd is not None and mean > 0) else None

    ci: list[float] | None = None
    if n >= 2 and sd is not None:
        if sd == 0:
            ci = [mean, mean]
        else:
            sem = sd / math.sqrt(n)
            half = float(stats.t.ppf(0.975, n - 1)) * sem
            ci = [round(max(0.0, mean - half), 1), round(mean + half, 1)]

    verdict, reason = _verdict(n, samples, cv, censored=bool(right or left))
    return {
        "key": constraint["key"],
        "is_baseline": constraint.get("is_baseline", False),
        "label": _config_label(constraint["config"]),
        "config": constraint["config"],
        "constraint": constraint["constraint"],
        "repeats": n,
        "samples_rps": samples,
        "mean_rps": round(mean, 1) if mean is not None else None,
        "sd_rps": round(sd, 1) if sd is not None else None,
        "cv": round(cv, 3) if cv is not None else None,
        "ci95_rps": ci,
        "ci_halfwidth_rps": round((ci[1] - ci[0]) / 2, 1) if ci else None,
        "right_censored": right,
        "left_censored": left,
        "verdict": verdict,
        "reason": reason,
        "git_commits": sorted(
            {e["git_commit"][:8] for e in constraint["evidence"] if e.get("git_commit")}
        ),
    }


def build_validity(results_dir: Any = None) -> dict[str, Any]:
    """Full validity view over every measured constraint, sorted most-replicated first."""
    sweeps = rr.load_sweeps(results_dir) if results_dir else rr.load_sweeps()
    constraints = rr.measured_constraints(sweeps)
    rows = sorted((_row(c) for c in constraints), key=lambda r: (-r["repeats"], r["label"]))

    replicated = [r for r in rows if r["repeats"] >= 2]
    stable = [r for r in replicated if r["verdict"] == "stable"]
    cvs = [r["cv"] for r in replicated if r["cv"] is not None]
    return {
        "rows": rows,
        "threshold_note": "boundary = highest offered rps whose checkout p95 still met the SLO, per repeat",
        "stable_cv": STABLE_CV,
        "summary": {
            "configs": len(rows),
            "replicated": len(replicated),
            "unreplicated": len(rows) - len(replicated),
            "stable": len(stable),
            "noisy": len(replicated) - len(stable),
            "median_cv": round(statistics.median(cvs), 3) if cvs else None,
            "max_ci_halfwidth_rps": max(
                (r["ci_halfwidth_rps"] for r in replicated if r["ci_halfwidth_rps"] is not None),
                default=None,
            ),
        },
    }

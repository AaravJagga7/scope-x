"""Cross-application transfer (#5): does a boundary measured on Flutterzon hold on Myntra?

One read-only prober (``livelab/probe/probe.js``: GET the product list on a single local
backend) steps up the offered load on each application. Same machine, client and SLO.
Before every step the same load is sent to a trivial control server: if the control also
fails, the prober or machine is the limit and the step is marked invalid. A run stops at
the first violating or invalid step, never exceeds ``MAX_RPS`` and only targets 127.0.0.1.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from livelab.load import testdata

BASE_DIR = Path(__file__).resolve().parent.parent
OUT_FILE = BASE_DIR / "data" / "transfer_summary.json"
MAX_RPS = 1600.0
LEVELS = (25, 50, 100, 200, 400, 600, 800, 1200, 1600)
STEP_SECONDS = 8.0
SLO_P95_MS = 500.0
SLO_ERROR_PCT = 1.0
PROBE_DIR = BASE_DIR / "livelab" / "probe"
CONTROL_PORT = 8399
#: A send this late means the prober was stalled (e.g. the machine slept): discard the step.
MAX_LAG_MS = 500.0
APPS = {
    "flutterzon": {"base": "http://127.0.0.1:8105", "path": "/api/products?category=Mobiles", "label": "Flutterzon (Amazon clone)"},
    "myntra": {"base": "http://127.0.0.1:8205", "path": "/api/v1/products", "label": "Myntra clone"},
}


def _flutterzon_headers() -> dict[str, str]:
    """Signs in as a load-test account (never a real user)."""
    seeded = testdata.seed(1)
    users, password = seeded.get("users") or [], seeded.get("password") or "loadtest-123"
    email = users[0]["email"] if users and isinstance(users[0], dict) else "lt-0000@loadtest.scopex.invalid"
    r = httpx.post(f"{APPS['flutterzon']['base']}/api/signin", json={"email": email, "password": password})
    r.raise_for_status()
    return {"x-auth-token": r.json()["token"]}


def _node(script: str, *args: str, timeout: float = 120.0) -> dict[str, Any]:
    done = subprocess.run(
        ["node", str(PROBE_DIR / script), *args], capture_output=True, text=True, timeout=timeout
    )
    if done.returncode != 0:
        raise RuntimeError(f"{script} failed: {(done.stderr or done.stdout).strip()[-300:]}")
    return json.loads(done.stdout.strip().splitlines()[-1])


def _ok(m: dict[str, Any]) -> bool:
    return m["p95_ms"] <= SLO_P95_MS and m["error_pct"] <= SLO_ERROR_PCT


def _step(url: str, headers: dict[str, str], rps: float, seconds: float = STEP_SECONDS) -> dict[str, Any]:
    """One load level on *url*, preceded by the same level on the control server."""
    args = (str(min(rps, MAX_RPS)), str(seconds))
    payload = _node("probe.js", url, "1", "1", json.dumps(headers))["payload_bytes"]
    control = subprocess.Popen(
        ["node", str(PROBE_DIR / "control.js"), str(CONTROL_PORT), str(max(payload, 1))],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        if control.stdout is None or control.stdout.readline().strip() != "ready":
            raise RuntimeError(f"control server could not start on port {CONTROL_PORT}")
        ctl = _node("probe.js", f"http://127.0.0.1:{CONTROL_PORT}/", *args)
    finally:
        control.terminate()
        control.wait(timeout=10)
    time.sleep(1.0)
    m = _node("probe.js", url, *args, json.dumps(headers))
    behind = m["sent_rps"] < 0.95 * rps or max(m["max_send_lag_ms"], ctl["max_send_lag_ms"]) > MAX_LAG_MS
    return {
        **m,
        "control_p95_ms": ctl["p95_ms"],
        "client_saturated": behind or not _ok(ctl) or ctl["sent_rps"] < 0.95 * rps,
        "meets_slo": _ok(m),
    }


def bound(steps: list[dict[str, Any]]) -> dict[str, Any]:
    """Highest level meeting the SLO and the first violating one (saturated steps ignored)."""
    valid = [s for s in steps if not s["client_saturated"]]
    ok = max((s["offered_rps"] for s in valid if s["meets_slo"]), default=None)
    bad = min((s["offered_rps"] for s in valid if not s["meets_slo"] and s["offered_rps"] > (ok or 0)), default=None)
    return {"last_ok": ok, "first_bad": bad, "tested_max": max((s["offered_rps"] for s in valid), default=None)}


def verdict(source: dict[str, Any], target: dict[str, Any]) -> tuple[str, str]:
    """Classify the target app against the source constraint 'rps >= first_bad => violation'."""
    if source["tested_max"] is None or target["tested_max"] is None:
        return "inconclusive", "no valid load step on one app (prober stalled or overloaded)"
    if source["first_bad"] is None:
        return "not testable", f"no violation seen on the source up to {source['tested_max']} rps, so there is no constraint to move"
    if target["first_bad"] is None:
        if (target["tested_max"] or 0) >= source["first_bad"]:
            return "does not transfer", (
                f"target still met the SLO at {target['tested_max']} rps, where the source rule predicts a violation"
            )
        return "inconclusive", f"target only validly tested to {target['tested_max']} rps"
    if source["last_ok"] == target["last_ok"] and source["first_bad"] == target["first_bad"]:
        return "holds", "both boundaries fall in the same interval"
    higher = target["first_bad"] > source["first_bad"]
    return "shifted " + ("up" if higher else "down"), (
        f"target boundary ({target['last_ok']}, {target['first_bad']}] vs source ({source['last_ok']}, {source['first_bad']}]"
    )


def probe(app: str, levels: tuple[float, ...] = LEVELS, seconds: float = STEP_SECONDS) -> list[dict[str, Any]]:
    spec = APPS[app]
    headers = _flutterzon_headers() if app == "flutterzon" else {}
    url = spec["base"] + spec["path"]
    first = httpx.get(url, headers=headers, timeout=10.0)
    if first.status_code != 200:
        raise RuntimeError(f"{app}: probe URL returned HTTP {first.status_code}")
    items = _item_count(first.json())
    if not items:  # comparing an empty response would be meaningless
        raise RuntimeError(f"{app}: product list is empty; seed test data first (livelab/probe/seed_myntra.js)")
    steps = []
    for rps in levels:
        step = _step(url, headers, float(rps), seconds)
        steps.append({**step, "items": items})
        if not step["meets_slo"] or step["client_saturated"]:
            break  # abort: never push a violating app, or past what the prober can send
        time.sleep(1.0)
    return steps


def _item_count(body: Any) -> int:
    return len(body) if isinstance(body, list) else len(body.get("products") or [])


def run(repeats: int = 2) -> dict[str, Any]:
    runs: dict[str, list[dict[str, Any]]] = {a: [] for a in APPS}
    for _ in range(repeats):
        for app in APPS:  # alternate apps so slow drift on the machine hits both
            steps = probe(app)
            runs[app].append({"steps": steps, "bound": bound(steps)})
            time.sleep(15.0)  # let queued work drain before the next run
    comparisons = [
        dict(zip(("verdict", "why"), verdict(s["bound"], t["bound"]), strict=True))
        for s, t in zip(runs["flutterzon"], runs["myntra"], strict=True)
    ]
    names = {c["verdict"] for c in comparisons}
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=BASE_DIR, capture_output=True, text=True).stdout.strip()
    result = {
        "label": "validated on testbed (local, single backend per app, read-only product listing)",
        "slo": {"p95_ms": SLO_P95_MS, "error_pct": SLO_ERROR_PCT},
        "step_seconds": STEP_SECONDS,
        "created_at": time.time(),
        "git_commit": commit,
        "apps": {a: {**APPS[a], "runs": runs[a]} for a in APPS},
        "comparisons": comparisons,
        "overall": names.pop() if len(names) == 1 else "unstable: repeats disagree",
    }
    OUT_FILE.write_text(json.dumps(result, indent=1))
    return result


def run_isolated(timeout: float = 900.0) -> dict[str, Any]:
    """Runs the probe in a clean interpreter so the caller's event loop and logging cannot skew it."""
    command = [sys.executable, "-m", "storefront.transfer"]
    if shutil.which("caffeinate"):  # macOS: keep the machine awake while measuring
        command = ["caffeinate", "-dims", *command]
    done = subprocess.run(command, cwd=BASE_DIR, capture_output=True, text=True, timeout=timeout)
    if done.returncode != 0:
        raise RuntimeError((done.stderr.strip().splitlines() or ["probe failed"])[-1][-300:])
    return json.loads(OUT_FILE.read_text())


def main() -> None:
    result = run()
    print(result["overall"], json.dumps(result["comparisons"]))
    for name, app in result["apps"].items():
        for r in app["runs"]:
            rows = [(s["offered_rps"], s["p95_ms"], s["error_pct"], s["client_saturated"]) for s in r["steps"]]
            print(name, r["bound"], rows)


if __name__ == "__main__":
    main()

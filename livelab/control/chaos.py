"""Chaos actions for the local Flutterzon testbed (resilience / crash testing).

Deliberately crash backend processes to watch the system degrade and recover. For the
local testbed only (processes in .flutterzon_pids.json); under Docker the replicas knob
is the equivalent. Every action is admin-token gated at the HTTP layer and logged.

- kill_one : SIGKILL one backend process (partial outage; the proxy routes around it if
             retries / circuit breaker are on, else ~1/N of requests fail until recover).
- kill_all : SIGKILL every backend (full outage; the website cannot reach the API).
- recover  : restart the backends to `replicas` via the runner (never re-seeds data).

A killed process stays dead until recover: the runner's own supervisor does not respawn it.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from typing import Any

from livelab.control.actuators import BASE_DIR, RUNNER, backend_pids


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def kill(which: str) -> dict[str, Any]:
    pids = [p for p in backend_pids() if _alive(p)]
    if not pids:
        return {"killed": [], "note": "no live local backends (already down, or running under Docker)"}
    targets = pids if which == "kill_all" else pids[-1:]
    killed = []
    for p in targets:
        try:
            os.kill(p, signal.SIGKILL)
            killed.append(p)
        except (ProcessLookupError, PermissionError):
            pass
    return {"killed": killed, "remaining_alive": [p for p in pids if p not in killed]}


def recover(replicas: int, timeout_s: float = 180.0) -> dict[str, Any]:
    res = subprocess.run([sys.executable, str(RUNNER), "scale", "--replicas", str(int(replicas))],
                         capture_output=True, text=True, timeout=timeout_s, cwd=str(BASE_DIR))
    if res.returncode != 0:
        raise RuntimeError(f"recover failed: {res.stderr.strip()[-300:]}")
    return {"recovered_replicas": int(replicas), "backends": backend_pids()}

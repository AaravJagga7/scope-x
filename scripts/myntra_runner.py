#!/usr/bin/env python3
"""Launch / stop the Myntra clone backend(s) for SCOPE-X monitoring (second website).

Mirrors scripts/flutterzon_runner.py but simpler: no reverse proxy — Prometheus scrapes the
backends directly. Each instance exposes /metrics and /health (service=myntra-backend).

    python scripts/myntra_runner.py up [--replicas 2]
    python scripts/myntra_runner.py down
    python scripts/myntra_runner.py status
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
MYNTRA_DIR = BASE_DIR / "MyntraClone"
ENTRY = MYNTRA_DIR / "backend" / "services.js"
PID_FILE = BASE_DIR / ".myntra_pids.json"
TARGETS_FILE = BASE_DIR / ".livelab" / "prom_targets" / "myntra.json"
BASE_PORT = int(os.getenv("MYNTRA_BASE_PORT", "8205"))
DB_URI = os.getenv("MYNTRA_DB_URI", "mongodb://127.0.0.1:27017/myntra")


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", port)) == 0


def mongo_up() -> bool:
    return port_in_use(27017)


def write_targets(ports: list[int]) -> None:
    TARGETS_FILE.parent.mkdir(parents=True, exist_ok=True)
    TARGETS_FILE.write_text(json.dumps([{"targets": [f"127.0.0.1:{p}" for p in ports], "labels": {}}], indent=1) + "\n")


def load_pids() -> dict:
    try:
        return json.loads(PID_FILE.read_text())
    except (OSError, ValueError):
        return {"backends": []}


def healthy(port: int, timeout: float = 20.0) -> bool:
    import urllib.request
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                if json.load(r).get("database") == "connected":
                    return True
        except Exception:
            time.sleep(0.4)
    return False


def start_instance(port: int) -> int:
    env = os.environ.copy()
    env.update({"PORT": str(port), "DB_URI": DB_URI, "NODE_ENV": "development",
                "SCOPEX_SERVICE": "myntra-backend", "DB_POOL_SIZE": os.getenv("DB_POOL_SIZE", "10")})
    log = open(BASE_DIR / f".myntra_{port}.log", "w")  # noqa: SIM115
    proc = subprocess.Popen(["node", str(ENTRY)], cwd=str(MYNTRA_DIR), env=env, stdout=log,
                            stderr=subprocess.STDOUT, start_new_session=True)
    return proc.pid


def up(args: argparse.Namespace) -> int:
    if not ENTRY.exists():
        print(f"Myntra backend not found at {ENTRY}")
        return 1
    if not mongo_up():
        print("MongoDB is not running on :27017 — start it first (brew services start mongodb-community).")
        return 1
    down(args)  # clean slate
    if not (MYNTRA_DIR / "node_modules").exists():
        print("  installing Myntra backend deps (npm install)…")
        subprocess.run(["npm", "install", "--no-audit", "--no-fund", "--loglevel=error"], cwd=str(MYNTRA_DIR), check=True)
    ports = [BASE_PORT + i for i in range(max(1, args.replicas))]
    backends = []
    for p in ports:
        print(f"  → starting Myntra backend on :{p}")
        pid = start_instance(p)
        backends.append({"port": p, "pid": pid})
        time.sleep(0.5)
    PID_FILE.write_text(json.dumps({"backends": backends}, indent=2))
    write_targets(ports)
    ok = all(healthy(p) for p in ports)
    print(f"✓ Myntra {'ready' if ok else 'started (health check slow)'} — {len(ports)} backend(s): {ports}")
    print("  Prometheus target file:", TARGETS_FILE)
    return 0 if ok else 1


def down(_args: argparse.Namespace) -> int:
    for b in load_pids().get("backends", []):
        try:
            os.killpg(os.getpgid(int(b["pid"])), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, KeyError, ValueError):
            try:
                os.kill(int(b["pid"]), signal.SIGTERM)
            except (ProcessLookupError, PermissionError, KeyError, ValueError):
                pass
    subprocess.run(["pkill", "-f", "MyntraClone/backend/services.js"], capture_output=True)
    PID_FILE.unlink(missing_ok=True)
    write_targets([])
    return 0


def status(_args: argparse.Namespace) -> int:
    for b in load_pids().get("backends", []):
        p = b["port"]
        print(f"  :{p}  {'up' if port_in_use(p) else 'down'}  http://127.0.0.1:{p}/metrics")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["up", "down", "scale", "status"])
    ap.add_argument("--replicas", type=int, default=2)
    a = ap.parse_args()
    sys.exit({"up": up, "scale": up, "down": down, "status": status}[a.command](a))


if __name__ == "__main__":
    main()

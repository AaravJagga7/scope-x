#!/usr/bin/env python3
"""Launch / stop / inspect the whole SCOPE-X Live Lab stack with one command.

    python scripts/livelab_stack.py up [--replicas 3] [--open]   # or: make livelab-up
    python scripts/livelab_stack.py down                         #     make livelab-down
    python scripts/livelab_stack.py restart [--open]             #     make livelab-restart
    python scripts/livelab_stack.py status                       #     make livelab-status

Start order (each waits for its health check): MongoDB (started if needed, never stopped) ->
Flutterzon backends :8105.. + proxy :8000 -> control API :8090 (reads the running replica count
and heap cap as its baseline) -> load generator :8092 ->
Prometheus :9091 -> monitor :8093 -> Constraint Lab :8010 -> Flutterzon web :5173.

Safety: Flutterzon is started WITHOUT re-seeding when its database already has products.
A process is only stopped if its command line matches the service it should be, so nothing
else that happens to use one of these ports is touched.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
LOGS = BASE / ".livelab" / "logs"
PY = str(BASE / ".venv" / "bin" / "python") if (BASE / ".venv" / "bin" / "python").exists() else sys.executable
RUNNER = BASE / "scripts" / "flutterzon_runner.py"
MYNTRA_RUNNER = BASE / "scripts" / "myntra_runner.py"
WEB_DIR = BASE / "amazon-clone" / "flutterzon-web"


@dataclass
class Service:
    name: str
    port: int
    health: str                    # URL path checked for HTTP 200
    cmd: list[str] = field(default_factory=list)
    match: tuple[str, ...] = ()    # substrings that must appear in the listener's command line to stop it
    url: str = ""
    note: str = ""
    timeout: float = 30.0


SERVICES = [
    Service("flutterzon", 8000, "/health", [], ("livelab/proxy.py",), "http://127.0.0.1:8000/health",
            "proxy + backends (runner)", 90.0),
    Service("myntra", 8205, "/health", [], ("MyntraClone/backend/services.js",), "http://127.0.0.1:8205/metrics",
            "2nd monitored website (Myntra, runner)", 90.0),
    Service("control", 8090, "/control/health", [PY, "-m", "livelab.control", "--port", "8090"],
            ("livelab.control",), "http://127.0.0.1:8090/docs", "constraints + event log"),
    Service("load", 8092, "/load/health", [PY, "-m", "livelab.load", "--port", "8092"],
            ("livelab.load",), "http://127.0.0.1:8092/load/snapshot", "load generator"),
    Service("prometheus", 9091, "/-/ready",
            ["prometheus", "--config.file=livelab/monitor/prometheus.local.yml", "--web.listen-address=127.0.0.1:9091",
             "--storage.tsdb.path=data/livelab/prometheus", "--storage.tsdb.retention.time=2d", "--web.enable-lifecycle"],
            ("prometheus", "prometheus.local.yml"), "http://127.0.0.1:9091/targets", "metrics store"),
    Service("monitor", 8093, "/api/health", [PY, "-m", "livelab.monitor", "--port", "8093"],
            ("livelab.monitor",), "http://127.0.0.1:8093/api/snapshot", "SLO / bottleneck API"),
    Service("lab", 8010, "/api/testbed", [PY, "-m", "storefront", "--port", "8010"],
            ("storefront",), "http://127.0.0.1:8010/#/live", "SCOPE-X Constraint Lab (dashboard)", 90.0),
    Service("web", 5173, "/", ["npm", "run", "dev", "--", "--port", "5173", "--host", "0.0.0.0", "--strictPort"],
            ("vite",), "http://127.0.0.1:5173/", "Flutterzon website (live API)"),
]
BY_NAME = {s.name: s for s in SERVICES}


# ── helpers ──────────────────────────────────────────────────────────────────
def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def healthy(svc: Service) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{svc.port}{svc.health}", timeout=2) as r:
            if r.status != 200:
                return False
            if svc.name == "lab":
                return json.load(r).get("state") == "running"
            return True
    except Exception:
        return False


def listener_pids(port: int) -> list[int]:
    out = subprocess.run(["lsof", f"-tiTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True).stdout
    return sorted({int(x) for x in out.split()})


def cmdline(pid: int) -> str:
    return subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()


def stop_pid(pid: int, grace: float = 15.0) -> bool:
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    end = time.time() + grace
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.2)
    try:
        os.kill(pid, signal.SIGKILL)  # stuck process (e.g. ignored SIGTERM)
    except ProcessLookupError:
        pass
    return True


def wait_healthy(svc: Service) -> bool:
    end = time.time() + svc.timeout
    while time.time() < end:
        if healthy(svc):
            return True
        time.sleep(0.5)
    return False


def flutterzon_has_data() -> bool:
    try:
        out = subprocess.run(["node", str(BASE / "livelab" / "load" / "testdata.js"), "status"], capture_output=True,
                             text=True, timeout=30).stdout
        return json.loads(out.strip().splitlines()[-1]).get("real_products", 0) > 0
    except Exception:
        return False


# ── up / down ────────────────────────────────────────────────────────────────
def start(svc: Service, replicas: int) -> str:
    if healthy(svc):
        return "already running"
    LOGS.mkdir(parents=True, exist_ok=True)
    log = open(LOGS / f"{svc.name}.log", "a")  # noqa: SIM115 - owned by the child
    if svc.name == "flutterzon":
        sub = "scale" if flutterzon_has_data() else "up"   # scale = restart without re-seeding
        res = subprocess.run([PY, str(RUNNER), sub, "--replicas", str(replicas)], cwd=BASE, stdout=log,
                             stderr=subprocess.STDOUT, timeout=180)
        if res.returncode != 0:
            return f"FAILED (runner {sub} exited {res.returncode}; see {LOGS / 'flutterzon.log'})"
        return ("started (existing data kept)" if sub == "scale" else "started (database was empty: seeded)") \
            if wait_healthy(svc) else "FAILED health check"
    if svc.name == "myntra":
        res = subprocess.run([PY, str(MYNTRA_RUNNER), "up", "--replicas", "2"], cwd=BASE, stdout=log,
                             stderr=subprocess.STDOUT, timeout=180)
        if res.returncode != 0:
            return f"FAILED (myntra runner exited {res.returncode}; see {LOGS / 'myntra.log'})"
        return "started" if wait_healthy(svc) else "FAILED health check"
    if svc.name == "prometheus":
        if not shutil.which("prometheus"):
            return "SKIPPED (prometheus not installed: brew install prometheus)"
        subprocess.run([PY, "-m", "livelab.monitor.targets"], cwd=BASE, capture_output=True)
    if svc.name == "web" and not (WEB_DIR / "node_modules").exists():
        subprocess.run(["npm", "install"], cwd=WEB_DIR, stdout=log, stderr=subprocess.STDOUT)
    if port_open(svc.port):
        return f"FAILED (port {svc.port} is used by something else: {cmdline(listener_pids(svc.port)[0])[:60]})"
    subprocess.Popen(svc.cmd, cwd=WEB_DIR if svc.name == "web" else BASE, stdout=log, stderr=subprocess.STDOUT,
                     start_new_session=True, env=os.environ.copy())
    return "started" if wait_healthy(svc) else f"FAILED health check (see {LOGS / (svc.name + '.log')})"


def stop(svc: Service) -> str:
    if svc.name == "myntra":
        if not port_open(8205):
            return "not running"
        subprocess.run([PY, str(MYNTRA_RUNNER), "down"], cwd=BASE, capture_output=True, timeout=60)
        return "stopped"
    if svc.name == "flutterzon":
        if not port_open(8000):
            return "not running"
        subprocess.run([PY, str(RUNNER), "down"], cwd=BASE, capture_output=True, timeout=60)
        return "stopped"
    pids = listener_pids(svc.port)
    if not pids:
        return "not running"
    mine = [p for p in pids if all(m in cmdline(p) for m in svc.match[:1]) and any(m in cmdline(p) for m in svc.match)]
    if not mine:
        return f"left alone (port {svc.port} is used by: {cmdline(pids[0])[:60]})"
    for p in mine:
        stop_pid(p)
    if svc.name == "lab":  # the Lab stops its own six services on shutdown; make sure they're gone
        for port in range(8001, 8007):
            for p in listener_pids(port):
                if "services." in cmdline(p) and "uvicorn" in cmdline(p):
                    stop_pid(p, grace=5)
    return "stopped"


def ensure_mongodb() -> str:
    if port_open(27017):
        return "running"
    for cmd in (["brew", "services", "start", "mongodb-community"],):
        subprocess.run(cmd, capture_output=True)
    for _ in range(20):
        if port_open(27017):
            return "started"
        time.sleep(0.5)
    return "NOT RUNNING (start MongoDB, then retry)"


def resume_backends() -> None:
    """Undo any CPU-throttle stop left behind by a control API that died mid-period."""
    try:
        for b in json.loads((BASE / ".flutterzon_pids.json").read_text()).get("backends", []):
            try:
                os.kill(int(b["pid"]), signal.SIGCONT)
            except (ProcessLookupError, PermissionError):
                pass
    except (OSError, ValueError):
        pass


def cmd_up(args: argparse.Namespace) -> int:
    resume_backends()
    print(f"  {'mongodb':11s} :27017  {ensure_mongodb()}")
    failed = 0
    for svc in SERVICES:
        if svc.name == "web" and args.no_web:
            continue
        r = start(svc, args.replicas)
        failed += r.startswith("FAILED")
        print(f"  {svc.name:11s} :{svc.port:<5d}  {r}")
    cmd_status(args)
    if args.open and not failed:
        for u in (BY_NAME["lab"].url, BY_NAME["web"].url):
            webbrowser.open(u)
    return 1 if failed else 0


def cmd_down(_args: argparse.Namespace) -> int:
    resume_backends()
    for svc in reversed(SERVICES):
        print(f"  {svc.name:11s} :{svc.port:<5d}  {stop(svc)}")
    print("  mongodb     :27017  left running (holds your data)")
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    print("\n  service      port   health   url")
    for svc in SERVICES:
        print(f"  {svc.name:11s} {svc.port:<6d} {'up' if healthy(svc) else 'DOWN':8s} {svc.url}   ({svc.note})")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["up", "down", "restart", "status"])
    ap.add_argument("--replicas", type=int, default=3)
    ap.add_argument("--open", action="store_true", help="open the Lab and the website in the browser")
    ap.add_argument("--no-web", action="store_true", help="don't start the Flutterzon website")
    a = ap.parse_args()
    if a.command == "restart":
        cmd_down(a)
        sys.exit(cmd_up(a))
    sys.exit({"up": cmd_up, "down": cmd_down, "status": cmd_status}[a.command](a))


if __name__ == "__main__":
    main()

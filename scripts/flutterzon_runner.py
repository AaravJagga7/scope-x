#!/usr/bin/env python3
"""Process & Container Orchestrator for Flutterzon (SCOPE-X Task F2).

Supports starting, stopping, scaling, and seeding Flutterzon services
via Docker Compose (when available) or isolated local daemon processes.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
SERVER_DIR = BASE_DIR / "amazon-clone" / "flutterzon_bloc" / "server"
COMPOSE_FILE = BASE_DIR / "docker-compose.flutterzon.yml"
PID_FILE = BASE_DIR / ".flutterzon_pids.json"
SEED_SCRIPT = BASE_DIR / "scripts" / "seed_flutterzon.js"
# Live Lab control plane (Task F4): backends and proxy read the admin token from this
# file to fetch knob values from livelab/control. No file -> faults stay at baseline.
LIVELAB_TOKEN_FILE = BASE_DIR / ".livelab" / "admin_token"
# Backends listen on 8105, 8106, ... so they never collide with the SCOPE-X Python
# microservices (8001-8006) used by the Constraint Lab (storefront/).
BACKEND_BASE_PORT = int(os.getenv("FLUTTERZON_BACKEND_BASE_PORT", "8105"))


def heap_flag() -> list[str]:
    """Live Lab memory knob: FLUTTERZON_NODE_HEAP_MB caps the V8 heap (visible in `ps`)."""
    mb = os.getenv("FLUTTERZON_NODE_HEAP_MB", "").strip()
    return [f"--max-old-space-size={int(mb)}"] if mb.isdigit() and int(mb) < 4096 else []


def livelab_env(env: dict[str, str]) -> dict[str, str]:
    """Adds Live Lab control-plane settings unless the caller already set them."""
    env.setdefault("SCOPEX_ADMIN_TOKEN_FILE", str(LIVELAB_TOKEN_FILE))
    env.setdefault("SCOPEX_CONTROL_URL", "http://127.0.0.1:8090")
    return env


def is_docker_available() -> bool:
    """Checks whether Docker CLI and daemon are operational."""
    if not shutil.which("docker"):
        return False
    try:
        res = subprocess.run(
            ["docker", "info"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
        return res.returncode == 0
    except Exception:
        return False


def is_port_in_use(port: int) -> bool:
    """Checks if a TCP port is currently listening."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def ensure_mongodb_running() -> bool:
    """Ensures local mongod daemon is running on port 27017."""
    if is_port_in_use(27017):
        return True

    print("  → Starting local MongoDB service...")
    try:
        # Try brew services first
        subprocess.run(
            ["brew", "services", "start", "mongodb-community"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5.0,
        )
    except Exception:
        pass

    if is_port_in_use(27017):
        return True

    # Fallback to direct mongod --fork
    if shutil.which("mongod"):
        db_path = Path("/opt/homebrew/var/mongodb")
        log_path = Path("/opt/homebrew/var/log/mongodb/mongo.log")
        db_path.mkdir(parents=True, exist_ok=True)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.run(
                [
                    "mongod",
                    "--dbpath",
                    str(db_path),
                    "--logpath",
                    str(log_path),
                    "--fork",
                ],
                check=True,
                timeout=10.0,
            )
            time.sleep(1.0)
            return is_port_in_use(27017)
        except Exception as e:
            print(f"  ⚠ Failed to start mongod directly: {e}")

    return is_port_in_use(27017)


def seed_database() -> bool:
    """Runs the realistic data seeder script."""
    print("  → Seeding database with 540 products, users, and orders...")
    try:
        subprocess.run(["node", str(SEED_SCRIPT)], check=True, cwd=str(BASE_DIR))
        return True
    except Exception as e:
        print(f"  ❌ Seeding failed: {e}")
        return False


def write_prometheus_targets(ports: list[int]) -> None:
    """Keep the Live Lab Prometheus file_sd list in sync (livelab/monitor/prometheus.local.yml)."""
    path = BASE_DIR / ".livelab" / "prom_targets" / "flutterzon.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([{"targets": [f"127.0.0.1:{p}" for p in ports], "labels": {}}], indent=1) + "\n")
    except OSError as exc:
        print(f"  ⚠ could not write Prometheus targets: {exc}")


def load_pids() -> dict[str, Any]:
    """Reads saved process PIDs."""
    if PID_FILE.exists():
        try:
            with open(PID_FILE) as fp:
                return json.load(fp)
        except Exception:
            pass
    return {"proxy_pid": None, "backends": []}


def save_pids(data: dict[str, Any]) -> None:
    """Persists active process PIDs."""
    with open(PID_FILE, "w") as fp:
        json.dump(data, fp, indent=2)


def start_backend_instance(port: int) -> int:
    """Spawns a Flutterzon Node.js backend on the specified internal port."""
    env = os.environ.copy()
    env["PORT"] = str(port)
    env["MONGODB_URI"] = "mongodb://127.0.0.1:27017/flutterzon"
    env["DB_POOL_SIZE"] = "10"
    env["JWT_SECRET"] = "passwordKey"
    livelab_env(env)

    log_path = BASE_DIR / f".backend_{port}.log"
    log_file = open(log_path, "w")
    proc = subprocess.Popen(
        ["node", *heap_flag(), "index.js"],
        cwd=str(SERVER_DIR),
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    return proc.pid


def start_proxy(port: int, backend_ports: list[int]) -> int:
    """Spawns the Python Livelab reverse proxy on host port 8000."""
    proxy_script = BASE_DIR / "livelab" / "proxy.py"
    ports_str = ",".join(str(p) for p in backend_ports)

    log_path = BASE_DIR / ".proxy_8000.log"
    log_file = open(log_path, "w")
    proc = subprocess.Popen(
        [sys.executable, str(proxy_script), str(port), ports_str],
        cwd=str(BASE_DIR),
        env=livelab_env(os.environ.copy()),
        stdout=log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    return proc.pid


def stop_local_stack() -> None:
    """Kills running local proxy and backend processes."""
    pids_data = load_pids()
    proxy_pid = pids_data.get("proxy_pid")
    if proxy_pid:
        try:
            os.kill(proxy_pid, 9)
        except OSError:
            pass

    for b in pids_data.get("backends", []):
        b_pid = b.get("pid")
        if b_pid:
            try:
                os.kill(b_pid, 9)
            except OSError:
                pass

    PID_FILE.unlink(missing_ok=True)

    # Clean any lingering node processes matching index.js on ports 8000..8015
    subprocess.run(
        ["pkill", "-f", "node index.js"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    subprocess.run(
        ["pkill", "-f", "livelab/proxy.py"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def up_cmd(replicas: int = 1, seed: bool = True) -> None:
    """Starts the complete stack (Docker Compose or Local Process Stack).

    ``seed=False`` keeps existing data (used by ``scale``; seeding wipes all users,
    products and orders).
    """
    print("================================================================")
    print("               STARTING FLUTTERZON STACK                        ")
    print("================================================================")

    if is_docker_available():
        print("  ✓ Docker detected. Starting stack via Docker Compose...")
        cmd = [
            "docker",
            "compose",
            "-f",
            str(COMPOSE_FILE),
            "up",
            "-d",
            "--scale",
            f"backend={replicas}",
        ]
        subprocess.run(cmd, check=True)
        time.sleep(3.0)
        if seed:
            seed_database()
        print(f"\n✓ Flutterzon is live via Docker Compose with {replicas} replicas!")
        print("  Proxy URL: http://localhost:8000")
        return

    print("  ⚠ Docker daemon not active; launching isolated local processes...")
    stop_local_stack()

    if not ensure_mongodb_running():
        print("  ❌ Could not connect to or start MongoDB on port 27017!")
        sys.exit(1)
    print("  ✓ MongoDB operational on port 27017.")

    if seed:
        seed_database()

    backend_ports = [BACKEND_BASE_PORT + i for i in range(replicas)]
    backends_info = []

    for p in backend_ports:
        print(f"  → Starting Flutterzon backend instance on port {p}...")
        pid = start_backend_instance(p)
        backends_info.append({"port": p, "pid": pid})
        time.sleep(0.5)

    print("  → Starting SCOPE-X Reverse Proxy & Load Balancer on port 8000...")
    proxy_pid = start_proxy(8000, backend_ports)

    save_pids({"proxy_pid": proxy_pid, "backends": backends_info})
    write_prometheus_targets(backend_ports)

    # Verify readiness
    time.sleep(1.0)
    for _ in range(10):
        try:
            with urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=1.0) as resp:
                if resp.status == 200:
                    break
        except Exception:
            time.sleep(0.5)

    print("\n================================================================")
    print(f"✓ Flutterzon is ready with {replicas} backend replica(s) behind proxy!")
    print("  Public Endpoint:  http://localhost:8000")
    print("  Health Status:    http://localhost:8000/health")
    print("  Default User:     user@email.com / 123456")
    print("  Admin User:       admin@email.com / 123456")
    print("================================================================\n")


def down_cmd() -> None:
    """Stops the stack."""
    print("Stopping Flutterzon stack...")
    if is_docker_available():
        subprocess.run(
            ["docker", "compose", "-f", str(COMPOSE_FILE), "down"], check=True
        )
        print("✓ Docker Compose stack stopped.")
        return

    stop_local_stack()
    print("✓ Local Flutterzon processes stopped.")


def scale_cmd(replicas: int) -> None:
    """Scales backend replicas behind the reverse proxy."""
    if replicas < 1:
        print("Replicas must be at least 1.")
        sys.exit(1)

    print(f"Scaling Flutterzon backend to {replicas} replicas...")

    if is_docker_available():
        cmd = [
            "docker",
            "compose",
            "-f",
            str(COMPOSE_FILE),
            "up",
            "-d",
            "--scale",
            f"backend={replicas}",
        ]
        subprocess.run(cmd, check=True)
        print(f"✓ Docker Compose scaled backend to {replicas} replicas.")
        return

    # Scale local processes (restarts backends + proxy; never re-seeds the database)
    up_cmd(replicas=replicas, seed=False)


def status_cmd() -> None:
    """Checks the health and status of the running services."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            print("================================================================")
            print("            FLUTTERZON STACK STATUS                             ")
            print("================================================================")
            print(f"Status:       {data.get('status', 'unknown')}")
            print(f"Replicas:     {data.get('replicas', 1)}")
            print(f"Backends:     {data.get('backends', [])}")
            print("Endpoint:     http://localhost:8000")
            print("================================================================")
    except Exception as e:
        print(f"Flutterzon proxy is not reachable at http://localhost:8000 ({e})")


def main() -> None:
    parser = argparse.ArgumentParser(description="Flutterzon Stack Controller")
    subparsers = parser.add_subparsers(dest="command")

    up_parser = subparsers.add_parser("up", help="Start MongoDB, backend, and proxy")
    up_parser.add_argument("--replicas", type=int, default=1, help="Number of backend replicas")

    subparsers.add_parser("down", help="Stop all Flutterzon services")

    scale_parser = subparsers.add_parser("scale", help="Scale backend replicas")
    scale_parser.add_argument(
        "--replicas", type=int, required=True, help="Number of replicas"
    )

    subparsers.add_parser("reset-data", help="Re-seed MongoDB with realistic data")
    subparsers.add_parser("status", help="Check stack health")

    args = parser.parse_args()

    if args.command == "up":
        up_cmd(replicas=args.replicas)
    elif args.command == "down":
        down_cmd()
    elif args.command == "scale":
        scale_cmd(replicas=args.replicas)
    elif args.command == "reset-data":
        seed_database()
    elif args.command == "status":
        status_cmd()
    else:
        parser.print_help()


if __name__ == "__main__":
    main()

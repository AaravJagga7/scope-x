"""Infrastructure actuators (Task F4): replicas, CPU and memory limits.

With Docker Compose they change the backend containers. Without Docker (this machine)
they act on the local backend processes listed in .flutterzon_pids.json:
- replicas: the runner restarts backends + proxy (never re-seeds data);
- CPU: LocalCpuThrottler enforces a per-100 ms CPU-time quota like a cgroup CFS quota
  (SIGSTOP once the quota is used, SIGCONT at the next period), instant, no restart;
- memory: backends restart with node --max-old-space-size (a V8 heap cap, not RSS).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Protocol

BASE_DIR = Path(__file__).resolve().parents[2]
COMPOSE_FILE = BASE_DIR / "docker-compose.flutterzon.yml"
OVERRIDE_FILE = BASE_DIR / ".livelab" / "compose.resources.override.yml"
RUNNER = BASE_DIR / "scripts" / "flutterzon_runner.py"
PIDS_FILE = BASE_DIR / ".flutterzon_pids.json"
NO_CPU_LIMIT = 4.0
NO_HEAP_CAP = 4096


def backend_pids() -> list[int]:
    try:
        return [int(b["pid"]) for b in json.loads(PIDS_FILE.read_text()).get("backends", [])]
    except Exception:
        return []


def observed_heap_mb() -> int | None:
    """Heap cap the running backends were started with (from their command line), if any."""
    for pid in backend_pids():
        out = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
        m = re.search(r"--max-old-space-size=(\d+)", out)
        if m:
            return int(m.group(1))
    return None


class LocalCpuThrottler:
    """CPU quota for the local backend processes, like a cgroup CFS quota: every 100 ms period
    each process may use `cores` x 100 ms of CPU time; once it has, it is paused (SIGSTOP) until
    the period ends, then resumed (SIGCONT). A process that stays under its quota is never paused.
    CPU time is read with psutil every 2 ms. Processes are always resumed when the limit is
    lifted, on shutdown, and on start-up (in case a previous control API died mid-period)."""

    PERIOD_S = 0.1
    POLL_S = 0.002

    def __init__(self) -> None:
        self.limit: float | None = None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.throttled_periods = 0
        self.resume_all()

    def set_limit(self, cores: float) -> str:
        with self._lock:
            self.limit = None if cores >= 1.0 else max(0.05, float(cores))
        if self.limit is None:
            self.resume_all()
            return "no CPU limit (backends run freely)"
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, daemon=True, name="cpu-quota")
            self._thread.start()
        return (f"CPU quota {self.limit:g} core per backend: {self.limit * self.PERIOD_S * 1000:.0f} ms of CPU "
                f"per {self.PERIOD_S * 1000:.0f} ms, paused once used up")

    @staticmethod
    def _signal(pids: list[int], sig: int) -> None:
        for p in pids:
            try:
                os.kill(p, sig)
            except (ProcessLookupError, PermissionError):
                pass

    def _loop(self) -> None:
        import psutil  # installed with locust

        procs: dict[int, psutil.Process] = {}
        while self.limit is not None:
            lim = self.limit
            pids = backend_pids()
            for pid in list(procs):
                if pid not in pids:
                    procs.pop(pid)
            for pid in pids:
                if pid not in procs:
                    try:
                        procs[pid] = psutil.Process(pid)
                    except psutil.Error:
                        pass
            start = time.monotonic()
            end = start + self.PERIOD_S
            quota = lim * self.PERIOD_S

            def cpu(pr: psutil.Process) -> float | None:
                try:
                    t = pr.cpu_times()
                    return t.user + t.system
                except psutil.Error:
                    return None

            base = {pid: cpu(pr) for pid, pr in procs.items()}
            stopped: set[int] = set()
            while time.monotonic() < end and self.limit is not None:
                for pid, pr in procs.items():
                    if pid in stopped or base.get(pid) is None:
                        continue
                    used = cpu(pr)
                    if used is not None and used - base[pid] >= quota:
                        self._signal([pid], signal.SIGSTOP)
                        stopped.add(pid)
                        self.throttled_periods += 1
                time.sleep(self.POLL_S)
            self._signal(list(stopped), signal.SIGCONT)
        self.resume_all()

    def resume_all(self) -> None:
        self._signal(backend_pids(), signal.SIGCONT)

    def stop(self) -> None:
        with self._lock:
            self.limit = None
        if self._thread is not None:
            self._thread.join(timeout=1)
        self.resume_all()


class NotAvailable(RuntimeError):
    """The knob cannot be applied in this environment."""


class Actuator(Protocol):
    def apply(self, param: str, value: float, state: dict[str, float]) -> str: ...


def docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=3).returncode == 0
    except Exception:
        return False


class SystemActuator:
    """Applies infra knobs to the real local environment."""

    def __init__(self, timeout_s: float = 180.0) -> None:
        self.timeout_s = timeout_s
        self.cpu = LocalCpuThrottler()

    def _run(self, cmd: list[str]) -> str:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout_s, cwd=str(BASE_DIR))
        if res.returncode != 0:
            raise RuntimeError(f"{' '.join(cmd[:4])}… failed ({res.returncode}): {res.stderr.strip()[-400:]}")
        return (res.stdout.strip().splitlines() or [""])[-1]

    def apply(self, param: str, value: float, state: dict[str, float]) -> str:
        if param == "replicas":
            n = int(value)
            if docker_available():
                return self._run(self._compose_cmd(state) + ["up", "-d", "--no-recreate", "--scale", f"backend={n}"])
            return self._runner_scale(n, int(state.get("backend_memory_limit_mb", NO_HEAP_CAP)))
        if param in ("backend_cpu_limit", "backend_memory_limit_mb") and not docker_available():
            if not backend_pids():
                raise NotAvailable("no local Flutterzon backends are running (start them with make livelab-up)")
            if param == "backend_cpu_limit":
                return self.cpu.set_limit(float(value))
            mb = int(value)
            self._runner_scale(len(backend_pids()) or int(state.get("replicas", 1)), mb)
            return f"backends restarted with {'heap cap ' + str(mb) + ' MiB' if mb < NO_HEAP_CAP else 'no heap cap'}"
        if param in ("backend_cpu_limit", "backend_memory_limit_mb"):
            self._write_override(state)
            n = int(state.get("replicas", 1))
            return self._run(self._compose_cmd(state) + ["up", "-d", "--scale", f"backend={n}", "backend"])
        raise NotAvailable(f"no actuator for {param}")

    def _runner_scale(self, replicas: int, heap_mb: int) -> str:
        """Restart the local backends (never re-seeds), keeping the current heap cap.
        The CPU throttler follows the new PIDs automatically (it re-reads the PID file each period)."""
        env = os.environ.copy()
        if heap_mb < NO_HEAP_CAP:
            env["FLUTTERZON_NODE_HEAP_MB"] = str(heap_mb)
        else:
            env.pop("FLUTTERZON_NODE_HEAP_MB", None)
        res = subprocess.run([sys.executable, str(RUNNER), "scale", "--replicas", str(replicas)], capture_output=True,
                             text=True, timeout=self.timeout_s, cwd=str(BASE_DIR), env=env)
        if res.returncode != 0:
            raise RuntimeError(f"runner restart failed: {res.stderr.strip()[-300:]}")
        return (res.stdout.strip().splitlines() or [""])[-1]

    def shutdown(self) -> None:
        self.cpu.stop()

    @staticmethod
    def _compose_cmd(state: dict[str, float]) -> list[str]:
        cmd = ["docker", "compose", "-f", str(COMPOSE_FILE)]
        if OVERRIDE_FILE.exists():
            cmd += ["-f", str(OVERRIDE_FILE)]
        return cmd

    @staticmethod
    def _write_override(state: dict[str, float]) -> None:
        OVERRIDE_FILE.parent.mkdir(parents=True, exist_ok=True)
        cpu = float(state.get("backend_cpu_limit", NO_CPU_LIMIT))
        mem = int(state.get("backend_memory_limit_mb", NO_HEAP_CAP))
        OVERRIDE_FILE.write_text(
            "# Generated by livelab/control — backend resource limits\n"
            "services:\n  backend:\n    deploy:\n      resources:\n        limits:\n"
            f'          cpus: "{cpu}"\n          memory: {mem}M\n'
        )


class RecordingActuator:
    """Test double: records calls instead of touching processes."""

    def __init__(self, unavailable: tuple[str, ...] = ()) -> None:
        self.calls: list[tuple[str, float]] = []
        self.unavailable = unavailable

    def apply(self, param: str, value: float, state: dict[str, float]) -> str:
        if param in self.unavailable:
            raise NotAvailable(f"{param} unavailable (test)")
        self.calls.append((param, value))
        return "ok"

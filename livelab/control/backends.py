"""Read-only backend health summary for the Live Lab page.

Scrapes each running Flutterzon backend's /metrics (ports from .flutterzon_pids.json)
and returns a few real values per instance. Nothing is estimated: an instance that
cannot be scraped is reported as ``up: false`` with no numbers.
"""

from __future__ import annotations

import json
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

_LINE = re.compile(r"^([a-zA-Z_:][\w:]*)(\{[^}]*\})?\s+(\S+)$")
# port -> recent (monotonic time, cpu seconds) samples. CPU % is computed over >= 1 s of
# history so two scrapes a few ms apart (several open pages) can't produce noise.
_cpu_hist: dict[int, list[tuple[float, float]]] = {}
_CPU_MIN_WINDOW_S, _CPU_KEEP_S = 1.0, 15.0


def backend_ports(pids_file: Path) -> list[int]:
    try:
        return [int(b["port"]) for b in json.loads(pids_file.read_text()).get("backends", [])]
    except Exception:
        return []


def _parse(text: str) -> dict[str, list[tuple[str, float]]]:
    out: dict[str, list[tuple[str, float]]] = {}
    for line in text.splitlines():
        m = _LINE.match(line)
        if m:
            try:
                out.setdefault(m.group(1), []).append((m.group(2) or "", float(m.group(3))))
            except ValueError:
                pass
    return out


def _sum(d: dict[str, list[tuple[str, float]]], name: str) -> float | None:
    rows = d.get(name)
    return sum(v for _, v in rows) if rows else None


def scrape(port: int, timeout: float = 1.0) -> dict[str, Any]:
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=timeout) as r:
            d = _parse(r.read().decode())
    except Exception as exc:
        return {"port": port, "up": False, "error": str(exc)[:120]}
    cpu_s = _sum(d, "process_cpu_seconds_total")
    cpu_pct = None
    now = time.monotonic()
    if cpu_s is not None:
        hist = [h for h in _cpu_hist.get(port, []) if now - h[0] <= _CPU_KEEP_S and h[1] <= cpu_s]
        older = [h for h in hist if now - h[0] >= _CPU_MIN_WINDOW_S]
        if older:
            t_old, c_old = older[-1]  # most recent sample at least 1 s old
            cpu_pct = round(100.0 * (cpu_s - c_old) / (now - t_old), 1)
        hist.append((now, cpu_s))
        _cpu_hist[port] = hist

    def ms(name: str) -> float | None:
        v = _sum(d, name)
        return round(v * 1000, 2) if v is not None else None

    rss = _sum(d, "process_resident_memory_bytes")
    return {
        "port": port, "up": True, "scrape_ms": round((now - t0) * 1000, 1),
        "control_connected": _sum(d, "scopex_control_connected") == 1,
        "config_version": _sum(d, "scopex_control_config_version"),
        "eventloop_lag_p99_ms": ms("nodejs_eventloop_lag_p99_seconds"),
        "eventloop_lag_ms": ms("nodejs_eventloop_lag_seconds"),
        "in_flight": _sum(d, "http_requests_in_flight"),
        "db_pool_active": _sum(d, "db_pool_connections_active"),
        "db_pool_waiting": _sum(d, "db_pool_wait_queue_size"),
        "db_pool_max": _sum(d, "db_pool_max_size"),
        "db_up": _sum(d, "db_connection_up") == 1,
        "rss_mb": round(rss / 1048576, 1) if rss is not None else None,
        "cpu_pct": cpu_pct,
        "requests_total": _sum(d, "http_requests_total"),
        "orders_placed_total": _sum(d, "flutterzon_orders_placed_total"),
    }


def summary(pids_file: Path) -> dict[str, Any]:
    ports = backend_ports(pids_file)
    with ThreadPoolExecutor(max_workers=max(1, len(ports))) as ex:
        instances = list(ex.map(scrape, ports))
    return {"ts": time.time(), "instances": instances}

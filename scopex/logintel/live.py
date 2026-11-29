"""Tails the two apps' real log files and labels each new line from its fields.

No model and no network: this runs on every refresh, and nothing leaves the machine.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

from scopex.logintel import rules

ROOT = Path(__file__).resolve().parent.parent.parent
PATTERNS = (".backend_81*.log", ".myntra_82*.log")
FIRST_BYTES = 16_000  # history shown when the page opens
MAX_BYTES = 200_000  # per file per refresh; older lines are skipped beyond this
MAX_ENTRIES = 300
SLOW_MS = 500.0
PROBE_PREFIX = "scopex-probe"
_STATIC = (".js", ".css", ".png", ".jpg", ".jpeg", ".webp", ".svg", ".ico", ".json", ".woff", ".gif")


def _request(d: dict[str, Any]) -> tuple[str, str, str]:
    """(label, severity, text) for one access-log line."""
    status, ms = int(d.get("status") or 0), float(d.get("latencyMs") or 0)
    text = f"{d.get('method', '')} {d.get('path', '')} → {status} in {ms:g} ms"
    if d.get("aborted") or status == 499:
        return "client_gave_up", "warn", text
    if status >= 500:
        return "server_error", "problem", text
    known = {429: "rate_limited", 409: "stock_conflict", 401: "auth_failure", 403: "request_refused"}
    if status in known:
        return known[status], "warn", text
    if status >= 400:
        return "client_error", "warn", text
    if ms > SLOW_MS:
        return "slow_response", "problem", text
    return "normal", "ok", text


def label(raw: str, service: str) -> dict[str, Any] | None:
    """One raw log line as a labelled entry, or None for blank lines and stray fragments."""
    raw = raw.strip()
    try:
        d = json.loads(raw)
        if not isinstance(d, dict):
            raise ValueError
    except ValueError:
        hit = rules.match(raw)
        if not hit or hit == "normal":
            return None
        return {"ts": None, "service": service, "label": hit, "severity": "problem", "text": raw[:300],
                "probe": False, "static": False}
    msg = str(d.get("msg", ""))
    probe = str(d.get("requestId", "")).startswith(PROBE_PREFIX)
    if msg == "request":
        # The Lab's checkout check is a dry run without a login, so 401 is its healthy answer.
        expected = probe and d.get("status") == 401 and d.get("path") == "/api/order"
        name, severity, text = _request({**d, "status": 200} if expected else d)
    elif msg == "control_config_applied":
        params = ", ".join(
            f"{k} " + (", ".join(f"{t}={x}" for t, x in v.items()) if isinstance(v, dict) else str(v))
            for k, v in (d.get("params") or {}).items()
        ) or "all faults cleared"
        name, severity, text = "setting_changed", "change", f"settings applied: {params}"
    else:
        detail = d.get("error") or d.get("reason") or ""
        text = f"{msg.replace('_', ' ')} {detail}".strip()
        severity = {"error": "problem", "fatal": "problem", "warn": "warn"}.get(str(d.get("level")), "ok")
        hit = rules.match(f"{msg} {detail}")
        name = hit or ("database_error" if msg.startswith("db_") and severity == "problem" else
                       "normal" if severity == "ok" else "other_problem")
    path = str(d.get("path", ""))
    return {
        "ts": d.get("ts"), "service": str(d.get("service") or service), "label": name, "severity": severity,
        "text": text[:300], "probe": probe,
        "static": path.lower().endswith(_STATIC),
    }


def _service(path: Path) -> tuple[str, int]:
    port = int(path.stem.rsplit("_", 1)[-1])
    return ("myntra-backend" if "myntra" in path.name else "flutterzon-backend"), port


def _up(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.2)
        return s.connect_ex(("127.0.0.1", port)) == 0


def read(cursor: dict[str, Any] | None = None, root: Path = ROOT) -> dict[str, Any]:
    """New entries since *cursor* (file name -> byte offset), plus which backends are listening.

    Only files matching ``PATTERNS`` are ever opened; the cursor supplies offsets, never paths.
    """
    cursor = cursor or {}
    entries: list[dict[str, Any]] = []
    offsets: dict[str, int] = {}
    backends = []
    for path in sorted(p for pattern in PATTERNS for p in root.glob(pattern)):
        try:
            service, port = _service(path)
        except ValueError:
            continue
        size = path.stat().st_size
        seen = cursor.get(path.name)
        if not isinstance(seen, int) or seen < 0:
            start = max(0, size - FIRST_BYTES)
        elif seen > size:  # the file was restarted
            start = 0
        else:
            start = max(seen, size - MAX_BYTES)
        with path.open("rb") as fh:
            fh.seek(start)
            chunk = fh.read(size - start)
        end = chunk.rfind(b"\n") + 1  # keep a half-written last line for next time
        offsets[path.name] = start + end
        lines = chunk[:end].decode(errors="replace").split("\n")
        if start and start != seen:
            lines = lines[1:]  # began mid-line
        for raw in lines:
            entry = label(raw, service) if raw else None
            if entry:
                entries.append({**entry, "port": port})
        backends.append({"service": service, "port": port, "up": _up(port)})
    entries.sort(key=lambda e: e["ts"] or "")
    return {"cursor": offsets, "entries": entries[-MAX_ENTRIES:], "backends": backends}

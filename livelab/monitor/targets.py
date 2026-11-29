"""Keep Prometheus' file_sd target list in sync with the running Flutterzon backends."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
PIDS_FILE = BASE_DIR / ".flutterzon_pids.json"
TARGETS_FILE = BASE_DIR / ".livelab" / "prom_targets" / "flutterzon.json"


def backend_ports(pids_file: Path = PIDS_FILE) -> list[int]:
    try:
        return sorted(int(b["port"]) for b in json.loads(pids_file.read_text()).get("backends", []))
    except Exception:
        return []


def write_targets(ports: list[int] | None = None, path: Path = TARGETS_FILE) -> bool:
    """Write the file_sd JSON atomically; returns True if it changed."""
    ports = backend_ports() if ports is None else ports
    body = json.dumps([{"targets": [f"127.0.0.1:{p}" for p in ports], "labels": {}}], indent=1) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.read_text() == body:
            return False
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".targets-")
    with os.fdopen(fd, "w") as fh:
        fh.write(body)
    os.replace(tmp, path)
    return True


if __name__ == "__main__":
    write_targets()
    print(TARGETS_FILE.read_text())

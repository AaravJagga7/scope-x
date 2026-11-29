"""Python wrapper around livelab/load/testdata.js (Mongo access via the backend's own mongoose)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).with_name("testdata.js")


class TestDataError(RuntimeError):
    __test__ = False


def run(cmd: str, *args: str, mongodb_uri: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
    env = os.environ.copy()
    if mongodb_uri:
        env["MONGODB_URI"] = mongodb_uri
    res = subprocess.run(["node", str(SCRIPT), cmd, *args], capture_output=True, text=True, timeout=timeout, env=env)
    line = (res.stdout.strip().splitlines() or ["{}"])[-1]
    try:
        out = json.loads(line)
    except ValueError as exc:
        raise TestDataError(f"testdata.js {cmd}: {res.stderr.strip()[-300:] or line}") from exc
    if not out.get("ok"):
        raise TestDataError(f"testdata.js {cmd}: {out.get('error')}")
    return out


def seed(users: int, flash_stock: int = 200, mongodb_uri: str | None = None) -> dict[str, Any]:
    return run("seed", "--users", str(users), "--flash-stock", str(flash_stock), mongodb_uri=mongodb_uri)


def status(mongodb_uri: str | None = None) -> dict[str, Any]:
    return run("status", mongodb_uri=mongodb_uri)


def cleanup(mongodb_uri: str | None = None) -> dict[str, Any]:
    return run("cleanup", mongodb_uri=mongodb_uri)


def reset_flash(stock: int, mongodb_uri: str | None = None) -> dict[str, Any]:
    return run("reset-flash", "--flash-stock", str(stock), mongodb_uri=mongodb_uri)

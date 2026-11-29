"""Run a command from the Lab and wait for it without ``subprocess.wait``.

The Lab process is gevent-patched (locust is imported), so waiting on a child from a
worker thread never returns. The child is a small supervisor that runs the command and
atomically writes the outcome to a file, which the Lab polls from its event loop.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

_SUPERVISOR = """
import json, os, subprocess, sys
out, timeout, command = sys.argv[1], float(sys.argv[2]), sys.argv[3:]
try:
    done = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    result = {"returncode": done.returncode, "stdout": done.stdout, "stderr": done.stderr}
except Exception as exc:
    result = {"returncode": -1, "stdout": "", "stderr": str(exc)}
with open(out + ".part", "w") as fh:
    json.dump(result, fh)
os.replace(out + ".part", out)
"""


async def run(command: list[str], cwd: Path, timeout: float = 180.0) -> dict[str, Any]:
    """Returns ``{returncode, stdout, stderr}``."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "result.json"
        child = subprocess.Popen(
            [sys.executable, "-c", _SUPERVISOR, str(out), str(timeout), *command],
            cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + timeout + 15
        while not out.exists():
            if time.monotonic() > deadline:
                child.kill()
                raise TimeoutError(f"no result after {timeout:.0f}s")
            await asyncio.sleep(0.2)
        return json.loads(out.read_text())

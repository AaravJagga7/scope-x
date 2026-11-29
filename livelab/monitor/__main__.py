"""Run the Live Lab monitor: ``python -m livelab.monitor [--port 8093]`` (needs Prometheus: make livelab-prometheus)."""

from __future__ import annotations

import argparse

import uvicorn

from livelab.monitor.app import create_app
from livelab.monitor.core import PROM_URL


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8093)
    args = ap.parse_args()
    print(f"Live Lab monitor on http://{args.host}:{args.port}  (Prometheus {PROM_URL})", flush=True)
    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

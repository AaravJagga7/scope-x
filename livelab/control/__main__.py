"""Run the Live Lab control API: ``python -m livelab.control [--port 8090]``.

Creates .livelab/admin_token (mode 600) on first run unless SCOPEX_ADMIN_TOKEN is set.
"""

from __future__ import annotations

import argparse

import uvicorn

from livelab.control.app import DEFAULT_TOKEN_FILE, build_default_app


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8090)
    args = ap.parse_args()
    app = build_default_app()
    print(f"Live Lab control API on http://{args.host}:{args.port}  (admin token: {DEFAULT_TOKEN_FILE} "
          "or $SCOPEX_ADMIN_TOKEN)")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

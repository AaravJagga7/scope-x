"""Run the Flutterzon load generator API: ``python -m livelab.load [--port 8092]``.

gevent must patch the standard library before anything else is imported.
"""

from gevent import monkey

monkey.patch_all()

import argparse  # noqa: E402
import signal  # noqa: E402

import gevent  # noqa: E402
from gevent.pywsgi import WSGIServer  # noqa: E402

from livelab.load.app import MAX_RPS, create_app  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8092)
    args = ap.parse_args()
    app, engine = create_app()
    server = WSGIServer((args.host, args.port), app, log=None)

    def shutdown(*_: object) -> None:
        engine.stop(reason="load generator shutting down", actor="signal")
        server.stop(timeout=2)

    gevent.signal_handler(signal.SIGTERM, shutdown)
    gevent.signal_handler(signal.SIGINT, shutdown)
    print(f"Live Lab load generator on http://{args.host}:{args.port}  (machine ceiling {MAX_RPS:g} req/s)", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

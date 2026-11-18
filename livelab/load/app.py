"""HTTP control API for the Flutterzon load generator (Task F5). Runs under gevent.

GET  /load/profiles            profile catalogue, limits, machine ceiling            (public)
GET  /load/snapshot            requested vs achieved rps, latency, errors, saturation (public)
POST /load/start   {profile, mode, rps, users, checkout_share, duration_s, ...}       (admin token)
POST /load/set     {rps?, users?, checkout_share?, burst_size?, ...} while running    (admin token)
POST /load/burst   {size}      fire a burst of journeys now                          (admin token)
POST /load/stop    {reason}                                                           (admin token)
GET  /load/testdata            test-dataset counts + real-data checksums             (public)
POST /load/testdata/cleanup    delete all load-test users/products/orders             (admin token, idle only)
POST /load/testdata/reset-flash {stock}                                               (admin token, idle only)
GET  /load/health
"""

from __future__ import annotations

import hmac
import json
import os
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, request

from livelab.load import profiles as P
from livelab.load import testdata
from livelab.load.engine import EngineError, LoadEngine

BASE_DIR = Path(__file__).resolve().parents[2]
TOKEN_FILE = Path(os.getenv("SCOPEX_ADMIN_TOKEN_FILE", BASE_DIR / ".livelab" / "admin_token"))
CONTROL_URL = os.getenv("SCOPEX_CONTROL_URL", "http://127.0.0.1:8090").rstrip("/")
MAX_RPS = float(os.getenv("LIVELAB_LOAD_MAX_RPS", "300"))
HARD_MAX_RPS = 2000.0


def read_token() -> str | None:
    if os.getenv("SCOPEX_ADMIN_TOKEN"):
        return os.environ["SCOPEX_ADMIN_TOKEN"].strip()
    try:
        return TOKEN_FILE.read_text().strip() or None
    except OSError:
        return None


class EventSink:
    """Posts events to the control API's store, in order. Events that can't be delivered stay
    queued (up to 5000) and are re-sent every 5 s, so a control-API restart loses nothing.
    The event's own timestamp is the time it happened (sent in details.occurred_at)."""

    def __init__(self, token: str | None) -> None:
        self.token = token
        self.recent: list[dict[str, Any]] = []
        self.pending: list[dict[str, Any]] = []
        self.dropped = 0
        self._lock = threading.Lock()
        threading.Thread(target=self._flush_forever, daemon=True).start()  # gevent-patched: a greenlet

    @property
    def undelivered(self) -> int:
        return len(self.pending)

    def __call__(self, kind: str, *, actor: str = "load-generator", **fields: Any) -> None:
        ev = {"kind": kind, "actor": actor, **{k: v for k, v in fields.items() if v is not None}}
        ev.setdefault("details", {})["occurred_at"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + "Z"
        self.recent = (self.recent + [ev])[-200:]
        self.pending.append(ev)
        if len(self.pending) > 5000:
            self.pending.pop(0)
            self.dropped += 1
        threading.Thread(target=self.flush, daemon=True).start()

    def flush(self) -> None:
        with self._lock:
            while self.pending:
                try:
                    req = urllib.request.Request(
                        CONTROL_URL + "/control/events", data=json.dumps(self.pending[0], default=str).encode(),
                        method="POST", headers={"Content-Type": "application/json", "X-Scopex-Admin-Token": self.token or ""})
                    urllib.request.urlopen(req, timeout=3).read()
                except Exception:
                    return  # keep it queued; retried by _flush_forever
                self.pending.pop(0)

    def _flush_forever(self) -> None:
        while True:
            time.sleep(5)
            self.flush()


def create_app(engine: LoadEngine | None = None, token: str | None = None,
               mongodb_uri: str | None = None) -> tuple[Flask, LoadEngine]:
    token = token or read_token()
    if not token or len(token) < 16:
        raise RuntimeError(f"admin token missing: start the control API once (make livelab-control) to create {TOKEN_FILE}")
    sink = EventSink(token)
    max_rps = min(MAX_RPS, HARD_MAX_RPS)
    if engine is None:
        engine = LoadEngine(max_rps=max_rps, event_sink=sink,
                            testdata=lambda n: testdata.seed(n, mongodb_uri=mongodb_uri))
    app = Flask("livelab-load")

    def admin() -> bool:
        supplied = request.headers.get("X-Scopex-Admin-Token", "")
        return bool(supplied) and hmac.compare_digest(supplied.encode(), token.encode())

    def actor() -> str:
        return (request.headers.get("X-Scopex-Actor") or (request.get_json(silent=True) or {}).get("actor") or "api")[:64]

    def body() -> dict[str, Any]:
        b = request.get_json(silent=True)
        return b if isinstance(b, dict) else {}

    @app.errorhandler(EngineError)
    def _engine_error(e: EngineError):  # type: ignore[no-untyped-def]
        return jsonify(error=str(e)), e.status

    @app.before_request
    def _auth():  # type: ignore[no-untyped-def]
        if request.method == "POST" and not admin():
            sink("load_auth_failure", actor=request.remote_addr or "unknown", reason=request.path, outcome="rejected")
            return jsonify(error="missing or invalid admin token (X-Scopex-Admin-Token)"), 401
        return None

    @app.after_request
    def _cors(resp):  # type: ignore[no-untyped-def]
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    @app.get("/load/health")
    def health():  # type: ignore[no-untyped-def]
        return jsonify(status="ok", state=engine.state, events_undelivered=sink.undelivered, events_dropped=sink.dropped)

    @app.get("/load/profiles")
    def profiles_():  # type: ignore[no-untyped-def]
        return jsonify(profiles=P.PROFILES, defaults=P.LoadSettings().to_dict(), limits=P.LIMITS,
                       max_rps=engine.max_rps, max_inflight=engine.max_inflight,
                       note="max_rps is this machine's ceiling (LIVELAB_LOAD_MAX_RPS); profiles whose peak exceeds it are refused.")

    @app.get("/load/snapshot")
    def snapshot():  # type: ignore[no-untyped-def]
        snap = engine.snapshot()
        snap["events_undelivered"] = sink.undelivered
        snap["recent_events"] = sink.recent[-10:]
        return jsonify(snap)

    @app.post("/load/start")
    def start():  # type: ignore[no-untyped-def]
        b = body()
        reason = str(b.pop("reason", ""))[:300]
        b.pop("actor", None)
        return jsonify(engine.start(b, actor=actor(), reason=reason))

    @app.post("/load/set")
    def set_():  # type: ignore[no-untyped-def]
        b = body()
        reason = str(b.pop("reason", ""))[:300]
        b.pop("actor", None)
        return jsonify(engine.set(b, actor=actor(), reason=reason))

    @app.post("/load/burst")
    def burst():  # type: ignore[no-untyped-def]
        try:
            size = int(body().get("size", engine.settings.burst_size))
        except (TypeError, ValueError):
            return jsonify(error="size must be an integer"), 422
        return jsonify(engine.burst(size, actor=actor()))

    @app.post("/load/stop")
    def stop():  # type: ignore[no-untyped-def]
        return jsonify(engine.stop(reason=str(body().get("reason", "stop requested"))[:300], actor=actor()))

    @app.get("/load/testdata")
    def td_status():  # type: ignore[no-untyped-def]
        try:
            return jsonify(testdata.status(mongodb_uri=mongodb_uri))
        except Exception as e:
            return jsonify(error=str(e)), 503

    @app.post("/load/testdata/cleanup")
    def td_cleanup():  # type: ignore[no-untyped-def]
        if engine.state != "idle":
            return jsonify(error="stop the load run before cleaning up"), 409
        out = testdata.cleanup(mongodb_uri=mongodb_uri)
        sink("load_testdata_cleanup", actor=actor(), details=out)
        return jsonify(out)

    @app.post("/load/testdata/reset-flash")
    def td_flash():  # type: ignore[no-untyped-def]
        if engine.state != "idle":
            return jsonify(error="stop the load run before resetting stock"), 409
        try:
            stock = int(body().get("stock", 200))
        except (TypeError, ValueError):
            return jsonify(error="stock must be an integer"), 422
        if not 0 <= stock <= 1_000_000:
            return jsonify(error="stock must be 0-1000000"), 422
        out = testdata.reset_flash(stock, mongodb_uri=mongodb_uri)
        sink("load_testdata_reset_flash", actor=actor(), new=stock)
        return jsonify(out)

    return app, engine

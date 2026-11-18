"""SCOPE-X Livelab Reverse Proxy & Load Balancer for Flutterzon.

Provides round-robin reverse proxying, CORS injection, and telemetry collection
in front of one or more Flutterzon Node.js backend instances.
"""

from __future__ import annotations

import hashlib
import hmac
import itertools
import json
import logging
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("flutterzon_proxy")

# The flash-sale shield (storefront/shield.py) guards Flutterzon's purchase path here at the edge.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from storefront.shield import Shield  # noqa: E402

# Purchase-path requests the shield guards; everything else (browsing) passes straight through.
PURCHASE_PATHS = {
    "/api/add-to-cart": "add_to_cart", "/api/add-to-cart-from-wish-list": "add_to_cart",
    "/api/move-to-cart": "add_to_cart", "/api/order": "checkout", "/api/place-order-buy-now": "checkout",
}
VIEW_PREFIXES = ("/api/get-ratings-average/", "/api/add-keep-shopping-for/", "/api/get-product-rating/")


class ShieldGate:
    """Thread-safe wrapper: the proxy is a ThreadingHTTPServer, the Shield is not thread-safe.
    Config comes from the Constraint Lab (mirrored, see storefront/flutterzon_link.py)."""

    def __init__(self) -> None:
        self.shield = Shield()
        self.lock = threading.Lock()

    def active(self) -> bool:
        c = self.shield.config
        return c.waiting_room or c.bot_defense

    @staticmethod
    def session(headers: Any, peer_ip: str) -> str:
        tok = headers.get("x-auth-token") or ""
        return "u:" + hashlib.sha256(tok.encode()).hexdigest()[:16] if tok else f"ip:{peer_ip}"


SHIELD = ShieldGate()

RETRYABLE_METHODS = {"GET", "HEAD"}  # never retry POST/DELETE: retrying /api/order could double-order
CB_FAILURE_THRESHOLD = 5
CB_OPEN_SECONDS = 10.0


class ProxyKnobs:
    """Live Lab knobs for the proxy (Task F4): retry_count, circuit_breaker_enabled.

    Polls livelab/control with the admin token. No token, rejected token, or control
    unreachable for > 5 s -> baseline (0 retries, breaker off).
    """

    def __init__(self) -> None:
        self.retry_count = 0
        self.circuit_breaker = False
        self.url = os.getenv("SCOPEX_CONTROL_URL", "http://127.0.0.1:8090").rstrip("/")
        self._last_ok = 0.0
        self._cb: dict[int, dict[str, float]] = {}
        self._lock = threading.Lock()

    def _token(self) -> str | None:
        if os.getenv("SCOPEX_ADMIN_TOKEN"):
            return os.environ["SCOPEX_ADMIN_TOKEN"].strip()
        f = os.getenv("SCOPEX_ADMIN_TOKEN_FILE")
        try:
            return open(f).read().strip() or None if f else None
        except OSError:
            return None

    def poll_forever(self, interval: float = 0.5) -> None:
        while True:
            try:
                tok = self._token()
                if not tok:
                    raise RuntimeError("no admin token")
                req = urllib.request.Request(self.url + "/control/config", headers={"X-Scopex-Admin-Token": tok})
                with urllib.request.urlopen(req, timeout=1.0) as r:
                    params = json.load(r).get("params", {})
                self.retry_count = int(params.get("retry_count", {}).get("all", 0))
                self.circuit_breaker = bool(params.get("circuit_breaker_enabled", {}).get("all", False))
                self._last_ok = time.monotonic()
            except Exception:
                if time.monotonic() - self._last_ok > 5.0:
                    self.retry_count, self.circuit_breaker = 0, False
            time.sleep(interval)

    # Circuit breaker per backend port
    def allowed(self, port: int) -> bool:
        if not self.circuit_breaker:
            return True
        with self._lock:
            st = self._cb.get(port)
            if not st or st["open_until"] == 0:
                return True
            if time.monotonic() >= st["open_until"]:
                st["open_until"] = 0  # half-open: let one request probe
                st["failures"] = CB_FAILURE_THRESHOLD - 1
                return True
            return False

    def record(self, port: int, ok: bool) -> None:
        with self._lock:
            st = self._cb.setdefault(port, {"failures": 0, "open_until": 0})
            if ok:
                st["failures"] = 0
                st["open_until"] = 0
                return
            st["failures"] += 1
            if self.circuit_breaker and st["failures"] >= CB_FAILURE_THRESHOLD:
                st["open_until"] = time.monotonic() + CB_OPEN_SECONDS
                logger.info(json.dumps({"msg": "circuit_open", "backend": port, "seconds": CB_OPEN_SECONDS}))


KNOBS = ProxyKnobs()


class FlutterzonProxyHandler(BaseHTTPRequestHandler):
    """HTTP Request Handler forwarding requests to Flutterzon backend replicas."""

    server_ports: list[int] = [8105]
    _round_robin = itertools.cycle([8105])
    metrics_buffer: list[dict[str, Any]] = []

    @classmethod
    def set_backends(cls, ports: list[int]) -> None:
        """Dynamically updates the pool of backend upstream ports."""
        cls.server_ports = list(ports)
        cls._round_robin = itertools.cycle(ports)

    def do_OPTIONS(self) -> None:
        """Handles CORS preflight requests."""
        self.send_response(200)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        if self.path == "/health":
            self._handle_health()
            return
        if self._shield_route("GET"):
            return
        self._proxy_request("GET")

    def do_HEAD(self) -> None:
        self._proxy_request("HEAD")

    def do_POST(self) -> None:
        if self._shield_route("POST"):
            return
        self._proxy_request("POST")

    def do_PUT(self) -> None:
        self._proxy_request("PUT")

    def do_DELETE(self) -> None:
        self._proxy_request("DELETE")

    def do_PATCH(self) -> None:
        self._proxy_request("PATCH")

    def _handle_health(self) -> None:
        """Synthetic proxy healthcheck endpoint."""
        body = (
            f'{{"status":"ok","proxy":"livelab-proxy","replicas":{len(self.server_ports)},'
            f'"backends":{list(self.server_ports)}}}'
        ).encode()
        self.send_response(200)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_cors_headers(self) -> None:
        """Injects CORS headers for seamless web client operation."""
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header(
            "Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS, PATCH"
        )
        self.send_header(
            "Access-Control-Allow-Headers",
            "Origin, X-Requested-With, Content-Type, Accept, x-auth-token, x-bz-signals",
        )

    # ── flash-sale shield ──────────────────────────────────────────────────
    def _json(self, status: int, body: Any, retry_after: float | None = None) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if retry_after:
            self.send_header("Retry-After", str(max(1, round(retry_after))))
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> dict[str, Any]:
        n = int(self.headers.get("Content-Length", 0) or 0)
        if n <= 0:
            return {}
        try:
            data = json.loads(self.rfile.read(n))
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    def _admin_ok(self) -> bool:
        tok = KNOBS._token()
        sup = self.headers.get("X-Scopex-Admin-Token", "")
        return bool(tok and sup) and hmac.compare_digest(sup.encode(), tok.encode())

    def _peer(self) -> str:
        return SHIELD.shield.client_ip(self.client_address[0], self.headers.get("X-Forwarded-For"))

    def _shield_route(self, method: str) -> bool:
        """Shield endpoints for the website (/shield/*) and the Lab (/__scopex/shield/*)."""
        path = self.path.split("?")[0]
        if not (path.startswith("/shield/") or path.startswith("/__scopex/shield/")):
            return False
        sid = ShieldGate.session(self.headers, self._peer())
        with SHIELD.lock:
            sh = SHIELD.shield
            if method == "GET" and path == "/shield/queue":
                self._json(200, sh.queue_status(sid))
            elif method == "POST" and path == "/shield/join":
                d = sh.join(sid, self._peer())
                self._json(d.status if not d.allowed else 200, d.body() if not d.allowed else d.detail, d.retry_after)
            elif method == "POST" and path == "/shield/challenge":
                self._json(200, sh.challenge(sid))
            elif method == "POST" and path == "/shield/solve":
                b = self._read_json()
                d = sh.solve(sid, str(b.get("challenge", ""))[:64], str(b.get("nonce", ""))[:32])
                self._json(d.status if not d.allowed else 200, d.body() if not d.allowed else d.detail)
            elif method == "GET" and path == "/__scopex/shield/status":
                st = sh.status()
                st["guarding"] = SHIELD.active()
                st["reservations_note"] = "not applied: Flutterzon has no stock-hold mechanism"
                self._json(200, st)
            elif method == "POST" and path in ("/__scopex/shield/config", "/__scopex/shield/reset"):
                if not self._admin_ok():
                    self._json(401, {"error": "admin token required"})
                elif path.endswith("/reset"):
                    sh.reset_state()
                    self._json(200, {"ok": True})
                else:
                    try:
                        cfg = sh.configure(self._read_json())
                        self._json(200, {"config": asdict(cfg)})
                    except (TypeError, ValueError) as e:
                        self._json(422, {"error": str(e)})
            else:
                self._json(404, {"error": "unknown shield endpoint"})
        return True

    def _shield_guard(self, method: str, body: bytes | None = None) -> bool:
        """True if the request may continue to the backends; otherwise the refusal was sent."""
        path = self.path.split("?")[0]
        if not SHIELD.active():
            return True
        sid = ShieldGate.session(self.headers, self._peer())
        if method == "GET" and path.startswith(VIEW_PREFIXES):
            with SHIELD.lock:
                SHIELD.shield.note_view(sid, path.rstrip("/").rsplit("/", 1)[-1])
            return True
        action = PURCHASE_PATHS.get(path) if method == "POST" else None
        if not action:
            return True
        product_id = None
        if action == "add_to_cart" and body:
            try:
                product_id = str(json.loads(body).get("id") or "") or None
            except (ValueError, AttributeError):
                product_id = None
        with SHIELD.lock:
            d = SHIELD.shield.guard(sid=sid, ip=self._peer(), user_agent=self.headers.get("User-Agent", ""),
                                    action=action, product_id=product_id,
                                    signals=Shield.parse_signals(self.headers.get("x-bz-signals")))
        if d.allowed:
            return True
        self._json(d.status, {"error": d.message, **d.body()}, d.retry_after)
        return False

    def _proxy_request(self, method: str) -> None:
        """Forwards client request to a backend replica via round-robin."""
        body: bytes | None = None
        content_length = int(self.headers.get("Content-Length", 0))
        if content_length > 0:
            body = self.rfile.read(content_length)
        if not self._shield_guard(method, body):
            return

        headers = {}
        for key, val in self.headers.items():
            if key.lower() not in ("host", "connection"):
                headers[key] = val

        attempts = 1 + (KNOBS.retry_count if method in RETRYABLE_METHODS else 0)
        last_exc: Exception | None = None
        tried = 0
        for _ in range(max(attempts, 1) + len(self.server_ports)):
            if tried >= attempts:
                break
            target_port = next(self._round_robin)
            if not KNOBS.allowed(target_port):
                if not any(KNOBS.allowed(p) for p in self.server_ports):
                    break  # every breaker open: fail fast
                continue
            tried += 1
            headers["Host"] = f"127.0.0.1:{target_port}"
            req = urllib.request.Request(
                url=f"http://127.0.0.1:{target_port}{self.path}", data=body, headers=headers, method=method,
            )
            try:
                with urllib.request.urlopen(req, timeout=10.0) as resp:
                    KNOBS.record(target_port, True)
                    self._relay(resp.status, resp.headers, resp.read(), target_port, tried - 1)
                    return
            except urllib.error.HTTPError as err:
                err_body = err.read()
                failed = err.code >= 500
                KNOBS.record(target_port, not failed)
                if failed and tried < attempts:
                    last_exc = err
                    continue
                self._relay(err.code, err.headers, err_body, target_port, tried - 1)
                return
            except Exception as exc:  # connection refused, timeout, ...
                KNOBS.record(target_port, False)
                last_exc = exc
                continue

        if last_exc is None:
            msg = b'{"error":"All backends unavailable (circuit breaker open)"}'
            status = 503
        else:
            msg = json.dumps({"error": f"Proxy forward failure: {last_exc}"}).encode()
            status = 502
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(msg)))
        self.send_header("X-Scopex-Retries", str(max(0, tried - 1)))
        self.end_headers()
        self.wfile.write(msg)

    def _relay(self, status: int, resp_headers: Any, resp_body: bytes, port: int, retries: int) -> None:
        self.send_response(status)
        self._send_cors_headers()
        for h_key, h_val in resp_headers.items():
            if h_key.lower() not in ("transfer-encoding", "content-length", "access-control-allow-origin",
                                     "connection"):
                self.send_header(h_key, h_val)
        self.send_header("Content-Length", str(len(resp_body)))
        self.send_header("X-Upstream-Backend", f"port-{port}")
        self.send_header("X-Scopex-Retries", str(retries))
        self.end_headers()
        self.wfile.write(resp_body)

    def log_message(self, format: str, *args: Any) -> None:
        """Silences standard BaseHTTPRequestHandler stdout spam."""
        pass


def run_proxy(port: int = 8000, backend_ports: list[int] | None = None) -> None:
    """Runs the ThreadingHTTPServer proxy on the specified port."""
    ports = backend_ports or [8105]
    FlutterzonProxyHandler.set_backends(ports)
    server_address = ("0.0.0.0", port)
    httpd = ThreadingHTTPServer(server_address, FlutterzonProxyHandler)
    threading.Thread(target=KNOBS.poll_forever, daemon=True, name="livelab-knobs").start()
    logger.info(
        "⚡ Flutterzon Proxy listening on http://0.0.0.0:%d (Backends: %s)",
        port,
        ports,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.shutdown()


if __name__ == "__main__":
    p = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    b_ports = [int(x) for x in sys.argv[2].split(",")] if len(sys.argv) > 2 else [8105]
    run_proxy(port=p, backend_ports=b_ports)

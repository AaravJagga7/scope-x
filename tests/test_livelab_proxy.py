"""Proxy retry / circuit-breaker knobs (Task F4), with in-process fake backends."""

from __future__ import annotations

import json
import socket
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from livelab import proxy


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _backend(status: int, hits: list[int]) -> ThreadingHTTPServer:
    class H(BaseHTTPRequestHandler):
        def _reply(self) -> None:
            hits.append(1)
            body = json.dumps({"status": status}).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _reply

        def log_message(self, *a: object) -> None:
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", _free_port()), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def stack() -> Iterator[dict]:
    bad_hits: list[int] = []
    good_hits: list[int] = []
    bad, good = _backend(503, bad_hits), _backend(200, good_hits)
    ports = [bad.server_address[1], good.server_address[1]]
    proxy.FlutterzonProxyHandler.set_backends(ports)
    p = ThreadingHTTPServer(("127.0.0.1", _free_port()), proxy.FlutterzonProxyHandler)
    threading.Thread(target=p.serve_forever, daemon=True).start()
    knobs = proxy.KNOBS
    knobs.retry_count, knobs.circuit_breaker = 0, False
    knobs._cb.clear()
    yield {"url": f"http://127.0.0.1:{p.server_address[1]}", "bad_hits": bad_hits, "good_hits": good_hits,
           "bad_port": ports[0]}
    for s in (bad, good, p):
        s.shutdown()
    knobs.retry_count, knobs.circuit_breaker = 0, False
    knobs._cb.clear()


def _get(url: str, method: str = "GET") -> tuple[int, dict]:
    req = urllib.request.Request(url, method=method, data=b"{}" if method == "POST" else None)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers)


def test_baseline_no_retry(stack: dict) -> None:
    codes = sorted(_get(stack["url"] + "/x")[0] for _ in range(4))
    assert codes == [200, 200, 503, 503]  # plain round robin, failures passed through


def test_retry_get_only(stack: dict) -> None:
    proxy.KNOBS.retry_count = 1
    assert all(_get(stack["url"] + "/x")[0] == 200 for _ in range(6))
    # POST is never retried (would risk duplicate orders)
    codes = sorted(_get(stack["url"] + "/api/order", "POST")[0] for _ in range(4))
    assert codes == [200, 200, 503, 503]


def test_circuit_breaker_opens(stack: dict) -> None:
    proxy.KNOBS.circuit_breaker = True
    for _ in range(12):
        _get(stack["url"] + "/x")
    hits_before = len(stack["bad_hits"])
    assert hits_before == proxy.CB_FAILURE_THRESHOLD  # opened after 5 consecutive failures
    assert all(_get(stack["url"] + "/x")[0] == 200 for _ in range(6))
    assert len(stack["bad_hits"]) == hits_before  # open breaker: bad backend no longer contacted


# ── flash-sale shield at the proxy ───────────────────────────────────────────
TOKEN = "s" * 32
BROWSER_UA = "Mozilla/5.0 (Macintosh) AppleWebKit/605 Safari/605"


@pytest.fixture
def shielded(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setenv("SCOPEX_ADMIN_TOKEN", TOKEN)
    hits: list[int] = []
    good = _backend(200, hits)
    proxy.FlutterzonProxyHandler.set_backends([good.server_address[1]])
    p = ThreadingHTTPServer(("127.0.0.1", _free_port()), proxy.FlutterzonProxyHandler)
    threading.Thread(target=p.serve_forever, daemon=True).start()
    proxy.SHIELD.shield = proxy.Shield()
    yield f"http://127.0.0.1:{p.server_address[1]}"
    proxy.SHIELD.shield = proxy.Shield()
    for s in (good, p):
        s.shutdown()


def _req(url: str, method: str = "GET", body: dict | None = None, headers: dict | None = None) -> tuple[int, dict]:
    h = {"Content-Type": "application/json", "User-Agent": BROWSER_UA, **(headers or {})}
    req = urllib.request.Request(url, method=method, headers=h, data=json.dumps(body or {}).encode() if method == "POST" else None)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_shield_config_needs_admin_token(shielded: str) -> None:
    assert _req(shielded + "/__scopex/shield/config", "POST", {"waiting_room": True})[0] == 401
    st, body = _req(shielded + "/__scopex/shield/config", "POST", {"waiting_room": True},
                    {"X-Scopex-Admin-Token": TOKEN})
    assert st == 200 and body["config"]["waiting_room"] is True
    assert _req(shielded + "/__scopex/shield/config", "POST", {"pow_bits": 99}, {"X-Scopex-Admin-Token": TOKEN})[0] == 422


def test_drop_mode_queues_then_admits(shielded: str) -> None:
    admin = {"X-Scopex-Admin-Token": TOKEN}
    _req(shielded + "/__scopex/shield/config", "POST", {"waiting_room": True, "force_queue": True, "admit_per_minute": 600}, admin)
    shopper = {"x-auth-token": "tok-shopper-1"}
    assert _req(shielded + "/api/products?category=Mobiles", headers=shopper)[0] == 200   # browsing stays open
    st, body = _req(shielded + "/api/order", "POST", {}, shopper)
    assert st == 403 and body["code"] == "queue_required"
    st, q = _req(shielded + "/shield/join", "POST", {}, shopper)
    assert st == 200 and q["state"] in ("queued", "admitted")
    import time as _t
    for _ in range(30):
        q = _req(shielded + "/shield/queue", headers=shopper)[1]
        if q["state"] == "admitted":
            break
        _t.sleep(0.2)
    assert q["state"] == "admitted"
    assert _req(shielded + "/api/order", "POST", {}, shopper)[0] == 200


def test_bot_defence_blocks_scripts_not_browsers(shielded: str) -> None:
    admin = {"X-Scopex-Admin-Token": TOKEN}
    _req(shielded + "/__scopex/shield/config", "POST", {"bot_defense": True}, admin)
    bot = {"x-auth-token": "tok-bot", "User-Agent": "python-requests/2.32"}
    st, body = _req(shielded + "/api/add-to-cart", "POST", {"id": "p1"}, bot)
    assert st == 403 and body["code"] in ("blocked", "challenge_required")
    human = {"x-auth-token": "tok-human", "x-bz-signals": json.dumps({"p": 12, "k": 3, "t": 0})}
    _req(shielded + "/api/get-ratings-average/p1", headers=human)    # viewed the product first
    import time as _t
    _t.sleep(0.8)
    assert _req(shielded + "/api/add-to-cart", "POST", {"id": "p1"}, human)[0] == 200
    # Same browser-like client, but adding a product it never viewed and with no interaction:
    # no_product_view + no_interaction_signals = 40 -> verification required.
    st, body = _req(shielded + "/api/add-to-cart", "POST", {"id": "p-never-viewed"}, {"x-auth-token": "tok-other"})
    assert st == 403 and body["code"] == "challenge_required" and "no_product_view" in body["reasons"]
    status = _req(shielded + "/__scopex/shield/status")[1]
    assert status["guarding"] and status["counters"].get("requests", 0) >= 2

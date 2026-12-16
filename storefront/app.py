"""Bazaaro storefront + SCOPE-X Constraint Lab (FastAPI).

Run with ``python -m storefront`` and open http://127.0.0.1:8010.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
import sys
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from storefront import jobs, real_repository, scaling
from storefront.catalog import CATEGORIES, PRODUCTS_BY_ID, search
from storefront.drop import run_drop
from storefront.flutterzon_link import FlutterzonLink
from storefront.lab import (
    SLO,
    TESTBED_LABEL,
    LoadRunner,
    LoadTest,
    StoreTelemetry,
    WhatIfConfig,
    load_constraint_registry,
    what_if,
)
from storefront.shield import Shield
from storefront.testbed import URLS, Testbed, TestbedConfig

STATIC_DIR = Path(__file__).resolve().parent / "static"
REPO_DIR = Path(__file__).resolve().parent.parent
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
CART_COOKIE = "bz_cart"

testbed = Testbed()
# Mirror every applied Lab config onto the Flutterzon testbed (FLUTTERZON_MIRROR=0 to disable).
flutterzon = FlutterzonLink(enabled=os.getenv("FLUTTERZON_MIRROR", "1") == "1")
testbed.listeners.append(flutterzon.on_testbed_applied)
flutterzon.shield_config = lambda: asdict(shield.config)
flutterzon.lab_test_running = lambda tid: bool(runner.tests.get(tid)) and runner.tests[tid].status == "running"
runner = LoadRunner()
telemetry = StoreTelemetry()
# The store runs with all three shield layers on unless SHIELD_ENABLED=0.
shield = Shield()
if os.getenv("SHIELD_ENABLED", "1") == "1":
    shield.configure({"waiting_room": True, "reservations": True, "bot_defense": True})
slo = SLO(
    p95_ms=float(os.getenv("SCOPEX_SLO_P95_MS", "500")),
    error_pct=float(os.getenv("SCOPEX_SLO_ERROR_PCT", "1")),
)
_client: httpx.AsyncClient | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _client
    _client = httpx.AsyncClient(timeout=10.0)
    if os.getenv("STOREFRONT_AUTOSTART", "1") == "1":
        asyncio.get_running_loop().run_in_executor(None, testbed.apply, TestbedConfig())
        flutterzon.start()  # probe Flutterzon + keep mirrored constraints in sync
    yield
    await flutterzon.stop()
    await _client.aclose()
    if runner.current is not None:
        runner.current.cancel = True
    await run_in_threadpool(testbed.stop)


app = FastAPI(title="Bazaaro", lifespan=lifespan)

# Optional write protection for public deployments: when LAB_TOKEN is set, anything that
# changes the testbed or starts/stops tests needs the header ``x-lab-token``.
LAB_TOKEN = os.getenv("LAB_TOKEN", "")
_PROTECTED_PREFIXES = ("/api/testbed/apply", "/api/lab/slo", "/api/lab/tests", "/api/lab/shield/",
                       "/api/flutterzon/mirror", "/api/inject/", "/api/inject-chaos", "/api/ai-summary",
                       "/api/lab/transfer", "/api/lab/formal", "/api/lab/logs")


@app.middleware("http")
async def lab_token_guard(request: Request, call_next):  # type: ignore[no-untyped-def]
    if (
        LAB_TOKEN
        and request.method != "GET"
        and request.url.path.startswith(_PROTECTED_PREFIXES)
        and not hmac.compare_digest(request.headers.get("x-lab-token", ""), LAB_TOKEN)
    ):
        return JSONResponse({"detail": "Lab token required"}, status_code=401)
    return await call_next(request)
@app.middleware("http")
async def revalidate_ui(request: Request, call_next):  # type: ignore[no-untyped-def]
    """The dashboard changes while people have it open: make browsers revalidate (ETag) every load
    instead of silently reusing a stale app.js."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _cart_id(request: Request, response: Response) -> str:
    cart_id = request.cookies.get(CART_COOKIE)
    if not cart_id:
        cart_id = f"web_{uuid.uuid4().hex[:12]}"
        response.set_cookie(CART_COOKIE, cart_id, httponly=True, samesite="lax")
    return cart_id


def _peer_ip(request: Request) -> str:
    peer = request.client.host if request.client else ""
    return shield.client_ip(peer, request.headers.get("x-forwarded-for"))


def _decision_response(decision: Any) -> dict[str, Any]:
    """Turns a shield refusal into an HTTP error (with Retry-After when known)."""
    if not decision.allowed:
        headers = (
            {"Retry-After": f"{max(1, round(decision.retry_after))}"}
            if decision.retry_after
            else None
        )
        raise HTTPException(decision.status, decision.body(), headers=headers)
    return decision.detail


def _guard(request: Request, sid: str, action: str, product_id: str | None = None) -> None:
    """Runs the flash-sale shield for a purchase-path request; raises on refusal."""
    _decision_response(
        shield.guard(
            sid=sid,
            ip=_peer_ip(request),
            user_agent=request.headers.get("user-agent", ""),
            action=action,
            product_id=product_id,
            signals=Shield.parse_signals(request.headers.get("x-bz-signals")),
        )
    )


def _error_detail(resp: httpx.Response) -> str:
    if resp.headers.get("content-type", "").startswith("application/json"):
        return str(resp.json().get("detail", resp.text))
    return resp.text


async def _call(route: str, method: str, url: str, **kwargs: Any) -> httpx.Response:
    assert _client is not None
    t0 = time.perf_counter()
    try:
        resp = await _client.request(method, url, **kwargs)
    except httpx.HTTPError as exc:
        telemetry.record(route, (time.perf_counter() - t0) * 1000, False)
        raise HTTPException(503, f"{route}: service unavailable ({type(exc).__name__})") from exc
    telemetry.record(route, (time.perf_counter() - t0) * 1000, resp.status_code < 500)
    return resp


# ---------------------------------------------------------------------------
# pages
# ---------------------------------------------------------------------------


@app.get("/", include_in_schema=False)
def index() -> Response:
    """index.html with each local script/stylesheet stamped with its file mtime (?v=…), so a browser
    holding an old cached copy always fetches the new one after a change."""
    html = (STATIC_DIR / "index.html").read_text()
    for name in ("app.js", "charts.js", "research.js", "shield.js", "styles.css"):
        f = STATIC_DIR / name
        if f.exists():
            html = html.replace(f'/static/{name}"', f'/static/{name}?v={int(f.stat().st_mtime)}"')
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-cache"})


# ---------------------------------------------------------------------------
# store API
# ---------------------------------------------------------------------------


@app.get("/api/categories")
def categories() -> list[dict[str, str]]:
    return [{"id": k, "name": v} for k, v in CATEGORIES.items()]


@app.get("/api/products")
async def products(
    q: str = "",
    category: str = "",
    sort: str = "featured",
    max_price: float | None = None,
    fast: bool = False,
    live: bool = False,
) -> list[dict[str, Any]]:
    """Catalog search; ``live=true`` adds each item's real stock from inventory."""
    items = [p.to_dict() for p in search(q, category, sort, max_price, fast)]
    if live:
        stocks = await asyncio.gather(*(_live_stock(i["id"]) for i in items))
        for item, stock in zip(items, stocks, strict=True):
            item["live_stock"] = stock
    return items


async def _live_stock(product_id: str) -> int | None:
    try:
        resp = await _call("inventory", "GET", f"{URLS['inventory']}/inventory/{product_id}")
    except HTTPException:
        return None
    return resp.json()["available_qty"] if resp.status_code == 200 else None


@app.get("/api/products/{product_id}")
async def product(product_id: str, request: Request, response: Response) -> dict[str, Any]:
    item = PRODUCTS_BY_ID.get(product_id)
    if not item:
        raise HTTPException(404, "Product not found")
    shield.note_view(_cart_id(request, response), product_id)
    data = item.to_dict()
    data["live_stock"] = None
    data["reserved"] = None
    data["max_per_customer"] = shield.config.max_per_customer if item.limited else None
    try:
        resp = await _call("inventory", "GET", f"{URLS['inventory']}/inventory/{product_id}")
        if resp.status_code == 200:
            data["live_stock"] = resp.json()["available_qty"]
            data["reserved"] = resp.json()["reserved_qty"]
    except HTTPException:
        pass
    return data


class AddToCart(BaseModel):
    product_id: str
    quantity: int = Field(default=1, ge=1, le=20)


@app.get("/api/cart")
async def get_cart(request: Request, response: Response) -> dict[str, Any]:
    cart_id = _cart_id(request, response)
    resp = await _call("cart", "GET", f"{URLS['cart']}/cart/{cart_id}")
    if resp.status_code != 200:
        return {"cart_id": cart_id, "items": [], "total_amount": 0.0}
    cart = resp.json()
    cart["reservations"] = shield.config.reservations
    cart["holds"] = await _holds(cart_id) if shield.config.reservations else {}
    return cart


async def _holds(cart_id: str) -> dict[str, Any]:
    try:
        resp = await _call("inventory", "GET", f"{URLS['inventory']}/inventory/holds/{cart_id}")
    except HTTPException:
        return {}
    if resp.status_code != 200:
        return {}
    return {line["product_id"]: line for line in resp.json()["lines"]}


async def _create_hold(cart_id: str, product_id: str, quantity: int) -> None:
    item = PRODUCTS_BY_ID[product_id]
    resp = await _call(
        "inventory",
        "POST",
        f"{URLS['inventory']}/inventory/holds",
        json={
            "hold_id": cart_id,
            "product_id": product_id,
            "quantity": quantity,
            "ttl_seconds": shield.config.hold_ttl_s,
            "max_per_hold": shield.config.max_per_customer if item.limited else None,
        },
    )
    if resp.status_code != 200:
        raise HTTPException(
            resp.status_code, {"code": "reservation_refused", "message": _error_detail(resp)}
        )


@app.post("/api/cart/items")
async def add_to_cart(body: AddToCart, request: Request, response: Response) -> dict[str, Any]:
    item = PRODUCTS_BY_ID.get(body.product_id)
    if not item:
        raise HTTPException(404, "Product not found")
    cart_id = _cart_id(request, response)
    _guard(request, cart_id, "add_to_cart", item.id)
    if shield.config.reservations:
        await _create_hold(cart_id, item.id, body.quantity)
    resp = await _call(
        "cart",
        "POST",
        f"{URLS['cart']}/cart/{cart_id}/items",
        json={
            "product_id": item.id,
            "product_name": item.name,
            "quantity": body.quantity,
            "unit_price": item.price,
        },
    )
    if resp.status_code != 200:
        raise HTTPException(resp.status_code, resp.text)
    cart = resp.json()
    if shield.config.reservations:
        cart["holds"] = await _holds(cart_id)
    return cart


@app.post("/api/cart/rehold")
async def rehold(request: Request, response: Response) -> dict[str, Any]:
    """Re-reserves cart lines whose hold expired (fails per line if stock is gone)."""
    cart_id = _cart_id(request, response)
    if not shield.config.reservations:
        return {"reserved": [], "failed": []}
    _guard(request, cart_id, "rehold")
    cart = (await _call("cart", "GET", f"{URLS['cart']}/cart/{cart_id}")).json()
    holds = await _holds(cart_id)
    reserved, failed = [], []
    for line in cart.get("items", []):
        have = holds.get(line["product_id"], {})
        missing = line["quantity"] - (have.get("quantity", 0) if have.get("seconds_left") else 0)
        if missing <= 0:
            continue
        try:
            await _create_hold(cart_id, line["product_id"], missing)
            reserved.append(line["product_id"])
        except HTTPException as exc:
            failed.append({"product_id": line["product_id"], "reason": str(exc.detail)})
    return {"reserved": reserved, "failed": failed}


@app.delete("/api/cart")
async def clear_cart(request: Request, response: Response) -> dict[str, str]:
    cart_id = _cart_id(request, response)
    await _call("cart", "DELETE", f"{URLS['cart']}/cart/{cart_id}")
    # Return reserved stock immediately rather than waiting for the TTL.
    await _call("inventory", "DELETE", f"{URLS['inventory']}/inventory/holds/{cart_id}")
    return {"status": "cleared"}


class CheckoutBody(BaseModel):
    name: str = "Guest"
    payment_method: str = "credit_card"


@app.post("/api/checkout")
async def checkout(body: CheckoutBody, request: Request, response: Response) -> dict[str, Any]:
    cart_id = _cart_id(request, response)
    _guard(request, cart_id, "checkout")
    t0 = time.perf_counter()
    resp = await _call(
        "checkout",
        "POST",
        f"{URLS['checkout']}/checkout",
        json={
            "cart_id": cart_id,
            "user_id": body.name or "guest",
            "payment_method": body.payment_method,
            "hold_id": cart_id if shield.config.reservations else None,
        },
    )
    elapsed = round((time.perf_counter() - t0) * 1000, 1)
    if resp.status_code != 200:
        raise HTTPException(
            resp.status_code, {"message": _error_detail(resp), "latency_ms": elapsed}
        )
    data = resp.json()
    data["latency_ms"] = elapsed
    shield.room.release(cart_id)  # purchase done: give the slot to the next shopper
    return data


@app.get("/api/health")
def health() -> dict[str, Any]:
    snap = telemetry.snapshot(slo, runner.current)
    snap["testbed"] = testbed.status()["state"]
    snap["testbed_label"] = TESTBED_LABEL
    snap["write_protected"] = bool(LAB_TOKEN)
    snap["slo"] = slo.__dict__
    cfg = shield.config
    snap["shield"] = {
        "waiting_room": cfg.waiting_room,
        "reservations": cfg.reservations,
        "bot_defense": cfg.bot_defense,
        "room_open": shield.room.is_open(cfg, time.time()),
        "queue_length": len(shield.room.queue),
        "hold_ttl_s": cfg.hold_ttl_s,
    }
    return snap


# ---------------------------------------------------------------------------
# flash-sale shield (shopper-facing)
# ---------------------------------------------------------------------------


@app.post("/api/shield/join")
def shield_join(request: Request, response: Response) -> dict[str, Any]:
    return _decision_response(shield.join(_cart_id(request, response), _peer_ip(request)))


@app.get("/api/shield/queue")
def shield_queue(request: Request, response: Response) -> dict[str, Any]:
    return shield.queue_status(_cart_id(request, response))


@app.post("/api/shield/challenge")
def shield_challenge(request: Request, response: Response) -> dict[str, Any]:
    return shield.challenge(_cart_id(request, response))


class SolveBody(BaseModel):
    challenge: str = Field(max_length=64)
    nonce: str = Field(max_length=32)


@app.post("/api/shield/solve")
def shield_solve(body: SolveBody, request: Request, response: Response) -> dict[str, Any]:
    return _decision_response(shield.solve(_cart_id(request, response), body.challenge, body.nonce))


# ---------------------------------------------------------------------------
# testbed + lab API
# ---------------------------------------------------------------------------


@app.get("/api/testbed")
def testbed_status() -> dict[str, Any]:
    return testbed.status()


@app.post("/api/testbed/apply")
async def testbed_apply(body: dict[str, Any]) -> dict[str, Any]:
    if runner.busy():
        raise HTTPException(409, "A load test is running; cancel it before changing the testbed.")
    try:
        cfg = TestbedConfig.from_dict(body)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return await run_in_threadpool(testbed.apply, cfg)


def _groq_key() -> str | None:
    k = os.getenv("GROQ_API_KEY")
    if k:
        return k.strip()
    try:
        return (REPO_DIR / ".livelab" / "groq_token").read_text().strip() or None
    except OSError:
        return None


async def _diagnose_context() -> dict[str, Any]:
    """Compact snapshot of what's happening now, for the AI to reason over. No secrets, no PII.
    Kept small (well under ~1500 tokens) so it fits Groq's free-tier per-minute budget."""
    try:
        fz = await flutterzon.status(slo.p95_ms, slo.error_pct)
    except Exception:  # noqa: BLE001
        fz = {}
    mon = fz.get("monitor") or {}
    ov = mon.get("overall") or {}
    bad_groups = [{"g": g.get("group"), "status": g.get("status"), "p95_ms": g.get("p95_ms"), "err%": g.get("error_pct")}
                  for g in (mon.get("groups") or []) if g.get("status") in ("warning", "violated")]
    inst = [{"i": (i.get("instance") or "").split(":")[-1], "status": i.get("status"), "cpu": i.get("cpu_cores"),
             "loop_p99_ms": i.get("eventloop_lag_p99_ms"), "pool": i.get("db_pool")}
            for i in (mon.get("instances") or [])]
    bn = mon.get("bottleneck") or {}
    ld = fz.get("load") or {}
    sh = fz.get("shield") or {}
    routes = {r.get("id"): {"ms": r.get("last_ms"), "p95": r.get("p95_ms"), "health": r.get("health")}
              for r in (fz.get("routes") or [])}
    faults = {k.get("param"): k.get("value") for k in ((fz.get("last_sync") or {}).get("results") or []) if k.get("value")}
    return {
        "slo": {"p95_ms": slo.p95_ms, "error_pct": slo.error_pct},
        "overall": {"status": ov.get("status"), "p95_ms": ov.get("p95_ms"), "err%": ov.get("error_pct"),
                    "rps": ov.get("rps"), "instances_up": ov.get("instances_up"), "of": ov.get("instances_total")},
        "unhealthy_route_groups": bad_groups,
        "instances": inst,
        "bottleneck_heuristic": {"suspect": bn.get("suspect"), "why": bn.get("explanation")},
        "active_injected_faults": faults,
        "testbed_config": testbed.status().get("config"),
        "probe_latency_ms": routes,
        "load_generator": {"state": ld.get("state"), "requested_rps": ld.get("requested_rps"),
                           "achieved_rps": ld.get("achieved_rps"), "saturated": ld.get("generator_saturated")},
        "shield": {"layers": sh.get("layers"), "queued": (sh.get("counters") or {}).get("queue_required"),
                   "blocked": (sh.get("counters") or {}).get("blocked")},
        "notes": ("flutterzon 'checkout' probe is a login-less DRY-RUN: HTTP 401 is the expected healthy outcome "
                  "(judge it by latency only). 'bottleneck' is a heuristic, not proven causation."),
    }


class AiBody(BaseModel):
    question: str = Field(default="What is the problem happening right now, and what should I change?", max_length=400)


@app.post("/api/ai-summary")
async def ai_summary(body: AiBody | None = None) -> dict[str, Any]:
    key = _groq_key()
    if not key:
        raise HTTPException(503, "No Groq API key configured (set GROQ_API_KEY or .livelab/groq_token).")
    body = body or AiBody()
    ctx = await _diagnose_context()
    system = ("You are an SRE assistant analysing a live e-commerce web-app testbed (Flutterzon) run by the "
              "SCOPE-X constraint-discovery project. You are given a JSON snapshot of live metrics: SLO targets, "
              "per-route and per-instance latency/errors, a bottleneck heuristic, active injected faults, load "
              "generator state, and the flash-sale shield. Answer in plain English for the operator. Be concise "
              "(<= 180 words). State: (1) is the SLO being met right now? (2) what, if anything, is wrong and the "
              "most likely cause, citing the actual numbers; (3) one or two concrete things to change. Only use "
              "the numbers given — never invent values. If everything is healthy, say so plainly. The 'bottleneck' "
              "field is a heuristic, not proven causation; treat it as such.")
    assert _client is not None
    try:
        r = await _client.post(GROQ_URL, timeout=30.0, headers={"Authorization": f"Bearer {key}"},
                               json={"model": GROQ_MODEL, "temperature": 0.2, "max_tokens": 700,
                                     "messages": [{"role": "system", "content": system},
                                                  {"role": "user", "content": f"{body.question}\n\nLive snapshot:\n{json.dumps(ctx, default=str)}"}]})
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Could not reach Groq: {e}") from e
    if r.status_code >= 400:
        detail = r.json().get("error", {}).get("message", r.text[:200]) if r.headers.get("content-type", "").startswith("application/json") else r.text[:200]
        raise HTTPException(502, f"Groq error {r.status_code}: {detail}")
    data = r.json()
    text = (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()
    usage = data.get("usage") or {}
    return {"summary": text or "(no response)", "model": GROQ_MODEL, "at": time.time(),
            "tokens": usage.get("total_tokens"), "context": ctx}


@app.get("/api/flutterzon")
async def flutterzon_status() -> dict[str, Any]:
    return await flutterzon.status(slo.p95_ms, slo.error_pct)


@app.get("/api/lab/formal")
def lab_formal() -> dict[str, Any]:
    """Model-checking results saved by scripts/run_model_check.py."""
    try:
        return json.loads((REPO_DIR / "data" / "formal_summary.json").read_text())
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "No results yet: run python scripts/run_model_check.py") from exc


@app.post("/api/lab/formal/replay")
async def lab_formal_replay() -> dict[str, Any]:
    """Runs the fault-injection tests on the real checkout code, now, and reports each result."""
    command = [sys.executable, "-m", "pytest", "tests/test_checkout_saga.py", "-v", "-p", "no:warnings", "--no-header"]
    try:
        done = await jobs.run(command, REPO_DIR)
    except TimeoutError as exc:
        raise HTTPException(504, f"Fault tests did not finish: {exc}") from exc
    results = re.findall(r"::(\S+) (PASSED|FAILED|ERROR)", done["stdout"])
    if not results:
        raise HTTPException(500, f"Fault tests did not run: {(done['stderr'] or done['stdout'])[-300:]}")
    return {"ok": done["returncode"] == 0, "results": [{"test": t, "outcome": o} for t, o in results]}


@app.get("/api/lab/logs")
def lab_logs() -> dict[str, Any]:
    """Log pipeline results saved by scripts/run_log_pipeline.py (synthetic logs)."""
    try:
        return json.loads((REPO_DIR / "data" / "logintel_summary.json").read_text())
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "No results yet: run python scripts/run_log_pipeline.py") from exc


@app.get("/api/lab/logs/live")
async def lab_logs_live(cursor: str = "") -> dict[str, Any]:
    """New lines from the two apps' own log files, labelled locally."""
    from scopex.logintel import live

    try:
        offsets = json.loads(cursor) if cursor else {}
    except ValueError as exc:
        raise HTTPException(422, "cursor must be JSON") from exc
    return live.read(offsets if isinstance(offsets, dict) else {})


_last_mail = {"at": 0.0}
MAIL_GAP_S = 30.0


@app.post("/api/lab/logs/mail")
async def lab_logs_mail(request: Request, body: dict[str, Any]) -> dict[str, Any]:
    """Emails the current logs to the recipients in .livelab/mail.json (never chosen by the caller)."""
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise HTTPException(415, "JSON only")  # stops other web pages posting here silently
    site = body.get("site", "")
    if site not in ("", "flutterzon", "myntra"):
        raise HTTPException(422, "unknown site")
    wait = MAIL_GAP_S - (time.time() - _last_mail["at"])
    if wait > 0:
        raise HTTPException(429, f"A mail was just sent. Try again in {int(wait) + 1} seconds.")
    _last_mail["at"] = time.time()
    try:
        command = [sys.executable, "-m", "scopex.logintel.alerter", "--now", f"--site={site}"]
        done = await jobs.run(command, REPO_DIR, 120.0)
    except TimeoutError as exc:
        raise HTTPException(504, str(exc)) from exc
    out = next((x for x in done["stdout"].splitlines() if x.startswith("RESULT ")), None)
    if out is None:
        raise HTTPException(500, f"Mail failed: {done['stderr'][-300:]}")
    return json.loads(out[7:])


@app.post("/api/lab/logs/classify")
async def lab_logs_classify(body: dict[str, Any]) -> dict[str, Any]:
    """Classifies one pasted line (regex, then similarity, then Groq with the line masked)."""
    line = str(body.get("line", "")).strip()[:500]
    if not line:
        raise HTTPException(422, "line is required")
    try:
        # One argument, "--line=...", so a line starting with "-" cannot be read as an option.
        done = await jobs.run([sys.executable, "scripts/run_log_pipeline.py", f"--line={line}"], REPO_DIR, 90.0)
    except TimeoutError as exc:
        raise HTTPException(504, str(exc)) from exc
    out = next((x for x in done["stdout"].splitlines() if x.startswith("RESULT ")), None)
    if out is None:
        raise HTTPException(500, f"Classifier failed: {done['stderr'][-300:]}")
    return json.loads(out[7:])


class MirrorBody(BaseModel):
    enabled: bool


@app.post("/api/flutterzon/mirror")
async def flutterzon_mirror(body: MirrorBody) -> dict[str, Any]:
    return await flutterzon.set_enabled(body.enabled)


# ---------------------------------------------------------------------------
# Inject page: play with Flutterzon's constraints and load from the Lab
# (relayed to livelab/control and livelab/load with the admin token, server side)
# ---------------------------------------------------------------------------


async def _relay(which: str, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    status, data = await flutterzon.forward(which, method, path, body)
    if status >= 400:
        msg = data.get("error") or data.get("detail") if isinstance(data, dict) else str(data)
        raise HTTPException(status, msg if isinstance(msg, str) else json.dumps(msg))
    return data


@app.get("/api/inject/params")
async def inject_params() -> Any:
    return await _relay("control", "GET", "/control/params")


@app.get("/api/inject/events")
async def inject_events(since_id: int = 0, limit: int = 150) -> Any:
    return await _relay("control", "GET", f"/control/events?since_id={int(since_id)}&limit={min(500, int(limit))}")


@app.post("/api/inject/set")
async def inject_set(body: dict[str, Any]) -> Any:
    allowed = {k: body[k] for k in ("param", "value", "target", "duration_s", "reason") if k in body}
    allowed.setdefault("reason", "Inject page")
    return await _relay("control", "POST", "/control/set", allowed)


@app.post("/api/inject/reset")
async def inject_reset() -> Any:
    out = await _relay("control", "POST", "/control/reset", {"reason": "Reset all (Inject page)"})
    flutterzon._dirty = True  # put the Lab-mirrored constraints back right away
    return out


@app.post("/api/inject/safe-mode")
async def inject_safe_mode(body: dict[str, Any]) -> Any:
    return await _relay("control", "POST", "/control/safe-mode",
                        {"enabled": bool(body.get("enabled", True)), "reason": "Inject page"})


@app.post("/api/inject-chaos")
async def inject_chaos(body: dict[str, Any]) -> Any:
    allowed = {k: body[k] for k in ("action", "replicas") if k in body}
    allowed["reason"] = "Inject page chaos"
    return await _relay("control", "POST", "/control/chaos", allowed)


@app.get("/api/inject-load")
async def inject_load_state() -> Any:
    snap, prof = await asyncio.gather(flutterzon.forward("load", "GET", "/load/snapshot"),
                                      flutterzon.forward("load", "GET", "/load/profiles"))
    if snap[0] >= 400:
        raise HTTPException(snap[0], snap[1].get("error") if isinstance(snap[1], dict) else "load generator error")
    return {"snapshot": snap[1], "profiles": prof[1] if prof[0] == 200 else None}


@app.post("/api/inject/load/{action}")
async def inject_load(action: str, body: dict[str, Any] | None = None) -> Any:
    if action not in ("start", "set", "stop", "burst"):
        raise HTTPException(404, "unknown load action")
    b = dict(body or {})
    b.setdefault("reason", f"Inject page: {action}")
    return await _relay("load", "POST", f"/load/{action}", b)


class SLOBody(BaseModel):
    p95_ms: float = Field(gt=0, le=60000)
    error_pct: float = Field(ge=0, le=100)


@app.post("/api/lab/slo")
def set_slo(body: SLOBody) -> dict[str, float]:
    slo.p95_ms, slo.error_pct = body.p95_ms, body.error_pct
    return slo.__dict__


@app.get("/api/lab/constraints")
def lab_constraints() -> list[dict[str, Any]]:
    return load_constraint_registry()


@app.get("/api/lab/repository")
async def lab_repository() -> dict[str, Any]:
    """Constraint repository built only from real testbed runs saved on disk."""
    return await run_in_threadpool(real_repository.build)


@app.get("/api/lab/math")
async def lab_math() -> dict[str, Any]:
    """Live artifacts behind the project's maths: the CEGIS/Z3 verification run and the
    learned + measured constraints, read from the real run data on disk."""
    data_dir = REPO_DIR / "data"

    def rd(name: str) -> Any:
        try:
            return json.loads((data_dir / name).read_text())
        except (OSError, ValueError):
            return None

    repo = await run_in_threadpool(real_repository.build)
    observed = [c for c in (repo.get("constraints") or []) if not c.get("is_baseline") and c.get("constraint")]
    return {
        "label": repo.get("label"),
        "cegis": rd("verification_summary.json"),
        "learned": (repo.get("learned") or {}).get("rules") or [],
        "learned_region": (repo.get("learned") or {}).get("region"),
        "observed_constraints": observed[:8],
        "baseline_config": repo.get("baseline_config"),
    }


@app.post("/api/lab/cegis/run")
async def lab_cegis_run(body: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run the CEGIS/Z3 verification loop live. Z3 proposes counterexamples and each is
    evaluated on the model simulation (labelled "verified in model"). Fast and self-contained."""
    budget = max(1, min(8, int((body or {}).get("budget", 5))))

    def run() -> dict[str, Any]:
        from scopex.discovery.verification import VerificationLoop
        return VerificationLoop(budget=budget).run().to_dict()

    try:
        return await run_in_threadpool(run)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"CEGIS run failed: {exc}") from exc


@app.get("/api/lab/runs")
async def lab_runs(limit: int = 400) -> dict[str, Any]:
    """Every saved experiment run as a reproducibility/validity row (config, bound, p95,
    load-generator saturation, git commit). Read straight from data/experiments on disk."""
    exp_dir = REPO_DIR / "data" / "experiments"

    def build() -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        files = sorted(exp_dir.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
        for f in files:
            if f.name.startswith("config_apply_"):
                continue
            try:
                d = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            if not isinstance(d, dict) or "experiment" not in d:
                continue
            res = d.get("result") or {}
            ob = res.get("observed_bound") or {}
            steps = d.get("steps") or []
            cfg = d.get("testbed_config") or {}
            saturated = any(st.get("client_saturated") for st in steps)
            p95 = None
            for st in steps:
                v = st.get("checkout_p95_ms")
                if v is not None and st.get("meets_slo"):
                    p95 = v
            rows.append({
                "id": d.get("test_id"), "kind": d.get("experiment"), "status": d.get("status"),
                "label": d.get("label"), "finished_at": d.get("finished_at"),
                "git_commit": (d.get("git_commit") or "")[:8],
                "duration_s": round((d.get("finished_at") or 0) - (d.get("started_at") or 0), 1) or None,
                "config": {k: cfg.get(k) for k in ("checkout_workers", "payment_latency_ms", "cache_enabled", "db_pool_size")},
                "bound_last_ok": ob.get("last_rps_meeting_slo"), "bound_first_violation": ob.get("first_rps_violating_slo"),
                "constraint": ob.get("constraint") or res.get("aborted") or ("meets SLO" if res.get("meets_slo") else None),
                "p95_at_bound_ms": round(p95, 1) if p95 is not None else None,
                "steps": len(steps), "generator_saturated": saturated,
                "valid": d.get("status") == "done",
            })
            if len(rows) >= limit:
                break
        return rows

    return {"runs": await run_in_threadpool(build)}


@app.get("/api/lab/validity")
async def lab_validity() -> dict[str, Any]:
    """Statistical-validity layer (feature #3): per-config boundary mean, sd, 95% CI and a
    stable/noisy verdict from the repeated real testbed runs. No synthetic numbers."""
    from storefront.validity import build_validity
    return await run_in_threadpool(build_validity)


@app.get("/api/lab/relearn")
def lab_relearn() -> dict[str, Any]:
    """Relearn-after-change study (simulated), as saved by scripts/run_relearn.py."""
    try:
        return json.loads((REPO_DIR / "data" / "relearn_summary.json").read_text())
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "No study yet: run python scripts/run_relearn.py") from exc


@app.get("/api/lab/relearn/map")
async def lab_relearn_map(change: str = "slow_payment", seed: int = 0) -> dict[str, Any]:
    """Step-by-step boundary maps for the live map (simulated, computed on request)."""
    from scopex.discovery.relearn import trace_map

    try:
        return await run_in_threadpool(trace_map, change, max(0, min(seed, 999)))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/lab/scorecard")
async def lab_scorecard() -> dict[str, Any]:
    from storefront import insights

    return await run_in_threadpool(insights.scorecard, slo.p95_ms)


def _rps(body: dict[str, Any]) -> float:
    try:
        return min(800.0, max(1.0, float(body.get("rps", 50))))
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, "rps must be a number") from exc


@app.post("/api/lab/predict")
async def lab_predict(body: dict[str, Any]) -> dict[str, Any]:
    """Forecast the next steady test on the current testbed config, before running it."""
    from storefront import insights

    return await run_in_threadpool(insights.forecast, asdict(testbed.config), _rps(body), slo.p95_ms)


@app.post("/api/lab/advise")
async def lab_advise(body: dict[str, Any]) -> dict[str, Any]:
    from storefront import insights

    return await run_in_threadpool(insights.advise, _rps(body))


# Strategy evaluation (before/after, Welch's t-test), failures, experiment tracker and the policy
# engine — read from results/ and data/ on disk. See storefront/strategies.py.
@app.get("/api/lab/strategies")
async def lab_strategies(profile: str = "flash_sale") -> dict[str, Any]:
    from storefront import strategies

    return await run_in_threadpool(strategies.comparison, profile)


@app.get("/api/lab/failures")
async def lab_failures() -> dict[str, Any]:
    from storefront import strategies

    return await run_in_threadpool(strategies.failures)


@app.get("/api/lab/experiments")
async def lab_experiments() -> dict[str, Any]:
    from storefront import strategies

    return await run_in_threadpool(strategies.experiments)


@app.post("/api/lab/policy")
async def lab_policy(body: dict[str, Any]) -> dict[str, Any]:
    from storefront import strategies

    try:
        return await run_in_threadpool(strategies.recommend, body)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


_transfer_lock = asyncio.Lock()


@app.get("/api/lab/transfer")
def lab_transfer() -> dict[str, Any]:
    try:
        saved = json.loads((REPO_DIR / "data" / "transfer_summary.json").read_text())
    except (OSError, ValueError):
        saved = None
    return {"running": _transfer_lock.locked(), "result": saved}


@app.post("/api/lab/transfer/run")
async def lab_transfer_run() -> dict[str, Any]:
    """Steps real read-only load on both local apps (capped, stops at the first violation)."""
    from storefront import transfer

    if _transfer_lock.locked() or runner.busy():
        raise HTTPException(409, "A load test is already running.")
    async with _transfer_lock:
        try:
            return await transfer.run_isolated()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"Transfer probe failed (are both apps running?): {exc}") from exc


@app.post("/api/lab/whatif")
async def lab_whatif(body: dict[str, Any]) -> dict[str, Any]:
    return await run_in_threadpool(what_if, WhatIfConfig.from_dict(body), slo)


class TestBody(BaseModel):
    kind: str = Field(pattern="^(steady|sweep|flash|drop|scaling)$")
    params: dict[str, Any] = Field(default_factory=dict)


def _validated_params(kind: str, p: dict[str, Any]) -> dict[str, Any]:
    share = min(1.0, max(0.0, float(p.get("checkout_share", 0.5))))
    if kind == "steady":
        return {
            "rps": min(800.0, max(1.0, float(p.get("rps", 20)))),
            "duration": min(120.0, max(3.0, float(p.get("duration", 15)))),
            "checkout_share": share,
        }
    if kind == "flash":
        return {
            "base_rps": min(200.0, max(1.0, float(p.get("base_rps", 5)))),
            "peak_rps": min(800.0, max(1.0, float(p.get("peak_rps", 80)))),
            "duration": min(60.0, max(3.0, float(p.get("duration", 10)))),
            "checkout_share": share,
        }
    levels = sorted({min(800.0, max(1.0, float(v))) for v in p.get("levels", [5, 10, 20, 40, 80])})
    return {
        "levels": levels[:12],
        "step_seconds": min(30.0, max(3.0, float(p.get("step_seconds", 6)))),
        "checkout_share": share,
    }


@app.post("/api/lab/tests")
async def start_test(body: TestBody, request: Request) -> dict[str, Any]:
    if runner.busy():
        raise HTTPException(409, "Another load test is already running.")
    status = testbed.status()
    if status["state"] != "running":
        raise HTTPException(409, f"Testbed is {status['state']}. Apply a config first.")
    if body.kind == "scaling":
        try:
            params = scaling.validate_params(body.params, _validated_params("sweep", body.params))
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        test = LoadTest(id=uuid.uuid4().hex[:8], kind="scaling", params=params)
        runner.tests[test.id] = test
        runner.current = test
        test.status = "running"
        # Blocking resets use asyncio.to_thread inside; FastAPI's run_in_threadpool
        # fails outside a request context.
        scaling.start(scaling.run_scaling(test, runner, testbed, SLO(slo.p95_ms, slo.error_pct)))
        return test.to_dict()
    if body.kind == "drop":
        test = LoadTest(id=uuid.uuid4().hex[:8], kind="drop", params=dict(body.params))
        runner.tests[test.id] = test
        runner.current = test
        test.status = "running"
        # Simulated shoppers must reach the store over loopback so their per-shopper
        # X-Forwarded-For IPs are trusted; behind a public proxy use SCOPEX_INTERNAL_URL.
        base = os.getenv("SCOPEX_INTERNAL_URL") or str(request.base_url)
        asyncio.create_task(run_drop(test, runner, shield, base, status["config"]))
        return test.to_dict()
    test = LoadTest(
        id=uuid.uuid4().hex[:8], kind=body.kind, params=_validated_params(body.kind, body.params)
    )
    runner.tests[test.id] = test
    asyncio.create_task(runner.run(test, status["config"], SLO(slo.p95_ms, slo.error_pct)))
    asyncio.create_task(flutterzon.mirror_load(test.id, test.kind, test.params))  # same load on Flutterzon
    return test.to_dict()


@app.get("/api/lab/tests/{test_id}")
def get_test(test_id: str) -> dict[str, Any]:
    test = runner.tests.get(test_id)
    if not test:
        raise HTTPException(404, "Unknown test")
    return test.to_dict()


@app.post("/api/lab/tests/{test_id}/cancel")
async def cancel_test(test_id: str) -> dict[str, str]:
    test = runner.tests.get(test_id)
    if not test:
        raise HTTPException(404, "Unknown test")
    test.cancel = True
    if flutterzon.load.get("lab_test") == test_id:
        asyncio.create_task(flutterzon.stop_load(f"Constraint Lab test {test_id} cancelled"))
    return {"status": "cancelling"}


@app.get("/api/lab/history")
def history() -> list[dict[str, Any]]:
    return list(runner.history)


@app.get("/api/lab/shield")
def lab_shield() -> dict[str, Any]:
    return shield.status()


@app.post("/api/lab/shield/config")
def lab_shield_config(body: dict[str, Any]) -> dict[str, Any]:
    if runner.busy():
        raise HTTPException(409, "A test is running; wait for it to finish.")
    try:
        shield.configure(body)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    flutterzon.shield_changed()  # same shield in front of the Flutterzon website
    return shield.status()


@app.post("/api/lab/shield/reset")
def lab_shield_reset() -> dict[str, Any]:
    shield.reset_state()
    flutterzon.shield_changed(reset=True)
    return shield.status()

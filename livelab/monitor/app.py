"""Live Lab monitor API (Task F6).

GET  /api/snapshot             p50/p95/p99, throughput, errors, in-flight, event-loop lag, DB time,
                               DB pool, cache hit ratio, CPU, memory — per route, group and instance;
                               SLO status per group; bottleneck heuristic
GET  /api/history?window=5m    aligned time series for charts (null = no data at that step)
GET  /stream                   Server-Sent Events: a snapshot every STREAM_INTERVAL_S (1.5 s)
GET  /api/slo                  current thresholds
POST /api/slo  {p95_ms, error_pct, warn_fraction}   (admin token)
GET  /api/health
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from livelab.monitor import core, targets

BASE_DIR = Path(__file__).resolve().parents[2]
TOKEN_FILE = Path(os.getenv("SCOPEX_ADMIN_TOKEN_FILE", BASE_DIR / ".livelab" / "admin_token"))
LOAD_URL = os.getenv("SCOPEX_LOAD_URL", "http://127.0.0.1:8092").rstrip("/")
STREAM_INTERVAL_S = min(2.0, max(1.0, float(os.getenv("SCOPEX_STREAM_INTERVAL_S", "1.5"))))


def _token() -> str | None:
    if os.getenv("SCOPEX_ADMIN_TOKEN"):
        return os.environ["SCOPEX_ADMIN_TOKEN"].strip()
    try:
        return TOKEN_FILE.read_text().strip() or None
    except OSError:
        return None


class SLOBody(BaseModel):
    p95_ms: float | None = None
    error_pct: float | None = None
    warn_fraction: float | None = None


def create_app(prom: core.Prom | None = None, sync_targets: bool = True) -> FastAPI:
    state: dict[str, Any] = {"slo": core.SLO(), "cache": None, "cache_at": 0.0, "lock": None}

    async def sync_loop() -> None:
        while True:
            try:
                targets.write_targets()
            except OSError:
                pass
            await asyncio.sleep(10)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        state["prom"] = prom or core.Prom()
        state["http"] = httpx.AsyncClient(timeout=2.0)
        state["lock"] = asyncio.Lock()
        task = asyncio.create_task(sync_loop()) if sync_targets else None
        yield
        if task:
            task.cancel()
        await state["http"].aclose()

    app = FastAPI(title="SCOPE-X Live Lab monitor", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"], allow_headers=["*"])

    async def load_summary() -> dict[str, Any] | None:
        try:
            s = (await state["http"].get(LOAD_URL + "/load/snapshot")).json()
        except (httpx.HTTPError, ValueError):
            return None
        g = s.get("generator") or {}
        return {k: s.get(k) for k in ("state", "profile", "phase", "requested_rps", "requested_rps_window_avg",
                                      "achieved_rps", "error_pct", "elapsed_s", "remaining_s")} | {
            "generator_saturated": g.get("saturated"), "generator_reasons": g.get("reasons")}

    async def current(max_age: float = 1.0, service: str = core.DEFAULT_SERVICE) -> dict[str, Any]:
        """One Prometheus round per (service, max_age), shared by every caller (SSE + polling)."""
        cache = state.setdefault("cache_by", {})
        async with state["lock"]:
            ent = cache.get(service)
            if ent is None or time.time() - ent[1] > max_age:
                snap, load = await asyncio.gather(core.snapshot(state["prom"], state["slo"], service=service), load_summary())
                snap["load_generator"] = load  # the load generator currently drives Flutterzon only
                cache[service] = (snap, time.time())
            return cache[service][0]

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        try:
            await state["prom"].query("vector(1)")
            ok, err = True, None
        except core.PromUnavailable as e:
            ok, err = False, str(e)
        return {"status": "ok", "prometheus_ok": ok, "prometheus_error": err, "prometheus_url": state["prom"].url}

    @app.get("/api/services")
    def services() -> dict[str, Any]:
        return {"services": [{"id": k, **v} for k, v in core.SERVICES.items()], "default": core.DEFAULT_SERVICE}

    def _svc(service: str) -> str:
        return service if service in core.SERVICES else core.DEFAULT_SERVICE

    @app.get("/api/snapshot")
    async def snapshot(service: str = Query(core.DEFAULT_SERVICE)) -> dict[str, Any]:
        return await current(service=_svc(service))

    @app.get("/api/history")
    async def history(window: str = Query("5m"), rate_window: str = Query("30s", pattern=r"^\d{1,4}[smh]$"),
                      service: str = Query(core.DEFAULT_SERVICE)) -> dict[str, Any]:
        try:
            return await core.history(state["prom"], window, rate_window, service=_svc(service))
        except ValueError as e:
            raise HTTPException(422, str(e)) from e

    @app.get("/api/slo")
    def get_slo() -> dict[str, Any]:
        return asdict(state["slo"])

    @app.post("/api/slo")
    def set_slo(body: SLOBody, x_scopex_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        tok = _token()
        if not tok or not x_scopex_admin_token or not hmac.compare_digest(x_scopex_admin_token.encode(), tok.encode()):
            raise HTTPException(401, "missing or invalid admin token")
        new = core.SLO(**{**asdict(state["slo"]), **{k: v for k, v in body.model_dump().items() if v is not None}})
        try:
            new.validate()
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        state["slo"] = new
        state["cache_by"] = {}
        return asdict(new)

    @app.get("/stream")
    async def stream(request: Request, service: str = Query(core.DEFAULT_SERVICE)) -> StreamingResponse:
        svc = _svc(service)
        async def gen() -> AsyncIterator[str]:
            yield "retry: 3000\n\n"
            while not await request.is_disconnected():
                snap = await current(max_age=STREAM_INTERVAL_S * 0.8, service=svc)
                yield f"event: snapshot\ndata: {json.dumps(snap, separators=(',', ':'))}\n\n"
                await asyncio.sleep(STREAM_INTERVAL_S)
        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return app

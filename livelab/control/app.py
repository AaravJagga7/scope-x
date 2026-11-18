"""Live Lab control API (Task F4).

GET  /control/params   knob registry: bounds, safe ceilings, current values, revert countdowns (public)
POST /control/set      {param, value, target, duration_s, reason, actor}            (admin token)
POST /control/reset    {reason, actor}                                              (admin token)
POST /control/safe-mode {enabled, reason, actor}                                    (admin token)
GET  /control/events   ?since_id=&limit=&kind=&param=                               (public, read-only)
POST /control/events   {kind, ...} from other Live Lab components, kind load_* / lab_* (admin token)
GET  /control/config   effective non-baseline values for backends/proxy             (admin token)
GET  /control/health
GET  /lab/backends     per-instance health scraped from each Flutterzon backend's /metrics (public)

Auth: header ``X-Scopex-Admin-Token`` (or ``Authorization: Bearer``), compared in constant time.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from livelab.control import backends, chaos
from livelab.control.actuators import Actuator, SystemActuator, observed_heap_mb
from livelab.control.state import ControlError, ControlState
from livelab.control.store import BASE_DIR, EventStore

DEFAULT_TOKEN_FILE = BASE_DIR / ".livelab" / "admin_token"
PIDS_FILE = BASE_DIR / ".flutterzon_pids.json"


def load_or_create_token(path: Path = DEFAULT_TOKEN_FILE, create: bool = True) -> str | None:
    env = os.getenv("SCOPEX_ADMIN_TOKEN")
    if env:
        return env.strip()
    if path.exists():
        tok = path.read_text().strip()
        if tok:
            return tok
    if not create:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    tok = secrets.token_urlsafe(32)
    path.write_text(tok + "\n")
    path.chmod(0o600)
    return tok


def observed_replicas() -> int | None:
    """Replica count of the running local testbed, so 'baseline' means what is actually running."""
    try:
        data = json.loads(PIDS_FILE.read_text())
        n = len(data.get("backends") or [])
        return n or None
    except Exception:
        return None


class SetBody(BaseModel):
    param: str
    value: Any
    target: str | None = None
    duration_s: float | None = Field(default=None, description="auto-revert after N s; faults default 120")
    reason: str = ""
    actor: str | None = None


class ResetBody(BaseModel):
    reason: str = ""
    actor: str | None = None


class ExternalEventBody(BaseModel):
    kind: str = Field(pattern=r"^(load|lab)_[a-z_]{1,40}$")
    actor: str = Field(default="component", max_length=64)
    param: str | None = Field(default=None, max_length=64)
    target: str | None = Field(default=None, max_length=128)
    old: Any = None
    new: Any = None
    reason: str = Field(default="", max_length=500)
    outcome: str = Field(default="applied", max_length=32)
    details: dict[str, Any] = Field(default_factory=dict)


class SafeModeBody(BaseModel):
    enabled: bool
    reason: str = ""
    actor: str | None = None


def create_app(*, token: str, store: EventStore | None = None, actuator: Actuator | None = None,
               baseline_overrides: dict[str, Any] | None = None, **state_kwargs: Any) -> FastAPI:
    if not token or len(token) < 16:
        raise ValueError("admin token must be at least 16 characters")
    store = store or EventStore()
    state = ControlState(store, actuator or SystemActuator(), baseline_overrides=baseline_overrides, **state_kwargs)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        state.shutdown()
        if hasattr(state.actuator, "shutdown"):
            state.actuator.shutdown()  # lift any CPU throttle: never leave backends stopped

    app = FastAPI(title="SCOPE-X Live Lab control API", version="1.0", lifespan=lifespan)
    app.state.control = state
    app.state.store = store
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

    def require_admin(request: Request, x_scopex_admin_token: str | None = Header(default=None),
                      authorization: str | None = Header(default=None)) -> str:
        supplied = x_scopex_admin_token or ""
        if not supplied and authorization and authorization.lower().startswith("bearer "):
            supplied = authorization[7:]
        if not supplied or not hmac.compare_digest(supplied.strip().encode(), token.encode()):
            # Logged without any payload, so a probe cannot write values into the audit trail.
            store.append("auth_failure", actor=request.client.host if request.client else "unknown",
                         reason=f"{request.method} {request.url.path}", outcome="rejected")
            raise HTTPException(status_code=401, detail="missing or invalid admin token")
        return "admin"

    def actor_of(body_actor: str | None, request: Request) -> str:
        return (body_actor or request.headers.get("x-scopex-actor") or "api")[:64]

    @app.exception_handler(ControlError)
    async def _control_error(_req: Request, exc: ControlError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content={"error": exc.message, "event": exc.event})

    @app.get("/control/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "version": state.version, "safe_mode": state.safe_mode}

    @app.get("/control/params")
    def params() -> dict[str, Any]:
        return state.params_view()

    @app.get("/control/config")
    def config(_: str = Depends(require_admin)) -> dict[str, Any]:
        return state.config()

    @app.post("/control/set")
    def set_param(body: SetBody, request: Request, _: str = Depends(require_admin)) -> dict[str, Any]:
        ev = state.set(body.param, body.value, body.target, body.duration_s,
                       actor=actor_of(body.actor, request), reason=body.reason)
        return {"event": ev, "version": state.version}

    @app.post("/control/reset")
    def reset(request: Request, body: ResetBody | None = None, _: str = Depends(require_admin)) -> dict[str, Any]:
        body = body or ResetBody()
        return state.reset(actor=actor_of(body.actor, request), reason=body.reason)

    @app.post("/control/safe-mode")
    def safe_mode(body: SafeModeBody, request: Request, _: str = Depends(require_admin)) -> dict[str, Any]:
        ev = state.set_safe_mode(body.enabled, actor=actor_of(body.actor, request), reason=body.reason)
        return {"event": ev, "version": state.version}

    @app.post("/control/events")
    def add_event(body: ExternalEventBody, _: str = Depends(require_admin)) -> dict[str, Any]:
        """Same audit log for the load generator / Lab (kinds are namespaced so they can't impersonate knob changes)."""
        return {"event": store.append(body.kind, actor=body.actor, param=body.param, target=body.target, old=body.old,
                                      new=body.new, reason=body.reason, outcome=body.outcome, details=body.details)}

    @app.get("/lab/backends")
    def lab_backends() -> dict[str, Any]:
        return backends.summary(PIDS_FILE)

    @app.post("/control/chaos")
    def control_chaos(body: dict[str, Any], request: Request, _: str = Depends(require_admin)) -> dict[str, Any]:
        action = str(body.get("action", ""))
        actor = actor_of(body.get("actor"), request)
        if action in ("kill_one", "kill_all"):
            out = chaos.kill(action)
            store.append("chaos_kill", actor=actor, param="backends", new=action, reason=str(body.get("reason", ""))[:300],
                         details=out)
            return {"action": action, **out}
        if action == "recover":
            replicas = int(body.get("replicas") or len(chaos.backend_pids()) or 3)
            try:
                out = chaos.recover(replicas)
            except (RuntimeError, OSError) as e:
                raise HTTPException(502, str(e)) from e
            store.append("chaos_recover", actor=actor, param="backends", new=replicas, details=out)
            return {"action": action, **out}
        raise HTTPException(422, "action must be kill_one, kill_all or recover")

    @app.get("/control/events")
    def events(since_id: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=5000),
               kind: str | None = None, param: str | None = None) -> dict[str, Any]:
        return {"events": store.list(since_id=since_id, limit=limit, kind=kind, param=param)}

    return app


def build_default_app() -> FastAPI:
    token = load_or_create_token()
    assert token
    overrides: dict[str, Any] = {}
    n = observed_replicas()
    if n:
        overrides["replicas"] = n
    heap = observed_heap_mb()
    if heap:
        overrides["backend_memory_limit_mb"] = heap  # baseline = what the running backends actually use
    events_db = os.getenv("LIVELAB_EVENTS_DB")
    store = EventStore(events_db) if events_db else EventStore()
    return create_app(token=token, store=store, baseline_overrides=overrides)

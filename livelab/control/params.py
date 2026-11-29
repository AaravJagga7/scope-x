"""Live Lab knob registry (Task F4).

Every knob has hard bounds (never exceeded), a safe-mode ceiling (enforced while
safe mode is on, the default), a baseline default (= no effect), and an honest
``apply`` class saying how a change reaches the system:

- ``instant``   picked up by the backend/proxy on its next control poll (<= 0.5 s)
- ``reconnect`` applied at runtime by an in-process MongoDB reconnect (brief stall)
- ``restart``   needs the affected processes restarted (done by the actuator)
- ``compose``   only possible under Docker Compose (container resource limits)
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

Kind = Literal["fault", "config", "infra"]
Scope = Literal["route", "dependency", "global"]
Apply = Literal["instant", "reconnect", "restart", "compose"]

#: Feature groups understood by the backend hook (server/scopex/control.js FEATURES).
FEATURES = ("auth", "search", "products", "cart", "checkout", "orders", "admin")

#: Feature -> route templates. Must match server/scopex/control.js FEATURES (checked by a test);
#: routes under /admin/ belong to "admin", anything else to "other".
FEATURE_ROUTES: dict[str, tuple[str, ...]] = {
    "auth": ("/api/signup", "/api/signin", "/IsTokenValid", "/"),
    "search": ("/api/products/search/:name",),
    "products": ("/api/products", "/api/deal-of-the-day", "/api/get-product-rating/:id", "/api/get-ratings-average/:id",
                 "/api/get-average-ratings-length/:id", "/api/rate-product", "/api/get-four-images-offer",
                 "/api/get-keep-shopping-for", "/api/add-keep-shopping-for/:id"),
    "cart": ("/api/get-cart", "/api/add-to-cart", "/api/remove-from-cart/:id", "/api/delete-from-cart/:id",
             "/api/save-for-later", "/api/get-save-for-later", "/api/delete-from-later/:id", "/api/move-to-cart",
             "/api/get-wish-list", "/api/add-to-wish-list", "/api/delete-from-wish-list/:id", "/api/is-wishlisted/:id",
             "/api/add-to-cart-from-wish-list"),
    "checkout": ("/api/order", "/api/place-order-buy-now", "/api/save-user-address"),
    "orders": ("/api/orders/me", "/api/orders/search/:name"),
}


def feature_of(route: str) -> str:
    for f, routes in FEATURE_ROUTES.items():
        if route in routes:
            return f
    return "admin" if route.startswith("/admin/") else "other"


#: Route templates from docs/flutterzon-map.md §2.3 (Express templates as labelled in /metrics).
ROUTES = (
    "/api/signup", "/api/signin", "/IsTokenValid", "/",
    "/api/products", "/api/products/search/:name", "/api/deal-of-the-day",
    "/api/rate-product", "/api/get-product-rating/:id", "/api/get-ratings-average/:id",
    "/api/get-average-ratings-length/:id",
    "/api/get-cart", "/api/add-to-cart", "/api/remove-from-cart/:id", "/api/delete-from-cart/:id",
    "/api/save-for-later", "/api/get-save-for-later", "/api/delete-from-later/:id", "/api/move-to-cart",
    "/api/get-wish-list", "/api/add-to-wish-list", "/api/delete-from-wish-list/:id",
    "/api/is-wishlisted/:id", "/api/add-to-cart-from-wish-list",
    "/api/get-keep-shopping-for", "/api/add-keep-shopping-for/:id", "/api/save-user-address",
    "/api/order", "/api/place-order-buy-now", "/api/orders/me", "/api/orders/search/:name",
    "/api/get-four-images-offer",
)


@dataclass(frozen=True)
class Param:
    name: str
    kind: Kind
    type: Literal["int", "float", "bool", "enum"]
    default: Any
    description: str
    unit: str = ""
    min: float | None = None
    max: float | None = None
    safe_max: float | None = None
    choices: tuple[str, ...] = ()
    scope: Scope = "global"
    targets: tuple[str, ...] = ("all",)  # allowed targets for dependency/global scope
    apply: Apply = "instant"
    layer: str = "backend"
    notes: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["choices"] = list(self.choices)
        d["targets"] = list(self.targets) if self.scope != "route" else ["all", *FEATURES, *ROUTES]
        return d


_P = Param
PARAMS: dict[str, Param] = {p.name: p for p in [
    # ── Fault knobs ────────────────────────────────────────────────────────────
    _P("latency_ms", "fault", "int", 0, "Added latency before the handler runs", "ms",
       0, 5000, 2000, scope="route"),
    _P("latency_jitter_ms", "fault", "int", 0, "Uniform ± jitter around latency_ms", "ms",
       0, 2000, 1000, scope="route"),
    _P("error_rate_pct", "fault", "float", 0.0, "Share of requests failed with error_type", "%",
       0, 100, 50, scope="route"),
    _P("error_type", "fault", "enum", "500", "Injected error: HTTP 500, HTTP 503, or timeout "
       "(connection held 10 s then dropped with no response)", choices=("500", "503", "timeout"), scope="route"),
    _P("cpu_burn_ms", "fault", "int", 0, "Synchronous CPU burn per request (blocks the event loop)", "ms",
       0, 1000, 200, scope="route"),
    _P("payload_pad_kb", "fault", "int", 0, "Extra JSON whitespace appended to responses "
       "(parsed body unchanged)", "KiB", 0, 4096, 1024, scope="route"),
    _P("dependency_outage", "fault", "bool", False, "Dependency down: db = every Mongoose op fails; "
       "payment = checkout returns 503 (payment is simulated)", scope="dependency", targets=("db", "payment")),
    _P("db_extra_latency_ms", "fault", "int", 0, "Extra delay per Mongoose operation", "ms",
       0, 2000, 1000, scope="dependency", targets=("db",)),
    _P("db_heavy_query_factor", "fault", "int", 0, "Extra unindexed regex scans per read "
       "(real work on mongod)", "scans", 0, 20, 10, scope="dependency", targets=("db",)),
    _P("payment_latency_ms", "fault", "int", 0, "Simulated payment-gateway latency on checkout", "ms",
       0, 10000, 3000, scope="dependency", targets=("payment",)),
    _P("payment_decline_pct", "fault", "float", 0.0, "Simulated payment declines (HTTP 402) on checkout", "%",
       0, 100, 50, scope="dependency", targets=("payment",)),
    # ── Config knobs ───────────────────────────────────────────────────────────
    _P("db_max_pool_size", "config", "int", 10, "MongoDB maxPoolSize per backend instance", "conns",
       1, 100, 50, scope="dependency", targets=("db",), apply="reconnect",
       notes="Default must match DB_POOL_SIZE given to the backends (10 in the runner)."),
    _P("db_wait_queue_timeout_ms", "config", "int", 0, "MongoDB waitQueueTimeoutMS (0 = wait forever)", "ms",
       0, 60000, 30000, scope="dependency", targets=("db",), apply="reconnect"),
    _P("cache_enabled", "config", "bool", False, "SCOPE-X in-memory response cache for product/search reads "
       "(added by SCOPE-X; Flutterzon has no cache)"),
    _P("cache_ttl_s", "config", "int", 30, "Cache entry TTL", "s", 1, 600, 300),
    _P("rate_limit_rps", "config", "float", 0.0, "Per-client token bucket, per backend instance (0 = off)",
       "req/s", 0, 1000, 1000, scope="route"),
    _P("admission_concurrency", "config", "int", 0, "Max concurrent requests per instance (0 = off)", "reqs",
       0, 1000, 1000),
    _P("admission_queue_size", "config", "int", 0, "Requests allowed to wait for admission; beyond -> 503",
       "reqs", 0, 10000, 5000),
    _P("request_timeout_ms", "config", "int", 0, "Server-side deadline; 504 when exceeded (0 = off)", "ms",
       0, 60000, 60000, scope="route"),
    _P("retry_count", "config", "int", 0, "Proxy retries of failed idempotent (GET/HEAD) requests on "
       "another backend", "retries", 0, 5, 3, layer="proxy",
       notes="Only the local livelab proxy (:8000). Not applied under docker-compose (nginx)."),
    _P("circuit_breaker_enabled", "config", "bool", False, "Proxy circuit breaker per backend: open after "
       "5 consecutive failures, half-open after 10 s", layer="proxy",
       notes="Only the local livelab proxy (:8000)."),
    # ── Infrastructure knobs ───────────────────────────────────────────────────
    _P("replicas", "infra", "int", 1, "Backend replicas behind the proxy", "replicas", 1, 8, 4,
       apply="restart", layer="runner",
       notes="Restarts backends + proxy (in-flight requests are dropped). Never re-seeds data."),
    _P("backend_cpu_limit", "infra", "float", 4.0, "CPU per backend process (4 = no limit; Node runs JS on one "
       "core, so limits take effect below 1.0)", "cores", 0.1, 4, 4, apply="instant", layer="control",
       notes="Local: duty-cycle throttle (SIGSTOP/SIGCONT every 100 ms, like cpulimit / a CFS quota). "
             "Docker: container cpus limit."),
    _P("backend_memory_limit_mb", "infra", "int", 4096, "V8 heap cap per backend (4096 = no cap)", "MiB",
       128, 4096, 4096, apply="restart", layer="runner",
       notes="Local: backends restart with node --max-old-space-size (heap only, not total RSS); "
             "a too-small heap makes Node exit with an out-of-memory error. Docker: container memory limit."),
]}


class ValidationError(ValueError):
    """Raised for an invalid knob change; message is safe to return to the client."""


def validate_target(p: Param, target: str) -> str:
    target = (target or "").strip() or ("all" if p.scope != "dependency" else p.targets[0])
    if p.scope == "route":
        if target == "all" or target in FEATURES or target in ROUTES:
            return target
        raise ValidationError(f"unknown target {target!r} for {p.name}: use 'all', a feature "
                              f"{list(FEATURES)} or a route template from docs/flutterzon-map.md")
    if target not in p.targets:
        raise ValidationError(f"target for {p.name} must be one of {list(p.targets)}")
    return target


def coerce_value(p: Param, value: Any, safe_mode: bool) -> Any:
    if p.type == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.lower() in ("true", "false", "1", "0", "on", "off"):
            return value.lower() in ("true", "1", "on")
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        raise ValidationError(f"{p.name} expects a boolean")
    if p.type == "enum":
        v = str(value)
        if v not in p.choices:
            raise ValidationError(f"{p.name} must be one of {list(p.choices)}")
        return v
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{p.name} expects a number") from exc
    if num != num or num in (float("inf"), float("-inf")):
        raise ValidationError(f"{p.name} must be finite")
    if p.type == "int":
        if num != int(num):
            raise ValidationError(f"{p.name} expects an integer")
        num = int(num)
    if p.min is not None and num < p.min:
        raise ValidationError(f"{p.name}={num} below minimum {p.min}{p.unit and ' ' + p.unit}")
    if p.max is not None and num > p.max:
        raise ValidationError(f"{p.name}={num} above hard maximum {p.max}{p.unit and ' ' + p.unit}")
    if safe_mode and p.safe_max is not None and num > p.safe_max:
        raise ValidationError(f"{p.name}={num} above safe-mode ceiling {p.safe_max}"
                              f"{p.unit and ' ' + p.unit}; disable safe mode to exceed it (hard max {p.max})")
    return num


def exceeds_safe(p: Param, value: Any) -> bool:
    return p.safe_max is not None and isinstance(value, (int, float)) and not isinstance(value, bool) \
        and value > p.safe_max

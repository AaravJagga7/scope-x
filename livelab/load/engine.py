"""Flutterzon load generator engine (Task F5).

Built on Locust's HTTP client (``FastHttpSession``, geventhttpclient) with its own
scheduler, because Locust's User scheduler is closed-loop only and cannot change
rate or mix while running. Two modes:

- open   (default): arrivals at the profile's rate, independent of response time
         (uniform or Poisson). In-flight requests are capped; arrivals over the cap
         are dropped and counted — that is the generator saturating, not the server.
- closed: N virtual users, each runs a journey then paces itself towards its share
         of the rate; a slow server therefore lowers achieved throughput.

Journeys (docs/flutterzon-map.md §2.4), using pre-created test users' tokens:
  browse   — one of: category feed, search, deal of the day, product rating (view)
  checkout — add a TEST product to cart, then POST /api/order  (2 requests)
Writes only touch test users/products (livelab/load/testdata.js). Payment is not
called: Flutterzon has no server-side payment (simulated via the control plane).

Generator self-checks (reported, never hidden): dispatch lag of scheduled arrivals,
gevent hub lag, process CPU, dropped arrivals, dispatched vs requested rate.
"""

from __future__ import annotations

import itertools
import math
import random
import resource
import time
import uuid
from collections import Counter, deque
from collections.abc import Callable
from typing import Any

import gevent
import gevent.lock
import gevent.pool
from locust.contrib.fasthttp import FastHttpSession
from locust.env import Environment

from livelab.load import profiles as P

WINDOW_S = 5.0          # rate window
LAT_WINDOW_S = 10.0     # latency percentile window
SAT_LAG_MS = 50.0       # dispatch/hub lag above this (p95) = generator saturated
SAT_CPU_PCT = 85.0      # one gevent process ~ one core
UNREACHABLE_ABORT_S = 10.0
CATEGORIES = ["Mobiles", "Electronics", "Fashion", "Books", "Home", "Appliances", "Beauty", "Grocery", "Essentials"]
SEARCH_TERMS = ["phone", "shirt", "book", "lamp", "watch", "shoe", "tv", "bag", "soap", "rice"]


def pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, math.ceil(q / 100 * len(s)) - 1))]


class EngineError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class LoadEngine:
    def __init__(self, *, max_rps: float, max_inflight: int = 1000,
                 testdata: Callable[[int], dict[str, Any]] | None = None,
                 event_sink: Callable[..., None] | None = None) -> None:
        self.max_rps = max_rps
        self.max_inflight = max_inflight
        self.testdata = testdata
        self.event_sink = event_sink or (lambda *a, **k: None)
        self.state = "idle"
        self.settings = P.LoadSettings()
        self.run_id: str | None = None
        self.started_wall: float | None = None
        self.t0 = 0.0
        self.last_stop: dict[str, Any] | None = None
        self._greenlets: list[gevent.Greenlet] = []
        self._user_loops: list[gevent.Greenlet] = []
        self._journeys = gevent.pool.Group()
        self._reset_stats()
        self._env = Environment()
        self._session: FastHttpSession | None = None
        self._pool: list[dict[str, Any]] = []
        self._data: dict[str, Any] = {}
        self._real_products: list[str] = []
        self._login_locks: dict[str, gevent.lock.Semaphore] = {}

    # ── stats ────────────────────────────────────────────────────────────────
    def _reset_stats(self) -> None:
        self.samples: deque[tuple[float, float, int, str, bool]] = deque(maxlen=400_000)  # t_end, ms, status, kind, retry
        self.dispatched: deque[float] = deque(maxlen=400_000)
        self.dispatch_lag: deque[tuple[float, float]] = deque(maxlen=50_000)
        self.hub_lag: deque[tuple[float, float]] = deque(maxlen=2_000)
        self.requested_hist: deque[tuple[float, float]] = deque(maxlen=10_000)  # (t, requested rate) as it was
        self.cpu: deque[tuple[float, float]] = deque(maxlen=200)
        self.drops: deque[float] = deque(maxlen=100_000)
        self.series: deque[dict[str, Any]] = deque(maxlen=600)
        self.totals: Counter[str] = Counter()
        self.inflight = 0
        self.max_inflight_seen = 0
        self.saturation_seen: set[str] = set()

    # ── lifecycle ────────────────────────────────────────────────────────────
    def start(self, changes: dict[str, Any], actor: str = "api", reason: str = "") -> dict[str, Any]:
        if self.state in ("starting", "running"):
            raise EngineError(409, "a load run is already active; stop it or change it with /load/set")
        try:
            s = P.apply_changes(P.LoadSettings(), changes, self.max_rps)
        except P.SettingsError as exc:
            self.event_sink("load_rejected", actor=actor, reason=reason, details={"error": str(exc), "request": changes})
            raise EngineError(422, str(exc)) from exc
        self.state = "starting"
        self.settings = s
        self.run_id = uuid.uuid4().hex[:8]
        self._reset_stats()
        try:
            self._prepare(s)
        except Exception as exc:
            self.state = "idle"
            self.event_sink("load_rejected", actor=actor, reason=reason, details={"error": f"setup failed: {exc}"})
            raise EngineError(503, f"setup failed: {exc}") from exc
        self.t0 = time.monotonic()
        self.started_wall = time.time()
        self.state = "running"
        self._greenlets = [gevent.spawn(self._monitor), gevent.spawn(self._autostop)]
        if s.mode == "open":
            self._greenlets.append(gevent.spawn(self._open_loop))
        else:
            self._greenlets.append(gevent.spawn(self._burst_loop))
            self._resize_users(s.users)
        self.event_sink("load_start", actor=actor, reason=reason, param="load", new=s.to_dict(),
                        details={"run_id": self.run_id, "max_rps": self.max_rps, "test_users": len(self._pool)})
        return self.snapshot()

    def set(self, changes: dict[str, Any], actor: str = "api", reason: str = "") -> dict[str, Any]:
        if self.state != "running":
            raise EngineError(409, "no load run is active")
        frozen = {"mode", "target_url"} & set(changes)
        if frozen:
            raise EngineError(422, f"{sorted(frozen)} cannot change during a run; stop and start again")
        old = self.settings
        try:
            new = P.apply_changes(old, changes, self.max_rps)
        except P.SettingsError as exc:
            self.event_sink("load_rejected", actor=actor, reason=reason, details={"error": str(exc), "request": changes})
            raise EngineError(422, str(exc)) from exc
        if new.users > len(self._pool) and self.testdata:
            self._extend_pool(new.users)
        self.settings = new
        if new.mode == "closed" and new.users != len(self._user_loops):
            self._resize_users(new.users)
        diff = {k: {"old": getattr(old, k), "new": getattr(new, k)} for k in changes if getattr(old, k) != getattr(new, k)}
        self.event_sink("load_change", actor=actor, reason=reason, param="load",
                        old={k: v["old"] for k, v in diff.items()}, new={k: v["new"] for k, v in diff.items()},
                        details={"run_id": self.run_id, "elapsed_s": round(self.elapsed(), 1)})
        return self.snapshot()

    def stop(self, reason: str = "stopped", actor: str = "api", outcome: str = "stopped") -> dict[str, Any]:
        if self.state not in ("starting", "running"):
            return self.snapshot()
        self.state = "stopping"
        for g in self._greenlets + self._user_loops:
            if g is not gevent.getcurrent():
                g.kill(block=False)
        self._user_loops = []
        self._journeys.join(timeout=5)      # let in-flight requests finish briefly
        self._journeys.kill(block=False)
        snap = self.snapshot()
        self.last_stop = {"at": time.time(), "reason": reason, "outcome": outcome, "elapsed_s": snap["elapsed_s"],
                          "totals": dict(self.totals), "run_id": self.run_id}
        self.state = "idle"
        self.event_sink("load_stop" if outcome == "stopped" else f"load_{outcome}", actor=actor, reason=reason,
                        param="load", old=self.settings.to_dict(), new=None,
                        details={"run_id": self.run_id, "elapsed_s": snap["elapsed_s"], "totals": dict(self.totals),
                                 "generator_saturated_at_some_point": sorted(self.saturation_seen)})
        return self.snapshot()

    def burst(self, size: int, actor: str = "api") -> dict[str, Any]:
        if self.state != "running":
            raise EngineError(409, "no load run is active")
        if not 1 <= size <= 2000:
            raise EngineError(422, "burst size must be 1-2000 journeys")
        self.event_sink("load_burst", actor=actor, param="burst_size", new=size, details={"run_id": self.run_id})
        self._fire(size, burst=True)
        return self.snapshot()

    def elapsed(self) -> float:
        return time.monotonic() - self.t0 if self.state in ("running", "stopping") else 0.0

    # ── setup ────────────────────────────────────────────────────────────────
    def _prepare(self, s: P.LoadSettings) -> None:
        self._session = FastHttpSession(s.target_url, self._env.events.request, user=None,
                                        concurrency=self.max_inflight, network_timeout=10.0, connection_timeout=5.0)
        if self.testdata is None:
            raise RuntimeError("no test dataset configured")
        self._data = self.testdata(max(s.users, 20))
        self._pool = []
        self._extend_pool(s.users)
        if not self._pool:
            raise RuntimeError("could not sign in any test user (is Flutterzon running at the target URL?)")
        # Real product ids for read-only "view product" requests.
        self._real_products = []
        for cat in CATEGORIES[:3]:
            st, _, body = self._raw("GET", f"/api/products?category={cat}", token=self._pool[0]["token"])
            if st == 200 and isinstance(body, list):
                self._real_products += [p["_id"] for p in body if isinstance(p, dict) and "_id" in p][:20]

    def _extend_pool(self, n: int) -> None:
        emails = self._data.get("users", [])
        want = emails[len(self._pool):n]
        if len(emails) < n and self.testdata:
            self._data = self.testdata(n)
            want = self._data["users"][len(self._pool):n]
        jobs = [gevent.spawn(self._login, {"email": e, "token": ""}) for e in want]
        gevent.joinall(jobs, timeout=30)
        self._pool += [j.value for j in jobs if j.value and j.value["token"]]

    def _login(self, u: dict[str, Any]) -> dict[str, Any]:
        st, _, body = self._raw("POST", "/api/signin", json={"email": u["email"], "password": self._data["password"]})
        u["token"] = body.get("token", "") if st == 200 and isinstance(body, dict) else ""
        self.totals["logins"] += 1
        return u

    def _relogin(self, u: dict[str, Any]) -> None:
        """Token rejected (expired/revoked): sign in again once, shared by concurrent journeys."""
        lock = self._login_locks.setdefault(u["email"], gevent.lock.Semaphore())
        stale = u["token"]
        with lock:
            if u["token"] == stale:
                self._login(u)
                self.totals["relogins"] += 1

    # ── HTTP ─────────────────────────────────────────────────────────────────
    def _raw(self, method: str, path: str, token: str = "", json: Any = None) -> tuple[int, float, Any]:
        assert self._session is not None
        headers = {"x-auth-token": token} if token else {}
        t = time.perf_counter()
        try:
            with self._session.request(method, path, name=path.split("?")[0], headers=headers, json=json,
                                       catch_response=True) as r:
                status = r.status_code or 0
                try:
                    body = r.json() if status and r.content else None
                except Exception:
                    body = None
                r.success()  # our own accounting below decides what counts as an error
        except Exception:
            status, body = 0, None
        return status, (time.perf_counter() - t) * 1000, body

    def _req(self, kind: str, method: str, path: str, u: dict[str, Any], json: Any = None) -> int:
        tries = 1 + P.retries(self.settings)
        status = 0
        for attempt in range(tries):
            self.inflight += 1
            self.max_inflight_seen = max(self.max_inflight_seen, self.inflight)
            self.dispatched.append(time.monotonic())
            status, ms, _ = self._raw(method, path, token=u["token"], json=json)
            self.inflight -= 1
            self.samples.append((time.monotonic(), ms, status, kind, attempt > 0))
            self.totals["requests"] += 1
            self.totals["retries"] += attempt > 0
            if status == 401:
                self._relogin(u)
                continue
            if status == 0 or status >= 500 or status == 429:
                continue  # retryable failure (only retried in retry-heavy)
            break
        self.totals["logical_requests"] += 1
        return status

    # ── journeys ─────────────────────────────────────────────────────────────
    def _journey(self, t: float, burst: bool = False) -> None:
        s = self.settings
        if not self._pool:
            return
        u = random.choice(self._pool)
        if random.random() < P.checkout_share(s, t):
            flash = P.uses_flash_item(s, t) and self._data.get("flash_product")
            pid = self._data["flash_product"] if flash else random.choice(self._data["products"])
            self.totals["checkout_journeys"] += 1
            st = self._req("add_to_cart", "POST", "/api/add-to-cart", u, json={"id": pid})
            if 200 <= st < 300:
                st = self._req("checkout", "POST", "/api/order", u, json={"totalPrice": 99, "address": "1 Load Test Lane"})
                if 200 <= st < 300:
                    self.totals["orders_placed"] += 1
                elif st == 400:
                    self.totals["orders_rejected"] += 1  # e.g. flash item sold out
        else:
            self.totals["browse_journeys"] += 1
            r = random.random()
            if r < 0.35:
                self._req("browse", "GET", f"/api/products?category={random.choice(CATEGORIES)}", u)
            elif r < 0.6:
                self._req("search", "GET", f"/api/products/search/{random.choice(SEARCH_TERMS)}", u)
            elif r < 0.75 or not self._real_products:
                self._req("browse", "GET", "/api/deal-of-the-day", u)
            else:
                self._req("view", "GET", f"/api/get-ratings-average/{random.choice(self._real_products)}", u)

    def _fire(self, n: int, burst: bool = False) -> None:
        t = self.elapsed()
        for _ in range(n):
            if len(self._journeys) >= self.max_inflight:  # each journey has at most one request in flight
                self.drops.append(time.monotonic())
                self.totals["dropped_arrivals"] += 1
                continue
            self._journeys.spawn(self._journey, t, burst)
        if burst:
            self.totals["burst_journeys"] += n

    def _journey_rate(self, t: float) -> float:
        """Journeys/s needed for the requested request rate (checkout journeys are 2 requests)."""
        return P.rate(self.settings, t) / (1.0 + P.checkout_share(self.settings, t))

    def _open_loop(self) -> None:
        next_at = time.monotonic()
        t_prev = 0.0
        while self.state == "running":
            now = time.monotonic()
            if now < next_at:
                gevent.sleep(min(next_at - now, 0.05))
                continue
            t = now - self.t0
            self.dispatch_lag.append((now, (now - next_at) * 1000))
            self._fire(1)
            n = P.bursts_due(self.settings, t_prev, t)
            if n:
                self._fire(n, burst=True)
            t_prev = t
            lam = max(0.01, self._journey_rate(t))
            gap = random.expovariate(lam) if self.settings.arrival == "poisson" else 1.0 / lam
            # If we fell far behind (e.g. hub stalled), don't try to catch up with a flood.
            next_at = max(next_at + gap, now - 1.0)

    def _burst_loop(self) -> None:
        t_prev = 0.0
        while self.state == "running":
            gevent.sleep(0.1)
            t = self.elapsed()
            n = P.bursts_due(self.settings, t_prev, t)
            if n:
                self._fire(n, burst=True)
            t_prev = t

    def _user_loop(self, idx: int) -> None:
        while self.state == "running" and idx < len(self._user_loops):
            start = time.monotonic()
            t = start - self.t0
            self._journeys.spawn(self._journey, t).join()
            per_user = max(0.01, self._journey_rate(t) / max(1, len(self._user_loops)))
            gevent.sleep(max(0.0, 1.0 / per_user - (time.monotonic() - start)))

    def _resize_users(self, n: int) -> None:
        while len(self._user_loops) > n:
            self._user_loops.pop().kill(block=False)
        while len(self._user_loops) < n:
            self._user_loops.append(gevent.spawn(self._user_loop, len(self._user_loops)))

    # ── monitoring & safety ──────────────────────────────────────────────────
    def _monitor(self) -> None:
        last_cpu = self._cpu_s()
        last_t = time.monotonic()
        last_series = last_t
        while self.state == "running":
            t0 = time.monotonic()
            gevent.sleep(0.1)
            now = time.monotonic()
            self.hub_lag.append((now, max(0.0, (now - t0 - 0.1) * 1000)))
            self.requested_hist.append((now, P.rate(self.settings, now - self.t0)))
            if now - last_t >= 1.0:
                c = self._cpu_s()
                self.cpu.append((now, 100.0 * (c - last_cpu) / (now - last_t)))
                last_cpu, last_t = c, now
            if now - last_series >= 1.0:
                last_series = now
                snap = self._window(now, 1.0)
                self.series.append({"t": time.time(), "elapsed_s": round(now - self.t0, 1),
                                    "requested_rps": round(P.rate(self.settings, now - self.t0), 2),
                                    "achieved_rps": snap["achieved_rps"], "p95_ms": snap["p95_ms"],
                                    "error_pct": snap["error_pct"], "inflight": self.inflight})
                sat = self._saturation(now)
                if sat["saturated"]:
                    # One event per cause per run (the message carries changing numbers).
                    new = set(sat["codes"]) - self.saturation_seen
                    if new:
                        self.saturation_seen |= new
                        self.event_sink("load_saturated", actor="load-generator", reason="; ".join(sat["reasons"]),
                                        details={"run_id": self.run_id, **sat})
                if self._unreachable(now):
                    gevent.spawn(self.stop, reason=f"target unreachable for {UNREACHABLE_ABORT_S:g} s",
                                 actor="safety", outcome="aborted")
                    return

    def _autostop(self) -> None:
        while self.state == "running":
            if self.elapsed() >= self.settings.total_s():
                gevent.spawn(self.stop, reason=f"duration reached ({self.settings.total_s():g} s)", actor="auto-stop",
                             outcome="autostop")
                return
            gevent.sleep(0.25)

    def _unreachable(self, now: float) -> bool:
        xs = [s for s in self.samples if now - s[0] <= UNREACHABLE_ABORT_S] if self.elapsed() > UNREACHABLE_ABORT_S else []
        return len(xs) >= 20 and sum(1 for s in xs if s[2] == 0) / len(xs) >= 0.9

    @staticmethod
    def _cpu_s() -> float:
        r = resource.getrusage(resource.RUSAGE_SELF)
        return r.ru_utime + r.ru_stime

    def _window(self, now: float, w: float) -> dict[str, Any]:
        xs = list(itertools.takewhile(lambda s: now - s[0] <= LAT_WINDOW_S, reversed(self.samples)))
        rate_xs = [s for s in xs if now - s[0] <= w]
        lats = [s[1] for s in xs if s[2] and s[2] < 500]
        n = len(rate_xs)
        errors = sum(1 for s in rate_xs if s[2] == 0 or s[2] >= 500 or s[2] == 429)
        rejected = sum(1 for s in rate_xs if 400 <= s[2] < 500 and s[2] != 429)
        return {
            "achieved_rps": round(n / w, 2),
            "ok_rps": round(sum(1 for s in rate_xs if 200 <= s[2] < 300) / w, 2),
            "error_pct": round(100 * errors / n, 2) if n else None,
            "rejected_pct": round(100 * rejected / n, 2) if n else None,
            "p50_ms": pct(lats, 50), "p95_ms": pct(lats, 95), "p99_ms": pct(lats, 99),
        }

    def _saturation(self, now: float) -> dict[str, Any]:
        lag = [v for t, v in self.dispatch_lag if now - t <= WINDOW_S]
        hub = [v for t, v in self.hub_lag if now - t <= WINDOW_S]
        cpu = [v for t, v in self.cpu if now - t <= WINDOW_S]
        drops = sum(1 for t in self.drops if now - t <= WINDOW_S)
        dispatched = sum(1 for t in self.dispatched if now - t <= WINDOW_S) / WINDOW_S
        requested = self._requested_avg(now)
        reasons: list[str] = []
        codes: list[str] = []
        lag95, hub95, cpu_now = pct(lag, 95), pct(hub, 95), (cpu[-1] if cpu else None)

        def flag(code: str, msg: str) -> None:
            codes.append(code)
            reasons.append(msg)

        if lag95 is not None and lag95 > SAT_LAG_MS:
            flag("dispatch_lag", f"arrivals dispatched late (p95 {lag95:.0f} ms)")
        if hub95 is not None and hub95 > SAT_LAG_MS:
            flag("hub_lag", f"generator event loop lagging (p95 {hub95:.0f} ms)")
        if cpu_now is not None and cpu_now > SAT_CPU_PCT:
            flag("cpu", f"generator CPU {cpu_now:.0f}%")
        if drops:
            flag("dropped", f"{drops} arrivals dropped (in-flight cap {self.max_inflight})")
        if self.settings.mode == "open" and self.elapsed() > WINDOW_S + 1 and requested > 0 and dispatched < 0.9 * requested:
            flag("under_dispatch", f"dispatched {dispatched:.1f} of {requested:.1f} req/s requested (last {WINDOW_S:g} s)")
        return {"saturated": bool(reasons), "reasons": reasons, "codes": codes, "dispatch_lag_p95_ms": lag95,
                "hub_lag_p95_ms": hub95, "cpu_pct": round(cpu_now, 1) if cpu_now is not None else None,
                "dispatched_rps": round(dispatched, 2), "dropped_last_5s": drops}

    def _requested_avg(self, now: float) -> float:
        """Requested rate averaged over the last WINDOW_S, from the rates actually in force at the time
        (so live changes and profile steps are compared like-for-like with achieved/dispatched)."""
        if self.state != "running":
            return 0.0
        xs = [r for t, r in self.requested_hist if now - t <= WINDOW_S]
        return sum(xs) / len(xs) if xs else P.rate(self.settings, now - self.t0)

    # ── snapshot ─────────────────────────────────────────────────────────────
    def snapshot(self) -> dict[str, Any]:
        now = time.monotonic()
        s = self.settings
        running = self.state == "running"
        t = self.elapsed()
        w = self._window(now, WINDOW_S)
        kinds: dict[str, Any] = {}
        recent = [x for x in self.samples if now - x[0] <= LAT_WINDOW_S]
        for k in ("browse", "search", "view", "add_to_cart", "checkout"):
            ks = [x for x in recent if x[3] == k]
            if ks:
                kinds[k] = {"rps": round(sum(1 for x in ks if now - x[0] <= WINDOW_S) / WINDOW_S, 2),
                            "p95_ms": pct([x[1] for x in ks if x[2] and x[2] < 500], 95),
                            "error_pct": round(100 * sum(1 for x in ks if x[2] == 0 or x[2] >= 500) / len(ks), 1)}
        logical = self.totals["logical_requests"]
        return {
            "state": self.state, "run_id": self.run_id,
            "profile": s.profile, "mode": s.mode, "phase": P.phase(s, t) if running else None,
            "settings": s.to_dict(), "max_rps": self.max_rps, "max_inflight": self.max_inflight,
            "elapsed_s": round(t, 1), "remaining_s": round(max(0.0, s.total_s() - t), 1) if running else None,
            "requested_rps": round(P.rate(s, t), 2) if running else 0.0,
            "requested_rps_window_avg": round(self._requested_avg(now), 2),
            "checkout_share_now": round(P.checkout_share(s, t), 2) if running else None,
            "window_s": WINDOW_S, **w, "inflight": self.inflight,
            "generator": self._saturation(now),
            "by_kind": kinds,
            "totals": dict(self.totals),
            "retry_amplification": round(self.totals["requests"] / logical, 2) if logical else None,
            "test_users_in_pool": len(self._pool),
            "series": list(self.series)[-180:],
            "last_stop": self.last_stop,
        }


"""Constraint Lab -> Flutterzon link.

Every time the Lab applies a testbed config (Apply button, what-if sweeps, scaling
runs, startup baseline), the equivalent constraints are pushed to the Flutterzon
testbed through the Live Lab control API (livelab/control, :8090). Flutterzon then
really becomes slower/faster; nothing here invents measurements.

Mapping is relative to the Lab baseline (TestbedConfig defaults), so a Lab at
baseline leaves Flutterzon at its own baseline:

  Lab payment_latency_ms  (baseline 50) -> Flutterzon payment_latency_ms  += (value - 50)
  Lab payment_failure_rate              -> Flutterzon payment_decline_pct  = rate * 100
  Lab order_delay_ms      (baseline 50) -> Flutterzon latency_ms on checkout += (value - 50)
  Lab db_pool_size                      -> Flutterzon db_max_pool_size     (same value)

Lab load tests are mirrored too: when the Lab starts a steady / flash / sweep test, the
Flutterzon load generator (livelab/load, :8092) runs the matching profile at the same
rates (capped at its machine ceiling) and stops when the Lab test ends or is cancelled.

Not mirrored (no honest Flutterzon equivalent): checkout/inventory workers (uvicorn
worker processes; Flutterzon's nearest knob, replicas, restarts every backend) and the
product cache (Flutterzon has no cache to switch off).

The link also measures Flutterzon itself: a background probe sends real requests
through the Flutterzon proxy (:8000) every 2 s and keeps the timings.

Runs as one asyncio task on the Lab's event loop (no threads): the Lab process is
gevent-monkey-patched (locust is imported via scopex.storage), so OS threads and
blocking sockets started from here would turn into greenlets and can stall requests.
Testbed.apply only sets a flag; the task notices it within 0.25 s and syncs.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from collections import deque
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx

from storefront.shield import ShieldConfig
from storefront.testbed import TestbedConfig

BASE_DIR = Path(__file__).resolve().parent.parent
CONTROL_URL = os.getenv("SCOPEX_CONTROL_URL", "http://127.0.0.1:8090").rstrip("/")
LOAD_URL = os.getenv("SCOPEX_LOAD_URL", "http://127.0.0.1:8092").rstrip("/")
MONITOR_URL = os.getenv("SCOPEX_MONITOR_URL", "http://127.0.0.1:8093").rstrip("/")
FLUTTERZON_URL = os.getenv("FLUTTERZON_URL", "http://127.0.0.1:8000").rstrip("/")
TOKEN_FILE = Path(os.getenv("SCOPEX_ADMIN_TOKEN_FILE", BASE_DIR / ".livelab" / "admin_token"))
DEMO_USER = {"email": "user@email.com", "password": "123456"}  # seeded test user; read-only use
FAULT_DURATION_S = 3600   # control API requires faults to auto-revert; the resync loop renews them
RESYNC_S = 10.0
PROBE_EVERY_S = 2.0
WINDOW_S = 30.0
BASELINE = TestbedConfig()

PROBES = (
    ("browse", "Browse products", "GET", "/api/products?category=Mobiles", True),
    ("search", "Search", "GET", "/api/products/search/phone", True),
    ("checkout", "Checkout (dry run)", "POST", "/api/order", False),
)


def desired_knobs(cfg: TestbedConfig) -> list[dict[str, Any]]:
    """Flutterzon knob values equivalent to a Lab config (see module docstring)."""
    pay = max(0.0, cfg.payment_latency_ms - BASELINE.payment_latency_ms)
    order = max(0.0, cfg.order_delay_ms - BASELINE.order_delay_ms)
    return [
        {"param": "payment_latency_ms", "target": "payment", "value": int(round(pay)),
         "from": f"payment latency {cfg.payment_latency_ms:g} ms (baseline {BASELINE.payment_latency_ms:g})"},
        {"param": "payment_decline_pct", "target": "payment", "value": round(cfg.payment_failure_rate * 100, 1),
         "from": f"payment failure rate {cfg.payment_failure_rate:g}"},
        {"param": "latency_ms", "target": "checkout", "value": int(round(order)),
         "from": f"order delay {cfg.order_delay_ms:g} ms (baseline {BASELINE.order_delay_ms:g})"},
        {"param": "db_max_pool_size", "target": "db", "value": int(cfg.db_pool_size),
         "from": f"DB pool size {cfg.db_pool_size}"},
    ]


def load_for_lab_test(kind: str, params: dict[str, Any], max_rps: float) -> tuple[dict[str, Any] | None, str]:
    """Flutterzon load-generator settings equivalent to a Lab test; (None, why) if not mirrored."""
    share = float(params.get("checkout_share", 0.3))
    capped = ""
    if kind == "steady":
        rps = float(params["rps"])
        if rps > max_rps:
            capped, rps = f"capped {rps:g} -> {max_rps:g} req/s (load-generator ceiling)", max_rps
        return {"profile": "mixed", "rps": rps, "duration_s": max(5.0, float(params["duration"])),
                "checkout_share": share}, capped
    if kind == "flash":
        base, peak = float(params["base_rps"]), float(params["peak_rps"])
        if peak > max_rps:
            capped, peak = f"peak capped {peak:g} -> {max_rps:g} req/s (load-generator ceiling)", max_rps
        base = min(base, peak)
        spike = float(params["duration"])
        return {"profile": "flash_sale", "rps": base, "peak_multiplier": min(20.0, max(1.0, peak / base)),
                "pre_s": 5.0, "spike_s": spike, "duration_s": 5.0 + spike + 8.0, "checkout_share": share}, capped
    if kind == "sweep":
        levels = [float(x) for x in params["levels"]]
        if max(levels) > max_rps:
            capped = f"levels above {max_rps:g} req/s capped (load-generator ceiling)"
            levels = [min(x, max_rps) for x in levels]
        step = float(params["step_seconds"])
        return {"profile": "steps", "levels": levels, "rps": levels[0], "step_s": step,
                "duration_s": max(5.0, step * len(levels)), "checkout_share": share}, capped
    return None, f"Lab '{kind}' tests have no Flutterzon equivalent (not mirrored)"


NOT_MIRRORED = [
    {"setting": "checkout / inventory workers",
     "why": "Lab workers are uvicorn processes; Flutterzon's equivalent (replicas) restarts every backend, so it is not changed automatically."},
    {"setting": "product cache",
     "why": "Flutterzon has no cache of its own, so turning the Lab cache off has no Flutterzon counterpart."},
]

FLUTTERZON_BASELINE = {"payment_latency_ms": 0, "payment_decline_pct": 0.0, "latency_ms": 0, "db_max_pool_size": 10}
FAULT_PARAMS = {"payment_latency_ms", "payment_decline_pct", "latency_ms"}


class FlutterzonLink:
    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self.cfg: TestbedConfig | None = None
        self.last_sync: dict[str, Any] = {"at": None, "results": [], "error": ""}
        self._dirty = False
        self._reason = "resync"
        self._samples: dict[str, deque[dict[str, Any]]] = {p[0]: deque(maxlen=200) for p in PROBES}
        self._user_token = ""
        self._last_probe_ok: float | None = None
        self._task: asyncio.Task | None = None
        self._client: httpx.AsyncClient | None = None
        self._sync_lock: asyncio.Lock | None = None
        self.lab_test_running: Any = None   # callable(test_id) -> bool, set by the app
        self.shield_config: Any = None      # callable() -> dict: the Lab's flash-sale shield config
        self._shield_dirty = True
        self._shield_reset = False
        self.shield_sync: dict[str, Any] = {"at": None, "error": "", "changed": []}
        self._shield_status: dict[str, Any] | None = None
        self.load: dict[str, Any] = {"lab_test": None, "run_id": None, "note": "", "error": ""}
        self._load_snap: dict[str, Any] | None = None

    # ── control API ─────────────────────────────────────────────────────────
    def _token(self) -> str | None:
        if os.getenv("SCOPEX_ADMIN_TOKEN"):
            return os.environ["SCOPEX_ADMIN_TOKEN"].strip()
        try:
            return TOKEN_FILE.read_text().strip() or None
        except OSError:
            return None

    async def _control(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        tok = self._token()
        if not tok:
            raise RuntimeError(f"no admin token ({TOKEN_FILE} missing): start the control API with `make livelab-control`")
        assert self._client is not None
        try:
            r = await self._client.request(method, CONTROL_URL + path, json=body, timeout=3.0,
                                           headers={"X-Scopex-Admin-Token": tok, "X-Scopex-Actor": "constraint-lab"})
        except httpx.HTTPError as e:
            raise RuntimeError(f"control API unreachable at {CONTROL_URL} ({type(e).__name__})") from e
        if r.status_code >= 400:
            try:
                msg = r.json().get("error") or r.json().get("detail") or r.reason_phrase
            except ValueError:
                msg = r.reason_phrase
            raise RuntimeError(f"control API {r.status_code}: {msg}")
        return r.json()

    def on_testbed_applied(self, cfg: TestbedConfig) -> None:
        """Testbed listener (runs in the apply worker): just record and flag; never blocks."""
        self.cfg = cfg
        self._reason = "Constraint Lab applied config"
        self._dirty = True

    async def sync(self, reason: str = "resync") -> dict[str, Any]:
        """Push the knobs that differ from what the control API currently holds."""
        if self._client is None:
            return self.last_sync
        if self._sync_lock is None:
            self._sync_lock = asyncio.Lock()
        async with self._sync_lock:
            cfg, enabled = self.cfg, self.enabled
            if cfg is None:
                return self.last_sync
            target_cfg = cfg if enabled else BASELINE
            results = []
            try:
                current = (await self._control("GET", "/control/config")).get("params", {})
                for k in desired_knobs(target_cfg):
                    have = current.get(k["param"], {}).get(k["target"], FLUTTERZON_BASELINE[k["param"]])
                    if float(have) == float(k["value"]):
                        results.append({**k, "outcome": "in sync"})
                        continue
                    # Periodic resyncs only maintain knobs the Lab actively holds away from baseline;
                    # anything else may have been set on the Inject page and is left alone.
                    if reason == "resync" and float(k["value"]) == float(FLUTTERZON_BASELINE[k["param"]]):
                        results.append({**k, "outcome": f"left as set elsewhere ({have:g})"})
                        continue
                    is_fault = k["param"] in FAULT_PARAMS and k["value"] != FLUTTERZON_BASELINE[k["param"]]
                    body = {"param": k["param"], "value": k["value"], "target": k["target"],
                            "duration_s": FAULT_DURATION_S if is_fault else 0,
                            "reason": f"{reason}: {k['from']}" if enabled else f"{reason}: mirroring off, back to baseline"}
                    try:
                        await self._control("POST", "/control/set", body)
                        results.append({**k, "outcome": "applied"})
                    except RuntimeError as e:
                        results.append({**k, "outcome": "refused", "error": str(e)})
                err = ""
            except RuntimeError as e:
                err = str(e)
            self.last_sync = {"at": time.time(), "results": results, "error": err, "mirroring": enabled}
            return self.last_sync

    async def set_enabled(self, enabled: bool) -> dict[str, Any]:
        self.enabled = enabled
        self._shield_dirty = True
        return await self.sync(reason="mirroring turned " + ("on" if enabled else "off"))

    # ── Inject page: forward to the control API / load generator with the admin token ──
    async def forward(self, which: str, method: str, path: str, body: dict[str, Any] | None = None,
                      actor: str = "scopex-lab-inject") -> tuple[int, Any]:
        """Server-side relay so the browser never holds the admin token. Returns (status, json)."""
        base = {"control": CONTROL_URL, "load": LOAD_URL}[which]
        tok = self._token()
        if not tok:
            return 503, {"error": "no admin token: start the control API once (make livelab-up)"}
        client = self._client or httpx.AsyncClient()
        try:
            r = await client.request(method, base + path, json=body, timeout=40.0,
                                     headers={"X-Scopex-Admin-Token": tok, "X-Scopex-Actor": actor})
        except httpx.HTTPError:
            name = "control API" if which == "control" else "load generator"
            return 503, {"error": f"{name} not reachable at {base} (start everything with make livelab-up)"}
        finally:
            if client is not self._client:
                await client.aclose()
        try:
            data = r.json()
        except ValueError:
            data = {"error": r.text[:200]}
        return r.status_code, data

    # ── Lab flash-sale shield -> Flutterzon proxy ───────────────────────────
    async def _proxy_shield(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        assert self._client is not None
        tok = self._token() or ""
        r = await self._client.request(method, FLUTTERZON_URL + "/__scopex/shield/" + path, json=body, timeout=3.0,
                                       headers={"X-Scopex-Admin-Token": tok})
        data = r.json()
        if r.status_code >= 400:
            raise RuntimeError(f"proxy shield {r.status_code}: {data.get('error')}")
        return data

    async def sync_shield(self, reason: str) -> None:
        """Push the Lab's shield config to the Flutterzon proxy when it differs (mirroring on);
        push the all-off defaults when mirroring is off."""
        if self._client is None or self.shield_config is None:
            return
        desired = self.shield_config() if self.enabled else asdict(ShieldConfig())
        try:
            if self._shield_reset:
                self._shield_reset = False
                await self._proxy_shield("POST", "reset", {})
            st = await self._proxy_shield("GET", "status")
            self._shield_status = st
            have = st.get("config") or {}
            changed = {k: {"old": have.get(k), "new": v} for k, v in desired.items() if have.get(k) != v}
            if changed:
                await self._proxy_shield("POST", "config", desired)
                self._shield_status = await self._proxy_shield("GET", "status")
                layers = {k: desired[k] for k in ("waiting_room", "force_queue", "reservations", "bot_defense")}
                await self._control("POST", "/control/events", {
                    "kind": "lab_shield_mirror", "actor": "constraint-lab", "param": "flash_sale_shield",
                    "target": "flutterzon-proxy", "old": {k: v["old"] for k, v in changed.items()},
                    "new": {k: v["new"] for k, v in changed.items()}, "reason": reason, "details": {"layers": layers}})
            self.shield_sync = {"at": time.time(), "error": "", "changed": sorted(changed)}
        except (httpx.HTTPError, ValueError, RuntimeError) as e:
            self.shield_sync = {"at": time.time(), "error": f"Flutterzon proxy shield unreachable ({e})", "changed": []}

    def shield_changed(self, reset: bool = False) -> None:
        """Called by the app when the Lab's shield config changes (or is reset)."""
        self._shield_dirty = True
        self._shield_reset = self._shield_reset or reset

    # ── Lab load -> Flutterzon load generator ──────────────────────────────
    async def _load_api(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        tok = self._token()
        if not tok:
            raise RuntimeError("no admin token")
        assert self._client is not None
        try:
            r = await self._client.request(method, LOAD_URL + path, json=body, timeout=40.0,
                                           headers={"X-Scopex-Admin-Token": tok, "X-Scopex-Actor": "constraint-lab"})
        except httpx.HTTPError as e:
            raise RuntimeError(f"load generator unreachable at {LOAD_URL} (start it with `make livelab-load`)") from e
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400:
            raise RuntimeError(f"load generator {r.status_code}: {data.get('error', r.reason_phrase)}")
        return data

    async def mirror_load(self, test_id: str, kind: str, params: dict[str, Any]) -> None:
        """Start the matching Flutterzon load for a Lab test (best effort, never blocks the Lab)."""
        if not self.enabled or self._client is None:
            return
        self.load = {"lab_test": test_id, "kind": kind, "run_id": None, "note": "", "error": ""}
        try:
            prof = await self._load_api("GET", "/load/profiles")
            settings, note = load_for_lab_test(kind, params, float(prof.get("max_rps", 300)))
            self.load["note"] = note
            if settings is None:
                return
            snap = await self._load_api("GET", "/load/snapshot")
            if snap.get("state") == "running":
                await self._load_api("POST", "/load/stop", {"reason": f"replaced by Constraint Lab test {test_id}"})
            out = await self._load_api("POST", "/load/start", {**settings, "users": 40,
                                                               "reason": f"Constraint Lab {kind} test {test_id}"})
            self.load["run_id"] = out.get("run_id")
            self.load["settings"] = settings
        except RuntimeError as e:
            self.load["error"] = str(e)

    async def stop_load(self, reason: str) -> None:
        if not self.load.get("run_id") or self._client is None:
            return
        try:
            snap = await self._load_api("GET", "/load/snapshot")
            if snap.get("state") == "running" and snap.get("run_id") == self.load["run_id"]:
                await self._load_api("POST", "/load/stop", {"reason": reason})
        except RuntimeError as e:
            self.load["error"] = str(e)
        self.load["run_id"] = None

    async def _watch_load(self) -> None:
        """Stop mirrored load when its Lab test is no longer running; cache a load snapshot for the UI."""
        try:
            self._load_snap = await self._load_api("GET", "/load/snapshot")
        except RuntimeError:
            self._load_snap = None
        lt = self.load.get("lab_test")
        if lt and self.load.get("run_id") and self.lab_test_running and not self.lab_test_running(lt):
            await self.stop_load(f"Constraint Lab test {lt} finished or was cancelled")

    # ── Flutterzon probe ────────────────────────────────────────────────────
    async def _fz(self, method: str, path: str, body: dict[str, Any] | None, auth: bool) -> tuple[int, float, Any]:
        assert self._client is not None
        headers = {"x-auth-token": self._user_token} if auth and self._user_token else {}
        # Marks the Lab's own checks in Flutterzon's logs, so the live log view can hide them.
        headers["x-request-id"] = f"scopex-probe-{uuid.uuid4().hex}"
        t0 = time.perf_counter()
        try:
            r = await self._client.request(method, FLUTTERZON_URL + path, json=body, headers=headers, timeout=15.0)
        except httpx.HTTPError:
            return 0, (time.perf_counter() - t0) * 1000, None
        ms = (time.perf_counter() - t0) * 1000
        try:
            return r.status_code, ms, r.json()
        except ValueError:
            return r.status_code, ms, None

    async def _probe_one(self, pid: str, method: str, path: str, auth: bool) -> None:
        st, ms, _ = await self._fz(method, path, {} if method == "POST" else None, auth)
        ok = (st == 401) if pid == "checkout" else (200 <= st < 300)  # dry run: no login -> 401, no order written
        if st == 401 and pid != "checkout":
            self._user_token = ""
        if st:
            self._last_probe_ok = time.time()
        self._samples[pid].append({"t": time.time(), "ms": round(ms, 1), "ok": ok, "status": st})

    async def _probe_once(self) -> None:
        if not self._user_token:
            st, _, j = await self._fz("POST", "/api/signin", DEMO_USER, False)
            if st == 200 and isinstance(j, dict):
                self._user_token = j.get("token", "")
        await asyncio.gather(*(self._probe_one(pid, m, path, auth) for pid, _l, m, path, auth in PROBES))

    async def _run(self) -> None:
        self._client = httpx.AsyncClient()
        last_probe = last_resync = 0.0
        try:
            while True:
                now = time.monotonic()
                if self._dirty:
                    self._dirty = False
                    await self.sync(reason=self._reason)
                    last_resync = now
                elif now - last_resync > RESYNC_S:
                    last_resync = now
                    await self.sync(reason="resync")
                    await self.sync_shield("resync (proxy may have restarted)")
                if self._shield_dirty:
                    self._shield_dirty = False
                    await self.sync_shield("Constraint Lab shield config")
                if now - last_probe >= PROBE_EVERY_S:
                    last_probe = now
                    asyncio.ensure_future(self._probe_once())  # slow Flutterzon must not delay syncing
                    asyncio.ensure_future(self._watch_load())
                await asyncio.sleep(0.25)
        except asyncio.CancelledError:
            pass
        finally:
            await self._client.aclose()
            self._client = None

    def start(self) -> None:
        """Start the background task on the running event loop (call from the app lifespan)."""
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    # ── status for the UI ───────────────────────────────────────────────────
    async def _backends(self) -> list[dict[str, Any]]:
        if self._client is None:
            return []
        try:
            r = await self._client.get(CONTROL_URL + "/lab/backends", timeout=2.0)
            return r.json().get("instances", [])
        except (httpx.HTTPError, ValueError):
            return []

    async def _shield_view(self) -> dict[str, Any]:
        try:
            st = await self._proxy_shield("GET", "status") if self._client is not None else None
        except (httpx.HTTPError, ValueError, RuntimeError):
            st = None
        if st is None:
            return {"available": False, "sync": self.shield_sync}
        c = st.get("config") or {}
        return {"available": True, "sync": self.shield_sync, "guarding": st.get("guarding"),
                "layers": {k: c.get(k) for k in ("waiting_room", "force_queue", "reservations", "bot_defense")},
                **{k: st.get(k) for k in ("room_open", "queue_length", "active_shoppers", "purchase_rps",
                                          "admitted_total", "abandoned_in_queue", "wait_p95_s", "counters")},
                "reservations_note": st.get("reservations_note")}

    def _load_view(self) -> dict[str, Any]:
        snap = self._load_snap
        view: dict[str, Any] = {"available": snap is not None, "mirror": dict(self.load)}
        if snap:
            g = snap.get("generator") or {}
            view.update({k: snap.get(k) for k in ("state", "profile", "phase", "requested_rps", "requested_rps_window_avg",
                                                   "achieved_rps", "ok_rps", "p95_ms", "error_pct", "rejected_pct",
                                                   "elapsed_s", "remaining_s", "max_rps")})
            view["generator_saturated"] = g.get("saturated")
            view["generator_reasons"] = g.get("reasons")
            view["series"] = (snap.get("series") or [])[-60:]
        return view

    async def _monitor(self) -> dict[str, Any] | None:
        """Server-side view from the Live Lab monitor (Prometheus); None if the monitor isn't running."""
        if self._client is None:
            return None
        try:
            s = (await self._client.get(MONITOR_URL + "/api/snapshot", timeout=3.0)).json()
        except (httpx.HTTPError, ValueError):
            return None
        b = s.get("bottleneck") or {}
        return {"prometheus_ok": (s.get("prometheus") or {}).get("ok"), "overall": s.get("overall"),
                "groups": [{k: g.get(k) for k in ("group", "status", "rps", "p95_ms", "error_pct")} for g in s.get("groups", [])
                           if g.get("status") not in ("idle",)],
                "bottleneck": {k: b.get(k) for k in ("label", "suspect", "elevated", "explanation")},
                "instances": [{k: i.get(k) for k in ("instance", "status", "cpu_cores", "eventloop_lag_p99_ms", "db_pool")}
                              for i in s.get("instances", [])]}

    async def status(self, slo_p95_ms: float = 500.0, slo_err_pct: float = 1.0) -> dict[str, Any]:
        now = time.time()
        routes = []
        for pid, label, method, path, _ in PROBES:
            xs = [s for s in self._samples[pid] if now - s["t"] <= WINDOW_S]
            if not xs:
                routes.append({"id": pid, "label": label, "request": f"{method} {path}", "n": 0, "health": "no data"})
                continue
            ms = sorted(s["ms"] for s in xs)
            p95 = ms[min(len(ms) - 1, max(0, int(0.95 * len(ms) + 0.999) - 1))]
            err = 100.0 * sum(1 for s in xs if not s["ok"]) / len(xs)
            health = "violated" if p95 > slo_p95_ms or err > slo_err_pct else "warning" if p95 > 0.8 * slo_p95_ms or err > 0 else "ok"
            last = xs[-1]
            routes.append({"id": pid, "label": label, "request": f"{method} {path}", "n": len(xs),
                           "last_ms": last["ms"], "last_status": last["status"], "p50_ms": ms[len(ms) // 2],
                           "p95_ms": p95, "error_pct": round(err, 1), "health": health,
                           "series": [{"t": s["t"], "ms": s["ms"], "ok": s["ok"]} for s in list(self._samples[pid])[-60:]]})
        return {
            "mirroring": self.enabled, "running": self._task is not None,
            "control_url": CONTROL_URL, "flutterzon_url": FLUTTERZON_URL,
            "reachable": self._last_probe_ok is not None and now - self._last_probe_ok < 3 * PROBE_EVERY_S + 15,
            "lab_config": asdict(self.cfg) if self.cfg else None,
            "mapping": desired_knobs(self.cfg) if self.cfg and self.enabled else [],
            "not_mirrored": NOT_MIRRORED,
            "last_sync": self.last_sync,
            "load": self._load_view(),
            "shield": await self._shield_view(),
            "routes": routes, "window_s": WINDOW_S,
            "backends": await self._backends(),
            "monitor": await self._monitor(),
        }

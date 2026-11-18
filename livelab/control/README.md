# Live Lab control API (Task F4)

Safe, audited knobs for the Flutterzon testbed. Faults run in the backend's
`server/scopex/` hook and the local proxy (`livelab/proxy.py`). This service holds
the values, validates them and logs every change.

```bash
make livelab-control          # :8090, creates .livelab/admin_token (mode 600) on first run
make down && make up REPLICAS=3   # restart the testbed so backends + proxy pick up the hook and token
TOKEN=$(cat .livelab/admin_token)

curl -s -XPOST localhost:8090/control/set -H "X-Scopex-Admin-Token: $TOKEN" -H 'Content-Type: application/json' \
  -d '{"param":"latency_ms","value":300,"target":"checkout","duration_s":120,"reason":"slow checkout demo"}'
curl -s -XPOST localhost:8090/control/reset -H "X-Scopex-Admin-Token: $TOKEN" -d '{}' -H 'Content-Type: application/json'
curl -s localhost:8090/control/events | python3 -m json.tool
```

| Endpoint | Auth | Purpose |
|---|---|---|
| `GET /control/params` | public | registry: bounds, safe ceilings, current values, revert countdowns |
| `POST /control/set` `{param, value, target, duration_s, reason, actor}` | token | change one knob |
| `POST /control/reset` `{reason}` | token | every knob back to baseline |
| `POST /control/safe-mode` `{enabled, reason}` | token | toggle ceilings; re-enabling reverts values above them |
| `GET /control/events?since_id=&kind=&param=` | public | audit log `{timestamp, kind, param, target, old, new, actor, reason, outcome}` |
| `GET /control/config` | token | effective values polled by backends and proxy |

## Rules
- **Bounds.** A value outside its hard min/max is rejected (422). While **safe mode** is on (the default), values above the safe ceiling are rejected too.
- **Auto-revert.** Faults must auto-revert (default 120 s, max 3600 s). Config and infra knobs persist unless `duration_s > 0`.
- **Events.** Every set, revert, reset, safe-mode toggle, rejected value and failed auth attempt is logged in `data/livelab/events.db`. Failed auth attempts are logged without their payload.
- **Fail-safe.** Faults apply only when the backend has `SCOPEX_ENABLED` on, it has an admin token, and the control API accepts that token. A backend or proxy that loses the control API for more than 5 s drops to baseline.
- **Targets.** Route-scoped knobs take `all`, a feature (`auth search products cart checkout orders admin`), or a route template (e.g. `/api/order`). The most specific target wins.

## Every knob: how it applies (honest)

| Knob | Range (safe ceiling) | Applies | Where | Notes |
|---|---|---|---|---|
| latency_ms, latency_jitter_ms | 0–5000 (2000), 0–2000 (1000) ms | **instant** (≤0.5 s poll) | backend | per route / feature |
| error_rate_pct + error_type | 0–100 (50) %; 500 / 503 / timeout | **instant** | backend | timeout = held 10 s, then the connection is dropped |
| cpu_burn_ms | 0–1000 (200) ms | **instant** | backend | synchronous; blocks the event loop |
| payload_pad_kb | 0–4096 (1024) KiB | **instant** | backend | trailing JSON whitespace; the parsed body is identical |
| dependency_outage db | on/off | **instant** | backend | every Mongoose op fails, giving clean 500s (the backends stay up since the app bug below was fixed) |
| dependency_outage payment, payment_latency_ms, payment_decline_pct | on/off; 0–10000 (3000) ms; 0–100 (50) % | **instant** | backend | **simulated**: Flutterzon pays client-side and the backend calls no gateway. Applies to `POST /api/order` and `/api/place-order-buy-now`. |
| db_extra_latency_ms | 0–2000 (1000) ms | **instant** | backend | per Mongoose operation |
| db_heavy_query_factor | 0–20 (10) | **instant** | backend | real extra unindexed regex scans on mongod. The effect scales with collection size and is small on tiny test DBs. |
| db_max_pool_size, db_wait_queue_timeout_ms | 1–100 (50); 0–60000 (30000) ms | **runtime reconnect** | backend | New DB ops wait at a drain gate while in-flight ops finish (up to 5 s), then the pool is replaced, so you get a short pause instead of errors. Without the gate, a cut-off query crashed backends through the `routes/product.js` bug (found in F6). Tested: 1,900 requests across 5 resizes under load, all 200. |
| cache_enabled, cache_ttl_s | off by default; 1–600 (300) s | **instant** | backend | **added by SCOPE-X** (Flutterzon has no cache): in-memory and per instance, covering product list, search, deal-of-the-day and rating reads. TTL-only, so reads can be stale up to the TTL. A valid token is still required. |
| rate_limit_rps | 0–1000 req/s (0 = off) | **instant** | backend | per client (auth token, else IP), **per instance**, so the global limit is N × replicas |
| admission_concurrency, admission_queue_size | 0–1000, 0–10000 | **instant** | backend | per instance; returns 503 when the queue is full |
| request_timeout_ms | 0–60000 ms | **instant** | backend | 504 to the client. The handler keeps running to completion (Express cannot cancel it), and its late writes are discarded. |
| retry_count | 0–5 (3) | **instant** | local proxy only | GET/HEAD only. POST is never retried, so orders can't be duplicated. |
| circuit_breaker_enabled | on/off | **instant** | local proxy only | per backend: opens after 5 consecutive failures, half-open after 10 s |
| replicas | 1–8 (4) | **restart** | runner / compose | locally this restarts backends + proxy, dropping in-flight requests. It never re-seeds data. |
| backend_cpu_limit | 0.1–4 cores (4 = no limit) | **instant** | control | **Without Docker:** a CPU quota per backend process, enforced like a cgroup CFS quota: every 100 ms a backend may use `limit × 100 ms` of CPU, then it is paused (SIGSTOP) until the next period. A process under its quota is never paused. Measured on the live testbed with 30 ms of CPU per request: about 0.23 cores per backend and p95 568 ms, versus 0.35 cores and 49 ms with no limit. **With Docker:** the container `cpus` limit. |
| backend_memory_limit_mb | 128–4096 MiB (4096 = no cap) | **restart** | runner | **Without Docker:** backends restart with `node --max-old-space-size` (a V8 heap cap, not total RSS; too small and Node exits out of memory). Keeps the running replica count. **With Docker:** the container memory limit. |

**Not implemented / partly implemented.**
- **The Docker Compose path for CPU and memory limits** is written but untested, because Docker isn't installed here. The local implementations above are tested.
- **Retries and the circuit breaker under docker-compose.** That path uses nginx, not `livelab/proxy.py`.
- **Retries inside the backend.** Its only dependency is MongoDB, and the driver's own `retryReads/retryWrites` defaults are left unchanged.

## Flutterzon bug surfaced by the outage knob (fixed 2026-11-18)
In `routes/product.js`, `GET /api/products` and `GET /api/products/search/:name` had
`catch (error) { …e.message }`, and `GET /` in `routes/auth.js` had no try/catch. Any DB error
on these routes crashed the backend process. All three now return a 500 instead. This is covered
by a regression test in `server/scopex/test/f4.e2e.test.js`.

## Removing
- Stop the service; with no token or control API, the backends and proxy stay at baseline.
- Remove the three `scopex` lines from `server/index.js`.
- Remove the `ProxyKnobs` block from `livelab/proxy.py`.

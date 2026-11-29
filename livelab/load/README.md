# Flutterzon load generator (Task F5)

Drives the Flutterzon API directly (not the Flutter UI), through the proxy on `:8000` by default.
It's built on Locust's HTTP client (`FastHttpSession`) with its own scheduler. Locust's `User`
scheduler is closed-loop only and can't change rate or mix while running.

```bash
make livelab-control                  # control API :8090 (creates .livelab/admin_token; events store)
make livelab-load                     # load generator :8092
TOK=$(cat .livelab/admin_token); H=(-H "X-Scopex-Admin-Token: $TOK" -H 'Content-Type: application/json')

curl -s "${H[@]}" -XPOST localhost:8092/load/start -d '{"profile":"flash_sale","rps":20,"peak_multiplier":4,"duration_s":120}'
curl -s "${H[@]}" -XPOST localhost:8092/load/set   -d '{"rps":30}'          # live: rps, users, checkout_share, burst_size, …
curl -s localhost:8092/load/snapshot                                       # requested vs achieved rps, p95, errors, saturation
curl -s "${H[@]}" -XPOST localhost:8092/load/stop  -d '{}'
make livelab-load-cleanup                                                  # delete all test users/products/orders
```

The Constraint Lab (`:8010`) mirrors its own load tests here. Steady → `mixed`, flash → `flash_sale`
and sweep → `steps` run at the same rates, capped at the ceiling, and stop when the Lab test ends.

## Profiles
`browsing_heavy` (10 % checkout), `checkout_heavy` (60 %), `mixed` (30 %), `flash_sale` (baseline →
`peak_multiplier`× spike on a limited-stock flash item → baseline), `ramp`, `steps`, `burst`,
`repeated_bursts`, `retry_heavy` (immediate retries of failed requests, no backoff).

**Modes.** `mode: open` (the default) is constant arrival, `uniform` or `poisson`, and is right for
queueing experiments. `mode: closed` runs N users, each pacing itself, so a slow server lowers throughput.

**Rate unit.** HTTP requests per second. A checkout journey is 2 requests (add to cart, then `POST /api/order`).
A browse journey is 1 request: category, search, deal of the day, or product rating.

## Safety
- **Machine ceiling.** `LIVELAB_LOAD_MAX_RPS` (default 300, hard 2000). Any start or change whose
  *peak* rate exceeds it is refused. The tests check that the dispatched rate never exceeds it.
- **Duration.** Every run has an auto-stop (default 300 s, max 3600 s). `/load/stop` stops a run at
  once, and SIGTERM stops it cleanly.
- **Unreachable target.** The run aborts if ≥ 90 % of requests fail to connect for 10 s.
- **Local only.** `target_url` must be a local address, so the generator can never load an external host.
- **Write access.** Every POST needs the admin token, and failed attempts are logged.

## Test data only
Writes come only from records created by `testdata.js`:
- users: `lt-NNNN@loadtest.scopex.invalid`, marked `scopexLoadTest`;
- products: category `ScopeX Load Test`, 20 items plus one flash item;
- orders: placed by those users.

Real products are only read. Each run starts with empty test carts. `GET /load/testdata` reports the
real-user, real-order and real-product counts and the total real stock, so you can check before and after.
In testing, two runs plus cleanup left real data identical: 22 users, 28 orders, 540 products,
stock 69,840.

## Requested vs achieved, and generator saturation
`/load/snapshot` reports these numbers:
- `requested_rps` (now) and `requested_rps_window_avg` (last 5 s, from the rates actually in force);
- `achieved_rps` (responses per second), `ok_rps`;
- p50, p95 and p99 latency;
- `error_pct` (5xx, 429, connection errors) and `rejected_pct` (4xx such as "out of stock");
- in-flight requests.

`generator.saturated` is set, with reasons, when any of these hold:
- arrivals were dispatched late (p95 > 50 ms);
- the gevent hub lagged (p95 > 50 ms);
- generator CPU was above 85 %;
- arrivals were dropped at the in-flight cap (1000);
- dispatched requests fell below 90 % of requested.

When the generator is saturated, its achieved numbers are not a server limit. Each saturation cause is
logged once per run.

## Events
Start, change, burst, stop, auto-stop, abort, saturation, rejected settings and test-data actions are
posted to the control plane's event store (`GET :8090/control/events?kind=load_*`). If the control API
is down, events are queued and re-sent, and `/load/health` shows how many are still undelivered.

## Known limits
- **One process.** It's a single gevent process, so it uses one CPU core; the saturation flags tell
  you when that's the limit. The Python proxy on `:8000` is also on the request path.
- **Token expiry.** Flutterzon tokens never expire. The generator still signs a test user in again on
  any 401 (tested with a fake server that expires tokens).
- **Payment.** The backend never calls a payment provider. Payment faults come from the control plane
  and are simulated.

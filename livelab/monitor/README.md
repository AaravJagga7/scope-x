# Live Lab monitor (Task F6)

A small backend that queries **Prometheus** and serves live Flutterzon health.

```bash
brew install prometheus        # once (no Docker on this machine)
make livelab-prometheus        # :9091, scrapes every 5 s, stores 2 days of data in data/livelab/prometheus
make livelab-monitor           # :8093
curl -s localhost:8093/api/snapshot | python3 -m json.tool
curl -s "localhost:8093/api/history?window=5m"
curl -N localhost:8093/stream  # Server-Sent Events, one snapshot every 1.5 s
```

**Scrape targets.**
- The Flutterzon backends come from `.livelab/prom_targets/flutterzon.json`, which the runner and
  the monitor keep in step with `.flutterzon_pids.json`. Scaling doesn't need a Prometheus restart.
- The Constraint Lab's own services (8001–8006) are scraped as a second job.

| Endpoint | Content |
|---|---|
| `GET /api/snapshot` | Overall, per group, per route and per instance: p50/p95/p99, throughput, error %, in-flight, event-loop lag (p99, mean), DB p95 and busiest ops, DB pool (active, open, max, waiting), DB time share, cache hit ratio (when present), CPU cores, RSS. Also SLO status per group, active fault knobs, the bottleneck indicator, and a load-generator summary. Rate window: 15 s. |
| `GET /api/history?window=5m` | Time series aligned on one grid for charts (30 s to 6 h, step ≥ 2 s, rate window 30 s): overall series, per-instance series, per-group throughput and p95, and scrape-gap counts. |
| `GET /stream` | SSE `event: snapshot`, every 1.5 s (`SCOPEX_STREAM_INTERVAL_S`, 1–2 s). All clients share one Prometheus query round. |
| `GET/POST /api/slo` | Thresholds: `p95_ms` (500), `error_pct` (1), `warn_fraction` (0.8). POST needs the admin token. |

## Honesty rules
- **No data.** A value Prometheus doesn't have is `null` with a reason, never estimated or carried forward:
  - the target is down;
  - the last scrape is older than 15 s (a scrape gap);
  - the series is missing;
  - Prometheus is unreachable;
  - the result is NaN, e.g. a ratio with no traffic.
- **Idle vs no data.** `idle` means data is present but there's no traffic. `no data` means the
  monitor can't see the group at all.
- **Group status.** A group is `violated` when p95 is over the SLO or errors are over the SLO. It's
  `warning` above 0.8 × either threshold.
- **Errors.** Error % counts 5xx and client-aborted requests. 4xx such as "out of stock" are not errors.

## Bottleneck indicator (a heuristic, labelled as such)
Each resource gets a score where 1.0 means it has reached its saturation reference:

| resource | signal | reference |
|---|---|---|
| backend CPU | cores used | 0.85 (single-threaded Node) |
| event loop | p99 lag | 50 ms |
| DB | pool waiters (queueing, highest weight); pool use | 80 % |
| DB | share of request time spent in DB, counted only when some group is at warning or worse, since being DB-bound at low load isn't saturation | 60 % |
| cache | (1 − hit ratio) × share of traffic, only when the SCOPE-X cache is on | — |

- **Suspect.** The highest score ≥ 1.0 is named as the suspect.
- **Elevated.** Scores from 0.6 to 1.0 are listed as "elevated" but not named.
- **No suspect.** If an SLO is violated and no resource is near saturation, the monitor says so: the
  delay is consistent with something that doesn't consume resources (an injected fault, a slow
  dependency, the proxy), not proven. It also lists the active fault knobs.

**Measured on the live testbed at 40 req/s**
- **Baseline:** no suspect.
- **+700 ms injected on products:** SLO violated, no suspect, and an explanation as above.
- **60 ms CPU burn per request:** suspect = event loop (p99 69 ms), with CPU also over its reference.
- **Pool 1 with heavy queries ×10:** latency didn't rise, because the dataset is too small, so there
  was nothing to flag.

## Known limits
- **Pool gauges are sampled every 5 s.** Very short queueing bursts can fall between scrapes. The DB
  time-share signal covers DB-dominated latency.
- **`db_time_share` is approximate.** It's the sum of DB operation time over the sum of request time;
  parallel queries can push it up, and it's capped at 1.
- **Event-loop lag sits around 11 ms when idle.** That's the resolution of prom-client's monitor
  (10 ms), not real lag.
- **Rates lag reality by up to the rate window:** 15 s for snapshots, 30 s for history.

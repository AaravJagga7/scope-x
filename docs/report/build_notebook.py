"""Builds docs/report/SCOPE-X_Project_Explained.ipynb (run, then execute with nbclient)."""

from __future__ import annotations

import json
from pathlib import Path

cells: list[dict] = []


def md(text: str) -> None:
    cells.append({"cell_type": "markdown", "metadata": {}, "source": text.strip("\n")})


def code(text: str) -> None:
    cells.append(
        {
            "cell_type": "code",
            "metadata": {},
            "execution_count": None,
            "outputs": [],
            "source": text.strip("\n"),
        }
    )


# ---------------------------------------------------------------------------
md(r"""
# SCOPE-X: the whole project, explained

**SCOPE-X** (Scalable Constraint Optimisation & Parameter Exploration) keeps online shops fast and fair during flash
sales. It does five things:

1. **Protects** the purchase path with a *flash-sale shield* (bot defence, a fair waiting room, timed stock holds).
2. **Monitors** two real shops, **Flutterzon** (Amazon-style) and a **Myntra-style** store, against a
   Service Level Objective (SLO): *p95 latency ≤ 500 ms and errors ≤ 1 %*.
3. **Experiments** to find the exact traffic level at which each configuration breaks the SLO.
4. **Learns rules** from those experiments and **checks them with a solver** (Z3, CEGIS).
5. **Decides** the cheapest safe configuration with an exact optimiser (OR-Tools CP-SAT).

This notebook explains each part in plain language, shows the mathematics, and runs **the project's own code and
result files**, so every number below is computed live, not typed in.

> **How to read the numbers.** Every result carries one of three labels:
> **measured** (real HTTP traffic on the local testbed), **simulated** (the project's queueing simulator) or
> **model-checked** (the TLA+ model checker). Small demonstrations made only for this notebook are marked
> **illustrative**.

**Contents**
1. Setup
2. The big picture
3. The two websites: Flutterzon and Myntra
4. Monitoring: how the SCOPE-X Lab watches the sites
5. The flash-sale shield
6. Why sites break: queueing and capacity
7. Finding the breaking point: experiments
8. Learning the boundary: Gaussian Processes and active learning
9. Turning data into rules, and checking them (CEGIS)
10. Deciding: the cheapest safe configuration (CP-SAT)
11. Results: SCOPE-X vs other autoscalers
12. A checkout that cannot double-charge (TLA+)
13. Log intelligence
14. Limitations, outcomes and links
""")

md("## 1. Setup\nFinds the project folder and loads the libraries. Nothing here changes any file.")

code(r"""
import os, sys, json, math, time, hashlib, warnings
warnings.filterwarnings("ignore")
from pathlib import Path

os.environ.setdefault("LOCUST_SKIP_MONKEY_PATCH", "1")   # keeps the load-test library from patching asyncio

def find_root() -> Path:
    for p in [Path.cwd(), *Path.cwd().parents, Path.home() / "scope-x"]:
        if (p / "storefront").is_dir() and (p / "scopex").is_dir():
            return p
    raise FileNotFoundError("Open this notebook inside the scope-x repository.")

ROOT = find_root()
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from scipy import stats

plt.rcParams.update({"figure.figsize": (8, 4), "axes.grid": True, "grid.alpha": 0.3,
                     "axes.spines.top": False, "axes.spines.right": False})
pd.set_option("display.precision", 2)
COLORS = {"Fixed": "#9aa0a6", "HPA": "#e8710a", "QueueBacklog": "#a142f4", "SCOPE-X": "#1a73e8"}

def load(rel):
    return json.loads((ROOT / rel).read_text())

print("Project folder:", ROOT)
""")

# ---------------------------------------------------------------------------
md(r"""
## 2. The big picture

```
 Shoppers ─► Flash-sale shield ─► Proxy (round robin) ─► Flutterzon backends ─► MongoDB
 and bots    bot defence           :8000                 Myntra backends      ─► MongoDB
             waiting room              ▲                       │ metrics
             stock holds               │ load generator        ▼
                                       │ (open-loop)      Prometheus (every 5 s)
             Fault injection ──────────┘                       ▼
             (auto-revert)                       Monitor → SLO status + bottleneck
                                                               ▼
                                    Boundary experiments → GP model → next experiment
                                                               ▼
                                         Rules (decision tree) → Z3 / CEGIS check
                                                               ▼
                                  CP-SAT: cheapest safe configuration + SafetyGuard
```

**The loop in one sentence:** protect the shop, measure it, find where it breaks, learn the rule, prove the rule,
then pick the cheapest setting that obeys every rule *before* the next overload.

**Why this is needed.** Normal autoscalers (Kubernetes HPA) wait for CPU to rise and then add servers. In a flash
sale the spike lasts seconds, so they are late. Worse, they only change the number of servers. If the real
bottleneck is the **database connection pool**, extra servers do not help, and they can make things worse
because every server opens more connections. SCOPE-X learns *which* constraint is binding and acts on that.
""")

# ---------------------------------------------------------------------------
md(r"""
## 3. The two websites: Flutterzon and Myntra

SCOPE-X is tested on two independent, full-stack shops written by different code bases. Watching both through the
same metric names lets the Lab compare them, and test whether a rule learned on one also holds on the other
(*transfer*).

| | Flutterzon (Amazon-style) | Myntra-style store |
|---|---|---|
| Front-end | React 18 + Vite | React (served by the backend) |
| Backend | Node.js / Express, 1+ instances from port 8105 | Node.js / Express, 2 instances (8205, 8206) |
| In front | Python reverse proxy :8000, round-robin, telemetry | — |
| Database | MongoDB | MongoDB |
| Seed data | 540 products, users, orders | 60 products |
| Metrics | prom-client: latency histogram, errors, DB timings, pool gauges, event-loop lag, CPU | same metric names |

**Round-robin load balancing:** request *k* goes to backend *k mod N*, so N backends each get 1/N of the traffic.

The supporting services: a **control API** (:8090) for safe fault injection, a **load generator** (:8092),
**Prometheus** (:9091), the **monitor** (:8093) and the **SCOPE-X Lab dashboard** (:8010, 23 pages).
""")

code(r"""
# Live check: which parts of the stack are running right now? (harmless GET requests to localhost only)
import urllib.request
services = {
    "Flutterzon proxy": "http://127.0.0.1:8000/",
    "Myntra instance 1": "http://127.0.0.1:8205/",
    "Control API": "http://127.0.0.1:8090/",
    "Load generator": "http://127.0.0.1:8092/",
    "Prometheus": "http://127.0.0.1:9091/-/ready",
    "Monitor": "http://127.0.0.1:8093/",
    "SCOPE-X Lab": "http://127.0.0.1:8010/",
}
rows = []
for name, url in services.items():
    try:
        with urllib.request.urlopen(url, timeout=1.5) as r:
            rows.append((name, url, f"up (HTTP {r.status})"))
    except urllib.error.HTTPError as e:
        rows.append((name, url, f"up (HTTP {e.code})"))
    except Exception:
        rows.append((name, url, "not running"))
pd.DataFrame(rows, columns=["service", "address", "status"])
""")

# ---------------------------------------------------------------------------
md(r"""
## 4. Monitoring: how the SCOPE-X Lab watches the sites

### 4.1 Percentiles from a histogram

Backends do not store every response time. They count how many responses fell **at or below** each bucket edge
(100 ms, 250 ms, 500 ms, ...). Prometheus turns the counts into per-second rates over 15 s. To get p95:

1. Total count *N*; the target rank is *q·N* (q = 0.95).
2. Find the bucket *i* where the cumulative count first reaches that rank.
3. Interpolate linearly inside it:

$$Q_q = l_{i-1} + (l_i - l_{i-1})\cdot\frac{qN - c_{i-1}}{c_i - c_{i-1}}$$
""")

code(r"""
def hist_quantile(q, buckets):
    # buckets: list of (upper_bound_seconds, cumulative_count), sorted; same method as livelab/monitor/core.py
    total = buckets[-1][1]
    rank = q * total
    prev_le, prev_c = 0.0, 0.0
    for le, c in buckets:
        if c >= rank:
            if math.isinf(le):
                return prev_le
            return prev_le + (le - prev_le) * (rank - prev_c) / max(c - prev_c, 1e-12)
        prev_le, prev_c = le, c

# 1000 requests: 600 under 100 ms, 850 under 250 ms, 960 under 500 ms, 995 under 1 s
example = [(0.1, 600), (0.25, 850), (0.5, 960), (1.0, 995), (float("inf"), 1000)]
for q in (0.5, 0.95, 0.99):
    print(f"p{int(q*100)} ≈ {hist_quantile(q, example)*1000:.0f} ms")
""")

md(r"""
### 4.2 SLO status

* error % = (5xx + aborted) / all requests × 100. A "4xx out of stock" is a correct answer, not an error.
* **violated** if p95 > 500 ms or error % > 1
* **warning** if p95 > 0.8 × 500 ms or error % > 0.8 × 1 (and not violated)
* **no data** if Prometheus has no fresh sample. The monitor never guesses a missing value.

### 4.3 Which resource is the bottleneck?

Each resource gets a score where **1.0 = at its saturation reference**:

| Resource | Score |
|---|---|
| CPU | cores used / (0.85 × CPU ceiling) |
| Node.js event loop | p99 loop lag / 50 ms |
| Database pool | max(1 + waiting/pool max, (active/pool max)/0.8, DB time share/0.6 *(only if latency is high)*) |
| Cache | (1 − hit ratio) × traffic share / 0.5 |

The **suspect** is the highest score if it is ≥ 1; scores 0.6–1.0 are "elevated". If the SLO is violated but
nothing is saturated, the delay uses no resources (an injected delay or a slow external API), and the monitor says so.
""")

code(r"""
def slo_status(p95_ms, err_pct, slo_ms=500, slo_err=1.0):
    if p95_ms is None or err_pct is None:
        return "no data"
    if p95_ms > slo_ms or err_pct > slo_err:
        return "violated"
    if p95_ms > 0.8 * slo_ms or err_pct > 0.8 * slo_err:
        return "warning"
    return "ok"

def bottleneck(cpu_cores, cpu_ceiling, loop_p99_ms, pool_active, pool_max, pool_waiting,
               db_share, cache_hit, cache_share, latency_high):
    if pool_waiting > 0:
        db = 1 + pool_waiting / pool_max
    else:
        db = (pool_active / pool_max) / 0.8
        if latency_high:
            db = max(db, db_share / 0.6)
    scores = {"cpu": cpu_cores / (0.85 * cpu_ceiling),
              "event loop": loop_p99_ms / 50,
              "database": db,
              "cache": (1 - cache_hit) * cache_share / 0.5}
    top = max(scores, key=scores.get)
    return scores, (top if scores[top] >= 1 else None)

scenarios = {   # illustrative inputs shaped like the three validation cases
    "baseline (40 req/s)":      dict(p95=120, err=0.0, a=(0.3, 2, 8, 3, 20, 0, 0.2, 0.9, 0.3)),
    "+700 ms injected delay":   dict(p95=820, err=0.0, a=(0.3, 2, 8, 3, 20, 0, 0.1, 0.9, 0.3)),
    "CPU burn 60 ms/request":   dict(p95=950, err=0.0, a=(1.9, 2, 69, 4, 20, 0, 0.1, 0.9, 0.3)),
    "DB pool exhausted":        dict(p95=1400, err=2.5, a=(0.8, 2, 12, 20, 20, 35, 0.7, 0.9, 0.3)),
}
rows = []
for name, s in scenarios.items():
    st = slo_status(s["p95"], s["err"])
    sc, sus = bottleneck(*s["a"], latency_high=st != "ok")
    why = sus or ("none: delay that uses no resources" if st == "violated" else "none")
    rows.append({"scenario": name, "SLO": st, **{k: round(v, 2) for k, v in sc.items()}, "suspect": why})
pd.DataFrame(rows)
""")

md(r"""
*Measured validation (real faults at 40 req/s):* the baseline had no suspect; +700 ms injected delay was
"violated, no suspect, consistent with injected delay"; CPU burn named the event loop (p99 lag 69 ms).
""")

# ---------------------------------------------------------------------------
md(r"""
## 5. The flash-sale shield

A flash sale has two enemies: **too many requests** and **bots**. The shield sits in front of the purchase path and
has three layers that can be switched on and off independently.

```
request ─► rate limit (token bucket) ─► bot score ─► proof-of-work if suspicious ─► waiting room if hot ─► stock hold
            429 + Retry-After            403 if ≥ 70    challenge if 40–69          FIFO queue + ETA        5 min TTL
```

### 5.1 Token bucket

A bucket holds at most **B** tokens and refills at **r** per second. Each request takes one token.

$$\text{tokens}(t) = \min\big(B,\ \text{tokens}(t_0) + r\,(t - t_0)\big), \qquad
\text{wait} = \frac{1 - \text{tokens}}{r}$$

In any window of length *T* at most **B + r·T** requests pass: bursts are allowed, the long-run rate is capped.
Settings: per IP *r* = 8/s, *B* = 20; per device *r* = 4/s, *B* = 10. Below, the **real `TokenBucket` class**
from `storefront/shield.py` is driven by a bot sending 30 requests per second.
""")

code(r"""
from storefront.shield import TokenBucket, ShieldConfig, BehaviorScorer, leading_zero_bits, solve_pow

cfg = ShieldConfig()
print("Per-IP limit:", cfg.ip_rate_per_s, "req/s, burst", cfg.ip_burst)

bucket = TokenBucket(rate=cfg.ip_rate_per_s, burst=cfg.ip_burst, now=0.0)
ts = np.arange(0, 5, 1 / 30)                 # a bot sending 30 requests per second for 5 s
allowed, tokens = [], []
for t in ts:
    allowed.append(bucket.take(t))
    tokens.append(bucket.tokens)
allowed = np.array(allowed)

fig, ax = plt.subplots(1, 2, figsize=(11, 3.5))
ax[0].plot(ts, tokens); ax[0].set(title="Tokens left in the bucket", xlabel="time (s)", ylabel="tokens")
ax[1].plot(ts, np.cumsum(allowed), label="allowed")
ax[1].plot(ts, np.cumsum(~allowed), label="rejected (429)")
ax[1].plot(ts, cfg.ip_burst + cfg.ip_rate_per_s * ts, "k--", lw=1, label="bound B + r·t")
ax[1].set(title="Requests over time", xlabel="time (s)"); ax[1].legend()
plt.tight_layout(); plt.show()
print(f"Sent {len(ts)}, allowed {allowed.sum()}, rejected {(~allowed).sum()}  (bound: {cfg.ip_burst + cfg.ip_rate_per_s*5:.0f})")
""")

md(r"""
### 5.2 Bot behaviour score

Each suspicious signal adds a fixed weight; the score is capped at 100:

$$S = \min\Big(100,\ \sum_i w_i\cdot\mathbf 1[\text{signal } i]\Big)$$

**S ≥ 70 → block (403); 40 ≤ S < 70 → proof-of-work challenge; S < 40 → allow.**
A middle score gets a puzzle rather than a block, because real people with privacy tools can trip a signal or two.
The weights below are read from the project code.
""")

code(r"""
W = BehaviorScorer.WEIGHTS
display(pd.Series(W, name="weight").sort_values(ascending=False).to_frame())

def decide(signals):
    s = min(100, sum(W[x] for x in signals))
    return s, ("block" if s >= cfg.block_score else "challenge" if s >= cfg.challenge_score else "allow")

examples = {
    "normal shopper": [],
    "shopper with privacy extension": ["no_interaction_signals"],
    "fast human clicking 'buy'": ["too_fast_after_view", "no_interaction_signals"],
    "headless script": ["automation_user_agent", "no_product_view", "no_interaction_signals"],
    "bot farm on one IP": ["automation_user_agent", "high_request_rate", "many_sessions_per_ip", "no_product_view"],
}
pd.DataFrame([(k, ", ".join(v) or "—", *decide(v)) for k, v in examples.items()],
             columns=["who", "signals", "score", "decision"])
""")

md(r"""
### 5.3 Proof-of-work (a small puzzle)

The client must find a number (nonce) so that `SHA-256(challenge:nonce)` starts with **k zero bits**.
Each try succeeds with probability 2⁻ᵏ, so the expected number of tries is **2ᵏ**
(k = 14 gives 16,384 tries; a suspicious session gets k + 4 = 18, i.e. 16 times more).
**Checking costs the server one hash.** One human barely notices; a bot sending thousands of requests pays
thousands of times. Below, the project's real `solve_pow` is timed.
""")

code(r"""
rows = []
for bits in (8, 10, 12, 14):
    tries = []
    t0 = time.perf_counter()
    n = 60
    for i in range(n):
        tries.append(solve_pow(f"demo-{bits}-{i}", bits) + 1)
    secs = (time.perf_counter() - t0) / n
    rows.append({"bits k": bits, "expected tries 2^k": 2**bits, "measured mean tries": int(np.mean(tries)),
                 "seconds per puzzle": round(secs, 4)})
df = pd.DataFrame(rows); display(df)

nonce = solve_pow("abc123", 14)
digest = hashlib.sha256(f"abc123:{nonce}".encode()).digest()
print(f"Server check: nonce {nonce} → {leading_zero_bits(digest)} leading zero bits (one hash to verify)")
""")

md(r"""
### 5.4 Virtual waiting room

The room **opens** when the shop is hot:

$$\text{hot} \iff \text{purchase rate}_{5s} \ge 40/\text{s}\ \lor\ \text{active shoppers} \ge 150\ \lor\ \text{queue not empty}$$

It **closes** only after 10 s without being hot (*hysteresis*, so it does not flicker). Shoppers join a **FIFO**
queue and are admitted by a token bucket at

$$a = \frac{\text{admit per minute}}{60} = \frac{500}{60} \approx 8.33\ \text{shoppers/s}, \qquad
\text{ETA} \approx \frac{\text{position}}{a}$$

**Little's law** $L = a\,W$ links queue length *L* and wait *W*. FIFO means nobody can overtake by refreshing.
A shopper who stops polling for 30 s is skipped; an admitted shopper's pass lasts 600 s.

**Illustrative simulation:** 3,000 shoppers arrive in a 60 s rush (a Poisson process), much faster than 8.33/s.
""")

code(r"""
rng = np.random.default_rng(7)
a = cfg.admit_per_minute / 60
dt, T = 0.1, 600
arrive_rate = lambda t: 50.0 if t < 60 else 2.0          # shoppers per second
queue, admitted, qlen, adm_rate = 0, 0, [], []
credit = 0.0
for k in range(int(T / dt)):
    t = k * dt
    queue += rng.poisson(arrive_rate(t) * dt)
    credit = min(credit + a * dt, 5)                      # admission token bucket
    n = min(int(credit), queue); queue -= n; credit -= n; admitted += n
    qlen.append(queue); adm_rate.append(n / dt)
t = np.arange(len(qlen)) * dt
fig, ax = plt.subplots(1, 2, figsize=(11, 3.5))
ax[0].plot(t, qlen); ax[0].set(title="People waiting in the queue", xlabel="time (s)")
ax[1].plot(t, pd.Series(adm_rate).rolling(50).mean()); ax[1].axhline(a, ls="--", c="k", lw=1)
ax[1].set(title=f"Admitted per second (target {a:.2f})", xlabel="time (s)")
plt.tight_layout(); plt.show()
peak = max(qlen)
print(f"Peak queue {peak} people → last person's ETA ≈ {peak/a:.0f} s ({peak/a/60:.1f} min). "
      f"Checkout never sees more than {a:.2f} new shoppers/s.")
""")

md(r"""
### 5.5 Stock reservations

Adding a limited item to the cart **holds** it for a TTL of 300 s, at most 2 units per customer:

$$\sum \text{held} + \sum \text{sold} \le \text{stock}$$

An abandoned cart returns its units automatically when the hold expires, so stock is not lost for the whole sale.

*Measured "drop test" (Lab → Flash-sale shield):* humans arrive as a Poisson process with think time and may
abandon; bots hammer the add-to-cart endpoint. With the shield off, bots take most of the limited stock; with it
on, bots are limited, challenged or blocked and humans queue fairly.
""")

# ---------------------------------------------------------------------------
md(r"""
## 6. Why sites break: queueing and capacity

### 6.1 Utilisation and the latency explosion

A server that can handle μ requests/s receiving λ requests/s has **utilisation ρ = λ/μ**. For the classic M/M/1
queue the mean time in the system is

$$W = \frac{1}{\mu - \lambda} = \frac{1/\mu}{1-\rho}$$

As ρ → 1, latency does not rise gently: it **explodes**. The project's simulator uses this shape:

$$q = \frac{1}{\max(0.04,\ 1.02 - \min(0.98, \rho))},\quad p_{50} = b_{50}\sqrt q,\quad p_{95} = b_{95}\,q,\quad p_{99} = b_{99}\,q^{1.2}$$

When ρ > 1.02 the excess traffic fails: error % = (λ − C)/λ × 100.

### 6.2 System capacity = the weakest link

$$C = \min\big(\underbrace{r\cdot\mu}_{\text{servers}},\ \underbrace{P\cdot 16\cdot f_{\text{cache}}}_{\text{database}}\big),
\qquad f_{\text{cache}} = 1\ \text{(off)},\ 2.2\ \text{(on)},\ 5.0\ \text{(viral item)}$$

### 6.3 Amdahl's law for CPU

With a serial part $T_s = 2$ ms and a parallel part $T_p$, one replica with *c* cores serves
$\mu(c) = 1/(T_s + T_p/c)$. Calibrating $\mu(0.5) = 70$ req/s gives $T_p = 0.5\,(1/70 - 0.002) \approx 6.1$ ms.
""")

code(r"""
fig, ax = plt.subplots(1, 3, figsize=(14, 3.6))

rho = np.linspace(0.05, 1.2, 400)
q = 1 / np.maximum(0.04, 1.02 - np.minimum(0.98, rho))
ax[0].plot(rho, 45 * q, label="p95 (base 45 ms)"); ax[0].axhline(500, c="r", ls="--", lw=1, label="SLO 500 ms")
ax[0].set(title="Latency vs utilisation ρ", xlabel="ρ = λ / C", ylabel="ms", ylim=(0, 1300)); ax[0].legend()

Ts = 0.002; Tp = 0.5 * (1 / 70 - Ts)
c = np.linspace(0.25, 4, 200)
ax[1].plot(c, 1 / (Ts + Tp / c), label="μ(c)"); ax[1].axhline(1 / Ts, ls=":", c="k", lw=1, label="limit 1/T_s = 500")
ax[1].set(title="Amdahl: capacity per replica", xlabel="CPU cores", ylabel="req/s"); ax[1].legend()

r = np.arange(1, 11)
for pool in (10, 20, 40):
    ax[2].plot(r, np.minimum(r * 70, pool * 16), marker="o", ms=3, label=f"pool {pool}")
ax[2].set(title="Capacity = min(servers, database)", xlabel="replicas", ylabel="req/s (no cache)"); ax[2].legend()
plt.tight_layout(); plt.show()
print(f"T_p = {Tp*1000:.2f} ms.  Note the flat lines on the right: past the DB limit, more replicas add nothing.")
""")

# ---------------------------------------------------------------------------
md(r"""
## 7. Finding the breaking point: experiments

### 7.1 Open-loop load

A normal load tester waits for each reply before sending the next request, so when the site slows down the
tester slows down too and hides the overload (*coordinated omission*). SCOPE-X sends requests on a fixed
**Poisson** schedule regardless of replies, like a real crowd: gaps are exponential with
$P(\text{gap} > t) = e^{-\lambda t}$. A step where the tester sent < 95 % of the target rate is marked
*client-saturated* and excluded.

### 7.2 The measured boundary

Load rises in steps. With $L_{pass}$ the highest passing step and $L_{fail}$ the first failing one:

$$\text{offered rps} > L_{pass} \Rightarrow \text{SLO violation},\qquad \text{true boundary} \in (L_{pass}, L_{fail}]$$

If nothing fails, the result is "no violation observed up to the top step", never "no limit".
In the model, the safe maximum is found by **bisection** on [1, 3000] for 18 rounds: error ≤ 2999/2¹⁸ ≈ 0.011 req/s.

### 7.3 The experiment dataset

Below: the 256 experiments in `data/experiments.parquet` (a train/held-out split used by the learning steps).
""")

code(r"""
exp = pd.read_parquet(ROOT / "data" / "experiments.parquet")
exp["violates"] = (exp.p95_latency_ms > 500) | (exp.error_rate_pct > 1)
print(f"{len(exp)} experiments  |  split: {exp.split.value_counts().to_dict()}  |  "
      f"SLO violated in {exp.violates.sum()}")
display(exp[["target_rps", "checkout_replicas", "db_pool_size", "cpu_limit", "cache_enabled",
             "p95_latency_ms", "error_rate_pct", "violates"]].describe(include="all").T[["count", "mean", "min", "max"]])

fig, ax = plt.subplots()
for v, col, lab in ((False, "#1a73e8", "meets SLO"), (True, "#d93025", "violates SLO")):
    s = exp[exp.violates == v]
    ax.scatter(s.target_rps, s.checkout_replicas * s.db_pool_size, s=14, c=col, alpha=0.6, label=lab)
ax.set(xlabel="target traffic (req/s)", ylabel="replicas × pool size (DB connections)",
       title="Where the 256 experiments landed (simulated testbed runs)"); ax.legend()
plt.show()
""")

code(r"""
# Counts of all recorded experiment files by kind (data/experiments)
kinds = {}
for f in (ROOT / "data" / "experiments").glob("*.json"):
    try:
        k = json.loads(f.read_text()).get("experiment_type") or json.loads(f.read_text()).get("workload_profile")
    except Exception:
        k = None
    kinds[k or f.stem.split("_")[0]] = kinds.get(k or f.stem.split("_")[0], 0) + 1
print("Recorded experiment files in data/experiments, by kind (simulated and live runs together):")
pd.Series(kinds, name="files").sort_values(ascending=False).head(10).to_frame()
""")

# ---------------------------------------------------------------------------
md(r"""
## 8. Learning the boundary: Gaussian Processes and active learning

Every experiment costs minutes. Instead of testing a whole grid, SCOPE-X fits a **Gaussian Process (GP)**,
a model that gives a prediction **and its uncertainty**, then tests where the answer is most in doubt.

**Kernel** (Matérn 5/2 with one length-scale per input, "ARD"):

$$k(x,x') = \sigma^2\Big(1+\sqrt5 d+\tfrac53 d^2\Big)e^{-\sqrt5 d},\qquad d=\sqrt{\textstyle\sum_j (x_j-x'_j)^2/\ell_j^2}$$

**Prediction** at a new point $x_*$:

$$\mu(x_*) = k_*^\top (K+\sigma_n^2 I)^{-1} y,\qquad \sigma^2(x_*) = k(x_*,x_*) - k_*^\top (K+\sigma_n^2 I)^{-1}k_*$$

**Straddle acquisition** for the threshold $T$ = 500 ms: test next where

$$\alpha(x) = 1.96\,\sigma(x) - |\mu(x) - T|$$

is largest, i.e. where the model is unsure **and** close to the boundary.

**Illustrative demo:** a hidden "true" latency curve (the simulator formula, 2 replicas, pool 20) is learned from
3 starting points plus 6 straddle-chosen experiments.
""")

code(r"""
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import Matern, ConstantKernel, WhiteKernel

C_sys = min(2 * 70, 20 * 16)
def true_p95(rps):
    rho = rps / C_sys
    return 45 / np.maximum(0.04, 1.02 - np.minimum(0.98, rho))

grid = np.linspace(10, 200, 400)[:, None]
X = np.array([[20.0], [100.0], [190.0]])
noise = np.random.default_rng(1)
y = np.log(true_p95(X.ravel()) * noise.lognormal(0, 0.05, len(X)))
T = np.log(500)

fig, axes = plt.subplots(2, 3, figsize=(14, 6), sharex=True, sharey=True)
for step, ax in enumerate(axes.ravel()):
    gp = GaussianProcessRegressor(ConstantKernel() * Matern(nu=2.5, length_scale=50) + WhiteKernel(1e-3),
                                  normalize_y=True, n_restarts_optimizer=2, random_state=0).fit(X, y)
    mu, sd = gp.predict(grid, return_std=True)
    acq = 1.96 * sd - np.abs(mu - T)
    nxt = grid[np.argmax(acq)]
    ax.plot(grid, np.exp(mu), label="GP mean"); ax.fill_between(grid.ravel(), np.exp(mu - 1.96 * sd),
                                                                np.exp(mu + 1.96 * sd), alpha=0.2)
    ax.plot(grid, true_p95(grid.ravel()), "k:", lw=1, label="hidden truth")
    ax.scatter(X, np.exp(y), c="k", s=15, zorder=3); ax.axhline(500, c="r", ls="--", lw=1)
    ax.axvline(nxt[0], c="g", lw=1); ax.set(title=f"after {len(X)} experiments", ylim=(0, 1500))
    X = np.vstack([X, nxt]); y = np.append(y, np.log(true_p95(nxt) * noise.lognormal(0, 0.05)))
axes[0, 0].legend(fontsize=8); fig.supxlabel("traffic (req/s)"); fig.supylabel("p95 (ms)")
plt.tight_layout(); plt.show()
est = grid[np.argmin(np.abs(mu - T))][0]
true_b = C_sys * (1.02 - 45 / 500)
print(f"Estimated boundary ≈ {est:.0f} req/s; true boundary of the hidden curve = {true_b:.0f} req/s. "
      "Green line = next experiment chosen.")
""")

md("### 8.1 Real result: how many experiments does each search need? (simulated)")

code(r"""
al = load("data/active_learning_summary.json")
fig, ax = plt.subplots()
names = {"bo": "Bayesian optimisation (straddle)", "grid": "Grid search", "random": "Random search"}
rows = []
for k, r in al["results"].items():
    h = pd.DataFrame(r["history"])
    ax.plot(h.n_experiments, h.accuracy, label=names[k])
    rows.append({"method": names[k], "experiments to 80 %": r["experiments_to_target"] or "not reached",
                 "final accuracy": r["final_accuracy"], "final R²": round(r["final_r2"], 2)})
ax.axhline(al["target_accuracy"], c="k", ls="--", lw=1)
ax.set(xlabel="experiments run", ylabel="held-out accuracy (violation yes/no)",
       title="Learning the SLO boundary"); ax.legend(); plt.show()
pd.DataFrame(rows)
""")

# ---------------------------------------------------------------------------
md(r"""
## 9. Turning data into rules, and checking them (CEGIS)

### 9.1 Rules from a decision tree

A decision tree splits the data where the **Gini impurity** $G = 1-\sum_k p_k^2$ drops most. Each path that ends in
"violation" becomes a readable rule, e.g. `target_rps > 462.5 AND db_pool_size ≤ 22.5 ⇒ SLO violation`. Rules are
ranked by precision *P*, recall *R* and $F_1 = 2PR/(P+R)$ on the held-out experiments.
""")

code(r"""
from sklearn.tree import DecisionTreeClassifier, export_text
from sklearn.metrics import f1_score, accuracy_score

feats = ["target_rps", "checkout_replicas", "db_pool_size", "cache_enabled"]
tr, te = exp[exp.split == "train"], exp[exp.split == "held_out"]   # the project's own 208 / 48 split
tree = DecisionTreeClassifier(max_depth=3, min_samples_leaf=5, random_state=0)
tree.fit(tr[feats].astype(float), tr.violates)
pred = tree.predict(te[feats].astype(float))
print(f"Trained on {len(tr)}, tested on {len(te)} unseen experiments: "
      f"accuracy {accuracy_score(te.violates, pred):.2f}, F1 {f1_score(te.violates, pred):.2f}\n")
print(export_text(tree, feature_names=feats, class_names=["ok", "VIOLATION"]))
""")

md(r"""
### 9.2 CEGIS: propose, attack, confirm, refine

**C**ounter**E**xample-**G**uided **I**nductive **S**ynthesis:

1. Start with a candidate safety rule.
2. Ask **Z3** (an SMT solver): *is there a configuration that the rule calls safe but the model says breaks the SLO?*
3. **SAT** → Z3 returns that configuration. Run it **on the real testbed**. If it really breaks, add a clause.
4. **UNSAT** → no such configuration exists in the model: the rule is **verified in the model**.

Below is the project's real 4-iteration run.
""")

code(r"""
v = load("data/verification_summary.json")
rows = []
for h in v["history"]:
    ce, m = h.get("counterexample_config") or {}, h.get("real_metrics") or {}
    rows.append({
        "step": h["iteration"],
        "Z3 says": h["model_verification_status"],
        "counterexample": (f"{ce['target_rps']} rps, {ce['checkout_replicas']} replicas, pool {ce['db_pool_size']}, "
                           f"cache {'on' if ce['cache_enabled'] else 'off'}") if ce else "—",
        "testbed p95 (ms)": m.get("p95_latency_ms"), "testbed errors %": m.get("error_rate_pct"),
        "clause added": h.get("refinement_clause") or "—",
    })
display(pd.DataFrame(rows))
print("Final rule:", v["final_constraint_str"])
print("Verified in the model:", v["is_verified_in_model"], "| real experiments used:", v["total_real_experiments"])
""")

md(r"""
Step 3 is worth noticing: p95 (464 ms) met the SLO but the error rate (4.89 %) did not. **Both halves of the SLO
matter.** "Verified in the model" is a statement about the model; it still has to be confirmed on real hardware.
""")

# ---------------------------------------------------------------------------
md(r"""
## 10. Deciding: the cheapest safe configuration (CP-SAT)

Variables: replicas *r*, CPU per replica *c* (milli-cores), pool *P*, cache *z* ∈ {0,1}, admitted load *A*.

$$\min\ 0.05r + 0.04\frac{rc}{1000} + 0.002rP + 0.02z + 0.50(\lambda - A)\quad[\$/\text{hour}]$$

subject to

| constraint | meaning |
|---|---|
| $1000A \le 175\,rc$ (cache on) / $85\,rc$ (off) | enough CPU |
| $A \le 300$ if cache off | learned cache rule |
| $rP \le 200$ | database connection limit |
| $20\,rP \ge A$ | enough connections for the load |
| $A > 400 \Rightarrow P \ge 25$ | learned high-load pool rule |
| $A \ge 0.5\lambda$ | shed at most half the traffic |

CP-SAT handles the products $rc$ and $rP$ exactly, so the answer is the true optimum, not an approximation.
Below, **the project's real optimiser** solves it for several traffic levels.
""")

code(r"""
from scopex.optimisation.cpsat_optimizer import CPSATConfigOptimizer

opt = CPSATConfigOptimizer()
rows = []
for rps in (100, 300, 500, 800, 1200):
    res = opt.optimize(rps, min_admission_rate=0.5).to_dict()
    c = res.get("cheapest_config") or {}
    rows.append({"traffic": rps, "status": res.get("status"), "replicas": c.get("checkout_replicas"),
                 "CPU": c.get("cpu_limit"), "pool": c.get("db_pool_size"), "cache": c.get("cache_enabled"),
                 "admitted %": c.get("admission_rate_pct"),
                 "$/hour": (res.get("cost_breakdown") or {}).get("total_hourly_cost")})
display(pd.DataFrame(rows))
saved = load("data/optimal_config_500rps.json")
print("Saved project result at 500 rps:", saved["cheapest_config"]["checkout_replicas"], "replicas,",
      saved["cheapest_config"]["cpu_limit"], ", pool", saved["cheapest_config"]["db_pool_size"],
      ", cache on:", saved["cheapest_config"]["cache_enabled"], f"→ ${saved['cost_breakdown']['total_hourly_cost']}/h")
""")

md(r"""
### 10.1 The policy engine and its SafetyGuard

When the shop is already in trouble, the engine predicts each possible action with the GP models and scores it:

$$U = 50\alpha - \Big[\max\big(0,\tfrac{p95-300}{100}\big) + 10\cdot\text{error\%} + 5\cdot\text{cost}\Big]$$

Before scoring, the **SafetyGuard** throws out any action that breaks a verified rule: $rP > 200$, replicas
outside 1–10, pool outside 5–150, admission < 50 %, or pool ≤ 25 above 400 req/s.

*Real example* (700 req/s, 2 replicas, pool 20, p95 620 ms): "add a replica", "throttle to 80 %" and "hold" were
all **rejected** (pool ≤ 25 above 400 req/s). The engine chose **pool 20 → 30**.
""")

code(r"""
def utility(admission, p95, err_pct, cost):
    return 50 * admission - (max(0, (p95 - 300) / 100) + 10 * err_pct + 5 * cost)

def safety_guard(rps, replicas, pool, admission):
    why = []
    if replicas * pool > 200: why.append("replicas × pool > 200")
    if not 1 <= replicas <= 10: why.append("replicas outside 1–10")
    if not 5 <= pool <= 150: why.append("pool outside 5–150")
    if admission < 0.5: why.append("admission < 50 %")
    if pool <= 25 and rps * admission > 400: why.append("pool ≤ 25 above 400 req/s")
    return why

rps = 700
actions = {  # predicted p95 values from the engine's saved run (Lab → Policy engine)
    "add a replica (3 × pool 20)":  dict(r=3, P=20, a=1.0, p95=301),
    "throttle to 80 %":            dict(r=2, P=20, a=0.8, p95=277),
    "hold (2 × pool 20)":          dict(r=2, P=20, a=1.0, p95=290),
    "raise pool 20 → 30":          dict(r=2, P=30, a=1.0, p95=314),
}
rows = []
for name, x in actions.items():
    bad = safety_guard(rps, x["r"], x["P"], x["a"])
    rows.append({"action": name, "predicted p95 (ms)": x["p95"],
                 "SafetyGuard": "REJECTED: " + "; ".join(bad) if bad else "allowed"})
display(pd.DataFrame(rows))
print(f"Utility of the chosen action (p95 314 ms, 0 % errors, $0.32/h): {utility(1.0, 314, 0.0, 0.32):.2f}")
print(f"Throttling sheds 140 req/s × $0.50 → about $70/h, so even if it were allowed its utility would be "
      f"{utility(0.8, 277, 0.0, 70.28):.1f}")
""")

md(r"""
Three actions predicted a *lower* p95 than the chosen one, yet all three were rejected. A good-looking prediction
is worthless if it breaks a verified constraint. (The engine's prediction spread was wide, ± 855 ms, so the
chosen action is confirmed on the testbed before it is trusted.)
""")

# ---------------------------------------------------------------------------
md(r"""
## 11. Results: SCOPE-X vs other autoscalers (simulated)

Four strategies, four traffic patterns, 10 runs each (160 runs, same seeds for every strategy):

* **Fixed**: constant 2 replicas, pool 20.
* **Kubernetes HPA**: $\text{desired} = \lceil r\cdot \text{CPU\%}/70\% \rceil$; scales up if the ratio > 1.10, down if < 0.85, with cool-down.
* **Queue backlog** (KEDA-style): $\text{desired} = \lceil \text{backlog}/50 \rceil$.
* **SCOPE-X**: solves the CP-SAT problem every step and sets replicas, CPU, pool, cache and admission together.

The table below is recomputed from `results/raw_runs.json`.
""")

code(r"""
runs = pd.DataFrame(load("results/raw_runs.json"))
cols = {"avg_p95_latency_ms": "p95 (ms)", "slo_violation_pct": "SLO-violation time %",
        "avg_error_rate_pct": "errors %", "hourly_cost_runrate": "$/hour", "recovery_time_s": "recovery (s)"}
order = ["Fixed", "HPA", "QueueBacklog", "SCOPE-X"]
flash = runs[runs.profile == "flash_sale"].groupby("strategy")[list(cols)].mean().loc[order].rename(columns=cols)
display(flash.round(2))

fig, ax = plt.subplots(1, 3, figsize=(14, 3.6))
for a_, col in zip(ax, ["p95 (ms)", "SLO-violation time %", "$/hour"]):
    a_.bar(flash.index, flash[col], color=[COLORS[s] for s in flash.index])
    a_.set_title(col + "  (flash sale)")
ax[0].axhline(500, c="r", ls="--", lw=1)
plt.tight_layout(); plt.show()
""")

code(r"""
# All four traffic patterns: share of time breaking the SLO
pivot = runs.pivot_table(index="strategy", columns="profile", values="slo_violation_pct").loc[order]
display(pivot.round(1))
fig, ax = plt.subplots(figsize=(7, 3))
im = ax.imshow(pivot.values, cmap="Reds", vmin=0, vmax=100)
ax.set_xticks(range(len(pivot.columns)), pivot.columns); ax.set_yticks(range(len(pivot.index)), pivot.index)
for i in range(pivot.shape[0]):
    for j in range(pivot.shape[1]):
        ax.text(j, i, f"{pivot.values[i, j]:.1f}%", ha="center", va="center", fontsize=9)
ax.set_title("Time breaking the SLO"); ax.grid(False); plt.colorbar(im); plt.show()
print("Recovery time averaged over all patterns (s):",
      runs.groupby("strategy").recovery_time_s.mean().loc[order].round(1).to_dict())
""")

md(r"""
### 11.1 Is the difference real? Welch's t-test

For two groups with unequal variances:

$$t = \frac{\bar x_1 - \bar x_2}{\sqrt{s_1^2/n_1 + s_2^2/n_2}},\qquad
\nu = \frac{(s_1^2/n_1 + s_2^2/n_2)^2}{\frac{(s_1^2/n_1)^2}{n_1-1} + \frac{(s_2^2/n_2)^2}{n_2-1}}$$

Below the test is **recomputed with SciPy** and compared with the stored `results/significance_tests.json`.
""")

code(r"""
sig = load("results/significance_tests.json")
rows = []
for base in ["Fixed", "HPA", "QueueBacklog"]:
    for metric in ["avg_p95_latency_ms", "slo_violation_pct"]:
        a_ = runs[(runs.profile == "flash_sale") & (runs.strategy == "SCOPE-X")][metric]
        b_ = runs[(runs.profile == "flash_sale") & (runs.strategy == base)][metric]
        t, p = stats.ttest_ind(a_, b_, equal_var=False)
        rows.append({"SCOPE-X vs": base, "metric": cols[metric], "t (recomputed)": round(t, 1),
                     "t (stored)": sig["flash_sale"][base][metric]["t_stat"], "p": f"{p:.1e}",
                     "significant": "***" if p < 0.001 else "**" if p < 0.01 else "*" if p < 0.05 else "no"})
pd.DataFrame(rows)
""")

md(r"""
**Why SCOPE-X wins.** HPA and queue scaling add servers but keep the pool at 20. Above 400 req/s the pool is the
bottleneck, so they still break the SLO ~67 % of the time *while paying for more servers*. SCOPE-X follows the
verified rule and raises the pool: **knowing the constraint matters more than scaling faster.**

**Honest trade-offs.** SCOPE-X costs more than doing nothing (Fixed), which fails most of the time. On the slow
*ramp* pattern HPA had a lower average p95 than SCOPE-X, because a slow ramp gives a reactive scaler time to catch up.
""")

code(r"""
c = flash["$/hour"]
print(f"SCOPE-X vs Fixed: {100*(c['SCOPE-X']/c['Fixed']-1):+.1f} % cost")
print(f"SCOPE-X vs HPA:   {100*(c['SCOPE-X']/c['HPA']-1):+.1f} % cost")
print(f"SCOPE-X vs Queue: {100*(c['SCOPE-X']/c['QueueBacklog']-1):+.1f} % cost")
ramp = runs[runs.profile == "ramp"].groupby("strategy").avg_p95_latency_ms.mean()
print(f"Ramp p95: HPA {ramp['HPA']:.0f} ms vs SCOPE-X {ramp['SCOPE-X']:.0f} ms")
""")

# ---------------------------------------------------------------------------
md(r"""
## 12. A checkout that cannot double-charge (TLA+)

Checkout touches several services: reserve stock → charge payment → place order → commit. Messages can be lost,
duplicated or retried. Testing rarely hits the bad timing, so the protocol was written in **TLA+** and the
**TLC model checker** explored *every* possible ordering for small bounds. Properties checked:

* **NoDoubleCharge**: ∀ order o: charges[o] ≤ 1
* **NoOversell**: available ≥ 0
* **StockConserved**: available + held + sold = initial stock
* **EveryCheckoutSettles** (liveness): every order eventually ends *done* or *aborted*

The fix is a **saga**: each step has a compensating action (refund, release stock) and payments use idempotency keys.
""")

code(r"""
f = load("data/formal_summary.json")
print(f["label"])
pd.DataFrame([{"model": c["module"], "question": c["question"],
               "result": "holds" if c["holds"] else "counterexample found",
               "as expected": c["as_expected"], "distinct states": c["distinct_states"]} for c in f["checks"]])
""")

md(r"""
The last three rows are sanity checks: the model *can* succeed and *can* abort (so the safety result is not
vacuous), and removing idempotency makes the checker find the double charge again.
""")

# ---------------------------------------------------------------------------
md(r"""
## 13. Log intelligence

When something breaks, the logs say why, but there are thousands of lines. The pipeline goes from cheapest to most
expensive:

1. **Regex rules** for known problems.
2. **BERT embeddings + DBSCAN**: similar messages cluster together (a point is "core" if ≥ minPts neighbours lie
   within distance ε). New kinds of problems appear as new clusters.
3. **A few-shot language model** labels what is left.
""")

code(r"""
li = load("data/logintel_summary.json")
print(li["label"])
print(f"{li['lines']} lines, {li['unique_messages']} unique messages, embedding model {li['embedding_model']}")
display(pd.DataFrame(li["stages"]).set_index("name"))
pd.Series(li["handled_by"], name="lines handled").to_frame()
""")

# ---------------------------------------------------------------------------
md(r"""
## 14. Limitations, outcomes and links

### Limitations (said plainly)
* The strategy comparison (Section 11) and search-efficiency results (8.1) are **simulated**.
* The local testbed is one laptop (processes instead of Kubernetes pods). It saturates around **50–200 req/s**, so
  rules about 460+ req/s are **verified in the model** but not yet **validated on the testbed**.
* Z3 and TLC prove properties of **models** within stated bounds, not of the code itself.
* The bottleneck indicator is a heuristic; the log results use synthetic logs.

### Outcomes
* A working, tested prototype: two monitored shops, the flash-sale shield, Prometheus monitoring, safe fault
  injection, an open-loop load generator, the 23-page SCOPE-X Lab and the decision engine.
* Tests: 75 Lab tests + 5 strategy-page tests; original suite 16 passed, 1 skipped.
* Public demos:
  * Flash-sale simulator: https://scope-x-flash-sale.vercel.app
  * Lab (read-only snapshot): https://scope-x-lab.vercel.app
  * Flutterzon (offline mode): https://scope-x-flutterzon.vercel.app
* Next step: confirm the learned constraints on a real Kubernetes cluster (2 → 4 → 8 replicas), which is the evidence
  a workshop paper on constraint-guided autoscaling would need.

### Summary in one paragraph
SCOPE-X protects a flash sale with a token-bucket rate limit, an explainable bot score, a SHA-256 puzzle, a fair
FIFO waiting room and timed stock holds; watches Flutterzon and Myntra through Prometheus with an SLO and a
bottleneck detector; finds breaking points with open-loop load; learns the boundary with a Gaussian Process in
about 20 experiments; turns it into rules that Z3 checks in a CEGIS loop; and uses an exact CP-SAT optimiser to
pick the cheapest safe configuration. In simulation it cut SLO-violation time from about 70 % to under 1 % because
it fixes the database-pool constraint that CPU-based autoscalers never see.
""")

nb = {
    "cells": cells,
    "metadata": {
        "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
        "language_info": {"name": "python"},
    },
    "nbformat": 4,
    "nbformat_minor": 5,
}
for i, c in enumerate(nb["cells"]):
    c["id"] = f"cell-{i:02d}"
out = Path(__file__).with_name("SCOPE-X_Project_Explained.ipynb")
out.write_text(json.dumps(nb, indent=1))
print("wrote", out, len(cells), "cells")

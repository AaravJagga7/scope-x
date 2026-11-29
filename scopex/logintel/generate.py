"""SYNTHETIC logs for Flutterzon and Myntra, with ground-truth labels.

Every problem has three groups of wordings:
  ``known``  - the regex rules and few-shot examples are written from these;
  ``dev``    - extra wordings used only to tune DBSCAN;
  ``unseen`` - wordings that appear only in the test set.
Two problems (``certificate_expired``, ``disk_full``) have no regex rule at all.
"""

from __future__ import annotations

import random
from typing import Any

APPS = {
    "flutterzon": ["/api/products", "/api/products/search/:name", "/api/order", "/api/add-to-cart", "/api/signin"],
    "myntra": ["/api/v1/products", "/api/v1/create_bag", "/api/v1/create_order", "/api/v1/bag/:id", "/api/v1/guest"],
}

T: dict[str, dict[str, list[tuple[str, str]]]] = {
    "normal": {
        "known": [("info", "request completed {route} status=200 latencyMs={ms}"), ("info", "mongoose connected to database"),
                  ("info", "order placed successfully orderId={id}")],
        "dev": [("info", "served {route} in {ms} ms"), ("info", "cart updated for user {id}")],
        "unseen": [("info", "handled {route} ok after {ms} ms"), ("info", "checkout finished, confirmation sent for {id}"),
                   ("info", "health probe succeeded in {ms} ms")],
    },
    "db_connection": {
        "known": [("error", "MongoNetworkError: connection to {ip}:27017 closed"),
                  ("error", "db_error ECONNREFUSED {ip}:27017"),
                  ("error", "mongoose disconnected, server selection timed out after {ms} ms")],
        "dev": [("error", "lost the link to the database server at {ip}"), ("error", "cannot reach mongo primary, socket hang up")],
        "unseen": [("error", "database host {ip} is not answering, giving up on {route}"),
                   ("error", "ReplicaSetNoPrimary: no writable mongo member found")],
    },
    "slow_query": {
        "known": [("warn", "slow query on collection products took {ms} ms"), ("warn", "db_slow operation=find durationMs={ms}")],
        "dev": [("warn", "query against orders exceeded time budget: {ms} ms")],
        "unseen": [("warn", "reading the catalogue from mongo needed {ms} ms, index may be missing"),
                   ("warn", "aggregation pipeline running for {ms} ms, performance degraded")],
    },
    "pool_exhausted": {
        "known": [("error", "MongoServerSelectionError: connection pool exhausted, {n} requests waiting"),
                  ("warn", "db pool waiting queue length={n}")],
        "dev": [("warn", "all database connections busy, {n} callers queued")],
        "unseen": [("error", "timed out while checking out a connection from the pool"),
                   ("warn", "no free db sockets left, request on {route} must wait")],
    },
    "payment_timeout": {
        "known": [("error", "payment gateway timeout after {ms} ms for order {id}"),
                  ("error", "checkout failed: payment provider did not respond ETIMEDOUT")],
        "dev": [("error", "card processor took too long, abandoning order {id}")],
        "unseen": [("error", "no answer from the bank while charging order {id}"),
                   ("error", "upi collect request expired waiting for the acquirer")],
    },
    "auth_failure": {
        "known": [("warn", "401 unauthorized: invalid auth token on {route}"), ("warn", "JsonWebTokenError: invalid signature")],
        "dev": [("warn", "login rejected, wrong password for user {id}")],
        "unseen": [("warn", "session credential could not be verified for {route}"),
                   ("warn", "TokenExpiredError: jwt expired {n} seconds ago")],
    },
    "out_of_memory": {
        "known": [("fatal", "FATAL ERROR: Reached heap limit Allocation failed - JavaScript heap out of memory"),
                  ("warn", "memory usage high rss={n} MB heap nearly full")],
        "dev": [("fatal", "process killed by the kernel for using too much memory")],
        "unseen": [("warn", "garbage collector cannot reclaim space, resident set at {n} MB"),
                   ("fatal", "container terminated with OOMKilled exit code 137")],
    },
    "event_loop_lag": {
        "known": [("warn", "event loop lag p99={ms} ms"), ("warn", "eventloop blocked for {ms} ms")],
        "dev": [("warn", "main thread was stalled for {ms} ms by synchronous work")],
        "unseen": [("warn", "node cannot process callbacks on time, delay {ms} ms"),
                   ("warn", "cpu bound handler on {route} froze the server briefly")],
    },
    "rate_limited": {
        "known": [("warn", "429 too many requests from client {ip}"), ("warn", "rate limit exceeded for {ip} on {route}")],
        "dev": [("warn", "throttling noisy caller {ip}")],
        "unseen": [("warn", "request quota used up, rejecting {ip} for {n} seconds"),
                   ("warn", "bot-like burst blocked by admission control")],
    },
    "upstream_down": {
        "known": [("error", "502 bad gateway: backend {ip} unavailable"), ("error", "circuit breaker open for backend {ip}")],
        "dev": [("error", "proxy could not forward request, no healthy upstream")],
        "unseen": [("error", "every replica refused the connection, returning 503 on {route}"),
                   ("error", "service instance {ip} stopped responding to health checks")],
    },
    "stock_conflict": {
        "known": [("warn", "409 conflict: product {id} is sold out"), ("warn", "insufficient stock for product {id} requested={n}")],
        "dev": [("warn", "cannot reserve {n} units, inventory too low")],
        "unseen": [("warn", "last item already taken by another shopper, cart {id} rejected"),
                   ("warn", "oversell prevented: reservation for {id} denied")],
    },
    "certificate_expired": {  # no regex rule on purpose
        "known": [("error", "TLS handshake failed: certificate has expired for payments host"),
                  ("error", "CERT_HAS_EXPIRED while calling the image service")],
        "dev": [("error", "https call refused, server certificate no longer valid")],
        "unseen": [("error", "unable to verify the ssl certificate chain, validity period ended"),
                   ("error", "secure connection aborted: x509 certificate is out of date")],
    },
    "disk_full": {  # no regex rule on purpose
        "known": [("error", "ENOSPC: no space left on device while writing log file"),
                  ("error", "upload failed, disk is full on volume data")],
        "dev": [("error", "cannot save file, storage volume has zero bytes free")],
        "unseen": [("error", "write rejected because the filesystem ran out of room"),
                   ("error", "mongo refused insert: available disk below minimum")],
    },
}

CLASSES = list(T)
NO_RULE = ("certificate_expired", "disk_full")
_PREFIXES = ["", "", "request handler: ", "worker: "]
_SUFFIXES = ["", "", " (will retry)", " during peak traffic"]


def _line(rng: random.Random, label: str, group: str, app: str, template: tuple[str, str], ts: float) -> dict[str, Any]:
    level, text = template
    message = text.format(
        route=rng.choice(APPS[app]), ms=rng.randint(5, 20000), n=rng.randint(2, 900),
        id=f"{rng.getrandbits(48):012x}", ip=f"10.0.{rng.randint(0, 9)}.{rng.randint(2, 250)}",
    )
    if label != "normal":
        message = rng.choice(_PREFIXES) + message + rng.choice(_SUFFIXES)
    return {"ts": round(ts, 3), "service": f"{app}-backend", "level": level, "msg": message,
            "label": label, "group": group}


def dataset(seed: int, groups: tuple[str, ...], n: int = 2000) -> list[dict[str, Any]]:
    """*n* shuffled lines: about half normal, the rest spread over the problems and *groups*."""
    rng = random.Random(seed)
    problems = [c for c in CLASSES if c != "normal"]
    lines = []
    for i in range(n):
        label = "normal" if rng.random() < 0.5 else rng.choice(problems)
        group = rng.choice(groups)
        lines.append(_line(rng, label, group, rng.choice(list(APPS)), rng.choice(T[label][group]), float(i)))
    return lines


def timeline(seed: int, incidents: int = 30, decoys: int = 20) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Time-ordered logs where some problems build up (warnings) before they fail (error).

    *decoys* are short warning bursts that recover on their own. Lead time exists by
    construction; this measures whether the predictor picks it up, not that real systems behave so.
    """
    rng = random.Random(seed)
    warn = {"pool_exhausted": T["pool_exhausted"]["known"][1], "out_of_memory": T["out_of_memory"]["known"][1],
            "slow_query": T["slow_query"]["known"][0], "event_loop_lag": T["event_loop_lag"]["known"][0]}
    unseen_warn = {k: [t for t in T[k]["unseen"] if t[0] == "warn"] for k in warn}
    failure = ("error", "service failed: request could not be completed on {route}")
    lines, events, t = [], [], 0.0
    plan = ["incident"] * incidents + ["decoy"] * decoys
    rng.shuffle(plan)
    for kind in plan:
        t += rng.uniform(200, 400)
        app, problem = rng.choice(list(APPS)), rng.choice(list(warn))
        count = rng.randint(3, 12) if kind == "incident" else rng.randint(1, 5)
        at = t
        for _ in range(count):
            template = rng.choice(unseen_warn[problem]) if rng.random() < 0.3 else warn[problem]
            lines.append(_line(rng, problem, "timeline", app, template, at))
            at += rng.uniform(3, 18)
        if kind == "incident":
            at += rng.uniform(5, 40)
            lines.append({**_line(rng, "normal", "timeline", app, failure, at), "label": "failure"})
            events.append({"service": f"{app}-backend", "problem": problem, "failure_at": round(at, 3), "start": round(t, 3)})
        t = at
        for _ in range(rng.randint(5, 20)):
            lines.append(_line(rng, "normal", "timeline", rng.choice(list(APPS)), rng.choice(T["normal"]["known"]), t + rng.uniform(0, 150)))
    return sorted(lines, key=lambda line: line["ts"]), events

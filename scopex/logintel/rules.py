"""Stage 1: regex rules (written from the ``known`` wordings only) and early-warning alerts."""

from __future__ import annotations

import re
from collections import defaultdict, deque
from typing import Any

RULES: list[tuple[str, str]] = [
    ("pool_exhausted", r"pool (?:exhausted|waiting queue)"),
    ("db_connection", r"MongoNetworkError|ECONNREFUSED \S*:27017|mongoose disconnected|server selection timed out"),
    ("slow_query", r"\bslow query\b|\bdb_slow\b"),
    ("payment_timeout", r"payment (?:gateway timeout|provider did not respond)"),
    ("auth_failure", r"\b401\b|JsonWebTokenError|invalid auth token"),
    ("out_of_memory", r"heap out of memory|heap limit|memory usage high"),
    ("event_loop_lag", r"event ?loop (?:lag|blocked)"),
    ("rate_limited", r"\b429\b|rate limit exceeded"),
    ("upstream_down", r"\b502\b|circuit breaker open"),
    ("stock_conflict", r"sold out|insufficient stock"),
    ("normal", r"request completed .* status=2\d\d|mongoose connected|order placed successfully"),
]
_COMPILED = [(label, re.compile(pattern, re.IGNORECASE)) for label, pattern in RULES]


def match(message: str) -> str | None:
    """The first rule that matches, or None (hand over to the next stage)."""
    return next((label for label, rx in _COMPILED if rx.search(message)), None)


_MASKS = [
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "<ip>"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "<email>"),
    (re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+"), "<token>"),
    (re.compile(r"\b(?=[0-9a-f]*\d)[0-9a-f]{8,}\b", re.IGNORECASE), "<id>"),
    (re.compile(r"(?<![A-Za-z])\d+(?:\.\d+)?"), "<num>"),
]


def mask(message: str) -> str:
    """Removes addresses, identifiers and numbers, so lines with one shape collapse together."""
    for rx, token in _MASKS:
        message = rx.sub(token, message)
    return message


def predict_failures(lines: list[dict[str, Any]], threshold: int = 3, window_s: float = 90.0,
                     cooldown_s: float = 180.0) -> list[dict[str, Any]]:
    """Alert when one service logs *threshold* matching warnings of one problem within *window_s*."""
    recent: dict[tuple[str, str], deque] = defaultdict(deque)
    quiet_until: dict[tuple[str, str], float] = {}
    alerts = []
    for line in lines:
        if line["level"] != "warn":
            continue
        problem = match(line["msg"])
        if problem in (None, "normal"):
            continue
        key = (line["service"], problem)
        seen = recent[key]
        seen.append(line["ts"])
        while seen and line["ts"] - seen[0] > window_s:
            seen.popleft()
        if len(seen) >= threshold and line["ts"] >= quiet_until.get(key, -1e18):
            alerts.append({"service": line["service"], "problem": problem, "at": line["ts"], "warnings": len(seen)})
            quiet_until[key] = line["ts"] + cooldown_s
    return alerts


def score_alerts(alerts: list[dict[str, Any]], events: list[dict[str, Any]]) -> dict[str, Any]:
    """An alert is correct if it falls between an incident's start and its failure (same service and problem)."""
    used: set[int] = set()
    leads = []
    for event in events:
        hits = [i for i, a in enumerate(alerts)
                if i not in used and a["service"] == event["service"] and a["problem"] == event["problem"]
                and event["start"] <= a["at"] < event["failure_at"]]
        if hits:
            used.add(hits[0])
            leads.append(event["failure_at"] - alerts[hits[0]]["at"])
    leads.sort()
    return {
        "incidents": len(events), "predicted": len(leads), "alerts": len(alerts), "false_alarms": len(alerts) - len(used),
        "recall": round(len(leads) / len(events), 3) if events else None,
        "precision": round(len(used) / len(alerts), 3) if alerts else None,
        "median_lead_s": round(leads[len(leads) // 2], 1) if leads else None,
    }

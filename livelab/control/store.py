"""Live Lab event store (Task F4; shared with the F5 load generator).

Append-only SQLite table. Every control-plane change — set, auto-revert, reset,
safe-mode toggle, rejected attempt, load start/stop/change — is one row:
``{id, timestamp, kind, param, target, old, new, actor, reason, outcome, details}``.
Stored separately from data/scopex_experiments.db so control actions never mix
with experiment runs.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parents[2]
DEFAULT_EVENTS_DB = BASE_DIR / "data" / "livelab" / "events.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    kind      TEXT NOT NULL,
    param     TEXT,
    target    TEXT,
    old       TEXT,
    new       TEXT,
    actor     TEXT NOT NULL,
    reason    TEXT NOT NULL DEFAULT '',
    outcome   TEXT NOT NULL DEFAULT 'applied',
    details   TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(timestamp);
"""


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class EventStore:
    """Thread-safe append-only event log."""

    def __init__(self, path: Path | str = DEFAULT_EVENTS_DB) -> None:
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def append(self, kind: str, *, actor: str, param: str | None = None, target: str | None = None,
               old: Any = None, new: Any = None, reason: str = "", outcome: str = "applied",
               details: dict[str, Any] | None = None) -> dict[str, Any]:
        row = {
            "timestamp": utc_now(), "kind": kind, "param": param, "target": target,
            "old": json.dumps(old), "new": json.dumps(new), "actor": actor or "unknown",
            "reason": reason or "", "outcome": outcome, "details": json.dumps(details or {}),
        }
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO events (timestamp, kind, param, target, old, new, actor, reason, outcome, details)"
                " VALUES (:timestamp, :kind, :param, :target, :old, :new, :actor, :reason, :outcome, :details)", row)
            self._conn.commit()
            row_id = cur.lastrowid
        return self._decode({**row, "id": row_id})

    def list(self, since_id: int = 0, limit: int = 200, kind: str | None = None,
             param: str | None = None) -> list[dict[str, Any]]:
        q = "SELECT * FROM events WHERE id > ?"
        args: list[Any] = [since_id]
        if kind:
            q += " AND kind LIKE ?"
            args.append(kind.replace("*", "%"))
        if param:
            q += " AND param = ?"
            args.append(param)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(max(1, min(limit, 5000)))
        with self._lock:
            rows = self._conn.execute(q, args).fetchall()
        return [self._decode(dict(r)) for r in reversed(rows)]

    @staticmethod
    def _decode(row: dict[str, Any]) -> dict[str, Any]:
        for k in ("old", "new", "details"):
            try:
                row[k] = json.loads(row[k]) if row[k] is not None else None
            except (TypeError, ValueError):
                pass
        return row

    def close(self) -> None:
        with self._lock:
            self._conn.close()

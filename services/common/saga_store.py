"""Tiny durable key -> record store (SQLite) for the idempotent checkout participants.

``first_write`` is the heart of it: the first caller for a key decides the record, every
later or concurrent caller gets that same record back and nothing is done twice.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any


class SagaStore:
    def __init__(self, env_var: str, default: str) -> None:
        self.env_var, self.default = env_var, default

    @contextlib.contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        path = Path(os.getenv(self.env_var, self.default))
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=10)
        try:
            db.execute("CREATE TABLE IF NOT EXISTS records (key TEXT PRIMARY KEY, body TEXT NOT NULL)")
            with db:  # one transaction
                yield db
        finally:
            db.close()

    @staticmethod
    def _read(db: sqlite3.Connection, key: str) -> dict[str, Any] | None:
        row = db.execute("SELECT body FROM records WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def get(self, key: str) -> dict[str, Any] | None:
        with self._db() as db:
            return self._read(db, key)

    def first_write(self, key: str, record: dict[str, Any]) -> dict[str, Any]:
        """Stores *record* unless the key exists; returns whatever is stored."""
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO records VALUES (?, ?)", (key, json.dumps(record)))
            return self._read(db, key)  # type: ignore[return-value]

    def move(self, key: str, field: str, old: str, changes: dict[str, Any]) -> dict[str, Any] | None:
        """Applies *changes* only if ``record[field] == old`` (compare and set)."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            record = self._read(db, key)
            if record and record.get(field) == old:
                record.update(changes)
                db.execute("UPDATE records SET body = ? WHERE key = ?", (json.dumps(record), key))
            return record

    def all(self) -> list[tuple[str, dict[str, Any]]]:
        with self._db() as db:
            return [(k, json.loads(b)) for k, b in db.execute("SELECT key, body FROM records")]

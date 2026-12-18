from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Optional


SCHEMA = """
CREATE TABLE IF NOT EXISTS publisher_outbox (
    message_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_attempt_at TEXT,
    last_error TEXT,
    acked_at TEXT,
    failed_at TEXT,
    signal_id TEXT
);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class PublisherOutbox:
    def __init__(self, path: Optional[str | os.PathLike[str]] = None) -> None:
        if path is None:
            appdata = os.environ.get("APPDATA")
            if not appdata:
                raise RuntimeError("APPDATA is required for the operator publisher outbox")
            path = Path(appdata) / "GenX" / "outbox.db"
        else:
            path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        self._connection = sqlite3.connect(
            self.path,
            timeout=30,
            check_same_thread=False,
        )
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA synchronous=FULL")
        self._connection.execute(SCHEMA)
        columns = {
            str(row[1])
            for row in self._connection.execute("PRAGMA table_info(publisher_outbox)")
        }
        if "failed_at" not in columns:
            self._connection.execute(
                "ALTER TABLE publisher_outbox ADD COLUMN failed_at TEXT"
            )
        self._connection.commit()

    def put(
        self,
        *,
        message_id: str,
        payload: str,
        signal_id: str,
    ) -> None:
        self._connection.execute(
            """
            INSERT OR IGNORE INTO publisher_outbox
                (message_id, payload, created_at, signal_id)
            VALUES (?, ?, ?, ?)
            """,
            (message_id, payload, utcnow(), signal_id),
        )
        self._connection.commit()

    def pending(self) -> list[tuple[str, str, str, int]]:
        rows = self._connection.execute(
            """
            SELECT message_id, payload, signal_id, attempts
            FROM publisher_outbox
            WHERE acked_at IS NULL AND failed_at IS NULL
            ORDER BY created_at ASC
            """
        ).fetchall()
        return [(str(a), str(b), str(c), int(d)) for a, b, c, d in rows]

    def pending_due(
        self,
        *,
        base_retry_seconds: float,
        max_retry_seconds: float,
        now: Optional[datetime] = None,
    ) -> list[tuple[str, str, str, int]]:
        current_time = now or datetime.now(timezone.utc)
        rows = self._connection.execute(
            """
            SELECT message_id, payload, signal_id, attempts, last_attempt_at
            FROM publisher_outbox
            WHERE acked_at IS NULL AND failed_at IS NULL
            ORDER BY created_at ASC
            """
        ).fetchall()
        due: list[tuple[str, str, str, int]] = []
        for message_id, payload, signal_id, attempts, last_attempt_at in rows:
            if last_attempt_at:
                attempted_at = datetime.fromisoformat(str(last_attempt_at))
                if attempted_at.tzinfo is None:
                    attempted_at = attempted_at.replace(tzinfo=timezone.utc)
                retry_delay = base_retry_seconds
                for _ in range(min(max(int(attempts) - 1, 0), 32)):
                    retry_delay = min(retry_delay * 2, max_retry_seconds)
                if (current_time - attempted_at).total_seconds() < retry_delay:
                    continue
            due.append(
                (str(message_id), str(payload), str(signal_id), int(attempts))
            )
        return due

    def is_pending(self, message_id: str) -> bool:
        row = self._connection.execute(
            """
            SELECT 1 FROM publisher_outbox
            WHERE message_id = ? AND acked_at IS NULL AND failed_at IS NULL
            """,
            (message_id,),
        ).fetchone()
        return row is not None

    def mark_attempt(self, message_id: str, error: Optional[str] = None) -> None:
        self._connection.execute(
            """
            UPDATE publisher_outbox
            SET attempts = attempts + 1,
                last_attempt_at = ?,
                last_error = ?
            WHERE message_id = ? AND acked_at IS NULL AND failed_at IS NULL
            """,
            (utcnow(), error, message_id),
        )
        self._connection.commit()

    def record_error(self, message_id: str, error: str) -> None:
        self._connection.execute(
            """
            UPDATE publisher_outbox
            SET last_error = ?
            WHERE message_id = ? AND acked_at IS NULL AND failed_at IS NULL
            """,
            (error, message_id),
        )
        self._connection.commit()

    def mark_failed(self, message_id: str, error: str) -> None:
        self._connection.execute(
            """
            UPDATE publisher_outbox
            SET failed_at = ?, last_error = ?
            WHERE message_id = ? AND acked_at IS NULL
            """,
            (utcnow(), error, message_id),
        )
        self._connection.commit()

    def mark_acked(self, message_id: str) -> bool:
        cursor = self._connection.execute(
            """
            UPDATE publisher_outbox
            SET acked_at = ?, failed_at = NULL, last_error = NULL
            WHERE message_id = ?
            """,
            (utcnow(), message_id),
        )
        self._connection.commit()
        return cursor.rowcount > 0

    def close(self) -> None:
        self._connection.close()

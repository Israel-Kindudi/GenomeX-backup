import sqlite3
from datetime import datetime, timedelta, timezone

from genx.operator_pc.publisher_outbox import PublisherOutbox


def test_outbox_persists_pending_and_ack(tmp_path):
    outbox = PublisherOutbox(tmp_path / "outbox.db")
    outbox.put(
        message_id="message-1",
        payload='{"type":"engine_order"}',
        signal_id="ord-1",
    )
    pending = outbox.pending()
    assert len(pending) == 1
    assert pending[0][0] == "message-1"
    assert pending[0][3] == 0

    outbox.mark_attempt("message-1", "connection dropped")
    pending = outbox.pending()
    assert pending[0][3] == 1

    outbox.mark_acked("message-1")
    assert outbox.pending() == []
    outbox.close()


def test_outbox_retries_only_after_backoff_and_stops_on_permanent_failure(tmp_path):
    outbox = PublisherOutbox(tmp_path / "outbox.db")
    outbox.put(
        message_id="message-2",
        payload='{"type":"engine_order"}',
        signal_id="ord-2",
    )
    outbox.mark_attempt("message-2")

    attempted_at = datetime.fromisoformat(
        outbox._connection.execute(
            "SELECT last_attempt_at FROM publisher_outbox WHERE message_id = ?",
            ("message-2",),
        ).fetchone()[0]
    )
    assert outbox.pending_due(
        base_retry_seconds=2,
        max_retry_seconds=30,
        now=attempted_at + timedelta(seconds=1),
    ) == []
    assert len(outbox.pending_due(
        base_retry_seconds=2,
        max_retry_seconds=30,
        now=attempted_at + timedelta(seconds=2),
    )) == 1

    outbox.mark_failed("message-2", "invalid action")
    assert outbox.pending() == []
    assert outbox.pending_due(
        base_retry_seconds=2,
        max_retry_seconds=30,
        now=datetime.now(timezone.utc) + timedelta(days=1),
    ) == []
    outbox.close()


def test_outbox_migrates_existing_database_without_failure_column(tmp_path):
    path = tmp_path / "legacy-outbox.db"
    connection = sqlite3.connect(path)
    connection.execute("""
        CREATE TABLE publisher_outbox (
            message_id TEXT PRIMARY KEY,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_attempt_at TEXT,
            last_error TEXT,
            acked_at TEXT,
            signal_id TEXT
        )
    """)
    connection.close()

    migrated = PublisherOutbox(path)
    columns = {
        row[1]
        for row in migrated._connection.execute("PRAGMA table_info(publisher_outbox)")
    }
    assert "failed_at" in columns
    migrated.close()

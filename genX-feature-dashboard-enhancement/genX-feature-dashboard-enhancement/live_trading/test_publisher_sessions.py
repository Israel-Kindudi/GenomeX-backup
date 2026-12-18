import gzip
import json
import sys
from pathlib import Path
from types import ModuleType

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.modules.setdefault("MetaTrader5", ModuleType("MetaTrader5"))

from live_trading import publisher_sessions


def test_snapshot_merges_events_sanitizes_fields_and_reconciles_open_tickets(tmp_path):
    session_dir = tmp_path / "session_20261121_120000"
    session_dir.mkdir()
    (session_dir / "trades.json").write_text(json.dumps([
        {
            "ticket": 1,
            "status": "open",
            "strategy": "alpha",
            "symbol": "EURUSD",
            "entry_price": 1.1,
            "entry_time": "2026-11-21T08:30:00+00:00",
            "dna": {"private": "do-not-publish"},
        },
        {
            "ticket": 2,
            "status": "open",
            "strategy": "beta",
            "symbol": "GBPUSD",
            "entry_price": 1.2,
        },
        {
            "ticket": 3,
            "status": "open",
            "strategy": "gamma",
            "symbol": "USDJPY",
        },
    ]), encoding="utf-8")
    events = [
        {
            "timestamp": "2026-11-21T08:30:00+00:00",
            "type": "trade_open",
            "data": {"ticket": 1, "strategy": "alpha", "symbol": "EURUSD"},
        },
        {
            "timestamp": "2026-11-21T09:00:00+00:00",
            "type": "trade_close",
            "data": {"ticket": 1, "exit_price": 1.2, "pnl": 10},
        },
        {
            "timestamp": "2026-11-21T09:00:00+00:00",
            "type": "equity",
            "data": {"equity": 1010, "balance": 1010, "cycle": 12},
        },
        {
            "timestamp": "2026-11-21T09:01:00+00:00",
            "type": "entry_candidate_blocked",
            "data": {"reason": "not a trade"},
        },
    ]
    (session_dir / "events.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in events),
        encoding="utf-8",
    )

    snapshot = publisher_sessions.build_session_snapshot(session_dir, {"2"})

    trades = {trade["ticket"]: trade for trade in snapshot["trades"]}
    assert trades[1]["status"] == "closed"
    assert trades[1]["pnl"] == 10
    assert trades[2]["status"] == "open"
    assert trades[3]["status"] == "stale"
    assert "dna" not in trades[1]
    assert len(snapshot["equity"]) == 1
    assert snapshot["equity"][0]["equity"] == 1010


def test_sync_sessions_skips_unchanged_files_and_retries_changed_snapshots(
    monkeypatch, tmp_path
):
    session_dir = tmp_path / "session_20261121_120000"
    session_dir.mkdir()
    trades_file = session_dir / "trades.json"
    trades_file.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(publisher_sessions, "LIVE_ROOT", tmp_path)
    publisher_sessions._synced_signatures.clear()
    sent = []
    monkeypatch.setattr(
        publisher_sessions,
        "_post_snapshot",
        lambda snapshot: sent.append(snapshot) or {"ok": True},
    )

    assert publisher_sessions.sync_sessions(set()) == (1, 1, 0)
    assert publisher_sessions.sync_sessions(set()) == (1, 0, 0)
    trades_file.write_text(
        json.dumps([{"ticket": 12, "status": "closed", "pnl": 5}]),
        encoding="utf-8",
    )
    assert publisher_sessions.sync_sessions(set()) == (1, 1, 0)
    assert len(sent) == 2
    publisher_sessions._synced_signatures.clear()


def test_snapshot_keeps_valid_rows_when_an_event_line_is_malformed(tmp_path):
    session_dir = tmp_path / "session_20261121_120001"
    session_dir.mkdir()
    (session_dir / "events.jsonl").write_text(
        "{malformed}\n"
        + json.dumps({
            "timestamp": "2026-11-21T09:00:00+00:00",
            "type": "equity",
            "data": {"equity": 1010},
        })
        + "\n",
        encoding="utf-8",
    )

    snapshot = publisher_sessions.build_session_snapshot(session_dir, set())

    assert snapshot["equity"] == [{
        "timestamp": "2026-11-21T09:00:00+00:00",
        "equity": 1010,
    }]


def test_large_session_snapshots_use_gzip():
    payload = {
        "session_id": "session_20261121_120002",
        "trades": [
            {"ticket": ticket, "status": "closed", "strategy": "alpha" * 24}
            for ticket in range(5000)
        ],
        "equity": [],
    }

    path, body, headers = publisher_sessions._encode_snapshot(payload)

    assert path == "/api/master/live-sessions/compressed"
    assert headers["content-encoding"] == "gzip"
    assert json.loads(gzip.decompress(body)) == payload

import asyncio
import gzip
from datetime import datetime, timezone

from fastapi import HTTPException
from starlette.requests import Request

from app.data_loader import GenXDataLoader
from app.routers import master_router


def _use_temp_master_store(monkeypatch, tmp_path):
    root = tmp_path / "live_results" / "master"
    monkeypatch.setattr(master_router, "MASTER_RESULTS_ROOT", root)
    monkeypatch.setattr(master_router, "MASTER_EQUITY_FILE", root / "performance.json")
    monkeypatch.setattr(
        master_router, "MASTER_EQUITY_HISTORY_FILE", root / "equity_history.json"
    )
    monkeypatch.setattr(
        master_router,
        "MASTER_EQUITY_HISTORY_JSONL_FILE",
        root / "equity_history.jsonl",
    )
    monkeypatch.setattr(master_router, "MASTER_TRADES_FILE", root / "trades.jsonl")
    monkeypatch.setattr(master_router, "MASTER_ANALYTICS_FILE", root / "analytics.json")
    monkeypatch.setattr(
        master_router,
        "MASTER_LIVE_SESSIONS_ROOT",
        tmp_path / "live_results",
    )
    monkeypatch.setattr(master_router.settings, "master_token", "test-master-token")


def test_equity_today_pnl_uses_persisted_day_open_after_restart(
    monkeypatch, tmp_path
):
    _use_temp_master_store(monkeypatch, tmp_path)
    current_time = [datetime(2026, 11, 20, 0, 5, tzinfo=timezone.utc)]
    broadcasts = []

    def fake_now():
        return current_time[0]

    async def fake_broadcast(message):
        broadcasts.append(message)

    monkeypatch.setattr(master_router, "_utc_now", fake_now)
    monkeypatch.setattr(master_router.manager, "broadcast", fake_broadcast)

    first = master_router.MasterEquityIn(
        equity=1000, balance=1000, initial_capital=500, cycle=1
    )
    asyncio.run(master_router.receive_master_equity(first, "test-master-token"))

    current_time[0] = datetime(2026, 11, 20, 2, 5, tzinfo=timezone.utc)
    latest = master_router.MasterEquityIn(
        equity=1025, balance=1020, initial_capital=500, cycle=1
    )
    asyncio.run(master_router.receive_master_equity(latest, "test-master-token"))

    # Rebuild from files, as the API does after an engine or backend restart.
    result = master_router.build_master_equity()
    assert result["summary"]["pnl_today"] == 25
    assert result["summary"]["pnl_total"] == 525
    assert len(result["points"]) == 1
    assert broadcasts[-1]["data"]["pnl_today"] == 25


def test_trade_history_upsert_is_idempotent_and_preserves_close(
    monkeypatch, tmp_path
):
    _use_temp_master_store(monkeypatch, tmp_path)

    async def fake_broadcast(_message):
        return None

    monkeypatch.setattr(master_router.manager, "broadcast", fake_broadcast)
    opened = master_router.MasterTradeIn(
        event="open",
        ticket=731,
        symbol="EURUSD",
        action="BUY",
        entry_price=1.1,
        lot=0.2,
        timestamp="2026-11-20T01:00:00+00:00",
    )
    closed = master_router.MasterTradeIn(
        event="close",
        ticket=731,
        exit_price=1.2,
        pnl=19.5,
        timestamp="2026-11-20T02:00:00+00:00",
    )

    asyncio.run(master_router.receive_master_trade(opened, "test-master-token"))
    asyncio.run(master_router.receive_master_trade(opened, "test-master-token"))
    asyncio.run(master_router.receive_master_trade(closed, "test-master-token"))
    asyncio.run(master_router.receive_master_trade(closed, "test-master-token"))

    lines = master_router.MASTER_TRADES_FILE.read_text(encoding="utf-8").splitlines()
    row = master_router._fold_master_trades()[731]
    assert len(lines) == 2
    assert row["status"] == "closed"
    assert row["entry_time"] == "2026-11-20T01:00:00+00:00"
    assert row["exit_time"] == "2026-11-20T02:00:00+00:00"
    assert row["pnl"] == 19.5


def test_batch_trade_sync_persists_multiple_events_idempotently(
    monkeypatch, tmp_path
):
    _use_temp_master_store(monkeypatch, tmp_path)

    async def fake_broadcast(_message):
        return None

    monkeypatch.setattr(master_router.manager, "broadcast", fake_broadcast)
    batch = master_router.MasterTradeBatchIn(trades=[
        master_router.MasterTradeIn(
            event="open",
            ticket=842,
            symbol="GBPUSD",
            action="SELL",
            entry_price=1.27,
            lot=0.1,
            timestamp="2026-11-20T03:00:00+00:00",
        ),
        master_router.MasterTradeIn(
            event="close",
            ticket=842,
            exit_price=1.26,
            pnl=10,
            timestamp="2026-11-20T04:00:00+00:00",
        ),
    ])

    result = asyncio.run(
        master_router.sync_master_trades(batch, "test-master-token")
    )
    repeated = asyncio.run(
        master_router.sync_master_trades(batch, "test-master-token")
    )

    assert result["changed"] == 2
    assert repeated["changed"] == 0
    assert len(master_router.MASTER_TRADES_FILE.read_text(encoding="utf-8").splitlines()) == 2
    row = master_router._fold_master_trades()[842]
    assert row["status"] == "closed"
    assert row["entry_time"] == "2026-11-20T03:00:00+00:00"
    assert row["exit_time"] == "2026-11-20T04:00:00+00:00"


def test_master_ingest_requires_configured_and_valid_token(monkeypatch):
    monkeypatch.setattr(master_router.settings, "master_token", "")
    try:
        master_router._require_master("token")
    except HTTPException as error:
        assert error.status_code == 503
    else:
        raise AssertionError("an unset master token must reject ingestion")

    monkeypatch.setattr(master_router.settings, "master_token", "expected")
    try:
        master_router._require_master("wrong")
    except HTTPException as error:
        assert error.status_code == 401
    else:
        raise AssertionError("an invalid master token must be rejected")


def test_master_analytics_is_published_as_a_public_master_only_artifact(
    monkeypatch, tmp_path
):
    _use_temp_master_store(monkeypatch, tmp_path)
    current_time = datetime(2026, 11, 21, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(master_router, "_utc_now", lambda: current_time)
    broadcasts = []

    async def fake_broadcast(message):
        broadcasts.append(message)

    monkeypatch.setattr(master_router.manager, "broadcast", fake_broadcast)
    body = master_router.MasterAnalyticsIn(
        source="mt5_history_deals",
        currency="USD",
        history_start="2025-01-01T00:00:00+00:00",
        updated_at="2026-11-21T11:59:00+00:00",
        initial_capital=1000,
        equity_points=[{
            "timestamp": "2026-11-21T11:59:00+00:00",
            "equity": 1050,
            "balance": 1050,
        }],
        metrics={
            "realized_pnl": 50,
            "win_rate": 60,
            "max_drawdown": 2.5,
            "profit_factor": 1.5,
            "sharpe": 1.2,
            "annualized_return": 0.15,
            "calmar": 6,
            "realized_rr": 1.25,
            "expectancy": 5,
            "closed_trades": 10,
            "open_trades": 1,
            "daily_observations": 100,
        },
    )

    result = asyncio.run(
        master_router.receive_master_analytics(body, "test-master-token")
    )

    public = master_router.public_master_analytics()
    assert result["ok"] is True
    assert public["available"] is True
    assert public["metrics"]["profit_factor"] == 1.5
    assert "equity_points" not in public
    assert broadcasts[0]["type"] == "master_analytics"


def test_master_live_session_snapshot_is_persisted_for_authenticated_analytics(
    monkeypatch, tmp_path
):
    _use_temp_master_store(monkeypatch, tmp_path)
    body = master_router.MasterLiveSessionIn(
        session_id="session_20261121_120000",
        trades=[
            {
                "ticket": 901,
                "status": "closed",
                "strategy": "alpha",
                "symbol": "EURUSD",
                "regime": "RANGING",
                "entry_time": "2026-11-21T08:30:00+00:00",
                "exit_time": "2026-11-21T09:00:00+00:00",
                "pnl": 12,
            }
        ],
        equity=[
            {
                "timestamp": "2026-11-21T09:00:00+00:00",
                "equity": 1012,
                "balance": 1012,
            }
        ],
    )

    result = master_router.receive_master_live_session(body, "test-master-token")

    assert result == {
        "ok": True,
        "session_id": "session_20261121_120000",
        "trades": 1,
        "equity_points": 1,
    }
    session = GenXDataLoader(str(tmp_path)).get_live_session(
        "session_20261121_120000"
    )
    assert session["trades"][0]["pnl"] == 12
    assert session["equity"][0]["equity"] == 1012
    analytics = GenXDataLoader(str(tmp_path)).get_live_analytics()
    assert analytics["summary"]["sessions"] == 1
    assert analytics["summary"]["closed"] == 1


def test_master_live_session_ingestion_rejects_bad_tokens_and_unsafe_ids(
    monkeypatch, tmp_path
):
    _use_temp_master_store(monkeypatch, tmp_path)
    body = master_router.MasterLiveSessionIn(
        session_id="session_20261121_120000",
        trades=[],
        equity=[],
    )
    try:
        master_router.receive_master_live_session(body, "wrong-token")
    except HTTPException as error:
        assert error.status_code == 401
    else:
        raise AssertionError("invalid master token must reject session ingestion")

    try:
        master_router.MasterLiveSessionIn(
            session_id="../private",
            trades=[],
            equity=[],
        )
    except ValueError:
        pass
    else:
        raise AssertionError("session IDs must not allow path traversal")


def test_compressed_master_live_session_ingestion_accepts_gzip_body(
    monkeypatch, tmp_path
):
    _use_temp_master_store(monkeypatch, tmp_path)
    body = master_router.MasterLiveSessionIn(
        session_id="session_20261121_120001",
        trades=[{"ticket": 902, "status": "closed", "pnl": 5}],
        equity=[],
    )
    compressed = gzip.compress(body.model_dump_json().encode("utf-8"))

    async def receive():
        return {"type": "http.request", "body": compressed, "more_body": False}

    request = Request({
        "type": "http",
        "headers": [(b"content-encoding", b"gzip")],
    }, receive)
    result = asyncio.run(
        master_router.receive_compressed_master_live_session(
            request, "test-master-token"
        )
    )

    assert result["ok"] is True
    assert result["trades"] == 1
    assert GenXDataLoader(str(tmp_path)).get_live_analytics()["summary"]["closed"] == 1


def test_compressed_master_live_session_rejects_oversized_expanded_body(
    monkeypatch, tmp_path
):
    _use_temp_master_store(monkeypatch, tmp_path)
    compressed = gzip.compress(b" " * (master_router.MAX_LIVE_SESSION_BODY_BYTES + 1))

    async def receive():
        return {"type": "http.request", "body": compressed, "more_body": False}

    request = Request({
        "type": "http",
        "headers": [(b"content-encoding", b"gzip")],
    }, receive)
    try:
        asyncio.run(
            master_router.receive_compressed_master_live_session(
                request, "test-master-token"
            )
        )
    except HTTPException as error:
        assert error.status_code == 413
    else:
        raise AssertionError("expanded session payloads must be size limited")

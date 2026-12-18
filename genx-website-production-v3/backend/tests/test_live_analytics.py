import json

from app.data_loader import GenXDataLoader


def _write_session(root, session_id, trades):
    session_dir = root / "live_results" / session_id
    session_dir.mkdir(parents=True)
    (session_dir / "trades.json").write_text(json.dumps(trades), encoding="utf-8")
    (session_dir / "events.jsonl").write_text("", encoding="utf-8")


def test_live_analytics_groups_trades_and_ranks_sessions(tmp_path):
    root = tmp_path / "engine"
    _write_session(root, "session_a", [
        {
            "status": "closed",
            "pnl": 12,
            "strategy": "alpha",
            "symbol": "EURUSD",
            "regime": "RANGING",
            "entry_time": "2026-11-20T08:30:00+00:00",
            "exit_time": "2026-11-20T09:00:00+00:00",
        },
        {
            "status": "closed",
            "pnl": -4,
            "strategy": "beta",
            "symbol": "GBPUSD",
            "regime": "WEAK_TREND",
            "entry_time": "2026-11-20T14:30:00+00:00",
            "exit_time": "2026-11-20T15:00:00+00:00",
        },
        {"status": "open", "pnl": 1, "strategy": "alpha"},
    ])
    _write_session(root, "session_b", [
        {
            "status": "closed",
            "pnl": 10,
            "strategy": "alpha",
            "symbol": "EURUSD",
            "regime": "RANGING",
            "entry_time": "2026-11-21T08:30:00+00:00",
            "exit_time": "2026-11-21T09:00:00+00:00",
        }
    ])

    analytics = GenXDataLoader(str(root)).get_live_analytics()

    assert analytics["summary"]["closed"] == 3
    assert analytics["summary"]["open"] == 1
    assert analytics["summary"]["pnl"] == 18
    assert analytics["best_sessions"][0]["name"] == "session_b"
    assert analytics["worst_sessions"][0]["name"] == "session_a"
    assert analytics["best_strategies"][0]["name"] == "alpha"
    assert analytics["by_regime"][0]["name"] == "RANGING"
    assert analytics["by_hour"][0]["name"] == "08:00 UTC"
    assert analytics["realized_pnl_curve"][-1]["pnl"] == 18


def test_live_session_loader_rejects_path_traversal(tmp_path):
    assert GenXDataLoader(str(tmp_path)).get_live_session("../secret") is None

from types import SimpleNamespace

from app.routers import bridge_router


def _analytics_payload():
    return bridge_router.ClientAnalyticsIn(
        source="mt5_history_deals",
        currency="USD",
        history_start="2025-01-01T00:00:00+00:00",
        updated_at="2026-11-21T16:00:00+00:00",
        initial_capital=1000,
        equity_points=[
            {
                "timestamp": "2026-11-20T23:59:59+00:00",
                "equity": 1050,
                "balance": 1050,
            }
        ],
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


def test_client_analytics_are_persisted_and_scoped_to_the_owner(monkeypatch, tmp_path):
    monkeypatch.setattr(bridge_router, "CLIENT_RESULTS_ROOT", tmp_path / "clients")
    owner = SimpleNamespace(id=12)
    other_user = SimpleNamespace(id=13)

    result = bridge_router.store_client_analytics(_analytics_payload(), owner)

    assert result["ok"] is True
    stored = bridge_router.get_client_analytics(owner)
    assert stored["available"] is True
    assert stored["user_id"] == owner.id
    assert stored["metrics"]["profit_factor"] == 1.5
    assert bridge_router.get_client_analytics(other_user) == {"available": False}


def test_client_analytics_reject_non_finite_metric():
    payload = _analytics_payload().model_dump()
    payload["metrics"]["expectancy"] = float("nan")

    try:
        bridge_router.ClientAnalyticsIn.model_validate(payload)
    except ValueError:
        return
    raise AssertionError("non-finite client analytics must be rejected")

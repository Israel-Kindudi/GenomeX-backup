import sys
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.modules.setdefault("MetaTrader5", ModuleType("MetaTrader5"))

from live_trading import publisher


class FakeMT5:
    DEAL_TYPE_BUY = 0
    DEAL_TYPE_SELL = 1
    DEAL_TYPE_BALANCE = 2
    DEAL_ENTRY_IN = 0
    DEAL_ENTRY_OUT = 1
    DEAL_ENTRY_INOUT = 2
    DEAL_ENTRY_OUT_BY = 3
    POSITION_TYPE_BUY = 0

    def __init__(self, deals=(), positions=()):
        self.deals = list(deals)
        self.positions = list(positions)

    def history_deals_get(self, *args, **kwargs):
        return self.deals

    def positions_get(self):
        return self.positions

    @staticmethod
    def last_error():
        return "fake MT5 error"


def _deal(ticket, entry, kind, timestamp, price, volume, **extra):
    fields = {
        "ticket": ticket,
        "position_id": 42,
        "entry": entry,
        "type": kind,
        "time": timestamp,
        "time_msc": timestamp * 1000,
        "price": price,
        "volume": volume,
        "profit": 0.0,
        "commission": 0.0,
        "swap": 0.0,
        "fee": 0.0,
        "symbol": "EURUSD",
        "comment": "GenX",
    }
    fields.update(extra)
    return SimpleNamespace(**fields)


def test_build_recent_history_includes_closed_trade_and_net_costs():
    mt5 = FakeMT5([
        _deal(1, FakeMT5.DEAL_ENTRY_IN, FakeMT5.DEAL_TYPE_BUY, 100, 1.1, 0.2),
        _deal(
            2,
            FakeMT5.DEAL_ENTRY_OUT,
            FakeMT5.DEAL_TYPE_SELL,
            200,
            1.2,
            0.2,
            profit=10.0,
            commission=-1.0,
            swap=-0.5,
            fee=0.1,
        ),
    ])

    events = publisher.build_recent_trade_events(
        mt5, now=datetime.fromtimestamp(300, timezone.utc)
    )

    assert [event["event"] for event in events] == ["open", "close"]
    assert events[0]["ticket"] == 42
    assert events[0]["action"] == "BUY"
    assert events[1]["pnl"] == pytest.approx(8.6)
    assert events[1]["exit_price"] == 1.2


def test_missing_trade_events_only_sends_server_gaps():
    opening = {
        "event": "open",
        "ticket": 42,
        "symbol": "EURUSD",
        "action": "BUY",
        "entry_price": 1.1,
        "lot": 0.2,
        "entry_time": "1970-01-01T00:01:40+00:00",
    }
    closing = {
        "event": "close",
        "ticket": 42,
        "exit_price": 1.2,
        "pnl": 8.6,
        "exit_time": "1970-01-01T00:03:20+00:00",
    }

    missing = publisher.missing_trade_events(
        [opening, closing],
        [{
            "ticket": 42,
            "status": "open",
            "symbol": "EURUSD",
            "action": "BUY",
            "entry_price": 1.1,
            "lot": 0.2,
            "entry_time": opening["entry_time"],
        }],
    )

    assert missing == [closing]


def test_sync_queries_server_and_posts_only_missing_events(monkeypatch):
    deal = _deal(1, FakeMT5.DEAL_ENTRY_IN, FakeMT5.DEAL_TYPE_BUY, 100, 1.1, 0.2)
    mt5 = FakeMT5([deal], [
        SimpleNamespace(
            ticket=42,
            identifier=42,
            symbol="EURUSD",
            type=FakeMT5.POSITION_TYPE_BUY,
            price_open=1.1,
            volume=0.2,
            sl=1.0,
            tp=1.3,
        )
    ])
    calls = []

    def fake_request(method, path, payload=None):
        calls.append((method, path, payload))
        if method == "GET":
            return {"trades": []}
        return {"ok": True}

    monkeypatch.setattr(publisher, "request_json", fake_request)
    total, sent = publisher.sync_recent_trades(
        mt5, now=datetime.fromtimestamp(300, timezone.utc)
    )

    assert total == 1
    assert sent == 1
    assert calls[0][:2] == ("GET", "/api/master/trades?limit=10000")
    assert calls[1][0:2] == ("POST", "/api/master/trades/sync")
    assert calls[1][2]["trades"][0]["ticket"] == 42


def test_master_analytics_uses_mt5_history_and_publishes_json(monkeypatch):
    history = [
        _deal(
            1, -1, FakeMT5.DEAL_TYPE_BALANCE,
            int(datetime(2026, 11, 1, 12, tzinfo=timezone.utc).timestamp()),
            0, 0, profit=1000, position_id=0,
        ),
        _deal(
            2, FakeMT5.DEAL_ENTRY_IN, FakeMT5.DEAL_TYPE_BUY,
            int(datetime(2026, 11, 2, 12, tzinfo=timezone.utc).timestamp()),
            1.1, 0.1, commission=-1,
        ),
        _deal(
            3, FakeMT5.DEAL_ENTRY_OUT, FakeMT5.DEAL_TYPE_SELL,
            int(datetime(2026, 11, 2, 13, tzinfo=timezone.utc).timestamp()),
            1.2, 0.1, profit=101, commission=-1,
        ),
        _deal(
            4, FakeMT5.DEAL_ENTRY_IN, FakeMT5.DEAL_TYPE_BUY,
            int(datetime(2026, 11, 3, 12, tzinfo=timezone.utc).timestamp()),
            1.1, 0.1, commission=-1, position_id=43,
        ),
        _deal(
            5, FakeMT5.DEAL_ENTRY_OUT, FakeMT5.DEAL_TYPE_SELL,
            int(datetime(2026, 11, 3, 13, tzinfo=timezone.utc).timestamp()),
            1.0, 0.1, profit=-51, commission=-1, position_id=43,
        ),
    ]
    mt5 = FakeMT5(history)
    account = SimpleNamespace(balance=1046, equity=1046, currency="USD")
    now = datetime(2026, 11, 21, 12, tzinfo=timezone.utc)

    analytics = publisher.build_master_analytics(mt5, account, now=now)

    assert analytics["metrics"]["closed_trades"] == 2
    assert analytics["metrics"]["realized_pnl"] == pytest.approx(46)
    assert analytics["metrics"]["profit_factor"] == pytest.approx(99 / 53)
    assert analytics["metrics"]["expectancy"] == pytest.approx(23)
    assert analytics["equity_points"][-1]["equity"] == pytest.approx(1046)

    calls = []

    def fake_request_json(method, path, payload=None):
        calls.append((method, path, payload))
        return {"ok": True}

    monkeypatch.setattr(publisher, "request_json", fake_request_json)
    response, published = publisher.sync_master_analytics(mt5, account, now=now)
    assert response == {"ok": True}
    assert calls[0][:2] == ("POST", "/api/master/analytics")
    assert calls[0][2]["metrics"] == published["metrics"]

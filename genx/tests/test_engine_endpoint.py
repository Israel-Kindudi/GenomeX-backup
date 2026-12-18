# FILE: C:\Users\PC\GenomeX\genx\tests\test_engine_endpoint.py
# --- BEGIN FILE ---
"""
test_engine_endpoint.py — step-10 probe.

Asserts:
  - token_from_headers handles dict, Starlette-like, missing, malformed.
  - authorize() is constant-time (via hmac) and rejects wrong token.
  - A valid EngineHelloMsg populates hello_sink.
  - A valid EngineOrderMsg pushes the decoded Order onto BUS.
  - Order.id dedup: second occurrence is dropped (no second BUS push).
  - EngineAccountMsg and EnginePositionsMsg populate their sinks.
  - EngineShutdownMsg raises EngineShutdownSignal.
  - Malformed frame raises ValueError (caller closes with CLOSE_PROTOCOL).
  - engine_endpoint.py passes the vps_guard (§7.1).
  - When GENX_ROLE=vps, importing engine_endpoint installs the MT5 blocker.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from genx.bridge import engine_endpoint
from genx.bridge.engine_endpoint import (
    EngineEndpoint, EngineShutdownSignal,
    CLOSE_PROTOCOL, CLOSE_UNAUTHORIZED, CLOSE_SHUTDOWN,
)
from genx.signal_bus import SignalBus, open_order
from genx.protocol_engine import (
    EngineHelloMsg, EngineOrderMsg, EngineAccountMsg, EnginePositionsMsg,
    EnginePosition, EngineShutdownMsg, dumps as engine_dumps,
)
from genx import vps_guard


def _run(coro):
    import asyncio
    return asyncio.new_event_loop().run_until_complete(coro)


def _drain(bus):
    out = []
    while not bus._queue.empty():
        out.append(bus._queue.get_nowait())
    return out


@pytest.fixture(autouse=True)
def _reset_guard():
    vps_guard._reset_for_tests()
    yield
    vps_guard._reset_for_tests()


@pytest.fixture
def bus():
    return SignalBus()


@pytest.fixture
def endpoint(bus):
    return EngineEndpoint(bus=bus, auth_token="secret-token")


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

def test_token_from_dict_headers():
    h = {"Authorization": "Bearer abc123"}
    assert EngineEndpoint.token_from_headers(h) == "abc123"


def test_token_from_dict_lowercase():
    h = {"authorization": "bearer abc123"}
    assert EngineEndpoint.token_from_headers(h) == "abc123"


def test_token_from_starlette_like():
    class Headers:
        def __init__(self, d):
            self._d = {k.lower(): v for k, v in d.items()}
        def get(self, k):
            return self._d.get(k.lower())
    assert EngineEndpoint.token_from_headers(
        Headers({"Authorization": "Bearer xyz"})
    ) == "xyz"


def test_token_missing_returns_none():
    assert EngineEndpoint.token_from_headers({}) is None
    assert EngineEndpoint.token_from_headers(None) is None


def test_token_malformed_returns_none():
    assert EngineEndpoint.token_from_headers(
        {"Authorization": "NotBearer xyz"}
    ) is None
    assert EngineEndpoint.token_from_headers(
        {"Authorization": "Bearer"}
    ) is None


def test_authorize_accepts_correct_token(endpoint):
    assert endpoint.authorize("secret-token") is True


def test_authorize_rejects_wrong_token(endpoint):
    assert endpoint.authorize("nope") is False
    assert endpoint.authorize("") is False
    assert endpoint.authorize(None) is False


# ---------------------------------------------------------------------------
# Hello
# ---------------------------------------------------------------------------

def test_hello_populates_sink(endpoint):
    msg = EngineHelloMsg(
        operator_id="op1", engine_version="1.2.3",
        mt5_login=12345678, mt5_server="GainX",
        started_at=datetime.now(timezone.utc),
    )
    _run(endpoint.handle_frame(engine_dumps(msg)))
    assert endpoint.hello_sink["operator_id"] == "op1"
    assert endpoint.hello_sink["mt5_login"] == 12345678


# ---------------------------------------------------------------------------
# Order
# ---------------------------------------------------------------------------

def test_order_pushed_to_bus(endpoint, bus):
    o = open_order(
        symbol="EURUSD", tier="default", action="BUY",
        risk_pct=1.0, sl_points=20.0, tp_points=40.0, entry_price=1.1,
    )
    msg = EngineOrderMsg(order=o)
    _run(endpoint.handle_frame(engine_dumps(msg)))
    orders = _drain(bus)
    assert len(orders) == 1
    assert orders[0].id == o.id


def test_order_dedup_by_id(endpoint, bus):
    o = open_order(
        symbol="EURUSD", tier="default", action="BUY",
        risk_pct=1.0, sl_points=20.0, tp_points=40.0, entry_price=1.1,
    )
    frame = engine_dumps(EngineOrderMsg(order=o))

    async def go():
        await endpoint.handle_frame(frame)
        await endpoint.handle_frame(frame)  # duplicate

    _run(go())
    orders = _drain(bus)
    assert len(orders) == 1  # second was dropped


# ---------------------------------------------------------------------------
# Account, positions
# ---------------------------------------------------------------------------

def test_account_populates_sink(endpoint):
    msg = EngineAccountMsg(
        balance=10000.0, equity=10050.0, margin=500.0, free_margin=9550.0,
        daily_pnl=50.0, drawdown_pct=0.5, currency="USD",
        captured_at=datetime.now(timezone.utc),
    )
    _run(endpoint.handle_frame(engine_dumps(msg)))
    assert endpoint.account_sink["equity"] == 10050.0


def test_positions_populate_sink(endpoint):
    p = EnginePosition(
        ticket=1, symbol="EURUSD", side="BUY", volume=0.1,
        open_price=1.1, current_price=1.105, sl=1.098, tp=1.11,
        profit=5.0, swap=0.0, commission=-0.7, magic=999999,
        opened_at=datetime.now(timezone.utc),
    )
    msg = EnginePositionsMsg(positions=[p], captured_at=datetime.now(timezone.utc))
    _run(endpoint.handle_frame(engine_dumps(msg)))
    positions = endpoint.positions_sink["positions"]
    assert len(positions) == 1
    assert positions[0].ticket == 1


# ---------------------------------------------------------------------------
# Shutdown
# ---------------------------------------------------------------------------

def test_shutdown_raises_signal(endpoint):
    msg = EngineShutdownMsg(reason="operator stop", at=datetime.now(timezone.utc))
    with pytest.raises(EngineShutdownSignal, match="operator stop"):
        _run(endpoint.handle_frame(engine_dumps(msg)))


# ---------------------------------------------------------------------------
# Malformed frames
# ---------------------------------------------------------------------------

def test_malformed_frame_raises(endpoint):
    with pytest.raises(ValueError):
        _run(endpoint.handle_frame("not json"))


def test_unknown_message_type_raises(endpoint):
    with pytest.raises(ValueError, match="unknown engine message type"):
        _run(endpoint.handle_frame(json.dumps({"type": "nope"})))


# ---------------------------------------------------------------------------
# §7.1 checks
# ---------------------------------------------------------------------------

def test_engine_endpoint_passes_vps_guard():
    """The endpoint module itself must be clean."""
    path = Path(engine_endpoint.__file__)
    vps_guard.assert_no_mt5_imports([path])


def test_bridge_dir_passes_vps_guard():
    """Every module in genx/bridge must be clean."""
    path = Path(engine_endpoint.__file__).parent
    vps_guard.assert_no_mt5_imports([path])


def test_importing_endpoint_with_vps_role_installs_blocker(monkeypatch):
    """If GENX_ROLE=vps, importing engine_endpoint installs the MT5 blocker.

    Because the module was already imported in this process, we simulate by
    reloading it under the vps role. The guard installs at module-load time,
    so the reload will re-run that.
    """
    monkeypatch.setenv("GENX_ROLE", "vps")
    import importlib
    sys.modules.pop("genx.bridge.engine_endpoint", None)
    importlib.import_module("genx.bridge.engine_endpoint")
    # Blocker present in sys.meta_path.
    assert any(isinstance(f, vps_guard._MT5Blocker) for f in sys.meta_path)
    sys.modules.pop("MetaTrader5", None)
    with pytest.raises(ImportError, match="§7.1"):
        import MetaTrader5  # noqa: F401
# --- END FILE ---
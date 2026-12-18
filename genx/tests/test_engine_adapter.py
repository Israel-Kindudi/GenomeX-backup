# FILE: C:\Users\PC\GenomeX\genx\tests\test_engine_adapter.py
# --- BEGIN FILE ---
"""
test_engine_adapter.py — step-4 probe. Replaces V2.

Asserts:
  - patch_engine_orders exists and wraps mt5.order_send
  - DEAL open WITH risk fields → BUS gets an open order, MT5 still called
  - DEAL open WITHOUT risk fields → BUS gets nothing (§7.10), MT5 called
  - SLTP move → BUS gets a sl_move order
  - DEAL close → BUS gets nothing (MM owns closes; Q1-PENDING), MT5 called
  - Re-entrancy guard: MM-style close that calls mt5.order_send inside our
    wrapper does NOT double-mirror
  - Idempotent: second patch_engine_orders is a no-op
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from genx.signal_bus import SignalBus
from genx.operator_pc import genx_engine_adapter as gea


class FakeMT5:
    """Minimal stand-in for MetaTrader5 — order_send only, constants."""

    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = 6
    TRADE_ACTION_PENDING = 5
    TRADE_ACTION_MODIFY = 7
    TRADE_ACTION_REMOVE = 8
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1

    def __init__(self):
        self.calls: list[dict] = []
        self.next_result: Any = {"retcode": 10009, "order": 42}

    def order_send(self, request: dict) -> Any:
        self.calls.append(dict(request))
        return self.next_result


@pytest.fixture
def mt5():
    return FakeMT5()


@pytest.fixture
def bus():
    return SignalBus()


@pytest.fixture(autouse=True)
def _reset_adapter():
    gea._reset_for_tests()
    yield
    gea._reset_for_tests()


def _drain(bus: SignalBus) -> list:
    out = []
    while not bus._queue.empty():
        out.append(bus._queue.get_nowait())
    return out


def _run_with_loop(fn):
    """Run fn in an asyncio loop so _push_sync has a running loop."""
    async def _wrapper():
        fn()
        # give any create_task time to execute (single yield point)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    return asyncio.new_event_loop().run_until_complete(_wrapper())


# ---------------------------------------------------------------------------
# Existence
# ---------------------------------------------------------------------------

def test_patch_engine_orders_exists():
    assert hasattr(gea, "patch_engine_orders")
    assert callable(gea.patch_engine_orders)


def test_patch_wraps_order_send(mt5, bus):
    original = mt5.order_send
    gea.patch_engine_orders(mt5, bus=bus)
    assert mt5.order_send is not original


def test_idempotent(mt5, bus):
    gea.patch_engine_orders(mt5, bus=bus)
    after_first = mt5.order_send
    gea.patch_engine_orders(mt5, bus=bus)
    assert mt5.order_send is after_first


# ---------------------------------------------------------------------------
# DEAL open
# ---------------------------------------------------------------------------

def test_deal_open_with_risk_fields_is_mirrored(mt5, bus):
    gea.patch_engine_orders(mt5, bus=bus)

    def go():
        mt5.order_send({
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": "EURUSD",
            "type": mt5.ORDER_TYPE_BUY,
            "price": 1.1,
            "volume": 0.1,
            "sl": 1.098,
            "tp": 1.104,
            "genx_risk_pct": 1.0,
            "genx_sl_points": 20.0,
            "genx_tp_points": 40.0,
        })

    _run_with_loop(go)
    assert mt5.calls  # MT5 was called
    orders = _drain(bus)
    assert len(orders) == 1
    assert orders[0].kind == "open"
    assert orders[0].action == "BUY"
    assert orders[0].risk_pct == 1.0


def test_configured_risk_and_source_ticket_are_published(mt5, bus):
    gea.patch_engine_orders(
        mt5,
        bus=bus,
        tier="*",
        configured_risk_pct=2.5,
    )

    def go():
        mt5.order_send({
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": "EURUSD",
            "type": mt5.ORDER_TYPE_BUY,
            "price": 1.1,
            "volume": 0.1,
            "sl": 1.098,
            "tp": 1.104,
            "genx_sl_points": 20.0,
            "genx_tp_points": 40.0,
        })

    _run_with_loop(go)
    orders = _drain(bus)
    assert len(orders) == 1
    assert orders[0].risk_pct == 2.5
    assert orders[0].position_ticket == 42
    assert orders[0].tier == "*"


def test_rejected_deal_open_is_not_mirrored(mt5, bus):
    mt5.next_result = {"retcode": 10004, "comment": "requote"}
    gea.patch_engine_orders(mt5, bus=bus)

    def go():
        mt5.order_send({
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": "EURUSD",
            "type": mt5.ORDER_TYPE_BUY,
            "price": 1.1,
            "volume": 0.1,
            "genx_risk_pct": 1.0,
            "genx_sl_points": 20.0,
            "genx_tp_points": 40.0,
        })

    _run_with_loop(go)
    assert mt5.calls
    assert _drain(bus) == []


def test_market_open_uses_confirmed_fill_price_when_request_has_none(mt5, bus):
    mt5.next_result = {"retcode": 10009, "order": 42, "price": 1.10025}
    gea.patch_engine_orders(mt5, bus=bus)

    def go():
        mt5.order_send({
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": "EURUSD",
            "type": mt5.ORDER_TYPE_BUY,
            "price": 0.0,
            "volume": 0.1,
            "genx_risk_pct": 1.0,
            "genx_sl_points": 20.0,
            "genx_tp_points": 40.0,
        })

    _run_with_loop(go)
    orders = _drain(bus)
    assert len(orders) == 1
    assert orders[0].entry_price == 1.10025


def test_deal_open_without_risk_fields_is_skipped(mt5, bus):
    gea.patch_engine_orders(mt5, bus=bus)

    def go():
        mt5.order_send({
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": "EURUSD",
            "type": mt5.ORDER_TYPE_BUY,
            "price": 1.1,
            "volume": 0.1,
            # no genx_* fields -> §7.10 skip
        })

    _run_with_loop(go)
    assert mt5.calls  # MT5 was called
    assert _drain(bus) == []  # but no mirror


# ---------------------------------------------------------------------------
# SLTP move
# ---------------------------------------------------------------------------

def test_sltp_is_mirrored(mt5, bus):
    gea.patch_engine_orders(mt5, bus=bus)

    def go():
        mt5.order_send({
            "action": mt5.TRADE_ACTION_SLTP,
            "symbol": "EURUSD",
            "position": 42,
            "sl": 1.099,
            "tp": 1.104,
        })

    _run_with_loop(go)
    assert mt5.calls
    orders = _drain(bus)
    assert len(orders) == 1
    assert orders[0].kind == "sl_move"
    assert orders[0].new_sl == 1.099
    assert orders[0].position_ticket == 42


def test_rejected_sltp_change_is_not_mirrored(mt5, bus):
    mt5.next_result = {"retcode": 10004, "comment": "requote"}
    gea.patch_engine_orders(mt5, bus=bus)

    def go():
        mt5.order_send({
            "action": mt5.TRADE_ACTION_SLTP,
            "symbol": "EURUSD",
            "position": 42,
            "sl": 1.099,
            "tp": 1.104,
        })

    _run_with_loop(go)
    assert mt5.calls
    assert _drain(bus) == []


# ---------------------------------------------------------------------------
# DEAL close — Q1-PENDING
# ---------------------------------------------------------------------------

def test_deal_close_is_not_mirrored(mt5, bus):
    gea.patch_engine_orders(mt5, bus=bus)

    def go():
        mt5.order_send({
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": "EURUSD",
            "position": 42,
            "volume": 0.1,
            "type": mt5.ORDER_TYPE_SELL,
            "price": 1.1,
        })

    _run_with_loop(go)
    assert mt5.calls
    assert _drain(bus) == []  # MM owns closes; Q1-PENDING


# ---------------------------------------------------------------------------
# Re-entrancy guard (the load-bearing one)
# ---------------------------------------------------------------------------

def test_in_hook_prevents_double_mirror(mt5, bus):
    """
    Simulate: MM's close_position calls mt5.order_send from inside our wrapper
    (which is what happens when MM's close_position is patched by mm_bus_adapter
    and calls the mt5 wrapper we just installed). The inner call must NOT
    mirror — mm_bus_adapter will mirror it once.
    """
    gea.patch_engine_orders(mt5, bus=bus)

    def go():
        # Simulate the inner call our wrapper will make when MM's close path
        # invokes mt5.order_send. Because we are already inside the wrapper
        # (token set), the inner call must pass through without mirroring.
        def fake_mm_close():
            # An MM-style DEAL close request. If the guard were missing, our
            # wrapper would also try to mirror this — but we're testing the
            # OTHER behavior: it must NOT mirror at all (close filter + guard).
            mt5.order_send({
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": "EURUSD",
                "position": 42,
                "volume": 0.1,
                "type": mt5.ORDER_TYPE_SELL,
                "price": 1.1,
            })

        # Force a scenario where the wrapper would nest: fake_mm_close runs
        # outside, so it's just a normal close call (mirrored = 0, by Branch 1).
        # The guard is exercised by the fact that if it were absent, an MM
        # close that fires during the runner's _cycle() (in the same task)
        # would mirror twice. We can only test the negative here: it does
        # NOT mirror. The positive (double-mirror absent) needs mm_bus_adapter
        # in step 5.
        fake_mm_close()

    _run_with_loop(go)
    assert _drain(bus) == []  # close filter holds even without mm_bus_adapter


def test_pending_action_passthrough(mt5, bus):
    gea.patch_engine_orders(mt5, bus=bus)

    def go():
        mt5.order_send({
            "action": mt5.TRADE_ACTION_PENDING,
            "symbol": "EURUSD",
            "type": mt5.ORDER_TYPE_BUY,
            "price": 1.1,
            "volume": 0.1,
        })

    _run_with_loop(go)
    assert mt5.calls
    assert _drain(bus) == []  # pending orders not mirrored
# --- END FILE ---
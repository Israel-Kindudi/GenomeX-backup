# FILE: C:\Users\PC\GenomeX\genx\tests\test_mm_bus_adapter.py
# --- BEGIN FILE ---
"""
test_mm_bus_adapter.py — step-5 probe.

Asserts:
  - patch_mm_module wraps close_position / open_reversed_position /
    modify_position_sl; does NOT patch close_symbol_positions.
  - MM close with SL metadata -> BUS gets one close order.
  - MM close without SL metadata -> BUS gets nothing (§7.10), but the
    underlying function is still called.
  - MM close returns falsy (MT5 rejected) -> BUS gets nothing.
  - MM reverse alone does not mirror; the engine adapter publishes the
    confirmed reverse DEAL exactly once.
  - MM sl_move -> BUS gets one sl_move order; invalid new_sl -> skip.
  - Idempotent: second patch_mm_module is a no-op except tier change.
  - THE KEY TEST: MM close + engine wrapper installed together produces
    exactly ONE mirror. This is the positive case step 4 could only assert
    the negative of.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from genx.signal_bus import SignalBus
from genx.operator_pc import mm_bus_adapter, genx_engine_adapter as gea


# ---------------------------------------------------------------------------
# Fake MM
# ---------------------------------------------------------------------------

class FakeSymbolInfo:
    def __init__(self, point=0.00001):
        self.point = point


class FakeMT5ForMM:
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = 6
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1

    def __init__(self):
            self.calls = []

    def order_send(self, req):
            self.calls.append(dict(req))
            return {
                "retcode": 10009,
                "order": 9001,
                "price": req.get("price", 1.1),
            }

    def symbol_info(self, symbol):
            return SimpleNamespace(point=0.00001)

def _mkpos(*, ticket=42, symbol="EURUSD", type_=0, entry=1.1,
          sl=1.098, tp=1.104, volume=0.1, has_sl=True, risk_pct=1.0):
    sl_val = sl if has_sl else 0.0
    return SimpleNamespace(
        ticket=ticket, symbol=symbol, type=type_,
        price_open=entry, sl=sl_val, tp=tp, volume=volume,
        risk_pct=risk_pct,
    )


class FakeMM:
    """Stand-in for money_management_alpha. Functions return configurable."""

    def __init__(self):
        self.mt5 = FakeMT5ForMM()
        self.calls = []
        self.next_result = True  # close_position etc. return truthy
        self.raise_on = None     # name of function to raise from

    def close_position(self, pos, *args, **kwargs):
        self.calls.append(("close_position", pos.ticket, args, kwargs))
        if self.raise_on == "close_position":
            raise RuntimeError("boom")
        return self.next_result

    def open_reversed_position(self, pos, *args, **kwargs):
        self.calls.append(("open_reversed_position", pos.ticket, args, kwargs))
        if self.raise_on == "open_reversed_position":
            raise RuntimeError("boom")
        return self.next_result

    def modify_position_sl(self, pos, new_sl, *args, **kwargs):
        self.calls.append(("modify_position_sl", pos.ticket, (new_sl,), kwargs))
        if self.raise_on == "modify_position_sl":
            raise RuntimeError("boom")
        return self.next_result

    def close_symbol_positions(self, symbol):
        self.calls.append(("close_symbol_positions", symbol, (), {}))
        # Simulates MM's real behavior: loops and calls close_position.
        # But close_position here is the *unpatched* one on the instance —
        # however, the patch replaces the attribute on the instance, so this
        # would call the patched one. That's why we don't patch
        # close_symbol_positions itself.
        return True


@pytest.fixture
def mm():
    return FakeMM()


@pytest.fixture
def bus():
    return SignalBus()


@pytest.fixture(autouse=True)
def _reset(mm):
    mm_bus_adapter._reset_for_tests(mm)
    gea._reset_for_tests()
    yield
    mm_bus_adapter._reset_for_tests(mm)
    gea._reset_for_tests()


def _run(fn):
    async def wrapper():
        fn()
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    return asyncio.new_event_loop().run_until_complete(wrapper())


def _drain(bus):
    out = []
    while not bus._queue.empty():
        out.append(bus._queue.get_nowait())
    return out


# ---------------------------------------------------------------------------
# Installation
# ---------------------------------------------------------------------------

def _underlying(fn):
    """Return the underlying function of a method, or fn itself if it's plain."""
    return getattr(fn, "__func__", fn)


def test_patches_three_functions(mm):
    orig_close = _underlying(mm.close_position)
    orig_rev = _underlying(mm.open_reversed_position)
    orig_mod = _underlying(mm.modify_position_sl)
    orig_sym = _underlying(mm.close_symbol_positions)

    mm_bus_adapter.patch_mm_module(mm)

    assert _underlying(mm.close_position) is not orig_close
    assert _underlying(mm.open_reversed_position) is not orig_rev
    assert _underlying(mm.modify_position_sl) is not orig_mod
    # close_symbol_positions is NOT patched (same underlying function).
    assert _underlying(mm.close_symbol_positions) is orig_sym
def test_idempotent(mm):
    mm_bus_adapter.patch_mm_module(mm)
    after_first = mm.close_position
    mm_bus_adapter.patch_mm_module(mm)
    assert mm.close_position is after_first


# ---------------------------------------------------------------------------
# close_position
# ---------------------------------------------------------------------------

def test_close_with_sl_metadata_mirrors(mm, bus):
    mm_bus_adapter.patch_mm_module(mm, bus=bus)
    pos = _mkpos()

    def go():
        mm.close_position(pos, reason="target_hit")

    _run(go)
    assert ("close_position", 42, (), {"reason": "target_hit"}) in mm.calls
    orders = _drain(bus)
    assert len(orders) == 1
    assert orders[0].kind == "close"
    assert orders[0].close_reason == "target_hit"
    assert orders[0].position_ticket == 42


def test_close_without_sl_metadata_skips_mirror(mm, bus):
    mm_bus_adapter.patch_mm_module(mm, bus=bus)
    pos = _mkpos(has_sl=False)

    def go():
        mm.close_position(pos)

    _run(go)
    # MM function was called (MT5 close still executes)
    assert any(c[0] == "close_position" for c in mm.calls)
    # But no mirror
    assert _drain(bus) == []


def test_close_returns_falsy_skips_mirror(mm, bus):
    mm.next_result = False  # MT5 rejected
    mm_bus_adapter.patch_mm_module(mm, bus=bus)

    def go():
        mm.close_position(_mkpos())

    _run(go)
    assert _drain(bus) == []


# ---------------------------------------------------------------------------
# open_reversed_position
# ---------------------------------------------------------------------------

def test_reverse_without_engine_wrapper_does_not_mirror(mm, bus):
    mm_bus_adapter.patch_mm_module(mm, bus=bus)
    pos = _mkpos(type_=0)  # BUY being reversed -> new action SELL

    def go():
        mm.open_reversed_position(pos)

    _run(go)
    assert ("open_reversed_position", pos.ticket, (), {}) in mm.calls
    assert _drain(bus) == []


def test_reverse_with_engine_wrapper_mirrors_exactly_once(mm, bus):
    gea.patch_engine_orders(
        mm.mt5,
        bus=bus,
        configured_risk_pct=1.0,
    )
    mm_bus_adapter.patch_mm_module(mm, bus=bus)
    pos = _mkpos(type_=0)

    def open_reversed_position_like_real(position, *args, **kwargs):
        mm.calls.append(
            ("open_reversed_position", position.ticket, args, kwargs)
        )
        return mm.mt5.order_send({
            "action": mm.mt5.TRADE_ACTION_DEAL,
            "symbol": position.symbol,
            "type": mm.mt5.ORDER_TYPE_SELL,
            "price": 1.1,
            "sl": position.sl,
            "tp": position.tp,
            "volume": position.volume,
        })

    originals = getattr(mm, mm_bus_adapter._ATTR_ORIG, None)
    assert originals is not None
    originals["open_reversed_position"] = open_reversed_position_like_real

    def go():
        mm.open_reversed_position(pos)

    _run(go)
    orders = _drain(bus)
    assert len(orders) == 1
    assert orders[0].kind == "open"
    assert orders[0].action == "SELL"
    assert orders[0].position_ticket == 9001


# ---------------------------------------------------------------------------
# modify_position_sl
# ---------------------------------------------------------------------------

def test_sl_move_mirrors(mm, bus):
    mm_bus_adapter.patch_mm_module(mm, bus=bus)
    pos = _mkpos()

    def go():
        mm.modify_position_sl(pos, 1.099)

    _run(go)
    orders = _drain(bus)
    assert len(orders) == 1
    assert orders[0].kind == "sl_move"
    assert orders[0].new_sl == 1.099


def test_sl_move_invalid_new_sl_skips(mm, bus):
    mm_bus_adapter.patch_mm_module(mm, bus=bus)
    pos = _mkpos()

    def go():
        mm.modify_position_sl(pos, float("nan"))

    _run(go)
    assert _drain(bus) == []


# ---------------------------------------------------------------------------
# THE KEY TEST: MM close + engine wrapper together -> exactly one mirror
# ---------------------------------------------------------------------------

def test_mm_close_with_engine_wrapper_mirrors_exactly_once(mm, bus):
    """
    With both patches installed, MM's close_position calls mt5.order_send
    (through the engine wrapper) AND fires the mm_bus_adapter's mirror.
    The engine wrapper's DEAL-close branch must not mirror (Q1-PENDING).
    The mm_bus_adapter's mirror must fire exactly once.
    """
    class FakeMT5:
        TRADE_ACTION_DEAL = 1
        TRADE_ACTION_SLTP = 6
        ORDER_TYPE_BUY = 0
        ORDER_TYPE_SELL = 1

        def __init__(self):
            self.calls = []

        def order_send(self, req):
            self.calls.append(dict(req))
            return {"retcode": 10009}

    fake_mt5 = FakeMT5()
    gea.patch_engine_orders(fake_mt5, bus=bus)
    mm_bus_adapter.patch_mm_module(mm, bus=bus)

    # Replace mm.mt5.order_send with the *wrapped* order_send so MM's
    # close_position, which calls self.mt5.order_send, exercises the wrapper.
    mm.mt5.order_send = fake_mt5.order_send

    # Make FakeMM's close_position actually call mt5.order_send before
    # returning True. This is what real money_management_alpha does.
    def close_position_like_real(pos, *args, **kwargs):
        mm.mt5.order_send({
            "action": mm.mt5.TRADE_ACTION_DEAL,
            "symbol": pos.symbol,
            "position": pos.ticket,
            "volume": pos.volume,
            "type": mm.mt5.ORDER_TYPE_SELL,
            "price": pos.price_open,
        })
        mm.calls.append(("close_position", pos.ticket, args, kwargs))
        return True

    # Overwrite the *unpatched* function that the patched wrapper calls.
    # `mm_bus_adapter._ATTR_ORIG["close_position"]` holds the original; set
    # it to our real-like version so the wrapper invokes it.
    originals = getattr(mm, mm_bus_adapter._ATTR_ORIG, None)
    assert originals is not None
    originals["close_position"] = close_position_like_real

    pos = _mkpos()

    def go():
        mm.close_position(pos, reason="target_hit")

    _run(go)

    # The MT5 call went through the wrapper.
    assert fake_mt5.calls, "engine wrapper was not exercised"
    # Exactly one mirror on BUS — not zero (mm adapter mirrors), not two
    # (engine wrapper's DEAL-close branch stays silent).
    orders = _drain(bus)
    assert len(orders) == 1, (
        f"expected exactly 1 mirror, got {len(orders)}: "
        f"{[(o.kind, o.close_reason) for o in orders]}"
    )
    assert orders[0].kind == "close"# ---------------------------------------------------------------------------
# Tier change
# ---------------------------------------------------------------------------

def test_set_tier(mm, bus):
    mm_bus_adapter.patch_mm_module(mm, tier="default", bus=bus)
    mm_bus_adapter.set_tier(mm, "pro")

    def go():
        mm.close_position(_mkpos())

    _run(go)
    orders = _drain(bus)
    assert len(orders) == 1
    assert orders[0].tier == "pro"
# --- END FILE ---
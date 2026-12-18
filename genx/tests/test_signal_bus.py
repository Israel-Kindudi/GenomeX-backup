# FILE: C:\Users\PC\GenomeX\genx\tests\test_signal_bus.py
# --- BEGIN FILE ---
"""
test_signal_bus.py — step-1 probe.

Asserts:
  - BUS.push / pop / qsize round-trip an Order
  - Order is the v2 tier model
  - non-optional risk fields raise on open/reverse when unpopulatable (§7.10)
  - kind-specific required fields raise (sl_move w/o new_sl, close w/o
    close_reason, open w/o action)
  - naive datetimes raise
  - action vocabulary is BUY/SELL, not open/close
  - signal_bus.__file__ is this repo's signal_bus.py

Do NOT put conftest content here. Layout/import checks live in conftest.py.
"""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import datetime, timezone

import pytest

import genx.signal_bus as sb


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_signal_bus_module_is_this_repo_copy():
    import pathlib
    p = pathlib.Path(sb.__file__).resolve()
    # It must live directly under the repo root as genx\signal_bus.py.
    assert p.name == "signal_bus.py"
    assert p.parent.name == "genx", (
        f"signal_bus resolved to {p} — parent should be ...\\genx"
    )


def test_order_kind_enum():
    assert sb.ALL_ORDER_KINDS == frozenset(
        ("open", "open_reverse", "close", "sl_move")
    )
    assert sb.ALL_ACTIONS == frozenset(("BUY", "SELL"))


def test_bus_round_trip():
    bus = sb.SignalBus()

    async def go():
        order = sb.open_order(
            symbol="EURUSD", tier="default", action="BUY",
            risk_pct=1.0, sl_points=20.0, tp_points=40.0, entry_price=1.1000,
            sl=1.0980, tp=1.1040,
        )
        assert bus.qsize() == 0
        await bus.push(order)
        assert bus.qsize() == 1
        got = await bus.pop()
        assert got is order
        assert bus.qsize() == 0

    _run(go())


def test_bus_push_rejects_non_order():
    bus = sb.SignalBus()

    async def go():
        with pytest.raises(TypeError):
            await bus.push({"kind": "open"})

    _run(go())


def test_open_order_requires_positive_risk_and_sl():
    with pytest.raises(ValueError, match="requires positive risk_pct/sl_points"):
        sb.open_order(
            symbol="EURUSD", tier="default", action="BUY",
            risk_pct=0.0, sl_points=0.0, tp_points=40.0, entry_price=1.1000,
        )
    with pytest.raises(ValueError, match="requires positive risk_pct/sl_points"):
        sb.open_order(
            symbol="EURUSD", tier="default", action="BUY",
            risk_pct=1.0, sl_points=0.0, tp_points=40.0, entry_price=1.1000,
        )


def test_open_order_requires_action():
    with pytest.raises(ValueError, match="requires action"):
        sb.open_order(
            symbol="EURUSD", tier="default", action=None,
            risk_pct=1.0, sl_points=20.0, tp_points=40.0, entry_price=1.1000,
        )


def test_open_order_action_vocabulary():
    with pytest.raises(ValueError, match="not in"):
        sb.open_order(
            symbol="EURUSD", tier="default", action="open",
            risk_pct=1.0, sl_points=20.0, tp_points=40.0, entry_price=1.1000,
        )
    with pytest.raises(ValueError, match="not in"):
        sb.open_order(
            symbol="EURUSD", tier="default", action="CLOSE",
            risk_pct=1.0, sl_points=20.0, tp_points=40.0, entry_price=1.1000,
        )
    o = sb.open_order(
        symbol="EURUSD", tier="default", action="SELL",
        risk_pct=1.0, sl_points=20.0, tp_points=40.0, entry_price=1.1000,
    )
    assert o.action == "SELL"
    assert o.kind == "open"


def test_reverse_order_is_kind_open_reverse():
    o = sb.reverse_order(
        symbol="EURUSD", tier="default", action="BUY",
        risk_pct=1.0, sl_points=20.0, tp_points=40.0, entry_price=1.1000,
    )
    assert o.kind == "open_reverse"
    assert o.action == "BUY"


def test_close_order_requires_close_reason():
    with pytest.raises(ValueError, match="requires close_reason"):
        sb.close_order(
            symbol="EURUSD", tier="default", close_reason=None,
            position_ticket=12345, signal_id="sig_abc",
        )
    o = sb.close_order(
        symbol="EURUSD", tier="default", close_reason="target_hit",
        position_ticket=12345, signal_id="sig_abc",
    )
    assert o.kind == "close"
    assert o.close_reason == "target_hit"
    assert o.action is None


def test_sl_move_order_requires_new_sl():
    with pytest.raises(ValueError, match="requires new_sl"):
        sb.Order(
            kind="sl_move", symbol="EURUSD", tier="default",
            id="x", created_at=datetime.now(timezone.utc), comment="",
            risk_pct=0.0, sl_points=0.0, tp_points=0.0, entry_price=0.0,
        )
    o = sb.sl_move_order(
        symbol="EURUSD", tier="default", new_sl=1.0990,
        position_ticket=12345, signal_id="sig_abc",
    )
    assert o.kind == "sl_move"
    assert o.new_sl == 1.0990


def test_naive_datetime_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        sb.Order(
            kind="close", symbol="EURUSD", tier="default",
            id="x", created_at=datetime(2026, 1, 1, 0, 0, 0),
            comment="", risk_pct=0.0, sl_points=0.0, tp_points=0.0,
            entry_price=0.0, close_reason="signal",
        )


def test_unknown_kind_rejected():
    with pytest.raises(ValueError, match="not in"):
        sb.Order(
            kind="signal",
            symbol="EURUSD", tier="default",
            id="x", created_at=datetime.now(timezone.utc), comment="",
            risk_pct=1.0, sl_points=20.0, tp_points=40.0, entry_price=1.1,
            action="BUY",
        )


def test_order_field_count():
    """Structural check: field names are what the v2 tier model expects."""
    names = [f.name for f in dataclasses.fields(sb.Order)]
    assert len(names) == 20, (
        f"expected 20 fields, got {len(names)}: {names}"
    )
    for required in ("risk_pct", "sl_points", "tp_points", "entry_price", "tier"):
        assert required in names
# --- END FILE ---
# FILE: C:\Users\PC\GenomeX\genx\tests\test_protocol_engine.py
# --- BEGIN FILE ---
"""
test_protocol_engine.py — step-2 probe. Replaces V4/V5.

Asserts:
  - All five Engine*Msg types exist with the expected fields
  - EngineOrderMsg.order is annotated as tier `Order`
  - to_dict -> parse_engine_message is a round-trip for all five types
  - Datetimes serialize with +00:00; naive input rejected on construction
  - Unknown message type rejected on parse
  - order_codec enforces the field set on decode (missing/extra -> ValueError)
  - ORDER_SCHEMA_VERSION is 1
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timezone

import pytest

from genx import protocol_engine as pe
from genx.signal_bus import open_order, close_order, sl_move_order
from genx import order_codec


def _now():
    return datetime.now(timezone.utc)


def test_order_schema_version_is_one():
    assert pe.ORDER_SCHEMA_VERSION == 1


def test_five_message_types():
    assert set(pe.MESSAGE_TYPES) == {
        "engine_hello", "engine_order", "engine_account",
        "engine_positions", "engine_shutdown",
        "engine_signal_ack", "engine_signal_nack",
    }


def test_engine_hello_roundtrip():
    msg = pe.EngineHelloMsg(
        operator_id="op_1", engine_version="0.1.0",
        mt5_login=12345678, mt5_server="GainX-Live",
        started_at=_now(),
    )
    wire = pe.dumps(msg)
    assert "+00:00" in wire
    parsed = pe.parse_engine_message(wire)
    assert isinstance(parsed, pe.EngineHelloMsg)
    assert parsed.operator_id == "op_1"
    assert parsed.mt5_login == 12345678


def test_engine_order_roundtrip_open():
    o = open_order(
        symbol="EURUSD", tier="default", action="BUY",
        risk_pct=1.0, sl_points=20.0, tp_points=40.0, entry_price=1.1,
        sl=1.098, tp=1.104,
    )
    msg = pe.EngineOrderMsg(order=o)
    wire = pe.dumps(msg)
    parsed = pe.parse_engine_message(wire)
    assert isinstance(parsed, pe.EngineOrderMsg)
    assert parsed.order.kind == "open"
    assert parsed.order.action == "BUY"
    assert parsed.order.risk_pct == 1.0
    assert parsed.order_schema_version == 1


def test_engine_order_roundtrip_close():
    o = close_order(
        symbol="EURUSD", tier="default", close_reason="target_hit",
        position_ticket=12345, signal_id="sig_abc",
    )
    parsed = pe.parse_engine_message(pe.dumps(pe.EngineOrderMsg(order=o)))
    assert parsed.order.kind == "close"
    assert parsed.order.close_reason == "target_hit"
    assert parsed.order.signal_id == "sig_abc"


def test_engine_order_roundtrip_sl_move():
    o = sl_move_order(
        symbol="EURUSD", tier="default", new_sl=1.099,
        position_ticket=12345, signal_id="sig_abc",
    )
    parsed = pe.parse_engine_message(pe.dumps(pe.EngineOrderMsg(order=o)))
    assert parsed.order.kind == "sl_move"
    assert parsed.order.new_sl == 1.099


def test_engine_order_rejects_non_tier_order():
    with pytest.raises(TypeError):
        pe.EngineOrderMsg(order={"kind": "open"})  # type: ignore[arg-type]


def test_engine_signal_ack_roundtrip():
    msg = pe.EngineSignalAckMsg(
        message_id="message-1",
        signal_id="ord_123",
        delivery_count=2,
    )
    parsed = pe.parse_engine_message(pe.dumps(msg))
    assert isinstance(parsed, pe.EngineSignalAckMsg)
    assert parsed.message_id == "message-1"
    assert parsed.signal_id == "ord_123"
    assert parsed.delivery_count == 2


def test_engine_signal_nack_roundtrip():
    msg = pe.EngineSignalNackMsg(
        message_id="message-2",
        reason="invalid action",
        retriable=False,
    )
    parsed = pe.parse_engine_message(pe.dumps(msg))
    assert isinstance(parsed, pe.EngineSignalNackMsg)
    assert parsed.message_id == "message-2"
    assert parsed.reason == "invalid action"
    assert parsed.retriable is False


def test_engine_account_roundtrip():
    msg = pe.EngineAccountMsg(
        balance=10000.0, equity=10050.0, margin=500.0, free_margin=9550.0,
        daily_pnl=50.0, drawdown_pct=0.5, currency="USD",
        captured_at=_now(),
    )
    parsed = pe.parse_engine_message(pe.dumps(msg))
    assert parsed.equity == 10050.0
    assert parsed.currency == "USD"


def test_engine_positions_roundtrip():
    p = pe.EnginePosition(
        ticket=1, symbol="EURUSD", side="BUY", volume=0.1,
        open_price=1.1, current_price=1.105, sl=1.098, tp=1.11,
        profit=5.0, swap=0.0, commission=-0.7, magic=999999,
        opened_at=_now(),
    )
    msg = pe.EnginePositionsMsg(positions=[p], captured_at=_now())
    parsed = pe.parse_engine_message(pe.dumps(msg))
    assert len(parsed.positions) == 1
    assert parsed.positions[0].ticket == 1


def test_engine_shutdown_roundtrip():
    msg = pe.EngineShutdownMsg(reason="operator stop", at=_now())
    parsed = pe.parse_engine_message(pe.dumps(msg))
    assert parsed.reason == "operator stop"


def test_naive_datetime_rejected_on_hello():
    with pytest.raises(ValueError, match="timezone-aware"):
        pe.EngineHelloMsg(
            operator_id="op", engine_version="0",
            mt5_login=0, mt5_server="s",
            started_at=datetime(2026, 1, 1, 0, 0, 0),
        )


def test_naive_datetime_rejected_on_parse():
    raw = '{"type":"engine_shutdown","reason":"x","at":"2026-01-01T00:00:00"}'
    with pytest.raises(ValueError, match="timezone-aware"):
        pe.parse_engine_message(raw)


def test_unknown_message_type_rejected():
    with pytest.raises(ValueError, match="unknown engine message type"):
        pe.parse_engine_message('{"type":"not_a_type"}')


def test_codec_rejects_missing_field():
    o = open_order(
        symbol="EURUSD", tier="default", action="BUY",
        risk_pct=1.0, sl_points=20.0, tp_points=40.0, entry_price=1.1,
    )
    d = order_codec.order_to_dict(o)
    del d["risk_pct"]
    with pytest.raises(ValueError, match="shape mismatch"):
        order_codec.order_from_dict(d)


def test_codec_rejects_extra_field():
    o = open_order(
        symbol="EURUSD", tier="default", action="BUY",
        risk_pct=1.0, sl_points=20.0, tp_points=40.0, entry_price=1.1,
    )
    d = order_codec.order_to_dict(o)
    d["not_a_real_field"] = 1
    with pytest.raises(ValueError, match="shape mismatch"):
        order_codec.order_from_dict(d)


def test_codec_field_names_match_dataclass():
    names = {f.name for f in dataclasses.fields(
        __import__("genx.signal_bus", fromlist=["Order"]).Order
    )}
    assert names == order_codec.ORDER_FIELDS, (
        f"dataclass={sorted(names)} codec={sorted(order_codec.ORDER_FIELDS)}"
    )
# --- END FILE ---
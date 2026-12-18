# FILE: C:\Users\PC\GenomeX\genx\protocol_engine.py
# --- BEGIN FILE ---
"""
protocol_engine.py — the engine-side wire contract. FROZEN.

Five message types (handoff §3):
    engine_hello
    engine_order        (envelope around the tier `Order` from signal_bus)
    engine_account
    engine_positions
    engine_shutdown

Invariants (do not break without an explicit amendment):
  - All datetime fields are timezone-aware UTC. Naive rejected on construction
    and on parse.
  - to_dict() serializes datetimes as ISO 8601 with explicit +00:00.
  - ORDER_SCHEMA_VERSION = 1. Bump only for a breaking envelope change.
  - EngineOrderMsg.order is the *same* `Order` class from signal_bus.py.
    Not a copy. Not a re-derivation. The tier model is the wire model.

Do not import MetaTrader5 here. Do not import asyncio here. This module is
pure data + serialization, so it can run on the operator PC, the VPS, and in
tests without dragging in anything platform-specific.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, Union

from .signal_bus import Order
from .shared.time_utils import to_iso_utc, require_aware, utcnow


ORDER_SCHEMA_VERSION = 1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _dt_to_wire(dt: datetime) -> str:
    return to_iso_utc(dt)


def _dt_from_wire(raw: str, *, field_name: str) -> datetime:
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except Exception as e:
        raise ValueError(f"{field_name} is not ISO 8601: {raw!r}") from e
    return require_aware(dt, field=field_name)


# ---------------------------------------------------------------------------
# EnginePosition
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class EnginePosition:
    ticket: int
    symbol: str
    side: str                # "BUY" | "SELL"
    volume: float
    open_price: float
    current_price: float
    sl: float
    tp: float
    profit: float
    swap: float
    commission: float
    magic: int
    opened_at: datetime

    def __post_init__(self) -> None:
        require_aware(self.opened_at, field="EnginePosition.opened_at")


# ---------------------------------------------------------------------------
# Message types
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class EngineHelloMsg:
    operator_id: str
    engine_version: str
    mt5_login: int
    mt5_server: str
    started_at: datetime
    type: str = "engine_hello"

    def __post_init__(self) -> None:
        require_aware(self.started_at, field="EngineHelloMsg.started_at")


@dataclass(frozen=True)
class EngineOrderMsg:
    order: Order
    order_schema_version: int = ORDER_SCHEMA_VERSION
    message_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    type: str = "engine_order"

    def __post_init__(self) -> None:
        if not isinstance(self.order, Order):
            raise TypeError(
                f"EngineOrderMsg.order must be tier Order, "
                f"got {type(self.order).__name__}"
            )
        if self.order_schema_version != ORDER_SCHEMA_VERSION:
            raise ValueError(
                f"EngineOrderMsg.order_schema_version="
                f"{self.order_schema_version} != {ORDER_SCHEMA_VERSION}"
            )
        if not isinstance(self.message_id, str) or not self.message_id:
            raise ValueError("EngineOrderMsg.message_id must be a non-empty string")


@dataclass(frozen=True)
class EngineAccountMsg:
    balance: float
    equity: float
    margin: float
    free_margin: float
    daily_pnl: float
    drawdown_pct: float
    currency: str
    captured_at: datetime
    type: str = "engine_account"

    def __post_init__(self) -> None:
        require_aware(self.captured_at, field="EngineAccountMsg.captured_at")


@dataclass(frozen=True)
class EnginePositionsMsg:
    positions: list[EnginePosition]
    captured_at: datetime
    type: str = "engine_positions"

    def __post_init__(self) -> None:
        require_aware(self.captured_at, field="EnginePositionsMsg.captured_at")
        for i, p in enumerate(self.positions):
            if not isinstance(p, EnginePosition):
                raise TypeError(
                    f"EnginePositionsMsg.positions[{i}] is "
                    f"{type(p).__name__}, expected EnginePosition"
                )


@dataclass(frozen=True)
class EngineShutdownMsg:
    reason: str
    at: datetime
    type: str = "engine_shutdown"

    def __post_init__(self) -> None:
        require_aware(self.at, field="EngineShutdownMsg.at")


@dataclass(frozen=True)
class EngineSignalAckMsg:
    message_id: str
    signal_id: str
    delivery_count: int
    type: str = "engine_signal_ack"

    def __post_init__(self) -> None:
        if not self.message_id:
            raise ValueError("EngineSignalAckMsg.message_id is required")
        if not self.signal_id:
            raise ValueError("EngineSignalAckMsg.signal_id is required")
        if self.delivery_count < 0:
            raise ValueError("EngineSignalAckMsg.delivery_count cannot be negative")


@dataclass(frozen=True)
class EngineSignalNackMsg:
    message_id: str
    reason: str
    retriable: bool
    type: str = "engine_signal_nack"

    def __post_init__(self) -> None:
        if not self.reason:
            raise ValueError("EngineSignalNackMsg.reason is required")


EngineMessage = Union[
    EngineHelloMsg,
    EngineOrderMsg,
    EngineAccountMsg,
    EnginePositionsMsg,
    EngineShutdownMsg,
    EngineSignalAckMsg,
    EngineSignalNackMsg,
]

MESSAGE_TYPES: dict[str, type] = {
    "engine_hello": EngineHelloMsg,
    "engine_order": EngineOrderMsg,
    "engine_account": EngineAccountMsg,
    "engine_positions": EnginePositionsMsg,
    "engine_shutdown": EngineShutdownMsg,
    "engine_signal_ack": EngineSignalAckMsg,
    "engine_signal_nack": EngineSignalNackMsg,
}


# ---------------------------------------------------------------------------
# to_dict — explicit, one per type (keeps dataclass serialization controlled)
# ---------------------------------------------------------------------------

def _position_to_dict(p: EnginePosition) -> dict:
    return {
        "ticket": p.ticket,
        "symbol": p.symbol,
        "side": p.side,
        "volume": p.volume,
        "open_price": p.open_price,
        "current_price": p.current_price,
        "sl": p.sl,
        "tp": p.tp,
        "profit": p.profit,
        "swap": p.swap,
        "commission": p.commission,
        "magic": p.magic,
        "opened_at": _dt_to_wire(p.opened_at),
    }


def to_dict(msg: EngineMessage) -> dict:
    if isinstance(msg, EngineHelloMsg):
        return {
            "type": msg.type,
            "operator_id": msg.operator_id,
            "engine_version": msg.engine_version,
            "mt5_login": msg.mt5_login,
            "mt5_server": msg.mt5_server,
            "started_at": _dt_to_wire(msg.started_at),
        }
    if isinstance(msg, EngineOrderMsg):
        from .order_codec import order_to_dict
        return {
            "type": msg.type,
            "message_id": msg.message_id,
            "order": order_to_dict(msg.order),
            "order_schema_version": msg.order_schema_version,
        }
    if isinstance(msg, EngineAccountMsg):
        return {
            "type": msg.type,
            "balance": msg.balance,
            "equity": msg.equity,
            "margin": msg.margin,
            "free_margin": msg.free_margin,
            "daily_pnl": msg.daily_pnl,
            "drawdown_pct": msg.drawdown_pct,
            "currency": msg.currency,
            "captured_at": _dt_to_wire(msg.captured_at),
        }
    if isinstance(msg, EnginePositionsMsg):
        return {
            "type": msg.type,
            "positions": [_position_to_dict(p) for p in msg.positions],
            "captured_at": _dt_to_wire(msg.captured_at),
        }
    if isinstance(msg, EngineShutdownMsg):
        return {
            "type": msg.type,
            "reason": msg.reason,
            "at": _dt_to_wire(msg.at),
        }
    if isinstance(msg, EngineSignalAckMsg):
        return {
            "type": msg.type,
            "message_id": msg.message_id,
            "signal_id": msg.signal_id,
            "delivery_count": msg.delivery_count,
        }
    if isinstance(msg, EngineSignalNackMsg):
        return {
            "type": msg.type,
            "message_id": msg.message_id,
            "reason": msg.reason,
            "retriable": msg.retriable,
        }
    raise TypeError(f"to_dict: unknown message type {type(msg).__name__}")


# ---------------------------------------------------------------------------
# parse_engine_message — the only way to decode wire frames
# ---------------------------------------------------------------------------

def parse_engine_message(raw: str) -> EngineMessage:
    """Decode a JSON frame into one of the five Engine*Msg types.

    Rejects naive datetimes (via the dataclass __post_init__ and the
    explicit _dt_from_wire calls). Rejects unknown message types. Rejects
    EngineOrderMsg with a non-tier Order (via order_codec).
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"not valid JSON: {e}") from e

    if not isinstance(data, dict):
        raise ValueError(f"expected a JSON object, got {type(data).__name__}")

    msg_type = data.get("type")
    cls = MESSAGE_TYPES.get(msg_type)
    if cls is None:
        raise ValueError(
            f"unknown engine message type {msg_type!r}; "
            f"expected one of {sorted(MESSAGE_TYPES)}"
        )

    if cls is EngineHelloMsg:
        return EngineHelloMsg(
            operator_id=data["operator_id"],
            engine_version=data["engine_version"],
            mt5_login=int(data["mt5_login"]),
            mt5_server=data["mt5_server"],
            started_at=_dt_from_wire(
                data["started_at"], field_name="started_at"
            ),
        )
    if cls is EngineOrderMsg:
        from .order_codec import order_from_dict
        schema = int(data.get("order_schema_version", ORDER_SCHEMA_VERSION))
        if schema != ORDER_SCHEMA_VERSION:
            raise ValueError(
                f"order_schema_version={schema} != {ORDER_SCHEMA_VERSION}"
            )
        order = order_from_dict(data["order"])
        message_id = str(data.get("message_id") or "")
        if not message_id:
            message_id = str(order.id)
        return EngineOrderMsg(
            order=order,
            order_schema_version=schema,
            message_id=message_id,
        )
    if cls is EngineAccountMsg:
        return EngineAccountMsg(
            balance=float(data["balance"]),
            equity=float(data["equity"]),
            margin=float(data["margin"]),
            free_margin=float(data["free_margin"]),
            daily_pnl=float(data["daily_pnl"]),
            drawdown_pct=float(data["drawdown_pct"]),
            currency=data["currency"],
            captured_at=_dt_from_wire(
                data["captured_at"], field_name="captured_at"
            ),
        )
    if cls is EnginePositionsMsg:
        positions = [
            EnginePosition(
                ticket=int(p["ticket"]),
                symbol=p["symbol"],
                side=p["side"],
                volume=float(p["volume"]),
                open_price=float(p["open_price"]),
                current_price=float(p["current_price"]),
                sl=float(p["sl"]),
                tp=float(p["tp"]),
                profit=float(p["profit"]),
                swap=float(p["swap"]),
                commission=float(p["commission"]),
                magic=int(p["magic"]),
                opened_at=_dt_from_wire(
                    p["opened_at"], field_name="opened_at"
                ),
            )
            for p in data["positions"]
        ]
        return EnginePositionsMsg(
            positions=positions,
            captured_at=_dt_from_wire(
                data["captured_at"], field_name="captured_at"
            ),
        )
    if cls is EngineShutdownMsg:
        return EngineShutdownMsg(
            reason=data["reason"],
            at=_dt_from_wire(data["at"], field_name="at"),
        )
    if cls is EngineSignalAckMsg:
        return EngineSignalAckMsg(
            message_id=str(data["message_id"]),
            signal_id=str(data["signal_id"]),
            delivery_count=int(data["delivery_count"]),
        )
    if cls is EngineSignalNackMsg:
        return EngineSignalNackMsg(
            message_id=str(data["message_id"]),
            reason=str(data["reason"]),
            retriable=bool(data["retriable"]),
        )
    raise RuntimeError("unreachable")


def dumps(msg: EngineMessage) -> str:
    """Serialize to compact JSON. Datetimes are ISO 8601 with +00:00."""
    return json.dumps(to_dict(msg), separators=(",", ":"))
# --- END FILE ---
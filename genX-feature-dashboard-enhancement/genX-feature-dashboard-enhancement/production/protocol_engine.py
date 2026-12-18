"""
protocol_engine.py — Wire protocol for the Operator PC ↔ VPS link (/ws/engine).

Additive module. Defines the message vocabulary carried over the engine socket.

Hard rules honored here:
  - §7.4  : Order is the wire contract; SignalMsg is a client-side projection.
  - §7.5  : created_at round-trips as datetime (enforced by order_codec).
  - §7.6  : exactly one /ws/engine connection per operator; no multiplexing.
  - §4.Q6 : nested `order: dict` envelope + `order_schema_version: int`.

Path T: `Order` is the 19-field tier model
(tier_production.signal_bus.Order). The flat signal_bus.py is dataclass-only
and deprecated. This import was corrected from `from signal_bus import Order`
(flat, 18 fields) to the tier module. Encode/decode round-trip is enforced
by order_codec which introspects the dataclass fields.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from order_codec import decode_order
from tier_production.signal_bus import Order

# Bump only when the on-wire shape of `order` or the envelope changes in a
# backward-incompatible way. Additive fields do NOT require a bump.
ORDER_SCHEMA_VERSION: int = 1


# --------------------------------------------------------------------------- #
# Message types (string constants — never use raw literals elsewhere)
# --------------------------------------------------------------------------- #
MSG_HELLO      = "engine_hello"
MSG_ORDER      = "engine_order"
MSG_ACCOUNT    = "engine_account"
MSG_POSITIONS  = "engine_positions"
MSG_SHUTDOWN   = "engine_shutdown"

_KNOWN_TYPES = {MSG_HELLO, MSG_ORDER, MSG_ACCOUNT, MSG_POSITIONS, MSG_SHUTDOWN}


# --------------------------------------------------------------------------- #
# Exceptions
# --------------------------------------------------------------------------- #
class ProtocolEngineError(ValueError):
    """Raised when an engine message fails validation."""


# --------------------------------------------------------------------------- #
# Message dataclasses
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class EngineHelloMsg:
    """First message after auth. Identifies the operator PC and its engine."""
    operator_id: str
    engine_version: str
    mt5_login: int
    mt5_server: str
    started_at: datetime
    type: str = MSG_HELLO

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "operator_id": self.operator_id,
            "engine_version": self.engine_version,
            "mt5_login": self.mt5_login,
            "mt5_server": self.mt5_server,
            "started_at": _iso(self.started_at),
        }


@dataclass(frozen=True)
class EngineOrderMsg:
    """
    A single Order (signal / close / sl_move) emitted by the operator engine.
    The `order` payload is the full 19-field tier Order projected to a
    JSON-safe dict by order_codec.encode_order.
    """
    order: Order
    order_schema_version: int = ORDER_SCHEMA_VERSION
    type: str = MSG_ORDER

    def to_dict(self) -> dict[str, Any]:
        from order_codec import encode_order
        return {
            "type": self.type,
            "order_schema_version": self.order_schema_version,
            "order": encode_order(self.order),
        }


@dataclass(frozen=True)
class EngineAccountMsg:
    """Master account snapshot. KPIs precomputed per §4.Q8."""
    balance: float
    equity: float
    margin: float
    free_margin: float
    daily_pnl: float
    drawdown_pct: float
    currency: str
    captured_at: datetime
    type: str = MSG_ACCOUNT

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "balance": self.balance,
            "equity": self.equity,
            "margin": self.margin,
            "free_margin": self.free_margin,
            "daily_pnl": self.daily_pnl,
            "drawdown_pct": self.drawdown_pct,
            "currency": self.currency,
            "captured_at": _iso(self.captured_at),
        }


@dataclass(frozen=True)
class EnginePosition:
    """One open master position. Fields per §4.Q9."""
    ticket: int
    symbol: str
    side: str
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket": self.ticket,
            "symbol": self.symbol,
            "side": self.side,
            "volume": self.volume,
            "open_price": self.open_price,
            "current_price": self.current_price,
            "sl": self.sl,
            "tp": self.tp,
            "profit": self.profit,
            "swap": self.swap,
            "commission": self.commission,
            "magic": self.magic,
            "opened_at": _iso(self.opened_at),
        }


@dataclass(frozen=True)
class EnginePositionsMsg:
    """Full snapshot of master open positions (not a delta)."""
    positions: list[EnginePosition]
    captured_at: datetime
    type: str = MSG_POSITIONS

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "captured_at": _iso(self.captured_at),
            "positions": [p.to_dict() for p in self.positions],
        }


@dataclass(frozen=True)
class EngineShutdownMsg:
    """Graceful shutdown notice."""
    reason: str
    at: datetime
    type: str = MSG_SHUTDOWN

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "reason": self.reason, "at": _iso(self.at)}


EngineMessage = (
    EngineHelloMsg
    | EngineOrderMsg
    | EngineAccountMsg
    | EnginePositionsMsg
    | EngineShutdownMsg
)


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
def parse_engine_message(raw: str | bytes | dict[str, Any]) -> EngineMessage:
    if isinstance(raw, (str, bytes)):
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProtocolEngineError(f"invalid JSON: {exc}") from exc
    elif isinstance(raw, dict):
        obj = raw
    else:
        raise ProtocolEngineError(f"unsupported frame type: {type(raw).__name__}")

    if not isinstance(obj, dict):
        raise ProtocolEngineError("frame must be a JSON object")

    msg_type = obj.get("type")
    if msg_type not in _KNOWN_TYPES:
        raise ProtocolEngineError(f"unknown message type: {msg_type!r}")

    if msg_type == MSG_HELLO:      return _parse_hello(obj)
    if msg_type == MSG_ORDER:      return _parse_order(obj)
    if msg_type == MSG_ACCOUNT:    return _parse_account(obj)
    if msg_type == MSG_POSITIONS:  return _parse_positions(obj)
    if msg_type == MSG_SHUTDOWN:   return _parse_shutdown(obj)
    raise ProtocolEngineError(f"unhandled message type: {msg_type!r}")


def _require(obj: dict, key: str, expected: type | tuple[type, ...]):
    if key not in obj:
        raise ProtocolEngineError(f"missing field: {key!r}")
    val = obj[key]
    if expected is int and isinstance(val, bool):
        raise ProtocolEngineError(f"field {key!r} must be int, got bool")
    if not isinstance(val, expected):
        raise ProtocolEngineError(
            f"field {key!r} must be {expected}, got {type(val).__name__}"
        )
    return val


def _require_iso(obj: dict, key: str) -> datetime:
    raw = _require(obj, key, str)
    return _parse_iso(raw, key)


def _parse_iso(raw: str, key: str) -> datetime:
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ProtocolEngineError(f"field {key!r} is not ISO 8601: {raw!r}") from exc
    if dt.tzinfo is None:
        raise ProtocolEngineError(f"field {key!r} must be timezone-aware")
    return dt.astimezone(timezone.utc)


def _parse_hello(obj: dict) -> EngineHelloMsg:
    return EngineHelloMsg(
        operator_id=_require(obj, "operator_id", str),
        engine_version=_require(obj, "engine_version", str),
        mt5_login=_require(obj, "mt5_login", int),
        mt5_server=_require(obj, "mt5_server", str),
        started_at=_require_iso(obj, "started_at"),
    )


def _parse_order(obj: dict) -> EngineOrderMsg:
    version = _require(obj, "order_schema_version", int)
    if version != ORDER_SCHEMA_VERSION:
        raise ProtocolEngineError(
            f"unsupported order_schema_version: {version} "
            f"(this build speaks {ORDER_SCHEMA_VERSION})"
        )
    raw_order = _require(obj, "order", dict)
    from order_codec import OrderCodecError
    try:
        order = decode_order(raw_order)
    except OrderCodecError as exc:
        raise ProtocolEngineError(f"invalid order payload: {exc}") from exc
    return EngineOrderMsg(order=order, order_schema_version=version)


def _parse_account(obj: dict) -> EngineAccountMsg:
    return EngineAccountMsg(
        balance=_require(obj, "balance", (int, float)),
        equity=_require(obj, "equity", (int, float)),
        margin=_require(obj, "margin", (int, float)),
        free_margin=_require(obj, "free_margin", (int, float)),
        daily_pnl=_require(obj, "daily_pnl", (int, float)),
        drawdown_pct=_require(obj, "drawdown_pct", (int, float)),
        currency=_require(obj, "currency", str),
        captured_at=_require_iso(obj, "captured_at"),
    )


def _parse_positions(obj: dict) -> EnginePositionsMsg:
    raw_positions = _require(obj, "positions", list)
    positions: list[EnginePosition] = []
    for i, p in enumerate(raw_positions):
        if not isinstance(p, dict):
            raise ProtocolEngineError(f"positions[{i}] must be an object")
        positions.append(_parse_position(p, i))
    return EnginePositionsMsg(
        positions=positions,
        captured_at=_require_iso(obj, "captured_at"),
    )


def _parse_position(p: dict, idx: int) -> EnginePosition:
    prefix = f"positions[{idx}]."
    side = _require(p, "side", str)
    if side not in ("buy", "sell"):
        raise ProtocolEngineError(f"{prefix}side must be 'buy' or 'sell', got {side!r}")
    return EnginePosition(
        ticket=_require(p, "ticket", int),
        symbol=_require(p, "symbol", str),
        side=side,
        volume=_require(p, "volume", (int, float)),
        open_price=_require(p, "open_price", (int, float)),
        current_price=_require(p, "current_price", (int, float)),
        sl=_require(p, "sl", (int, float)),
        tp=_require(p, "tp", (int, float)),
        profit=_require(p, "profit", (int, float)),
        swap=_require(p, "swap", (int, float)),
        commission=_require(p, "commission", (int, float)),
        magic=_require(p, "magic", int),
        opened_at=_require_iso(p, "opened_at"),
    )


def _parse_shutdown(obj: dict) -> EngineShutdownMsg:
    return EngineShutdownMsg(
        reason=_require(obj, "reason", str),
        at=_require_iso(obj, "at"),
    )


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ProtocolEngineError(
            "cannot serialize naive datetime; use tzinfo=timezone.utc"
        )
    return dt.astimezone(timezone.utc).isoformat()
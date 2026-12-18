"""
protocol.py — Shared message schemas for the GenX Bridge.

Every message between server and client is one of these Pydantic models.
Serialized as JSON over WebSocket.

Tier-aware: signals carry a `tier` tag; the server routes only to clients
on that tier. Today everyone is on "default".

Risk-relative: SignalMsg carries `risk_pct` and `sl_points`/`tp_points` so
clients can size their positions by their own equity while using the same
absolute SL/TP levels the server uses.
"""

from __future__ import annotations
from datetime import datetime
from enum import Enum
from typing import Optional, Literal
from pydantic import BaseModel, Field


# ============================================================
# ENUMS
# ============================================================
class Action(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class CloseReason(str, Enum):
    SIGNAL = "signal"
    TARGET_HIT = "target_hit"
    SL_HIT = "sl_hit"
    TP_HIT = "tp_hit"
    REVERSE_TRIGGERED = "reverse_triggered"
    SYMBOL_PROFIT_LOCK = "symbol_profit_lock"
    ADMIN = "admin"
    LICENSE_EXPIRED = "license_expired"
    SHUTDOWN = "shutdown"


class AckStatus(str, Enum):
    FILLED = "filled"
    REJECTED = "rejected"
    CLOSED = "closed"
    PARTIAL = "partial"
    ERROR = "error"


# ============================================================
# BASE
# ============================================================
class Message(BaseModel):
    """Base class. Every message has a `type` discriminator."""
    type: str
    timestamp: datetime = Field(default_factory=datetime.utcnow)


# ============================================================
# SERVER → CLIENT
# ============================================================
class HelloMsg(Message):
    """First message on a new WebSocket connection."""
    type: Literal["hello"] = "hello"
    session_id: str
    server_time: datetime
    heartbeat_interval: int = 30


class SignalMsg(Message):
    """
    Open a new position.
    Absolute SL/TP levels are shared across all clients on the tier.
    Volume is computed per-client from risk_pct and the client's own equity.
    """
    type: Literal["signal"] = "signal"
    id: str                             # unique signal id, client must ACK
    action: Action
    symbol: str
    # ----- Absolute levels (identical across the tier) -----
    sl: float = 0.0
    tp: float = 0.0
    entry_price: float = 0.0            # informational; client re-quotes
    # ----- Risk-relative sizing inputs -----
    risk_pct: float = 0.0               # % of client equity to risk
    sl_points: float = 0.0              # price distance entry → SL
    tp_points: float = 0.0              # price distance entry → TP
    # ----- Informational -----
    server_volume: float = 0.0
    comment: str = "GenX"
    # ----- Tier routing -----
    tier: str = "default"


class CloseMsg(Message):
    """Close an existing position by signal_id."""
    type: Literal["close"] = "close"
    id: str
    position_ticket: int = 0            # server-side ticket (informational)
    signal_id: Optional[str] = None     # original signal id — client resolves local ticket
    reason: CloseReason = CloseReason.SIGNAL
    tier: str = "default"


class SLMoveMsg(Message):
    """Modify SL of an existing position. Absolute level — same for all clients."""
    type: Literal["sl_move"] = "sl_move"
    id: str
    position_ticket: int = 0
    signal_id: Optional[str] = None
    new_sl: float
    tier: str = "default"


class HeartbeatMsg(Message):
    type: Literal["heartbeat"] = "heartbeat"
    server_ts: datetime = Field(default_factory=datetime.utcnow)


class ShutdownMsg(Message):
    type: Literal["shutdown"] = "shutdown"
    reason: str
    close_positions: bool = False


class ConfigMsg(Message):
    """Sent on auth. Tells the client what tier it's on and what limits apply."""
    type: Literal["config"] = "config"
    max_positions: int
    max_per_symbol: int
    symbols_allowed: list[str]
    tier: str = "default"
    tier_balance: float = 0.0           # tier engine's own balance (for display)


# ============================================================
# CLIENT → SERVER
# ============================================================
class AuthMsg(Message):
    """Client's first message after Hello. Includes account metadata + tier request."""
    type: Literal["auth"] = "auth"
    username: str
    password_hash: str                  # sha256 hex (server bcrypts at rest)
    license: str
    mt5_account: int
    hw_fingerprint: str
    # ----- Account metadata for sizing + caps -----
    balance: float = 0.0
    equity: float = 0.0
    currency: str = ""
    leverage: int = 0
    margin_free: float = 0.0
    max_concurrent_positions: int = 7   # client-computed ceiling
    # ----- Tier preference -----
    requested_tier: str = ""            # empty = server auto-assigns to "default"


class AckMsg(Message):
    """Client acknowledges a signal/close/sl_move."""
    type: Literal["ack"] = "ack"
    id: str                             # id of the message being ACKed
    status: AckStatus
    ticket: Optional[int] = None        # client-side ticket
    price: Optional[float] = None       # fill price
    reason: Optional[str] = None        # error detail if rejected


class PositionUpdateMsg(Message):
    """Client reports live position state every ~5s."""
    type: Literal["position_update"] = "position_update"
    ticket: int
    symbol: str
    profit: float
    sl: float
    tp: float
    volume: float


class AccountUpdateMsg(Message):
    """Client reports account snapshot every ~10s."""
    type: Literal["account_update"] = "account_update"
    equity: float
    balance: float
    margin_free: float
    margin_level: float
    open_positions: int


class ClientHeartbeatMsg(Message):
    type: Literal["client_heartbeat"] = "client_heartbeat"
    client_ts: datetime = Field(default_factory=datetime.utcnow)
    mt5_connected: bool


class ErrorMsg(Message):
    type: Literal["error"] = "error"
    msg: str


# ============================================================
# HELPERS
# ============================================================
MESSAGE_TYPES = {
    "hello": HelloMsg,
    "signal": SignalMsg,
    "close": CloseMsg,
    "sl_move": SLMoveMsg,
    "heartbeat": HeartbeatMsg,
    "shutdown": ShutdownMsg,
    "config": ConfigMsg,
    "auth": AuthMsg,
    "ack": AckMsg,
    "position_update": PositionUpdateMsg,
    "account_update": AccountUpdateMsg,
    "client_heartbeat": ClientHeartbeatMsg,
    "error": ErrorMsg,
}


def parse_message(raw: str) -> Message:
    """Parse a raw JSON string into the correct Message subclass."""
    import json
    data = json.loads(raw)
    msg_type = data.get("type")
    cls = MESSAGE_TYPES.get(msg_type)
    if cls is None:
        raise ValueError(f"Unknown message type: {msg_type}")
    return cls(**data)


def message_to_json(msg: Message) -> str:
    """Serialize a Message to compact JSON."""
    return msg.model_dump_json()
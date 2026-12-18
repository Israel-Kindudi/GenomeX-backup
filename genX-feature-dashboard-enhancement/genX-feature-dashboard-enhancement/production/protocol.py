"""
protocol.py — Shared message schemas for the GenX Bridge.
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
    type: str
    timestamp: datetime = Field(default_factory=datetime.utcnow)


# ============================================================
# SERVER → CLIENT
# ============================================================
class HelloMsg(Message):
    type: Literal["hello"] = "hello"
    session_id: str
    server_time: datetime
    heartbeat_interval: int = 30


class SignalMsg(Message):
    """Open a new position, sized relative to the client's own equity."""
    type: Literal["signal"] = "signal"
    id: str
    action: Action
    symbol: str
    # ----- Risk-relative fields (authoritative) -----
    risk_pct: float = 0.0          # % of client equity to risk
    sl_points: float = 0.0         # price distance entry → SL
    tp_points: float = 0.0         # price distance entry → TP
    entry_price: float = 0.0       # informational; client re-quotes
    # ----- Absolute fields (informational / fallback) -----
    server_volume: float = 0.0
    server_sl: float = 0.0
    server_tp: float = 0.0
    comment: str = "GenX"
    expires_at: Optional[datetime] = None  # §6 Step 1: optional expiry, enforced in Step 6


class CloseMsg(Message):
    type: Literal["close"] = "close"
    id: str
    position_ticket: int = 0
    signal_id: Optional[str] = None
    reason: CloseReason = CloseReason.SIGNAL


class SLMoveMsg(Message):
    type: Literal["sl_move"] = "sl_move"
    id: str
    position_ticket: int = 0
    signal_id: Optional[str] = None
    new_sl: float


class HeartbeatMsg(Message):
    type: Literal["heartbeat"] = "heartbeat"
    server_ts: datetime = Field(default_factory=datetime.utcnow)


class ShutdownMsg(Message):
    type: Literal["shutdown"] = "shutdown"
    reason: str
    close_positions: bool = False


class ConfigMsg(Message):
    type: Literal["config"] = "config"
    max_positions: int
    max_per_symbol: int
    symbols_allowed: list[str]


# ============================================================
# CLIENT → SERVER
# ============================================================
class AuthMsg(Message):
    type: Literal["auth"] = "auth"
    username: str
    password_hash: str
    license: str
    mt5_account: int
    hw_fingerprint: str
    # ----- Account metadata for sizing & caps -----
    balance: float = 0.0
    equity: float = 0.0
    currency: str = ""
    leverage: int = 0
    margin_free: float = 0.0
    max_concurrent_positions: int = 7   # client-computed cap


class AckMsg(Message):
    type: Literal["ack"] = "ack"
    id: str
    status: AckStatus
    ticket: Optional[int] = None
    price: Optional[float] = None
    reason: Optional[str] = None


class PositionUpdateMsg(Message):
    type: Literal["position_update"] = "position_update"
    ticket: int
    symbol: str
    profit: float
    sl: float
    tp: float
    volume: float


class AccountUpdateMsg(Message):
    """Client → Server periodic account snapshot."""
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
    import json
    data = json.loads(raw)
    msg_type = data.get("type")
    cls = MESSAGE_TYPES.get(msg_type)
    if cls is None:
        raise ValueError(f"Unknown message type: {msg_type}")
    return cls(**data)
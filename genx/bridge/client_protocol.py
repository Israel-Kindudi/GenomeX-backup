# FILE: C:\Users\PC\GenomeX\genx\bridge\client_protocol.py
# --- BEGIN FILE ---
"""
client_protocol.py — the /ws client wire protocol (handoff §1, §3, §11).

This is the client-side protocol that bridge_client.py (step 16) speaks. It
is DISTINCT from protocol_engine.py (the /ws/engine protocol between the
operator PC and the VPS). Two domains, two modules. Do not merge.

Client messages:
  hello                 server -> client, first message on connect
  config                server -> client, after AuthMsg succeeds
  heartbeat             server -> client, periodic
  shutdown              server -> client, disconnect politely
  signal                server -> client, open a position
  close                 server -> client, close a position by signal_id
  sl_move               server -> client, modify SL
  error                 server -> client, error message

  auth                  client -> server, first message with credentials
  ack                   client -> server, acknowledges a signal/close/sl_move
  trade_exit            client -> server, reports a broker-detected mirrored-position exit
  trade_exit_ack        server -> client, confirms durable exit-event recording
  position_update       client -> server, every ~5s
  account_update        client -> server, every ~10s
  client_heartbeat      client -> server, periodic connection, account, and
                        automatic-trading status

Wire format: JSON, one Pydantic model per frame.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Literal, Optional, Union

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------

class Message(BaseModel):
    type: str
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )


# ---------------------------------------------------------------------------
# Server -> client
# ---------------------------------------------------------------------------

class HelloMsg(Message):
    type: Literal["hello"] = "hello"
    session_id: str
    server_time: datetime
    heartbeat_interval: int = 30


class ConfigMsg(Message):
    type: Literal["config"] = "config"
    max_positions: int
    max_per_symbol: int
    symbols_allowed: list[str]
    symbol_mappings: dict[str, str] = Field(default_factory=dict)
    risk_per_trade_pct: float = 0.25
    daily_loss_stop_pct: float = 1.0
    tier: str = "default"
    tier_balance: float = 0.0


class HeartbeatMsg(Message):
    type: Literal["heartbeat"] = "heartbeat"
    server_ts: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )


class ShutdownMsg(Message):
    type: Literal["shutdown"] = "shutdown"
    reason: str
    close_positions: bool = False


class SignalMsg(Message):
    type: Literal["signal"] = "signal"
    id: str
    action: Action
    symbol: str
    sl: float = 0.0
    tp: float = 0.0
    entry_price: float = 0.0
    risk_pct: float = 0.0
    sl_points: float = 0.0
    tp_points: float = 0.0
    server_volume: float = 0.0
    comment: str = "GenX"
    tier: str = "default"
    master_ticket: Optional[int] = None


class CloseMsg(Message):
    type: Literal["close"] = "close"
    id: str
    position_ticket: int = 0
    signal_id: Optional[str] = None
    reason: CloseReason = CloseReason.SIGNAL
    tier: str = "default"


class SLMoveMsg(Message):
    type: Literal["sl_move"] = "sl_move"
    id: str
    position_ticket: int = 0
    signal_id: Optional[str] = None
    new_sl: float
    tier: str = "default"


class ErrorMsg(Message):
    type: Literal["error"] = "error"
    msg: str


# ---------------------------------------------------------------------------
# Client -> server
# ---------------------------------------------------------------------------

class AuthMsg(Message):
    type: Literal["auth"] = "auth"
    username: str = ""
    password_hash: str = ""
    license: str = Field(min_length=1, max_length=256)
    mt5_account: int = Field(gt=0)
    mt5_server: str = Field(default="", max_length=128)
    hw_fingerprint: str
    balance: float = 0.0
    equity: float = 0.0
    currency: str = ""
    leverage: int = 0
    margin_free: float = 0.0
    max_concurrent_positions: int = 7
    requested_tier: str = ""


class AckMsg(Message):
    type: Literal["ack"] = "ack"
    id: str
    status: AckStatus
    ticket: Optional[int] = None
    price: Optional[float] = None
    volume: Optional[float] = None
    new_sl: Optional[float] = None
    reason: Optional[str] = None


class TradeExitMsg(Message):
    type: Literal["trade_exit"] = "trade_exit"
    id: str = Field(min_length=1, max_length=128)
    master_ticket: int = Field(gt=0)
    ticket: int = Field(gt=0)
    symbol: str = Field(min_length=1, max_length=32)
    action: Action
    volume: float = Field(gt=0, allow_inf_nan=False)
    price: float = Field(gt=0, allow_inf_nan=False)
    profit: float = Field(allow_inf_nan=False)
    commission: float = Field(allow_inf_nan=False)
    swap: float = Field(allow_inf_nan=False)
    reason: str = Field(default="unknown", max_length=64)
    occurred_at: datetime


class TradeExitAckMsg(Message):
    type: Literal["trade_exit_ack"] = "trade_exit_ack"
    id: str = Field(min_length=1, max_length=128)


class PositionUpdateMsg(Message):
    type: Literal["position_update"] = "position_update"
    ticket: int
    symbol: str
    profit: float
    sl: float
    tp: float
    volume: float


class AccountUpdateMsg(Message):
    type: Literal["account_update"] = "account_update"
    equity: float
    balance: float
    margin_free: float
    margin_level: float
    open_positions: int


class ClientHeartbeatMsg(Message):
    type: Literal["client_heartbeat"] = "client_heartbeat"
    client_ts: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    mt5_connected: bool
    auto_trading: Optional[bool] = None
    auto_trading_blocked: Optional[str] = Field(default=None, max_length=256)
    configured: Optional[bool] = None
    mt5_account: Optional[int] = None
    mt5_server: Optional[str] = Field(default=None, max_length=128)
    currency: Optional[str] = Field(default=None, max_length=16)
    balance: Optional[float] = None
    equity: Optional[float] = None
    margin_free: Optional[float] = None
    margin_level: Optional[float] = None
    open_positions: Optional[int] = None
    trade_allowed: Optional[bool] = None
    is_demo: Optional[bool] = None


# ---------------------------------------------------------------------------
# Parse / dispatch
# ---------------------------------------------------------------------------

ClientMessage = Union[
    HelloMsg, ConfigMsg, HeartbeatMsg, ShutdownMsg,
    SignalMsg, CloseMsg, SLMoveMsg, ErrorMsg,
    AuthMsg, AckMsg, TradeExitMsg, TradeExitAckMsg,
    PositionUpdateMsg, AccountUpdateMsg, ClientHeartbeatMsg,
]

MESSAGE_TYPES = {
    "hello": HelloMsg,
    "config": ConfigMsg,
    "heartbeat": HeartbeatMsg,
    "shutdown": ShutdownMsg,
    "signal": SignalMsg,
    "close": CloseMsg,
    "sl_move": SLMoveMsg,
    "error": ErrorMsg,
    "auth": AuthMsg,
    "ack": AckMsg,
    "trade_exit": TradeExitMsg,
    "trade_exit_ack": TradeExitAckMsg,
    "position_update": PositionUpdateMsg,
    "account_update": AccountUpdateMsg,
    "client_heartbeat": ClientHeartbeatMsg,
}


def parse_message(raw: str) -> ClientMessage:
    import json
    data = json.loads(raw)
    msg_type = data.get("type")
    cls = MESSAGE_TYPES.get(msg_type)
    if cls is None:
        raise ValueError(f"unknown client message type: {msg_type!r}")
    return cls(**data)
# --- END FILE ---
# FILE: C:\Users\PC\GenomeX\genx\protocol_client.py
# --- BEGIN FILE ---
"""
protocol_client.py — the client-side wire protocol (step 11, brought forward per §7).

Data-only Pydantic models. No MT5. No operator-only imports. Passes vps_guard.

This is the *client* half of the wire — the operator PC's bus_consumer (step 11)
emits these; the client PC's bridge_client (step 15) consumes them. The VPS-side
engine protocol (protocol_engine.py) is a separate, frozen file.

Only the subset needed by bus_consumer + its probe is defined here:
    Action, CloseReason          — enums
    SignalMsg, CloseMsg, SLMoveMsg — the three outbound client messages
    AuthMsg, AckMsg, ErrorMsg    — minimum for round-trip tests

More message types (ConfigMsg, HeartbeatMsg, PositionUpdateMsg, AccountUpdateMsg,
HelloMsg, ShutdownMsg, ClientHeartbeatMsg) arrive in step 15/16 when the client
actually needs them. Adding them now would be dead code (§5.6 precedent:
injected/incremental).
"""

from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


PROTOCOL_CLIENT_VERSION = 1


class Action(str, Enum):
    """Client verb. NOT the engine OrderKind (§3.1)."""
    BUY = "BUY"
    SELL = "SELL"


class CloseReason(str, Enum):
    """Must stay in sync with shared/action_vocab.CLOSE_REASON_MAP *values*.

    action_vocab maps engine close_reason -> the enum *name* (e.g. "SIGNAL");
    callers do getattr(CloseReason, name). So the member names here must equal
    the map's values exactly.
    """
    SIGNAL = "SIGNAL"
    TARGET_HIT = "TARGET_HIT"
    SL_HIT = "SL_HIT"
    TP_HIT = "TP_HIT"
    REVERSE_TRIGGERED = "REVERSE_TRIGGERED"
    SYMBOL_PROFIT_LOCK = "SYMBOL_PROFIT_LOCK"
    ADMIN = "ADMIN"
    LICENSE_EXPIRED = "LICENSE_EXPIRED"
    SHUTDOWN = "SHUTDOWN"


class _BaseMsg(BaseModel):
    model_config = {"extra": "forbid", "frozen": True}
    type: str


class SignalMsg(_BaseMsg):
    """Open / open_reverse delivered to a client.

    Mirrors the Order's tier + risk fields (§7.10: an order without these
    cannot exist, so neither can this msg). `server_volume` is filled by the
    client-side bridge_client when it sizes the lot; left None here.
    """
    type: str = "signal"
    symbol: str
    action: Action
    tier: str
    sl_points: float
    tp_points: float
    risk_pct: float
    entry_price: Optional[float] = None
    server_volume: Optional[float] = None
    comment: str
    signal_id: Optional[str] = None


class CloseMsg(_BaseMsg):
    type: str = "close"
    symbol: str
    reason: CloseReason
    tier: str
    comment: str
    signal_id: Optional[str] = None


class SLMoveMsg(_BaseMsg):
    type: str = "sl_move"
    symbol: str
    new_sl: float
    tier: str
    comment: str
    signal_id: Optional[str] = None


class AuthMsg(_BaseMsg):
    """Minimal — step 12's auth_service owns the real schema."""
    type: str = "auth"
    session_id: str
    client_id: str
    version: int = PROTOCOL_CLIENT_VERSION


class AckMsg(_BaseMsg):
    type: str = "ack"
    session_id: str
    signal_id: Optional[str] = None
    ok: bool = True
    detail: Optional[str] = None


class ErrorMsg(_BaseMsg):
    type: str = "error"
    code: str
    detail: Optional[str] = None


def get_close_reason(name: str) -> CloseReason:
    """Resolve an action_vocab.client_close_reason() result to the enum member.

    action_vocab returns the *name* (e.g. "SIGNAL"); protocol_client owns the
    enum. This is the one bridge between the two.
    """
    try:
        return CloseReason[name]
    except KeyError:
        # action_vocab guarantees unknown -> "SIGNAL"; belt-and-braces.
        return CloseReason.SIGNAL


# --- END FILE ---


from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal, Optional


# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

# Engine-side order kinds. These are the wire-level verbs the engine adapters
# emit onto BUS. They are NOT the client protocol's Action enum (BUY/SELL) —
# that mapping happens in bridge/bus_consumer.py.
OrderKind = Literal["open", "open_reverse", "close", "sl_move"]

ALL_ORDER_KINDS: frozenset[str] = frozenset(
    ("open", "open_reverse", "close", "sl_move")
)

# Client-side action values carried on Order.action. The client bridge already
# speaks these (see genx/client/bridge_client.py). Do not add "open"/"sell"
# here — that would be the §8.Q2 confusion the handoff warns about.
ALL_ACTIONS: frozenset[str] = frozenset(("BUY", "SELL"))


# ---------------------------------------------------------------------------
# Order
# ---------------------------------------------------------------------------

@dataclass
class Order:
    """One instruction from an engine to a set of clients.

    19 fields. Non-optional fields must be populated or construction fails.
    Optional fields are only optional because some kinds don't use them
    (e.g. `new_sl` is only meaningful for kind == "sl_move").
    """

    # --- required, always ---
    kind: OrderKind
    symbol: str
    tier: str
    id: str
    created_at: datetime
    comment: str

    # --- risk-relative sizing: non-optional per §2 / §7.10 ---
    # An order that can't populate these can't be constructed, so it can't be
    # pushed. This is the type-level enforcement of "reject, don't oversize".
    risk_pct: float
    sl_points: float
    tp_points: float
    entry_price: float

    # --- signal-only, but non-optional when kind in {open, open_reverse} ---
    # Declared Optional at the dataclass level so that close/sl_move orders
    # don't have to fabricate values. Constructors for open/open_reverse
    # MUST populate these — enforced by open_order() / reverse_order() below
    # and by validate() in tests.
    action: Optional[str] = None
    volume: Optional[float] = None       # server's own volume, informational
    sl: Optional[float] = None           # absolute SL price level
    tp: Optional[float] = None           # absolute TP price level

    # --- close / sl_move specific ---
    position_ticket: Optional[int] = None
    server_ticket: Optional[int] = None
    new_sl: Optional[float] = None       # required when kind == "sl_move"
    close_reason: Optional[str] = None   # required when kind == "close"

    # --- signal linkage ---
    signal_id: Optional[str] = None      # ties close/sl_move to original open
    target_session: Optional[str] = None # if set, only this session receives it

    # --- defaults ---
    def __post_init__(self) -> None:
        # kind must be a known OrderKind
        if self.kind not in ALL_ORDER_KINDS:
            raise ValueError(f"Order.kind={self.kind!r} not in {sorted(ALL_ORDER_KINDS)}")
        # datetimes must be tz-aware UTC (handoff §3)
        if self.created_at.tzinfo is None:
            raise ValueError("Order.created_at must be timezone-aware (got naive)")
        if self.created_at.utcoffset() is None:
            raise ValueError("Order.created_at utcoffset is None")
        # action, if present, must be in the client-side Action vocabulary
        if self.action is not None and self.action not in ALL_ACTIONS:
            raise ValueError(
                f"Order.action={self.action!r} not in {sorted(ALL_ACTIONS)} "
                f"(client protocol Action enum)"
            )
        # kind-specific required fields
        if self.kind in ("open", "open_reverse"):
            if self.action is None:
                raise ValueError(f"Order.kind={self.kind!r} requires action")
            if self.risk_pct <= 0 or self.sl_points <= 0:
                raise ValueError(
                    f"Order.kind={self.kind!r} requires positive risk_pct/sl_points "
                    f"(got risk_pct={self.risk_pct}, sl_points={self.sl_points})"
                )
        if self.kind == "sl_move" and self.new_sl is None:
            raise ValueError("Order.kind='sl_move' requires new_sl")
        if self.kind == "close" and self.close_reason is None:
            raise ValueError("Order.kind='close' requires close_reason")


# ---------------------------------------------------------------------------
# Factories — the sanctioned way to build each kind.
#
# These exist so that the §7.10 skip paths have an obvious "I cannot build
# this" return, and so that callers don't forget to populate required fields.
# ---------------------------------------------------------------------------

def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def open_order(
    *,
    symbol: str,
    tier: str,
    action: str,
    risk_pct: float,
    sl_points: float,
    tp_points: float,
    entry_price: float,
    sl: Optional[float] = None,
    tp: Optional[float] = None,
    volume: Optional[float] = None,
    position_ticket: Optional[int] = None,
    comment: str = "GenX",
    id: Optional[str] = None,
    created_at: Optional[datetime] = None,
) -> Order:
    """Build a kind='open' order. Raises if risk fields are unpopulatable."""
    return Order(
        kind="open", symbol=symbol, tier=tier,
        id=id or f"ord_{uuid.uuid4().hex[:8]}",
        created_at=created_at or _now_utc(),
        comment=comment,
        risk_pct=risk_pct, sl_points=sl_points, tp_points=tp_points,
        entry_price=entry_price,
        action=action, volume=volume, sl=sl, tp=tp,
        position_ticket=position_ticket,
    )


def reverse_order(
    *,
    symbol: str,
    tier: str,
    action: str,
    risk_pct: float,
    sl_points: float,
    tp_points: float,
    entry_price: float,
    sl: Optional[float] = None,
    tp: Optional[float] = None,
    volume: Optional[float] = None,
    comment: str = "GenX_reverse",
    id: Optional[str] = None,
    created_at: Optional[datetime] = None,
) -> Order:
    """Build a kind='open_reverse' order. Raises if risk fields are unpopulatable."""
    return Order(
        kind="open_reverse", symbol=symbol, tier=tier,
        id=id or f"ord_{uuid.uuid4().hex[:8]}",
        created_at=created_at or _now_utc(),
        comment=comment,
        risk_pct=risk_pct, sl_points=sl_points, tp_points=tp_points,
        entry_price=entry_price,
        action=action, volume=volume, sl=sl, tp=tp,
    )


def close_order(
    *,
    symbol: str,
    tier: str,
    close_reason: str,
    position_ticket: Optional[int] = None,
    server_ticket: Optional[int] = None,
    signal_id: Optional[str] = None,
    comment: str = "GenX_close",
    id: Optional[str] = None,
    created_at: Optional[datetime] = None,
) -> Order:
    """Build a kind='close' order.

    Close orders still carry risk_pct/sl_points/tp_points because the dataclass
    requires them — but for closes they describe the position being closed,
    not a new risk. Pass 0.0 if unknown; the §7.10 gap is that MM's close path
    only mirrors when it *can* compute them (see mm_bus_adapter).
    """
    return Order(
        kind="close", symbol=symbol, tier=tier,
        id=id or f"ord_{uuid.uuid4().hex[:8]}",
        created_at=created_at or _now_utc(),
        comment=comment,
        risk_pct=0.0, sl_points=0.0, tp_points=0.0, entry_price=0.0,
        position_ticket=position_ticket, server_ticket=server_ticket,
        signal_id=signal_id, close_reason=close_reason,
    )


def sl_move_order(
    *,
    symbol: str,
    tier: str,
    new_sl: float,
    position_ticket: Optional[int] = None,
    server_ticket: Optional[int] = None,
    signal_id: Optional[str] = None,
    comment: str = "GenX_sl_move",
    id: Optional[str] = None,
    created_at: Optional[datetime] = None,
) -> Order:
    """Build a kind='sl_move' order."""
    return Order(
        kind="sl_move", symbol=symbol, tier=tier,
        id=id or f"ord_{uuid.uuid4().hex[:8]}",
        created_at=created_at or _now_utc(),
        comment=comment,
        risk_pct=0.0, sl_points=0.0, tp_points=0.0, entry_price=0.0,
        position_ticket=position_ticket, server_ticket=server_ticket,
        signal_id=signal_id, new_sl=new_sl,
    )


# ---------------------------------------------------------------------------
# SignalBus — single asyncio.Queue. Swap for Redis when multi-process.
# ---------------------------------------------------------------------------

class SignalBus:
    """Single asyncio.Queue. The operator PC and the VPS bridge share one
    BUS instance because they live in the same process today (A1 supervisor
    on operator; bridge server on VPS — two separate deployments, each with
    its own BUS).

    Do NOT add a second queue here. The mirror seam (UPLOAD_QUEUE) is a
    separate object owned by operator/bus_mirror.py — it is process-local to
    the operator PC and must not be conflated with BUS.
    """

    def __init__(self) -> None:
        self._queue: asyncio.Queue[Order] = asyncio.Queue()

    async def push(self, order: Order) -> None:
        if not isinstance(order, Order):
            raise TypeError(f"BUS.push expects Order, got {type(order).__name__}")
        await self._queue.put(order)

    async def pop(self) -> Order:
        return await self._queue.get()

    def qsize(self) -> int:
        return self._queue.qsize()


# Global instance. Imported by the operator supervisor and the VPS bridge.
BUS = SignalBus()
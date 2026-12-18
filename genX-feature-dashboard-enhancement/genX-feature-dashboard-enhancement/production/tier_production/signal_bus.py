"""
signal_bus.py — Async bus between the strategy engine(s) and the bridge server.

Every Order carries a `tier` tag. The bridge server routes each order only
to clients whose session tier matches. Today everything runs on "default";
when multiple engines come online, each publishes with its own tier.

Also carries `risk_pct` + `sl_points`/`tp_points` so clients can size
positions relative to their own equity while keeping server levels
identical for everyone on the same tier.

Usage (from engine adapter):
    from signal_bus import BUS, Order
    order = Order(kind="signal", symbol="GainX 400", action="BUY",
                  sl=83500.0, tp=84200.0, risk_pct=2.0,
                  sl_points=121.92, tier="default")
    await BUS.push(order)
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional, Literal
import uuid


OrderKind = Literal["signal", "close", "sl_move"]


@dataclass
class Order:
    """One instruction from an engine to a set of clients."""

    kind: OrderKind
    symbol: str

    # ----- signal-specific: absolute levels (identical across a tier) -----
    action: Optional[str] = None          # "BUY" | "SELL"
    volume: Optional[float] = None        # server's own volume (informational)
    sl: Optional[float] = None            # absolute SL price level
    tp: Optional[float] = None            # absolute TP price level
    comment: str = "GenX"

    # ----- signal-specific: risk-relative sizing -----
    risk_pct: float = 0.0                 # % of client equity to risk
    sl_points: float = 0.0                # price distance entry → SL
    tp_points: float = 0.0                # price distance entry → TP
    entry_price: float = 0.0              # server's fill (informational)

    # ----- close / sl_move specific -----
    position_ticket: Optional[int] = None
    new_sl: Optional[float] = None
    close_reason: str = "signal"

    # ----- bridge metadata -----
    id: str = field(default_factory=lambda: f"ord_{uuid.uuid4().hex[:8]}")
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    signal_id: Optional[str] = None       # ties close/sl_move to original open
    server_ticket: Optional[int] = None   # server-side ticket (debug)
    target_session: Optional[str] = None  # if set, only this session receives it

    # ----- tier routing -----
    tier: str = "default"                 # clients on this tier receive the order


class SignalBus:
    """Single asyncio.Queue. Swap for Redis pub/sub when multi-process."""

    def __init__(self):
        self._queue: asyncio.Queue[Order] = asyncio.Queue()

    async def push(self, order: Order) -> None:
        await self._queue.put(order)

    async def pop(self) -> Order:
        return await self._queue.get()

    def qsize(self) -> int:
        return self._queue.qsize()


# Global bus instance — engine(s) and bridge_server both import this.
BUS = SignalBus()
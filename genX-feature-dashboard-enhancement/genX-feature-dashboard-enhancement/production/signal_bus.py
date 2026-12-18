"""
signal_bus.py — Core signal/order domain types shared across the bus,
the engine protocol, and the order codec.

The `Order` dataclass is the single source of truth for the wire format:
order_codec.py introspects `dataclasses.fields(Order)` to enforce exactly
19 fields on decode, so any field added here is automatically carried by
the codec.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


# The three legal order kinds. Kept as a frozenset so both the codec and
# any future producer can validate against the same constant.
ORDER_KINDS: frozenset[str] = frozenset({"signal", "close", "sl_move"})

# The two legal sides. `close` orders still carry a side for bookkeeping.
ORDER_SIDES: frozenset[str] = frozenset({"buy", "sell"})


@dataclass
class Order:
    """A single trade intent travelling over the signal bus.

    All 19 fields are required to be present on the wire (the codec
    rejects missing keys), but only `kind`, `symbol`, and `side` are
    semantically mandatory for every kind. The remaining numeric fields
    may legitimately be `None` (e.g. a `close` order has no new SL/TP),
    so their types are `Optional[...]` where that makes sense.

    NOTE: this dataclass is intentionally *mutable*. Tests mutate `kind`
    post-construction to exercise encode-side validation. Validation is
    therefore enforced at encode/decode time in order_codec.py, not in
    __post_init__.
    """

    # --- identity / routing ------------------------------------------------
    kind: str
    symbol: str
    side: str

    # --- requested trade parameters ---------------------------------------
    lot: Optional[float] = None
    sl: Optional[float] = None
    tp: Optional[float] = None

    # --- server-normalized values (post lot-size rounding etc.) -----------
    server_volume: Optional[float] = None
    server_sl: Optional[float] = None
    server_tp: Optional[float] = None

    # --- risk sizing -------------------------------------------------------
    risk_pct: Optional[float] = None
    sl_points: Optional[float] = None
    tp_points: Optional[float] = None

    # --- broker-side identifiers ------------------------------------------
    ticket: Optional[int] = None
    comment: Optional[str] = None
    magic: Optional[int] = None

    # --- audit / lifecycle -------------------------------------------------
    created_at: Optional[datetime] = None
    id: Optional[str] = None
    reason: Optional[str] = None
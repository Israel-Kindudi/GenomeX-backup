# FILE: C:\Users\PC\GenomeX\genx\order_codec.py
# --- BEGIN FILE ---
"""
order_codec.py — encode/decode the tier `Order`. FROZEN.

Enforces the field count on decode: the wire must carry exactly the same
fields the tier `Order` dataclass declares. If the wire has a different set
(extra keys, missing keys), decode raises. This is what makes the
19-field / 18-field distinction a *runtime* check, not just a convention.

The dataclass has 20 fields (see signal_bus.Order). The handoff's "19-field"
phrasing counts the non-defaulted ones differently; what matters is that the
codec and the dataclass agree, and that they both agree on the set of names
below. If you add a field to Order, add it here — and bump
ORDER_SCHEMA_VERSION in protocol_engine.py if the change is breaking.

Do not import MetaTrader5 here. Do not import protocol_engine here (to avoid
a circular import at module load — protocol_engine imports us inside its
functions, not at module top).
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from .signal_bus import Order, ALL_ACTIONS, ALL_ORDER_KINDS
from .shared.time_utils import to_iso_utc, require_aware


# The set of field names the tier Order dataclass declares.
# Keep this in sync with signal_bus.Order. The test_order_field_count test
# in test_signal_bus.py is the other half of the check.
ORDER_FIELDS: frozenset[str] = frozenset((
    "kind",
    "symbol",
    "tier",
    "id",
    "created_at",
    "comment",
    "risk_pct",
    "sl_points",
    "tp_points",
    "entry_price",
    "action",
    "volume",
    "sl",
    "tp",
    "position_ticket",
    "server_ticket",
    "new_sl",
    "close_reason",
    "signal_id",
    "target_session",
))


# ---------------------------------------------------------------------------
# Encode
# ---------------------------------------------------------------------------

def order_to_dict(order: Order) -> dict:
    if not isinstance(order, Order):
        raise TypeError(
            f"order_to_dict expects tier Order, got {type(order).__name__}"
        )
    return {
        "kind": order.kind,
        "symbol": order.symbol,
        "tier": order.tier,
        "id": order.id,
        "created_at": to_iso_utc(order.created_at),
        "comment": order.comment,
        "risk_pct": order.risk_pct,
        "sl_points": order.sl_points,
        "tp_points": order.tp_points,
        "entry_price": order.entry_price,
        "action": order.action,
        "volume": order.volume,
        "sl": order.sl,
        "tp": order.tp,
        "position_ticket": order.position_ticket,
        "server_ticket": order.server_ticket,
        "new_sl": order.new_sl,
        "close_reason": order.close_reason,
        "signal_id": order.signal_id,
        "target_session": order.target_session,
    }


def order_to_json(order: Order) -> str:
    return json.dumps(order_to_dict(order), separators=(",", ":"))


# ---------------------------------------------------------------------------
# Decode
# ---------------------------------------------------------------------------

def _dt_from_wire(raw: Any, *, field_name: str) -> datetime:
    if not isinstance(raw, str):
        raise ValueError(f"Order.{field_name} must be an ISO string, got {raw!r}")
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except Exception as e:
        raise ValueError(f"Order.{field_name} is not ISO 8601: {raw!r}") from e
    return require_aware(dt, field=field_name)


def order_from_dict(data: dict) -> Order:
    if not isinstance(data, dict):
        raise TypeError(f"order_from_dict expects dict, got {type(data).__name__}")

    keys = frozenset(data.keys())
    if keys != ORDER_FIELDS:
        missing = ORDER_FIELDS - keys
        extra = keys - ORDER_FIELDS
        raise ValueError(
            f"Order wire shape mismatch: missing={sorted(missing)}, "
            f"extra={sorted(extra)}"
        )

    kind = data["kind"]
    if kind not in ALL_ORDER_KINDS:
        raise ValueError(f"Order.kind={kind!r} not in {sorted(ALL_ORDER_KINDS)}")
    action = data["action"]
    if action is not None and action not in ALL_ACTIONS:
        raise ValueError(f"Order.action={action!r} not in {sorted(ALL_ACTIONS)}")

    return Order(
        kind=kind,
        symbol=data["symbol"],
        tier=data["tier"],
        id=data["id"],
        created_at=_dt_from_wire(data["created_at"], field_name="created_at"),
        comment=data["comment"],
        risk_pct=float(data["risk_pct"]),
        sl_points=float(data["sl_points"]),
        tp_points=float(data["tp_points"]),
        entry_price=float(data["entry_price"]),
        action=action,
        volume=data["volume"] if data["volume"] is None else float(data["volume"]),
        sl=data["sl"] if data["sl"] is None else float(data["sl"]),
        tp=data["tp"] if data["tp"] is None else float(data["tp"]),
        position_ticket=(
            data["position_ticket"] if data["position_ticket"] is None
            else int(data["position_ticket"])
        ),
        server_ticket=(
            data["server_ticket"] if data["server_ticket"] is None
            else int(data["server_ticket"])
        ),
        new_sl=(
            data["new_sl"] if data["new_sl"] is None
            else float(data["new_sl"])
        ),
        close_reason=data["close_reason"],
        signal_id=data["signal_id"],
        target_session=data["target_session"],
    )


def order_from_json(raw: str) -> Order:
    return order_from_dict(json.loads(raw))
# --- END FILE ---
"""
order_codec.py — JSON codec for the 19-field `Order` from signal_bus.py.

The Order dataclass is the wire contract (§7.4). This module is the single
place that converts Order ↔ JSON-safe dict. Every field must round-trip
losslessly. `created_at` must come back as `datetime`, not `str` (§7.5).

Strictness:
  - `kind` must be one of {"signal", "close", "sl_move"}. Anything else is
    rejected before it can enter the BUS.
  - Unknown fields are rejected on decode (no silent extras). This protects
    the dispatch layer from a wire format drift it doesn't know about.
  - Missing required fields are rejected. Optional fields default per the
    dataclass definition in signal_bus.py.

If Order's field set changes, this file changes in lockstep (§4.Q4).
"""
from __future__ import annotations

import dataclasses
from datetime import datetime, timezone
from typing import Any

from signal_bus import Order

# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #
class OrderCodecError(ValueError):
    """Raised when an Order cannot be encoded or decoded losslessly."""


# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #
VALID_KINDS = frozenset({"signal", "close", "sl_move"})

# Fields that hold datetime values and must be ISO-8601 strings on the wire.
# Update this set in lockstep with Order if more datetimes are added.
_DATETIME_FIELDS = frozenset({"created_at"})


# --------------------------------------------------------------------------- #
# Encode: Order -> dict
# --------------------------------------------------------------------------- #
def encode_order(order: Order) -> dict[str, Any]:
    """
    Serialize an Order to a JSON-safe dict.

    Every field on the dataclass is emitted. Datetime fields become ISO-8601
    strings with explicit UTC offset. No field is ever dropped.
    """
    if not isinstance(order, Order):
        raise OrderCodecError(f"expected Order, got {type(order).__name__}")

    # Guard: kind must be valid before we emit it. A bad kind on the operator
    # side would poison the BUS; fail here, not at dispatch time.
    if order.kind not in VALID_KINDS:
        raise OrderCodecError(
            f"order.kind must be one of {sorted(VALID_KINDS)}, got {order.kind!r}"
        )

    out: dict[str, Any] = {}
    for f in dataclasses.fields(Order):
        value = getattr(order, f.name)
        if f.name in _DATETIME_FIELDS:
            out[f.name] = _encode_dt(f.name, value)
        else:
            out[f.name] = value
    return out


# --------------------------------------------------------------------------- #
# Decode: dict -> Order
# --------------------------------------------------------------------------- #
def decode_order(data: dict[str, Any]) -> Order:
    """
    Deserialize a dict into an Order with strict validation.

    Rules:
      - `data` must be a dict.
      - `kind` must be present and in VALID_KINDS.
      - Every field emitted by encode_order must be present (no silent
        defaults for required fields — defaults are allowed only for fields
        that have them on the Order dataclass itself).
      - Unknown keys are rejected (defensive against wire drift).
      - Datetime fields must be ISO-8601 strings, parsed to aware datetimes.
    """
    if not isinstance(data, dict):
        raise OrderCodecError(f"expected dict, got {type(data).__name__}")

    # 1) Reject unknown keys before touching anything else. This is the
    #    earliest, clearest place to catch a schema mismatch.
    known_fields = {f.name for f in dataclasses.fields(Order)}
    extra = set(data.keys()) - known_fields
    if extra:
        raise OrderCodecError(f"unknown fields in order payload: {sorted(extra)}")

    # 2) kind is the discriminator; validate it first.
    kind = data.get("kind")
    if kind not in VALID_KINDS:
        raise OrderCodecError(
            f"order.kind must be one of {sorted(VALID_KINDS)}, got {kind!r}"
        )

    # 3) Build kwargs. For each field: prefer wire value; fall back to the
    #    dataclass default ONLY if the field declares one. Required fields
    #    without a wire value raise.
    kwargs: dict[str, Any] = {}
    for f in dataclasses.fields(Order):
        if f.name in data:
            raw = data[f.name]
            if f.name in _DATETIME_FIELDS:
                kwargs[f.name] = _decode_dt(f.name, raw)
            else:
                kwargs[f.name] = _coerce_field(f.name, raw, f.type)
        else:
            has_default = (
                f.default is not dataclasses.MISSING
                or f.default_factory is not dataclasses.MISSING  # type: ignore[misc]
            )
            if not has_default:
                raise OrderCodecError(f"missing required field: {f.name!r}")
            # Let the dataclass apply its own default.

    try:
        return Order(**kwargs)
    except TypeError as exc:
        raise OrderCodecError(f"failed to construct Order: {exc}") from exc


# --------------------------------------------------------------------------- #
# Datetime helpers
# --------------------------------------------------------------------------- #
def _encode_dt(name: str, value: Any) -> str:
    if not isinstance(value, datetime):
        raise OrderCodecError(
            f"field {name!r} must be datetime, got {type(value).__name__}"
        )
    if value.tzinfo is None:
        raise OrderCodecError(
            f"field {name!r} must be timezone-aware (got naive datetime)"
        )
    return value.astimezone(timezone.utc).isoformat()


def _decode_dt(name: str, raw: Any) -> datetime:
    if not isinstance(raw, str):
        raise OrderCodecError(
            f"field {name!r} must be ISO-8601 string, got {type(raw).__name__}"
        )
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise OrderCodecError(
            f"field {name!r} is not ISO-8601: {raw!r}"
        ) from exc
    if dt.tzinfo is None:
        raise OrderCodecError(
            f"field {name!r} must include a timezone offset (got naive)"
        )
    return dt.astimezone(timezone.utc)


# --------------------------------------------------------------------------- #
# Primitive coercion
# --------------------------------------------------------------------------- #
def _coerce_field(name: str, raw: Any, expected_type: Any) -> Any:
    """
    Light type check on non-datetime fields. We do not attempt to coerce
    numeric strings to numbers or similar — the producer is responsible for
    emitting correct primitives. This guards against the obvious failures
    (bool where int expected, string where number expected) without
    inventing a permissive parser.
    """
    # `expected_type` from dataclasses.fields is a type object or string.
    # We handle the common cases explicitly; anything exotic falls through.
    if isinstance(expected_type, type):
        if expected_type is int:
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise OrderCodecError(
                    f"field {name!r} must be int, got {type(raw).__name__}"
                )
        elif expected_type is float:
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise OrderCodecError(
                    f"field {name!r} must be number, got {type(raw).__name__}"
                )
            return float(raw)
        elif expected_type is str:
            if not isinstance(raw, str):
                raise OrderCodecError(
                    f"field {name!r} must be str, got {type(raw).__name__}"
                )
    return raw
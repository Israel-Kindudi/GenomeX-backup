"""
action_vocab.py — the §8.Q2 vocabulary, defined once.

This module is the single source of truth for how an Order's `kind` and
`action` map onto the client protocol's `Action` enum. It exists so that
bridge/bus_consumer.py and the engine adapters cannot drift apart.

The engine-side vocabulary is `OrderKind` in signal_bus.py:
    "open", "open_reverse", "close", "sl_move"

The client-side protocol (protocol_client.py) speaks `Action.BUY` / `Action.SELL`
and `CloseMsg` / `SLMoveMsg`. The mapping is:

    kind == "open"         → SignalMsg(Action.BUY or Action.SELL)   [via order.action]
    kind == "open_reverse" → SignalMsg(Action.BUY or Action.SELL)   [via order.action]
    kind == "close"        → CloseMsg(CloseReason mapped from close_reason)
    kind == "sl_move"      → SLMoveMsg(new_sl)

If you add a kind, add its mapping here. Do not add "open"/"close" strings
to the client Action enum — that was the §8.Q2 confusion.
"""

from __future__ import annotations

from typing import Optional

# kind → whether it produces a client SignalMsg (True) or a close/sl_move (False)
KIND_IS_OPEN: dict[str, bool] = {
    "open": True,
    "open_reverse": True,
    "close": False,
    "sl_move": False,
}

# close_reason (engine-side string) → client protocol CloseReason enum name.
# Keep in sync with protocol_client.CloseReason. Anything unknown falls back
# to "signal" — same as the old bridge_server._close_reason_enum.
CLOSE_REASON_MAP: dict[str, str] = {
    "signal": "SIGNAL",
    "target_hit": "TARGET_HIT",
    "sl_hit": "SL_HIT",
    "tp_hit": "TP_HIT",
    "reverse_triggered": "REVERSE_TRIGGERED",
    "symbol_profit_lock": "SYMBOL_PROFIT_LOCK",
    "admin": "ADMIN",
    "license_expired": "LICENSE_EXPIRED",
    "shutdown": "SHUTDOWN",
    # engine-side values added in v2 (see handoff §8.Q1):
    "engine_close": "SIGNAL",
}


def kind_is_open(kind: str) -> bool:
    try:
        return KIND_IS_OPEN[kind]
    except KeyError:
        raise ValueError(f"unknown OrderKind {kind!r}")


def client_close_reason(engine_reason: Optional[str]) -> str:
    """Map an engine-side close_reason to the client protocol enum *name*.

    Returns the enum member name (e.g. "SIGNAL"), not the enum value, so
    callers can do `getattr(CloseReason, name)`. Unknown → "SIGNAL".
    """
    if not engine_reason:
        return "SIGNAL"
    return CLOSE_REASON_MAP.get(engine_reason, "SIGNAL")
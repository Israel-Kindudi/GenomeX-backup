"""
mm_bus_adapter.py — Patch money_management_alpha (or v3) to mirror MT5 orders on the bus.

The MM module keeps running unchanged on the server MT5. We intercept its four
order-sending entry points and, in addition to the real MT5 call, publish a
matching Order on the SignalBus so the bridge server can route it to clients.

Patched entry points:
  - close_position           → close order
  - open_reversed_position   → signal order (tagged REVERSED)
  - modify_position_sl       → sl_move order
  - close_symbol_positions   → one close order per position (via close_position)

Signal-ID tracking:
  Every position opened by the engine or MM is registered in _SERVER_TICKET_TO_SIGNAL.
  When MM later closes or modifies that position, we look up the original signal_id
  and attach it to the outgoing Order. That's how clients know which of their local
  positions to close or move.

Usage (from bridge_server._mm_headless_loop):
    import money_management_alpha as mm
    from mm_bus_adapter import patch_mm_module, set_tier
    set_tier("default")
    patch_mm_module(mm)
    mm.main()
"""

from __future__ import annotations

import asyncio
import time
from typing import Optional

from signal_bus import BUS, Order


# ============================================================
# MODULE-LEVEL STATE
# ============================================================
DEFAULT_TIER: str = "default"

# server_ticket → signal_id
_SERVER_TICKET_TO_SIGNAL: dict[int, str] = {}

# signal_id → server_ticket (reverse lookup, for cleanup)
_SIGNAL_TO_SERVER_TICKET: dict[str, int] = {}


def set_tier(tier: str) -> None:
    """Called by bridge_server before patching, so mirrored orders carry the right tier."""
    global DEFAULT_TIER
    DEFAULT_TIER = tier or "default"


def register_server_ticket(ticket: int, signal_id: str) -> None:
    """Record the mapping from a server-side MT5 ticket to the bus signal id."""
    if not ticket or not signal_id:
        return
    _SERVER_TICKET_TO_SIGNAL[ticket] = signal_id
    _SIGNAL_TO_SERVER_TICKET[signal_id] = ticket


def signal_id_for_ticket(ticket: int) -> Optional[str]:
    return _SERVER_TICKET_TO_SIGNAL.get(ticket)


def ticket_for_signal(signal_id: str) -> Optional[int]:
    return _SIGNAL_TO_SERVER_TICKET.get(signal_id)


def unregister_ticket(ticket: int) -> None:
    sig = _SERVER_TICKET_TO_SIGNAL.pop(ticket, None)
    if sig:
        _SIGNAL_TO_SERVER_TICKET.pop(sig, None)


# ============================================================
# BUS PUSH (sync → async bridge)
# ============================================================
def _push_sync(order: Order) -> None:
    """Push an Order onto the bus from a sync context."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        asyncio.run_coroutine_threadsafe(BUS.push(order), loop)
    else:
        try:
            asyncio.run(BUS.push(order))
        except RuntimeError:
            pass

    target = order.symbol or f"#{order.position_ticket}"
    print(f"[ADAPTER-MM][{order.tier}] bus ← {order.kind} {target} "
          f"(id={order.id}, sig={order.signal_id})")


# ============================================================
# PATCH FUNCTION
# ============================================================
def patch_mm_module(mm) -> None:
    """
    Patch the MM module's order-sending functions so every order is mirrored
    onto the bus, while still executing on the server MT5.
    """
    print(f"[ADAPTER-MM] Patching {mm.__name__} → bus mirror mode "
          f"(tier={DEFAULT_TIER})")

    # ---- close_position -------------------------------------------
    original_close = mm.close_position

    def patched_close_position(pos, reason="unknown", was_reversed=False, record=True):
        sig_id = signal_id_for_ticket(pos.ticket)

        order = Order(
            kind="close",
            symbol=getattr(pos, "symbol", ""),
            position_ticket=pos.ticket,
            close_reason=str(reason),
            signal_id=sig_id,
            server_ticket=pos.ticket,
            tier=DEFAULT_TIER,
        )
        _push_sync(order)

        # Run the original — executes on server MT5 + records analytics
        result = original_close(pos, reason=reason,
                                was_reversed=was_reversed, record=record)

        # If the close succeeded, clean up our ticket map
        if isinstance(result, tuple) and result and result[0]:
            unregister_ticket(pos.ticket)

        return result

    mm.close_position = patched_close_position

    # ---- open_reversed_position -----------------------------------
    original_open_rev = mm.open_reversed_position

    def patched_open_reversed_position(original_pos):
        # Run the original first so the reverse actually opens on the server MT5
        ok, msg = original_open_rev(original_pos)
        if not ok:
            return ok, msg

        import MetaTrader5 as mt5

        reverse_magic = (getattr(original_pos, "magic", 0) or 0) + 999
        positions = mt5.positions_get(symbol=original_pos.symbol) or ()
        candidates = [p for p in positions if p.magic == reverse_magic]
        server_ticket = candidates[-1].ticket if candidates else None

        # Determine side
        new_action = ("SELL" if original_pos.type == mt5.ORDER_TYPE_BUY else "BUY")

        # Build the mirror order
        info = mt5.symbol_info(original_pos.symbol)
        digits = info.digits if info else 2

        sl = 0.0
        tp = 0.0
        risk_pct = 0.0
        sl_points = 0.0
        tp_points = 0.0
        entry_price = 0.0
        volume = float(original_pos.volume)

        if server_ticket is not None:
            real = mt5.positions_get(ticket=server_ticket)
            if real:
                p = real[0]
                sl = p.sl
                tp = p.tp
                entry_price = p.price_open
                sl_points = abs(p.price_open - sl) if sl > 0 else 0.0
                tp_points = abs(tp - p.price_open) if tp > 0 else 0.0

                acc = mt5.account_info()
                if info and acc and info.trade_tick_size and info.trade_tick_value:
                    ticks = sl_points / info.trade_tick_size
                    risk_money = ticks * info.trade_tick_value * volume
                    risk_pct = (risk_money / acc.equity * 100.0) if acc.equity else 0.0

        order = Order(
            kind="signal",
            symbol=original_pos.symbol,
            action=new_action,
            volume=volume,
            sl=sl,
            tp=tp,
            comment="REVERSED",
            risk_pct=round(risk_pct, 4),
            sl_points=round(sl_points, 6),
            tp_points=round(tp_points, 6),
            entry_price=round(entry_price, digits),
            tier=DEFAULT_TIER,
        )

        if server_ticket is not None:
            register_server_ticket(server_ticket, order.id)

        _push_sync(order)
        return ok, msg

    mm.open_reversed_position = patched_open_reversed_position

    # ---- modify_position_sl ---------------------------------------
    original_sl = mm.modify_position_sl

    def patched_modify_position_sl(pos, new_sl):
        sig_id = signal_id_for_ticket(pos.ticket)

        order = Order(
            kind="sl_move",
            symbol=getattr(pos, "symbol", ""),
            position_ticket=pos.ticket,
            new_sl=new_sl,
            signal_id=sig_id,
            server_ticket=pos.ticket,
            tier=DEFAULT_TIER,
        )
        _push_sync(order)

        return original_sl(pos, new_sl)

    mm.modify_position_sl = patched_modify_position_sl

    # ---- close_symbol_positions -----------------------------------
    # This function internally calls close_position for each ticket,
    # which is already patched. So just call the original — each individual
    # close will emit its own Order with the correct signal_id.
    original_close_sym = mm.close_symbol_positions

    def patched_close_symbol_positions(symbol, reason="symbol_profit_lock"):
        return original_close_sym(symbol, reason=reason)

    mm.close_symbol_positions = patched_close_symbol_positions

    print("[ADAPTER-MM] Patches applied.")
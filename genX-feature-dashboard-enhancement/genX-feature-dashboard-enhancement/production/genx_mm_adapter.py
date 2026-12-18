"""
genx_mm_adapter.py — Redirect money_management_pro_v3 through the bus.

The money management module handles:
  - break-even + profit-lock SL moves
  - reverse-on-loss (close + open opposite)
  - symbol profit locks (close symbol basket)
  - global target (close all natives)

All of those emit MT5 orders we need to route through the bridge.

Usage:
    import money_management_pro_v3 as mm
    from genx_mm_adapter import patch_mm_module
    patch_mm_module(mm)
"""

from __future__ import annotations

import asyncio
from typing import Any

from signal_bus import BUS, Order


# ============================================================
# Helpers (sync → async bridge)
# ============================================================
def _push(order: Order):
    """Push an Order from any context (sync or async)."""
    loop = asyncio.get_event_loop()
    if loop.is_running():
        asyncio.run_coroutine_threadsafe(BUS.push(order), loop)
    else:
        loop.run_until_complete(BUS.push(order))


def _push_signal(symbol: str, action: str, volume: float,
                 sl: float, tp: float, comment: str = "GenX"):
    o = Order(
        kind="signal", symbol=symbol, action=action.upper(),
        volume=volume, sl=sl, tp=tp, comment=comment,
    )
    _push(o)
    return o


def _push_close(ticket: int, reason: str):
    o = Order(kind="close", symbol="", position_ticket=ticket, close_reason=reason)
    _push(o)
    return o


def _push_sl_move(ticket: int, new_sl: float):
    o = Order(kind="sl_move", symbol="", position_ticket=ticket, new_sl=new_sl)
    _push(o)
    return o


# ============================================================
# Patches
# ============================================================
def patch_mm_module(mm):
    """
    Patch money_management_pro_v3's MT5-calling functions to push to the bus.
    The module keeps running its logic — it just doesn't send orders directly.
    """

    # --- close_position: the single choke point for all closes ---
    def patched_close_position(pos, reason="unknown", was_reversed=False, record=True):
        _push_close(pos.ticket, reason)
        if record:
            try:
                mm.record_trade(pos, reason, was_reversed=was_reversed)
            except Exception as e:
                print(f"[ADAPTER-MM] record_trade failed: {e}")
        return True, 10009, "queued"

    mm.close_position = patched_close_position

    # --- open_reversed_position: closing already routed via close_position above
    #     but the new reverse order itself needs to go through the bus ---
    def patched_open_reversed_position(original_pos):
        # Replicate the pricing logic from the original, then push to bus
        symbol = original_pos.symbol
        info = mm.mt5.symbol_info(symbol)
        if info is None:
            return False, "no symbol info"

        new_type = ("SELL" if original_pos.type == mm.mt5.ORDER_TYPE_BUY else "BUY")
        tick = mm.mt5.symbol_info_tick(symbol)
        if tick is None:
            return False, "no tick"

        price = tick.bid if new_type == "SELL" else tick.ask

        # SL: original entry
        sl = round(original_pos.price_open, info.digits)

        # TP: reverse_tp_pct × target, converted to price
        target = mm.STATE.get("target_amount", 0.0)
        tp_money = target * (mm.CONFIG["REVERSE_TP_PERCENT"] / 100.0)
        contract_size = info.trade_contract_size or 1.0
        volume = original_pos.volume
        tp_distance = tp_money / (volume * contract_size) if (volume * contract_size) > 0 else 0

        if new_type == "BUY":
            tp = round(price + tp_distance, info.digits)
            if sl >= price:
                sl = round(price - 10 * info.point, info.digits)
            if tp <= price:
                tp = round(price + 10 * info.point, info.digits)
        else:
            tp = round(price - tp_distance, info.digits)
            if sl <= price:
                sl = round(price + 10 * info.point, info.digits)
            if tp >= price:
                tp = round(price - 10 * info.point, info.digits)

        o = _push_signal(
            symbol=symbol,
            action=new_type,
            volume=volume,
            sl=sl, tp=tp,
            comment="REVERSED",
        )

        # Update the MM's own counters so its dashboard reflects reality
        mm.STATE["reversed_count"] += 1
        mm.STATE["reversed_tickets"].add(original_pos.ticket)

        msg = f"Reversed {symbol}: {new_type} {volume:.2f} @ {price} SL {sl} TP {tp}"
        mm.STATE["log"].append(f"⟲ {msg}")
        print(f"[ADAPTER-MM] {msg}")

        return True, msg

    mm.open_reversed_position = patched_open_reversed_position

    # --- modify_position_sl: route through bus ---
    def patched_modify_position_sl(pos, new_sl):
        info = mm.mt5.symbol_info(pos.symbol)
        if info is None:
            return False, None, "no symbol info"
        new_sl = round(new_sl, info.digits)
        _push_sl_move(pos.ticket, new_sl)
        # Update local state immediately so the MM's dashboard stays in sync
        # (it doesn't hold real MT5 positions anyway in bridge mode)
        print(f"[ADAPTER-MM] SL move queued #{pos.ticket} → {new_sl}")
        return True, 10009, "queued"

    mm.modify_position_sl = patched_modify_position_sl

    print("[ADAPTER-MM] money_management_pro_v3 patched → bus mode")
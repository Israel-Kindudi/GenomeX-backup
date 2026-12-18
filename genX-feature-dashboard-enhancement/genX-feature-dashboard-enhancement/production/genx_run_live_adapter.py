"""
genx_run_live_adapter.py — Redirect LiveTradingEngine's MT5 calls through the bus.

Instead of sending orders to MT5 directly, run_live will enqueue them on the
SignalBus. The bridge_server picks them up and broadcasts to clients.

Usage:
    from genx_run_live_adapter import patch_live_engine
    engine = LiveTradingEngine(...)
    patch_live_engine(engine)
    # Now engine.run_cycle() emits to the bus instead of hitting MT5.
"""

from __future__ import annotations

import asyncio
from typing import Any

from signal_bus import BUS, Order


# ============================================================
# Helpers
# ============================================================
def _push_signal(symbol: str, action: str, volume: float,
                 sl: float, tp: float, comment: str = "GenX"):
    """Enqueue a signal from a sync context."""
    order = Order(
        kind="signal",
        symbol=symbol,
        action=action.upper(),
        volume=volume,
        sl=sl,
        tp=tp,
        comment=comment,
    )
    # Fire-and-forget onto the running event loop
    loop = asyncio.get_event_loop()
    if loop.is_running():
        asyncio.run_coroutine_threadsafe(BUS.push(order), loop)
    else:
        loop.run_until_complete(BUS.push(order))
    print(f"[ADAPTER-LIVE] queued {action} {symbol} vol={volume} (id={order.id})")


def _push_close(ticket: int, reason: str = "signal"):
    order = Order(
        kind="close",
        symbol="",             # filled in by the client from ticket
        position_ticket=ticket,
        close_reason=reason,
    )
    loop = asyncio.get_event_loop()
    if loop.is_running():
        asyncio.run_coroutine_threadsafe(BUS.push(order), loop)
    else:
        loop.run_until_complete(BUS.push(order))
    print(f"[ADAPTER-LIVE] queued close ticket={ticket} reason={reason}")


# ============================================================
# Monkey-patches
# ============================================================
def patch_live_engine(engine):
    """
    Patch a LiveTradingEngine instance so its orders go to the bus.
    The engine still tracks positions and P&L internally — it just doesn't
    talk to MT5 anymore.
    """

    # --- patch _send_mt5_order ---
    original_send = engine._send_mt5_order

    def patched_send(symbol, action, lot, sl, tp, comment):
        _push_signal(symbol, action, lot, sl, tp, comment=comment)
        # Return shape expected by LiveTradingEngine:
        #   (success: bool, msg: str, order_id: int | None)
        # We hand back a synthetic order id so the engine can track it.
        fake_ticket = abs(hash((symbol, action, lot, sl, tp))) % 1_000_000_000
        return True, "queued to bus", fake_ticket

    engine._send_mt5_order = patched_send

    # --- patch close_position: keep the bookkeeping, skip MT5 close ---
    original_close = engine.close_position

    def patched_close(key, exit_price=None):
        # Let the original do the position_count, strategy_positions,
        # trade_log updates. But its MT5 branch calls
        # self.conn.close_position(...) — we need to intercept that.
        pos = engine.open_positions.get(key)
        if pos and pos.get("ticket"):
            _push_close(pos["ticket"], reason="signal")
            # Monkey-patch the connector's close_position to a no-op for
            # the duration of this call so the engine doesn't try to send
            # to MT5 itself.
            original_conn_close = engine.conn.close_position
            engine.conn.close_position = lambda *a, **kw: {
                "success": True, "order_id": 0, "price": 0.0
            }
            try:
                return original_close(key, exit_price)
            finally:
                engine.conn.close_position = original_conn_close
        return original_close(key, exit_price)

    engine.close_position = patched_close

    # --- patch _update_stop_loss: pushes SL move to bus ---
    original_sl = engine._update_stop_loss

    def patched_sl(ticket, new_sl):
        order = Order(
            kind="sl_move",
            symbol="",
            position_ticket=ticket,
            new_sl=new_sl,
        )
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.run_coroutine_threadsafe(BUS.push(order), loop)
        else:
            loop.run_until_complete(BUS.push(order))
        print(f"[ADAPTER-LIVE] queued SL move ticket={ticket} → {new_sl}")
        return True

    engine._update_stop_loss = patched_sl

    print("[ADAPTER-LIVE] LiveTradingEngine patched → bus mode")
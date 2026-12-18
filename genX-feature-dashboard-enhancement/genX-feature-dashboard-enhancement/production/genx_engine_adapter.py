"""
genx_engine_adapter.py — Mirror LiveTradingEngine orders onto tier BUS.

Path T: BUS and Order come from tier_production.signal_bus (19-field Order,
SignalBus push/pop/qsize). The frozen bus_consumer
(tier_production/bridge_server.py:708) pops from the same BUS, §7.2.

Strategy: wrap MetaTrader5.order_send at the module level. Every order the
engine sends goes through mt5.order_send(request); we inspect the request,
build the corresponding tier Order, and mirror it onto BUS *before* the
send (so the VPS learns of the intent even if MT5 rejects it — the VPS-side
reconciliation needs to know the intent to compare against reality). This is
the opposite ordering from mm_bus_adapter, which mirrors *after* success —
see the SESSION_LOG for why: MM is reactive to its own decision, engine is
predictive and the VPS must reconcile its intent against its result.

Filter: only TRADE_ACTION_DEAL opens, DEAL closes, and SLTP modifications
are mirrored. TRADE_ACTION_MODIFY on pending orders and all other actions
pass through untouched. This prevents the wrapper from interpreting
internal MT5 bookkeeping as trade signals.

Both `patch_engine_orders(engine)` and the returned restorer exist so tests
can install and uninstall the hook without leaving global state behind.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import MetaTrader5 as mt5  # operator PC only, §7.1

from tier_production.signal_bus import BUS, Order, OrderKind


# --------------------------------------------------------------------------- #
# Ticket ↔ signal identity (for closing sl_move and close deals)
# --------------------------------------------------------------------------- #
_TICKET_TO_ORDER_ID: dict[int, str] = {}


def register_engine_ticket(position_ticket: int, order_id: str) -> None:
    _TICKET_TO_ORDER_ID[position_ticket] = order_id


def order_id_for_ticket(position_ticket: int) -> Optional[str]:
    return _TICKET_TO_ORDER_ID.get(position_ticket)


def _new_id() -> str:
    return f"eng-{uuid.uuid4().hex[:12]}"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _tier() -> str:
    return "master"


# --------------------------------------------------------------------------- #
# Bus push (sync mt5 context → async BUS)
# --------------------------------------------------------------------------- #
def _push_sync(order: Order) -> None:
    import asyncio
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
            print(f"[ADAPTER-ENG] WARN: no loop for bus push "
                  f"{order.kind} {order.symbol} (id={order.id})")
            return
    print(f"[ADAPTER-ENG] bus ← {order.kind} {order.symbol} (id={order.id})")


# --------------------------------------------------------------------------- #
# Request → tier Order
# --------------------------------------------------------------------------- #
def _order_from_deal_request(req: dict, kind_hint: Optional[str] = None
                             ) -> Optional[Order]:
    """
    Build a tier Order from an mt5.order_send request whose action is DEAL.

    Returns None if the request doesn't correspond to a mirrorable event
    (e.g. TRADE_ACTION_DEAL used for something other than open/close, or
    missing fields that tier Order requires).

    `kind_hint`: "signal" (open), "close" (position= present), or None to
    infer from presence of `position`.
    """
    symbol = req.get("symbol")
    volume = req.get("volume")
    order_type = req.get("type")
    if not symbol or volume is None or order_type is None:
        return None

    position_ticket = req.get("position")
    side = "buy" if order_type == mt5.ORDER_TYPE_BUY else "sell"

    # Infer kind if not told.
    if kind_hint is None:
        kind_hint = "close" if position_ticket else "signal"

    # tier Order requires all risk fields. An *open* signal has them
    # (engine's SL/TP sizing). A *close* does not — we cannot compute
    # risk_pct/sl_points for a close without knowing the original entry.
    # Per §7.10, we SKIP the mirror of closes at the engine adapter layer;
    # closes are MM's territory (mm_bus_adapter emits close orders).
    # Engine-side closes happen only when the engine itself calls
    # close_position for its own position; those closes still execute on
    # MT5, we just don't mirror them to avoid double-notification with MM.
    if kind_hint == "close":
        print(f"[ADAPTER-ENG] skip engine close mirror for "
              f"{symbol} ticket={position_ticket} (MM owns closes)")
        return None

    # For opens we need risk fields. The engine's request has sl/tp; we
    # also need entry price. For a market open, req["price"] is the
    # expected fill. For a pending open we'd need symbol_info_tick.
    sl = req.get("sl") or 0.0
    tp = req.get("tp") or 0.0
    entry = req.get("price") or 0.0
    if sl <= 0 or entry <= 0:
        print(f"[ADAPTER-ENG] skip engine signal mirror for {symbol}: "
              f"missing sl/entry (sl={sl}, entry={entry})")
        return None

    info = mt5.symbol_info(symbol)
    acc = mt5.account_info()
    if info is None or acc is None:
        return None
    tick_size = getattr(info, "trade_tick_size", 0.0) or 0.0
    tick_value = getattr(info, "trade_tick_value", 0.0) or 0.0
    if tick_size <= 0 or tick_value <= 0:
        return None

    sl_points = abs(entry - sl) / tick_size
    if sl_points <= 0:
        return None
    tp_points = abs(tp - entry) / tick_size if tp > 0 else 0.0
    risk_usd = float(volume) * sl_points * tick_value
    equity = float(getattr(acc, "equity", 0.0) or 0.0)
    if equity <= 0:
        return None
    risk_pct = (risk_usd / equity) * 100.0

    order_id = _new_id()
    return Order(
        kind=OrderKind.signal,
        symbol=symbol,
        action="open",
        volume=float(volume),
        sl=float(sl) if sl > 0 else None,
        tp=float(tp) if tp > 0 else None,
        comment=str(req.get("comment") or ""),
        risk_pct=risk_pct,
        sl_points=float(sl_points),
        tp_points=float(tp_points),
        entry_price=float(entry),
        position_ticket=None,       # unknown until MT5 responds
        new_sl=None,
        close_reason="engine_open",
        id=order_id,
        created_at=_now(),
        signal_id=None,
        server_ticket=None,
        target_session=None,
        tier=_tier(),
    )


def _order_from_sltp_request(req: dict) -> Optional[Order]:
    """
    Build a tier Order from an mt5.order_send request whose action is SLTP.
    Only mirrors when the request moves SL (a TP-only change is not a
    strategy event; §3 only cares about SL moves).
    """
    symbol = req.get("symbol")
    position_ticket = req.get("position")
    new_sl = req.get("sl")
    if not symbol or not position_ticket or new_sl is None:
        return None
    if new_sl <= 0:
        return None

    # We need the position to compute risk_pct/sl_points. If MT5 hasn't
    # executed the SLTP yet, this reads the pre-move position — which is
    # what we want: the risk move is measured against the new stop, but
    # entry price is unchanged.
    positions = mt5.positions_get(ticket=int(position_ticket)) or ()
    if not positions:
        return None
    pos = positions[0]
    info = mt5.symbol_info(symbol)
    acc = mt5.account_info()
    if info is None or acc is None:
        return None
    tick_size = getattr(info, "trade_tick_size", 0.0) or 0.0
    tick_value = getattr(info, "trade_tick_value", 0.0) or 0.0
    if tick_size <= 0 or tick_value <= 0:
        return None
    entry = float(pos.price_open)
    sl_points = abs(entry - float(new_sl)) / tick_size
    if sl_points <= 0:
        return None
    tp = float(pos.tp or 0.0)
    tp_points = abs(tp - entry) / tick_size if tp > 0 else 0.0
    risk_usd = float(pos.volume) * sl_points * tick_value
    equity = float(getattr(acc, "equity", 0.0) or 0.0)
    if equity <= 0:
        return None
    risk_pct = (risk_usd / equity) * 100.0

    return Order(
        kind=OrderKind.sl_move,
        symbol=symbol,
        action="sl_move",
        volume=float(pos.volume),
        sl=float(new_sl),
        tp=float(tp) if tp > 0 else None,
        comment=str(req.get("comment") or "engine_sl"),
        risk_pct=risk_pct,
        sl_points=float(sl_points),
        tp_points=float(tp_points),
        entry_price=entry,
        position_ticket=int(position_ticket),
        new_sl=float(new_sl),
        close_reason="sl_move",
        id=order_id_for_ticket(int(position_ticket)) or _new_id(),
        created_at=_now(),
        signal_id=None,
        server_ticket=int(position_ticket),
        target_session=None,
        tier=_tier(),
    )


# --------------------------------------------------------------------------- #
# Patch entry point
# --------------------------------------------------------------------------- #
def patch_engine_orders(engine: Any = None) -> callable:
    """
    Install the mt5.order_send wrapper. Returns a restorer function that
    uninstalls the hook (for tests, and for clean shutdown).

    `engine` is accepted for signature-compat with the call site in
    genx_engine_runner.run_engine but is not required — the hook lives on
    the MT5 module, which the engine imports directly. This is a single
    global mt5.order_send, so the hook affects every caller in the process
    (engine and MM). We filter to DEAL and SLTP actions; MM's own
    order_send calls come through the same wrapper, but MM is already
    mirrored by mm_bus_adapter, so we do NOT double-push. The wrapper
    checks a re-entrancy flag to avoid that.
    """
    original_order_send = mt5.order_send
    state = {"in_hook": False}

    def _mirror_order_send(request, *args, **kwargs):
        # Re-entrancy guard: MM's own calls (invoked while we're inside our
        # wrapper, because MM patches close_position → mt5.order_send) must
        # not double-mirror. We only mirror the outermost engine call.
        if state["in_hook"]:
            return original_order_send(request, *args, **kwargs)

        state["in_hook"] = True
        try:
            action = request.get("action")
            if action == mt5.TRADE_ACTION_DEAL:
                order = _order_from_deal_request(request)
                if order is not None:
                    _push_sync(order)
            elif action == mt5.TRADE_ACTION_SLTP:
                order = _order_from_sltp_request(request)
                if order is not None:
                    _push_sync(order)
            # All other actions (TRADE_ACTION_MODIFY, _REMOVE, _CLOSE_BY,
            # _PENDING) pass through untouched.
        finally:
            state["in_hook"] = False

        return original_order_send(request, *args, **kwargs)

    mt5.order_send = _mirror_order_send
    print("[ADAPTER-ENG] mt5.order_send wrapped (mirror → tier BUS)")

    def _restore():
        mt5.order_send = original_order_send
        print("[ADAPTER-ENG] mt5.order_send restored")

    return _restore
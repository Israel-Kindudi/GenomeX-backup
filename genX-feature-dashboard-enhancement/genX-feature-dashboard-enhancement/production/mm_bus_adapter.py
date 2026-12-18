"""
mm_bus_adapter.py — Patch money_management_alpha (imported as
money_management_pro_v3 via the compat shim) so its MT5 order calls are ALSO
mirrored onto the SignalBus as 19-field tier Orders.

Runs on the OPERATOR PC (§7.1). MM executes unchanged on the master MT5;
every order it sends is also pushed onto BUS with the tier Order shape
(tier_production/signal_bus.py, §6), so engine_uploader.py can relay it to
the VPS without shape translation.

Path T (§7.2 amendment: tier_production/ is canonical):
  - Order is tier_production.signal_bus.Order: 19 fields, OrderKind enum,
    non-optional id / created_at / tier / comment / close_reason /
    risk_pct / sl_points / tp_points / entry_price.
  - SignalBus is tier_production.signal_bus.SignalBus: push/pop/qsize.
  - bus_consumer (tier_production/bridge_server.py:708) is the frozen
    consumer (§7.2). We push; it pops. We never pop.

§7.10 (reject, don't oversize):
  A mirrored Order is pushed only if every non-optional field can be
  populated. If MM cannot compute sl_points / risk_pct / entry_price for a
  given call (e.g. close with no SL, missing tick metadata), the adapter
  logs and skips the BUS push. The local MT5 call still executes — the
  adapter is a mirror, not a gate. The VPS simply never sees the order,
  which is the correct failure mode: no wire event with missing risk data.

§3.2 (reversal fix): reversed positions populate risk_pct / sl_points /
  tp_points BEFORE push. _compute_risk_fields uses tier Order's
  non-optional contract to force this — a reversal with no SL cannot be
  pushed at all.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

# Path T: tier is canonical. These resolve to the 19-field tier Order and
# the SignalBus with push/pop/qsize.
from tier_production.signal_bus import BUS, Order, OrderKind


# --------------------------------------------------------------------------- #
# Ticket ↔ signal identity
# --------------------------------------------------------------------------- #
# The tier Order carries both `position_ticket` (MT5 position) and `id`
# (wire signal identity). MM's own close/sl_move functions receive a raw
# position object; we need the signal `id` from the original entry so the
# VPS can correlate close/sl_move with the original signal.
_TICKET_TO_ORDER_ID: dict[int, str] = {}


def register_server_ticket(position_ticket: int, order_id: str) -> None:
    _TICKET_TO_ORDER_ID[position_ticket] = order_id


def order_id_for_ticket(position_ticket: int) -> Optional[str]:
    return _TICKET_TO_ORDER_ID.get(position_ticket)


def _new_id() -> str:
    return f"mm-{uuid.uuid4().hex[:12]}"


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- #
# Sync → async BUS bridge
# --------------------------------------------------------------------------- #
def _push_sync(order: Order) -> None:
    """Push an Order from a sync MM context onto the async BUS."""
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
            print(f"[ADAPTER-MM] WARN: no loop for bus push {order.kind} "
                  f"{order.symbol} (id={order.id})")
            return

    print(f"[ADAPTER-MM] bus ← {order.kind} {order.symbol} "
          f"(id={order.id}, ticket={order.position_ticket})")


# --------------------------------------------------------------------------- #
# Tier Order construction helpers
# --------------------------------------------------------------------------- #
def _tier() -> str:
    """
    Session tier. The tier string routes on the VPS (per-client dashboards vs
    master landing). The operator PC's master orders belong to the master
    landing feed. If a target_session is later needed for a client-routed
    order, that is a Step-6 addition — default 'master' is the honest value
    for orders emitted by the operator's own MM.
    """
    return "master"


def _compute_risk_fields(
    position_ticket: int,
    symbol: str,
    sl: float,
    tp: float,
    volume: float,
) -> Optional[tuple[float, float, float, float]]:
    """
    Return (risk_pct, sl_points, tp_points, entry_price) or None.

    All four must be computable for a tier Order to be pushable (they are
    non-optional on the dataclass). None means: do not push, log, let the
    local MT5 call proceed — §7.10.

    Uses MT5 per-symbol tick metadata and current account equity. Requires
    a live SL (sl > 0); a close/sl_move with no SL cannot produce
    risk_pct/sl_points and therefore cannot be mirrored under Path T.
    """
    try:
        import MetaTrader5 as mt5
    except Exception:
        return None

    if sl is None or sl <= 0:
        return None

    info = mt5.symbol_info(symbol)
    acc = mt5.account_info()
    if info is None or acc is None:
        return None

    tick_size = getattr(info, "trade_tick_size", 0.0) or 0.0
    tick_value = getattr(info, "trade_tick_value", 0.0) or 0.0
    if tick_size <= 0 or tick_value <= 0:
        return None

    positions = mt5.positions_get(ticket=position_ticket) or ()
    if not positions:
        return None
    entry = float(positions[0].price_open)

    sl_points = abs(entry - sl) / tick_size
    if sl_points <= 0:
        return None
    tp_points = abs(tp - entry) / tick_size if (tp and tp > 0) else 0.0

    risk_usd = volume * sl_points * tick_value
    equity = float(getattr(acc, "equity", 0.0) or 0.0)
    if equity <= 0:
        return None
    risk_pct = (risk_usd / equity) * 100.0

    return risk_pct, float(sl_points), float(tp_points), entry


# --------------------------------------------------------------------------- #
# Patch entry point
# --------------------------------------------------------------------------- #
def patch_mm_module(mm: Any) -> None:
    """Monkey-patch MM's order functions to mirror them onto tier BUS."""

    print("[ADAPTER-MM] Patching MM → tier BUS mirror (Path T)")

    # ----------------------------------------------------------------- #
    # close_position
    # ----------------------------------------------------------------- #
    original_close = mm.close_position

    def patched_close_position(pos, reason="unknown", was_reversed=False, record=True):
        ok, rc, cm = original_close(
            pos, reason=reason, was_reversed=was_reversed, record=record
        )
        # Push only on success. A failed MT5 close that we still mirrored
        # would tell the VPS a position closed when it hasn't — catastrophic
        # desync. Only mirror what actually happened.
        if not ok:
            return ok, rc, cm

        entry_price = float(pos.price_open)
        risk_bundle = _compute_risk_fields(
            position_ticket=int(pos.ticket),
            symbol=pos.symbol,
            sl=float(pos.sl or 0.0),
            tp=float(pos.tp or 0.0),
            volume=float(pos.volume),
        )
        if risk_bundle is None:
            # §7.10 — do not push an order with missing non-optional risk
            # fields. The local MT5 close succeeded; the VPS just won't see
            # this one. Log loudly so it isn't silent.
            print(f"[ADAPTER-MM] SKIP close push for {pos.symbol} "
                  f"#{pos.ticket}: cannot compute risk fields (no SL)")
            return ok, rc, cm

        risk_pct, sl_points, tp_points, entry_price = risk_bundle
        order = Order(
            kind=OrderKind.close,
            symbol=pos.symbol,
            action="close",
            volume=float(pos.volume),
            sl=None,
            tp=None,
            comment=str(reason) if reason else "",
            risk_pct=risk_pct,
            sl_points=sl_points,
            tp_points=tp_points,
            entry_price=entry_price,
            position_ticket=int(pos.ticket),
            new_sl=None,
            close_reason=str(reason) if reason else "unknown",
            id=order_id_for_ticket(int(pos.ticket)) or _new_id(),
            created_at=_now(),
            signal_id=None,
            server_ticket=int(pos.ticket),
            target_session=None,
            tier=_tier(),
        )
        _push_sync(order)
        return ok, rc, cm

    mm.close_position = patched_close_position

    # ----------------------------------------------------------------- #
    # open_reversed_position
    # ----------------------------------------------------------------- #
    original_open_rev = mm.open_reversed_position

    def patched_open_reversed_position(original_pos):
        ok, msg = original_open_rev(original_pos)
        if not ok:
            return ok, msg

        # Locate the freshly opened reverse position by magic+999.
        import MetaTrader5 as mt5
        reverse_magic = (getattr(original_pos, "magic", 0) or 0) + 999
        positions = mt5.positions_get(symbol=original_pos.symbol) or ()
        candidates = [p for p in positions if p.magic == reverse_magic]
        if not candidates:
            print(f"[ADAPTER-MM] WARN: reversal opened on {original_pos.symbol} "
                  f"but reverse ticket not found (magic={reverse_magic})")
            return ok, msg

        rev = candidates[-1]

        # §3.2 — populate risk_pct / sl_points / tp_points BEFORE push.
        # If they can't be computed, we do NOT push (tier Order is
        # non-optional on these).
        risk_bundle = _compute_risk_fields(
            position_ticket=int(rev.ticket),
            symbol=rev.symbol,
            sl=float(rev.sl or 0.0),
            tp=float(rev.tp or 0.0),
            volume=float(rev.volume),
        )
        if risk_bundle is None:
            print(f"[ADAPTER-MM] SKIP reverse-signal push for {rev.symbol} "
                  f"#{rev.ticket}: cannot compute risk fields (§3.2)")
            return ok, msg

        risk_pct, sl_points, tp_points, entry_price = risk_bundle

        new_order_id = _new_id()
        order = Order(
            kind=OrderKind.signal,
            symbol=rev.symbol,
            action="open_reverse",
            volume=float(rev.volume),
            sl=float(rev.sl) if rev.sl and rev.sl > 0 else None,
            tp=float(rev.tp) if rev.tp and rev.tp > 0 else None,
            comment="REVERSED",
            risk_pct=risk_pct,
            sl_points=sl_points,
            tp_points=tp_points,
            entry_price=entry_price,
            position_ticket=int(rev.ticket),
            new_sl=None,
            close_reason="reverse_open",
            id=new_order_id,
            created_at=_now(),
            signal_id=None,
            server_ticket=int(rev.ticket),
            target_session=None,
            tier=_tier(),
        )
        register_server_ticket(int(rev.ticket), new_order_id)
        _push_sync(order)
        return ok, msg

    mm.open_reversed_position = patched_open_reversed_position

    # ----------------------------------------------------------------- #
    # modify_position_sl
    # ----------------------------------------------------------------- #
    original_sl = mm.modify_position_sl

    def patched_modify_position_sl(pos, new_sl):
        ok, rc, cm = original_sl(pos, new_sl)
        if not ok:
            return ok, rc, cm

        # sl_move with no SL on the position is legal (moving to a stop).
        # But tier Order requires risk_pct/sl_points/tp_points — meaning we
        # need to know the position's *effective* risk after the move.
        # Compute from new_sl as the new protective stop.
        risk_bundle = _compute_risk_fields(
            position_ticket=int(pos.ticket),
            symbol=pos.symbol,
            sl=float(new_sl),
            tp=float(pos.tp or 0.0),
            volume=float(pos.volume),
        )
        if risk_bundle is None:
            print(f"[ADAPTER-MM] SKIP sl_move push for {pos.symbol} "
                  f"#{pos.ticket}: cannot compute risk fields")
            return ok, rc, cm

        risk_pct, sl_points, tp_points, entry_price = risk_bundle

        order = Order(
            kind=OrderKind.sl_move,
            symbol=pos.symbol,
            action="sl_move",
            volume=float(pos.volume),
            sl=float(new_sl),
            tp=float(pos.tp) if pos.tp and pos.tp > 0 else None,
            comment="sl_move",
            risk_pct=risk_pct,
            sl_points=sl_points,
            tp_points=tp_points,
            entry_price=entry_price,
            position_ticket=int(pos.ticket),
            new_sl=float(new_sl),
            close_reason="sl_move",
            id=order_id_for_ticket(int(pos.ticket)) or _new_id(),
            created_at=_now(),
            signal_id=None,
            server_ticket=int(pos.ticket),
            target_session=None,
            tier=_tier(),
        )
        _push_sync(order)
        return ok, rc, cm

    mm.modify_position_sl = patched_modify_position_sl

    # ----------------------------------------------------------------- #
    # close_symbol_positions
    # ----------------------------------------------------------------- #
    original_close_sym = mm.close_symbol_positions

    def patched_close_symbol_positions(symbol, reason="symbol_profit_lock"):
        # Delegates to close_position (already patched), which emits one
        # close Order per ticket. Preserve the original return contract
        # (closed, failed).
        return original_close_sym(symbol, reason=reason)

    mm.close_symbol_positions = patched_close_symbol_positions

    print("[ADAPTER-MM] Patches applied (4 order-fn's → tier BUS).")
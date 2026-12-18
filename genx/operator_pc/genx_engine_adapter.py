# FILE: C:\Users\PC\GenomeX\genx\operator_pc\genx_engine_adapter.py
# --- BEGIN FILE ---
"""
genx_engine_adapter.py — wraps mt5.order_send -> BUS (handoff §4, §6, §7.10).

Purpose: confirmed DEAL opens and SLTP changes appear on BUS, so the VPS can
reconcile intent vs reality. DEAL closes are
*not* mirrored here; MM owns closes (mm_bus_adapter mirrors them). Q1: if
LiveTradingEngine ever closes independently of MM, that filter must be
removed and the close tagged "engine_close". This module carries the
# Q1-PENDING marker at the close branch so the assertion is visible.

Re-entrancy guard (`in_hook`):
  MM's close_position calls mt5.order_send. If our wrapper also mirrored
  that call, every MM close would mirror twice (once by mm_bus_adapter, once
  by us). `in_hook` is a ContextVar (per-async-task) — not a global bool —
  because a plain global corrupts under asyncio when two tasks hit
  mt5.order_send concurrently. It is load-bearing. Do not remove.

Only successful DEAL opens and SLTP changes are mirrored. If we cannot
populate risk_pct / sl_points / tp_points / entry_price, we skip the push
and let the MT5 call proceed. Do not fabricate 0.0.
"""

from __future__ import annotations

import contextvars
import logging
import math
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Optional

from ..signal_bus import BUS, Order, SignalBus, open_order, sl_move_order
from ..protocol_engine import EngineOrderMsg, dumps as engine_dumps
from .publisher_outbox import PublisherOutbox


log = logging.getLogger(__name__)
_engine_mirror_suppressed: ContextVar[bool] = ContextVar(
    "engine_mirror_suppressed", default=False
)


@contextmanager
def suppress_engine_adapter_mirroring():
    token = _engine_mirror_suppressed.set(True)
    try:
        yield
    finally:
        _engine_mirror_suppressed.reset(token)


# Set while we are inside our own mt5.order_send wrapper. ContextVar, not a
# global — see module docstring.
_in_hook: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "genx_engine_in_hook", default=False
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _is_deal(req: dict) -> bool:
    return req.get("action") == getattr(_mt5_ref(), "TRADE_ACTION_DEAL", 1)


def _is_sltp(req: dict) -> bool:
    return req.get("action") == getattr(_mt5_ref(), "TRADE_ACTION_SLTP", 6)


# The adapter needs to compare request["action"] against mt5 constants without
# importing MT5. We stash the module on patch so the helpers can compare. The
# fallback integers are MT5's documented values (1 = DEAL, 6 = SLTP); used
# only if the adapter is somehow called before patch_engine_orders.
_mt5_module: Optional[Any] = None
_publisher_outbox: Optional[PublisherOutbox] = None


def _mt5_ref() -> Any:
    """Return the patched mt5 module (or a stand-in with default constants)."""
    if _mt5_module is not None:
        return _mt5_module

    class _Defaults:
        TRADE_ACTION_DEAL = 1
        TRADE_ACTION_SLTP = 6
        TRADE_ACTION_PENDING = 5
        TRADE_ACTION_MODIFY = 7
        TRADE_ACTION_REMOVE = 8
        TRADE_ACTION_CLOSE_BY = 10

    return _Defaults()


def _open_fields_from_request(
    req: dict,
    *,
    tier: str,
    symbol: str,
    result: Any,
    mt5_module: Any,
    configured_risk_pct: Optional[float],
) -> Optional[dict]:
    """
    Return kwargs for open_order() if the request can populate §7.10 fields,
    or None to skip (§7.10). Callers must treat None as "do not push".

    Uses the configured operator risk and derives stop distances from the
    executed prices when the request does not carry explicit GenX metadata.
    """
    risk_pct = (
        configured_risk_pct
        if configured_risk_pct is not None
        else req.get("genx_risk_pct")
    )
    sl_points = req.get("genx_sl_points")
    tp_points = req.get("genx_tp_points")
    execution_price = (
        result.get("price") if isinstance(result, dict)
        else getattr(result, "price", None)
    )
    entry_price = execution_price
    try:
        if entry_price is None or not math.isfinite(float(entry_price)) or float(entry_price) <= 0:
            entry_price = req.get("price")
    except (TypeError, ValueError):
        entry_price = req.get("price")

    try:
        entry_price = float(entry_price)
        risk_pct_f = float(risk_pct)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(entry_price) or not math.isfinite(risk_pct_f):
        return None
    if entry_price <= 0 or risk_pct_f <= 0:
        return None

    try:
        stop = float(req.get("sl") or 0.0)
        take_profit = float(req.get("tp") or 0.0)
        if sl_points is None or tp_points is None:
            info = mt5_module.symbol_info(symbol)
            point = float(getattr(info, "point", 0.0) or 0.0)
            if not math.isfinite(point) or point <= 0:
                return None
            if sl_points is None:
                if stop <= 0:
                    return None
                sl_points = abs(entry_price - stop) / point
            if tp_points is None:
                tp_points = abs(take_profit - entry_price) / point if take_profit > 0 else 0.0
        sl_points_f = float(sl_points)
        tp_points_f = float(tp_points)
    except (AttributeError, TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in (sl_points_f, tp_points_f)):
        return None
    if sl_points_f <= 0 or tp_points_f < 0:
        return None

    order_type = req.get("type")
    if order_type == getattr(_mt5_ref(), "ORDER_TYPE_BUY", 0):
        action = "BUY"
    elif order_type == getattr(_mt5_ref(), "ORDER_TYPE_SELL", 1):
        action = "SELL"
    else:
        return None
    ticket = (
        result.get("order") if isinstance(result, dict)
        else getattr(result, "order", None)
    )
    try:
        position_ticket = int(ticket)
    except (TypeError, ValueError):
        return None
    if position_ticket <= 0:
        return None

    return {
        "symbol": symbol,
        "tier": tier,
        "action": action,
        "risk_pct": risk_pct_f,
        "sl_points": sl_points_f,
        "tp_points": tp_points_f,
        "entry_price": entry_price,
        "sl": req.get("sl") or None,
        "tp": req.get("tp") or None,
        "volume": req.get("volume"),
        "position_ticket": position_ticket,
        "comment": req.get("comment") or "GenX",
    }


def _successful_execution(result: Any) -> bool:
    if isinstance(result, dict):
        retcode = result.get("retcode")
    else:
        retcode = getattr(result, "retcode", None)
    mt5 = _mt5_ref()
    return retcode in {
        getattr(mt5, "TRADE_RETCODE_DONE", 10009),
        getattr(mt5, "TRADE_RETCODE_DONE_PARTIAL", 10010),
    }


def _result_reason(result: Any) -> str:
    if isinstance(result, dict):
        return str(result.get("comment") or result.get("retcode") or "unknown result")
    return str(getattr(result, "comment", "") or getattr(result, "retcode", None) or "unknown result")


# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------

def patch_engine_orders(
    mt5_module: Any,
    *,
    engine: Any = None,
    bus: SignalBus = BUS,
    tier: str = "default",
    publisher_outbox: Optional[PublisherOutbox] = None,
    configured_risk_pct: Optional[float] = None,
) -> None:
    """
    Wrap mt5_module.order_send so confirmed DEAL opens and SLTP moves land on BUS.

    Idempotent: second call is a no-op (guarded by _genx_engine_patched).
    `engine` is stored for future use (e.g. reading an engine_id for the
    comment); the wrapper does not require it to mirror — it observes mt5.
    """
    global _mt5_module, _publisher_outbox

    if getattr(mt5_module, "_genx_engine_patched", False):
        return

    _mt5_module = mt5_module
    _publisher_outbox = publisher_outbox
    original_order_send = mt5_module.order_send

    def _mirror_order_send(request: dict) -> Any:
        # Re-entrancy: if we are already inside our wrapper (e.g. MM's
        # close_position called mt5.order_send while WE were mid-push), pass
        # straight through. Without this guard, MM closes would mirror twice.
        if _in_hook.get() or _engine_mirror_suppressed.get():
            return original_order_send(request)

        token = _in_hook.set(True)
        try:
            # ----- Branch 1: DEAL close → DO NOT mirror. Q1-PENDING. -----
            # MM owns closes; mm_bus_adapter mirrors them. If Q1 ever becomes
            # "engine closes independently of MM", delete this branch and
            # mirror with close_reason="engine_close".
            if _is_deal(request) and "position" in request:
                return original_order_send(request)

            # Publish DEAL opens only after MT5 confirms execution.
            if _is_deal(request) and "position" not in request:
                result = original_order_send(request)
                if not _successful_execution(result):
                    log.warning(
                        "[engine_adapter] DEAL open rejected; not mirroring "
                        "symbol=%s result=%s",
                        request.get("symbol"), _result_reason(result),
                    )
                    return result
                fields = _open_fields_from_request(
                    request,
                    tier=tier,
                    symbol=request.get("symbol", ""),
                    result=result,
                    mt5_module=mt5_module,
                    configured_risk_pct=configured_risk_pct,
                )
                if fields is None:
                    log.warning(
                        "[engine_adapter] confirmed DEAL open was not mirrored: "
                        "missing or invalid risk/stop/ticket data symbol=%s",
                        request.get("symbol"),
                    )
                else:
                    try:
                        order = open_order(**fields)
                        if _publisher_outbox is not None:
                            _publisher_outbox.put(
                                message_id=str(order.id),
                                payload=engine_dumps(
                                    EngineOrderMsg(order=order, message_id=str(order.id))
                                ),
                                signal_id=str(order.id),
                            )
                        _push_sync(bus, order)
                    except Exception as e:
                        log.error(
                            "[engine_adapter] DEAL open mirror failed: %s", e
                        )
                return result

            # Publish SLTP changes only after MT5 confirms them.
            if _is_sltp(request):
                result = original_order_send(request)
                if not _successful_execution(result):
                    log.warning(
                        "[engine_adapter] SLTP change rejected; not mirroring "
                        "symbol=%s result=%s",
                        request.get("symbol"), _result_reason(result),
                    )
                    return result
                try:
                    new_sl = float(request.get("sl") or 0.0)
                    if not math.isfinite(new_sl) or new_sl <= 0:
                        raise ValueError("SLTP request has no valid stop-loss price")
                    order = sl_move_order(
                        symbol=request.get("symbol", ""),
                        tier=tier,
                        new_sl=new_sl,
                        position_ticket=request.get("position"),
                    )
                    if _publisher_outbox is not None:
                        _publisher_outbox.put(
                            message_id=str(order.id),
                            payload=engine_dumps(
                                EngineOrderMsg(order=order, message_id=str(order.id))
                            ),
                            signal_id=str(order.id),
                        )
                    _push_sync(bus, order)
                except Exception as e:
                    log.error(
                        "[engine_adapter] SLTP mirror failed: %s", e
                    )
                return result

            # ----- Branch 4: anything else (PENDING/MODIFY/REMOVE) -----
            # Mirror nothing. MT5 executes normally.
            return original_order_send(request)
        finally:
            _in_hook.reset(token)

    mt5_module.order_send = _mirror_order_send  # type: ignore[assignment]
    mt5_module._genx_engine_patched = True  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Sync push from a sync context
#
# mt5.order_send is called from sync code (the engine loop). BUS is an
# asyncio.Queue. We schedule the put on the running loop if there is one.
# If there is no running loop (tests calling from sync), we can't await; the
# test harness in step 4 provides its own loop. The runner (step 8) is an
# asyncio app, so a loop is always present in production.
# ---------------------------------------------------------------------------

def _push_sync(bus: SignalBus, order: Order) -> None:
    import asyncio

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # No running loop — cannot schedule. This only happens in tests that
        # don't set one up. Caller must handle; we log and skip the push.
        log.warning(
            "[engine_adapter] no running loop; order %s not pushed",
            order.id,
        )
        return
    # Fire-and-forget. The push is queued in FIFO order by asyncio.Queue.
    loop.create_task(bus.push(order))


# ---------------------------------------------------------------------------
# Test helper
# ---------------------------------------------------------------------------

def _reset_for_tests() -> None:
    """Restore the module-level state so tests can install more than once."""
    global _mt5_module, _publisher_outbox
    _mt5_module = None
    _publisher_outbox = None
    _in_hook.set(False)
# --- END FILE ---
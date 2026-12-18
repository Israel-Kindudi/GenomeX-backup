# FILE: C:\Users\PC\GenomeX\genx\operator_pc\mm_bus_adapter.py
# --- BEGIN FILE ---
"""
mm_bus_adapter.py — patches MM -> BUS (handoff §4, §6, §7.10).

Wraps three functions on the MM module object:
  mm.close_position (mirrored here after MT5 success)
  mm.open_reversed_position (delegates mirroring to genx_engine_adapter)
  mm.modify_position_sl (mirrored here after MT5 success)

Not patched: mm.close_symbol_positions. It calls close_position internally,
and close_position's patch already mirrors. Patching both would double-mirror.

Mirror-after ordering (§6): MM is reactive. When MT5 succeeds, the decision is
fully known and the VPS should see it. If MT5 fails, the position is still
open and the VPS should not be told it closed. This is deliberately the
opposite of genx_engine_adapter, which mirrors opens BEFORE MT5 (predictive).
Do not standardize.

§7.10 skip: if _compute_risk_fields returns None (missing SL tick metadata,
non-finite new_sl, etc.), the mirror is SKIPPED and the MT5 call still
executes. Do not fabricate sl_points=0.0.

Tier: patch_mm_module(mm, tier=...) sets the tier used for all mirrors from
this MM module. set_tier(mm, tier) changes it at runtime.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Optional

from ..signal_bus import (
    BUS,
    SignalBus,
    close_order,
    open_order,
    sl_move_order,
)
from .genx_engine_adapter import suppress_engine_adapter_mirroring


log = logging.getLogger(__name__)


# Attribute on the MM module where we store current tier and the original fns.
_ATTR_TIER = "_genx_mm_tier"
_ATTR_ORIG = "_genx_mm_originals"
_ATTR_PATCHED = "_genx_mm_patched"


# ---------------------------------------------------------------------------
# Risk-field computation (§7.10)
# ---------------------------------------------------------------------------

def _compute_risk_fields(
    mm: Any, pos: Any, *, require_risk_pct: bool = False
) -> Optional[dict]:
    """
    Derive risk_pct / sl_points / tp_points / entry_price from MM's own
    position record + MT5 symbol info.

    Returns None if any required datum is missing. Callers MUST skip the
    push on None. Do not fabricate.

    require_risk_pct: if True (for open/reverse), risk_pct must be > 0 or
    we return None (§7.10). If False (for close/sl_move), risk_pct can be 0
    because no risk is being opened.
    """
    try:
        symbol = getattr(pos, "symbol", None)
        entry = float(getattr(pos, "price_open", 0.0) or 0.0)
        sl_price = float(getattr(pos, "sl", 0.0) or 0.0)
        tp_price = float(getattr(pos, "tp", 0.0) or 0.0)
        volume = float(getattr(pos, "volume", 0.0) or 0.0)
    except (TypeError, ValueError):
        return None

    if not symbol or entry <= 0:
        return None
    if sl_price <= 0:
        return None

    mt5 = getattr(mm, "mt5", None)
    point = None
    if mt5 is not None:
        try:
            info = mt5.symbol_info(symbol)
            if info is not None:
                point = float(getattr(info, "point", 0.0) or 0.0)
        except Exception:
            point = None

    if point is None or point <= 0:
        return None

    sl_points = abs(entry - sl_price) / point
    tp_points = abs(tp_price - entry) / point if tp_price > 0 else 0.0
    if not math.isfinite(sl_points) or sl_points <= 0:
        return None
    if not math.isfinite(tp_points):
        return None

    risk_pct = float(getattr(pos, "risk_pct", 0.0) or 0.0)
    if require_risk_pct and risk_pct <= 0:
        return None

    action = "BUY" if getattr(pos, "type", 0) == 0 else "SELL"

    return {
        "symbol": symbol,
        "action": action,
        "entry_price": entry,
        "sl_points": sl_points,
        "tp_points": tp_points,
        "risk_pct": risk_pct,
        "volume": volume,
        "sl": sl_price,
        "tp": tp_price or None,
        "position_ticket": int(getattr(pos, "ticket", 0) or 0) or None,
    }
def _tier_of(mm: Any) -> str:
    return getattr(mm, _ATTR_TIER, "default") or "default"


# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------

def patch_mm_module(mm: Any, *, tier: str = "default", bus: SignalBus = BUS) -> None:
    """
    Wrap MM's close_position / open_reversed_position / modify_position_sl.
    Closes and SL changes are mirrored here; reverse entries are mirrored by
    genx_engine_adapter after its wrapped MT5 DEAL open succeeds.

    Idempotent: second call is a no-op.
    """
    if getattr(mm, _ATTR_PATCHED, False):
        # Allow tier change through a second call — but do NOT re-wrap.
        setattr(mm, _ATTR_TIER, tier)
        return

    setattr(mm, _ATTR_TIER, tier)
    originals = {
        "close_position": mm.close_position,
        "open_reversed_position": mm.open_reversed_position,
        "modify_position_sl": mm.modify_position_sl,
    }
    setattr(mm, _ATTR_ORIG, originals)

    # ---- close_position ----
    def close_position_patched(pos: Any, *args: Any, **kwargs: Any) -> Any:
        with suppress_engine_adapter_mirroring():
            result = originals["close_position"](pos, *args, **kwargs)
        succeeded = result[0] if isinstance(result, tuple) and result else result
        if not succeeded:
            return result
        fields = _compute_risk_fields(mm, pos)
        if fields is None:
            log.warning(
                "[mm_adapter] close skipped (§7.10): no SL metadata "
                "ticket=%s symbol=%s",
                getattr(pos, "ticket", "?"), getattr(pos, "symbol", "?"),
            )
            return result
        try:
            order = close_order(
                symbol=fields["symbol"],
                tier=_tier_of(mm),
                close_reason=kwargs.get("reason", "signal"),
                position_ticket=fields["position_ticket"],
                server_ticket=fields["position_ticket"],
                signal_id=getattr(pos, "signal_id", None),
            )
            _push_sync(bus, order)
        except Exception as e:
            log.warning("[mm_adapter] close mirror failed: %s", e)
        return result

    # ---- open_reversed_position ----
    def open_reversed_position_patched(pos: Any, *args: Any, **kwargs: Any) -> Any:
        result = originals["open_reversed_position"](pos, *args, **kwargs)
        # The confirmed MT5 DEAL open is mirrored by genx_engine_adapter,
        # which also captures the new source position ticket.
        return result

    # ---- modify_position_sl ----
    def modify_position_sl_patched(pos: Any, *args: Any, **kwargs: Any) -> Any:
        new_sl = kwargs.get("new_sl")
        if new_sl is None and args:
            new_sl = args[0]
        with suppress_engine_adapter_mirroring():
            result = originals["modify_position_sl"](pos, *args, **kwargs)
        if not result:
            return result
        try:
            new_sl_f = float(new_sl) if new_sl is not None else None
        except (TypeError, ValueError):
            new_sl_f = None
        if new_sl_f is None or not math.isfinite(new_sl_f) or new_sl_f <= 0:
            log.warning(
                "[mm_adapter] sl_move skipped (§7.10): invalid new_sl "
                "ticket=%s new_sl=%r",
                getattr(pos, "ticket", "?"), new_sl,
            )
            return result
        try:
            order = sl_move_order(
                symbol=getattr(pos, "symbol", ""),
                tier=_tier_of(mm),
                new_sl=new_sl_f,
                position_ticket=int(getattr(pos, "ticket", 0) or 0) or None,
                server_ticket=int(getattr(pos, "ticket", 0) or 0) or None,
                signal_id=getattr(pos, "signal_id", None),
            )
            _push_sync(bus, order)
        except Exception as e:
            log.warning("[mm_adapter] sl_move mirror failed: %s", e)
        return result

    mm.close_position = close_position_patched
    mm.open_reversed_position = open_reversed_position_patched
    mm.modify_position_sl = modify_position_sl_patched
    setattr(mm, _ATTR_PATCHED, True)


def set_tier(mm: Any, tier: str) -> None:
    """Change the tier used for mirrors from this MM module."""
    setattr(mm, _ATTR_TIER, tier)


# ---------------------------------------------------------------------------
# Sync push (same helper as genx_engine_adapter)
# ---------------------------------------------------------------------------

def _push_sync(bus: SignalBus, order: Any) -> None:
    import asyncio

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        log.warning(
            "[mm_adapter] no running loop; order %s not pushed",
            getattr(order, "id", "?"),
        )
        return
    loop.create_task(bus.push(order))


# ---------------------------------------------------------------------------
# Test helper
# ---------------------------------------------------------------------------

def _reset_for_tests(mm: Any) -> None:
    """Restore the MM module to its pre-patch state."""
    if not getattr(mm, _ATTR_PATCHED, False):
        return
    originals = getattr(mm, _ATTR_ORIG, None)
    if originals:
        mm.close_position = originals["close_position"]
        mm.open_reversed_position = originals["open_reversed_position"]
        mm.modify_position_sl = originals["modify_position_sl"]
    for attr in (_ATTR_PATCHED, _ATTR_TIER, _ATTR_ORIG):
        if hasattr(mm, attr):
            delattr(mm, attr)
# --- END FILE ---
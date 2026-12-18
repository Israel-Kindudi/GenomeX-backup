# FILE: C:\Users\PC\GenomeX\genx\operator_pc\genx_engine_runner.py
# --- BEGIN FILE ---
"""
genx_engine_runner.py — A1 supervisor (handoff §4).

One process, one asyncio loop. Two concurrent tasks:
  1. cycle loop: drives the engine (successful opens mirrored after
     mt5.order_send) and the MM (manage_sl / reverse / close, mirrored
     by mm_bus_adapter AFTER mt5 success). Order within a tick: engine first,
     MM second, so MM's update_state sees this tick's engine opens.
  2. uploader: drains UPLOAD_QUEUE -> /ws/engine.

Wiring done once, in run():
  - bus_mirror.install_mirror(BUS)        (so BUS.push also lands on UPLOAD_QUEUE)
  - patch_mm_module(mm, tier, bus)        (so MM actions land on BUS)
  - patch_engine_orders(mt5, engine, bus) (so DEAL opens / SLTP moves land on BUS)
  - mm.mt5_init()                         (the one place mt5 initializes)

Shutdown: exactly one mt5.shutdown() in the finally. Cancelling either task
still reaches it.

This module does NOT import MetaTrader5 or money_management_pro_v3 at module
top. Both are passed in. run_operator.py is the only file that imports them
(and only on the operator PC; §7.1).
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Optional

from ..signal_bus import BUS, SignalBus
from .bus_mirror import install_mirror
from .genx_engine_adapter import patch_engine_orders
from .mm_bus_adapter import patch_mm_module
from .engine_uploader import Uploader
from .publisher_outbox import PublisherOutbox


log = logging.getLogger(__name__)


# How long to sleep between MM cycles if the runner isn't told otherwise.
# The real value comes from MM's CONFIG when available.
_DEFAULT_CYCLE_INTERVAL = 2.0


class Runner:
    """
    A1 supervisor. See module docstring.

    Dependencies are injected so tests can run without MT5, MM, or network.
    """

    def __init__(
        self,
        *,
        engine: Any,
        mm: Any,
        mt5: Any,
        bus: SignalBus = BUS,
        uploader: Optional[Uploader] = None,
        publisher_outbox: Optional[PublisherOutbox] = None,
        tier: str = "default",
        cycle_interval: Optional[float] = None,
        live_mode: bool = False,
        publisher_risk_pct: Optional[float] = None,
    ) -> None:
        self._engine = engine
        self._mm = mm
        self._mt5 = mt5
        self._bus = bus
        self._uploader = uploader  # may be None until run() constructs it
        if publisher_outbox is None and os.environ.get("APPDATA"):
            publisher_outbox = PublisherOutbox()
        self._publisher_outbox = publisher_outbox
        self._tier = tier
        self._live_mode = live_mode
        self._publisher_risk_pct = publisher_risk_pct
        self._live_block_logged = False
        self._cycle_interval = (
            cycle_interval
            if cycle_interval is not None
            else self._interval_from_mm()
        )
        self._tasks: list[asyncio.Task] = []
        self._shutdown_done = False

    def _interval_from_mm(self) -> float:
        try:
            cfg = getattr(self._mm, "CONFIG", {}) or {}
            return float(cfg.get("CHECK_INTERVAL_SECONDS", _DEFAULT_CYCLE_INTERVAL))
        except Exception:
            return _DEFAULT_CYCLE_INTERVAL

    # ------------------------------------------------------------------
    # Wiring
    # ------------------------------------------------------------------

    def _install_patches(self) -> None:
        install_mirror(self._bus)
        patch_mm_module(self._mm, tier=self._tier, bus=self._bus)
        patch_engine_orders(
            self._mt5,
            engine=self._engine,
            bus=self._bus,
            publisher_outbox=self._publisher_outbox,
            configured_risk_pct=self._publisher_risk_pct,
        )

    # ------------------------------------------------------------------
    # Cycle loop (engine + MM)
    # ------------------------------------------------------------------

    async def _cycle_loop(self) -> None:
        while True:
            try:
                self._run_one_cycle()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("[runner] cycle error: %s", e)
            await asyncio.sleep(self._cycle_interval)

    def _run_one_cycle(self) -> None:
        """One tick of engine + MM. Synchronous — called from the async loop."""
        mm = self._mm
        engine = self._engine

        # Engine first: the adapter mirrors only successful MT5 executions.
        # Then MM: sees this tick's opens in update_state and manages from
        # there. Order is load-bearing (see handoff §4).
        live_orders_enabled = False
        try:
            rc = getattr(engine, "run_cycle", None)
            engine_demo_mode = getattr(engine, "demo_mode", None)
            live_orders_enabled = self._live_mode and engine_demo_mode is False
            if callable(rc) and (engine_demo_mode is True or live_orders_enabled):
                rc()
            elif callable(rc):
                if not self._live_block_logged:
                    log.error(
                        "[runner] blocked live engine cycle because live mode "
                        "was not explicitly confirmed"
                    )
                    self._live_block_logged = True
            # If the engine has no run_cycle, this is MM-only mode. Log once.
        except Exception as e:
            log.exception("[runner] engine.run_cycle error: %s", e)

        try:
            mm.update_state()
            mm.detect_sl_tp_exits()

            # ml_entry_snapshot on new tickets only.
            captured = mm.STATE.get("captured_entries", set())
            for pos in mm.STATE.get("positions", []):
                if pos.ticket not in captured:
                    try:
                        mm.ml_entry_snapshot(pos)
                    except Exception as e:
                        log.warning("[runner] ml_entry_snapshot failed: %s", e)
                    captured.add(pos.ticket)
            mm.STATE["captured_entries"] = captured

            mm.manage_all_positions_sl()
            mm.check_symbol_profit_locks()
            if live_orders_enabled:
                mm.check_and_reverse()

            target = mm.STATE.get("target_amount", 0.0) or 0.0
            native, _ = mm.split_positions()
            native_pnl = sum(getattr(p, "profit", 0.0) for p in native)
            if target > 0 and native_pnl >= target and native:
                log.info(
                    "[runner] target hit: native PnL %+.2f >= %.2f",
                    native_pnl, target,
                )
                mm.close_all_positions(native_only=True)
        except Exception as e:
            log.exception("[runner] mm cycle error: %s", e)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def run(self) -> None:
        self._install_patches()

        # One mt5_init. Idempotent in MM (per handoff §4).
        try:
            self._mm.mt5_init()
        except Exception as e:
            log.exception("[runner] mt5_init failed: %s", e)
            # If MT5 can't init, still let the uploader run so any queued
            # orders flush. Cycle loop will log every tick but not crash.

        # Construct the uploader now if not injected.
        if self._uploader is None:
            self._uploader = Uploader(
                outbox=self._publisher_outbox,
            )

        self._tasks = [
            asyncio.create_task(self._cycle_loop(), name="genx-cycle"),
            asyncio.create_task(self._uploader.run(), name="genx-uploader"),
        ]
        try:
            await asyncio.gather(*self._tasks)
        except asyncio.CancelledError:
            log.info("[runner] cancellation received")
            raise
        finally:
            await self._shutdown()

    async def _shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._shutdown_done = True

        # Cancel any tasks still running.
        for t in self._tasks:
            if not t.done():
                t.cancel()
        for t in self._tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass

        # Close the uploader transport.
        if self._uploader is not None:
            try:
                await self._uploader._transport.close()
            except Exception:
                pass

        if self._publisher_outbox is not None:
            try:
                self._publisher_outbox.close()
            except Exception:
                log.exception("[runner] failed to close publisher outbox")

        # Exactly one mt5.shutdown() in the whole process, here.
        try:
            self._mt5.shutdown()
        except Exception as e:
            log.warning("[runner] mt5.shutdown raised: %s", e)

        log.info("[runner] shutdown complete")
# --- END FILE ---
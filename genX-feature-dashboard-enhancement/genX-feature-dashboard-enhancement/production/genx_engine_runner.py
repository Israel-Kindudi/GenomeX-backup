"""
genx_engine_runner.py — Operator-PC supervisor. D1 topology, A1, Path T.

Single process, single event loop, three concurrent tasks:
  1. engine   — LiveTradingEngine (live_trading_ml_gate_v2)
  2. MM       — money_management_alpha (imported as money_management_pro_v3)
  3. uploader — engine_uploader.Uploader, drains UPLOAD_QUEUE → VPS

BUS is mirrored by bus_mirror.install_mirror(BUS): every BUS.push also
lands on UPLOAD_QUEUE (process-local). The uploader drains UPLOAD_QUEUE.
The frozen bus_consumer (tier_production/bridge_server.py:708) keeps seeing
every order exactly once on BUS — untouched. §7.2 preserved.

Path T: signal_bus is tier_production.signal_bus (19-field Order,
SignalBus.push/pop/qsize). The flat production/signal_bus.py is
dataclass-only and no longer used by this file.

No MT5 order logic here. No socket here. This file supervises only.

mt5.initialize() is called by MM (via mt5_init) and by the engine; MT5-py
makes repeat initialize() calls idempotent. mt5.shutdown() is called ONCE
in run_all's finally — if any task calls it earlier, the other tasks lose
their connection mid-run.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROD_DIR = Path(__file__).resolve().parent
for _p in (str(PROJECT_ROOT), str(PROD_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from tier_production.signal_bus import BUS
from bus_mirror import install_mirror
from mm_bus_adapter import patch_mm_module
from engine_uploader import Uploader, VPS_WSS_URL, GENX_ENGINE_TOKEN


# --------------------------------------------------------------------------- #
# Task 1 — engine
# --------------------------------------------------------------------------- #
async def run_engine(symbols=None, cycles=10**9, interval=60,
                     demo_mode=True, use_optimized=False,
                     risk=1.0, terminal_path=None) -> None:
    try:
        from live_trading.live_trading_ml_gate_v2 import LiveTradingEngine
    except ImportError as e:
        print(f"[RUNNER] LiveTradingEngine not importable: {e} — engine task disabled")
        return

    engine = LiveTradingEngine(
        symbols=symbols,
        use_optimized=use_optimized,
        demo_mode=demo_mode,
        verbose=False,
        risk_per_trade=risk,
        terminal_path=terminal_path,
    )
    try:
        from genx_engine_adapter import patch_engine_orders
        patch_engine_orders(engine)
    except Exception as e:
        print(f"[RUNNER] WARN: engine order patch skipped: {e}")

    print(f"[RUNNER] engine started (symbols={symbols}, interval={interval}s)")
    try:
        for _ in range(cycles):
            engine.run_cycle(bars=200)
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        print("[RUNNER] engine cancelled")
        raise


# --------------------------------------------------------------------------- #
# Task 2 — MM (alpha via compat shim, patched to mirror onto BUS)
# --------------------------------------------------------------------------- #
async def run_mm(interval=None) -> None:
    try:
        import money_management_pro_v3 as mm  # resolves to alpha via shim
    except ImportError as e:
        print(f"[RUNNER] MM not importable: {e} — MM task disabled")
        return

    patch_mm_module(mm)

    loop = asyncio.get_running_loop()

    # mt5_init is sync and terminal-bound; run in executor.
    ok = await loop.run_in_executor(None, mm.mt5_init)
    if not ok:
        print("[RUNNER] MM: mt5_init failed — MM task disabled")
        return
    await loop.run_in_executor(None, mm.load_analytics)

    secs = interval or mm.CONFIG["CHECK_INTERVAL_SECONDS"]
    print(f"[RUNNER] MM started (TUI-free cycle, interval={secs}s)")

    def _cycle():
        # Same order as mm.main()'s loop body, no TUI, no sleeps here.
        mm.update_state()
        mm.detect_sl_tp_exits()
        for pos in mm.STATE["positions"]:
            if pos.ticket not in mm.STATE["captured_entries"]:
                try:
                    mm.ml_entry_snapshot(pos)
                except Exception:
                    pass
                mm.STATE["captured_entries"].add(pos.ticket)
        mm.manage_all_positions_sl()
        mm.check_symbol_profit_locks()
        mm.check_and_reverse()
        target = mm.STATE["target_amount"]
        native, _ = mm.split_positions()
        native_pnl = sum(p.profit for p in native)
        if target > 0 and native_pnl >= target and native:
            mm.close_all_positions(native_only=True)

    try:
        while True:
            await loop.run_in_executor(None, _cycle)
            await asyncio.sleep(secs)
    except asyncio.CancelledError:
        print("[RUNNER] MM cancelled")
        raise


# --------------------------------------------------------------------------- #
# Task 3 — uploader (relay)
# --------------------------------------------------------------------------- #
async def run_uploader() -> None:
    if not GENX_ENGINE_TOKEN:
        print("[RUNNER] ERROR: GENX_ENGINE_TOKEN not set — uploader task disabled")
        return
    up = Uploader(VPS_WSS_URL, GENX_ENGINE_TOKEN)
    print(f"[RUNNER] uploader started → {VPS_WSS_URL}")
    try:
        await up.run()
    except asyncio.CancelledError:
        await up.shutdown("runner cancelled")
        raise


# --------------------------------------------------------------------------- #
# Supervisor
# --------------------------------------------------------------------------- #
async def run_all(symbols=None, engine_interval=60, mm_interval=None) -> None:
    install_mirror(BUS)  # BUS.push → BUS + UPLOAD_QUEUE (idempotent)

    tasks = [
        asyncio.create_task(run_engine(symbols=symbols, interval=engine_interval),
                            name="engine"),
        asyncio.create_task(run_mm(interval=mm_interval), name="mm"),
        asyncio.create_task(run_uploader(), name="uploader"),
    ]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for d in done:
            exc = d.exception()
            if exc is not None:
                print(f"[RUNNER] task {d.get_name()} died: {exc!r}")
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # Exactly one mt5.shutdown() for the whole process.
        try:
            import MetaTrader5 as mt5
            mt5.shutdown()
            print("[RUNNER] MT5 shut down")
        except Exception as e:
            print(f"[RUNNER] WARN: MT5 shutdown raised: {e}")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--symbols", help="Comma-separated symbols")
    p.add_argument("--engine-interval", type=int, default=60)
    p.add_argument("--mm-interval", type=int, default=None,
                   help="Override MM CHECK_INTERVAL_SECONDS")
    args = p.parse_args()

    symbols = [s.strip() for s in args.symbols.split(",")] if args.symbols else None

    try:
        asyncio.run(run_all(symbols=symbols,
                            engine_interval=args.engine_interval,
                            mm_interval=args.mm_interval))
    except KeyboardInterrupt:
        print("\n[RUNNER] stopped")


if __name__ == "__main__":
    main()
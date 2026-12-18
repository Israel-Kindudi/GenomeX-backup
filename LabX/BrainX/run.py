"""
run.py — one command to run the whole stack.

Usage:
  python run.py live                    # live MT5 (or synthetic fallback)
  python run.py live --symbols EURUSD,XAUUSD
  python run.py live --no-monitor       # headless (server / systemd)
  python run.py replay bars.csv --speed 50
  python run.py replay bars.csv --symbol XAUUSD --speed 100
  python run.py discover                # refresh run/symbols.json
  python run.py discover --include "EUR*" "XAU*"
  python run.py metrics                 # just print metrics endpoint

Environment (live):
  MT5_LOGIN / MT5_PASSWORD / MT5_SERVER / MT5_PATH
  MT5_SYMBOLS="EURUSD,GBPUSD,XAUUSD"
  MT5_EXECUTION=1
  MT5_FORCE_SYNTHETIC=1                # dev without terminal
  BREAKX_CONFIG=config.yaml
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

import yaml

# ------------------------------------------------------------------
# path setup — so this works when invoked from any cwd
# ------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
RUN_DIR = ROOT / "run"
RUN_DIR.mkdir(exist_ok=True)

# local imports
from config_loader import load_config, resolve_all
from symbol_discovery import discover, read_symbol_specs
from metrics import get_metrics

log = logging.getLogger("run")


# ------------------------------------------------------------------
# helpers
# ------------------------------------------------------------------
def reset_run_files(keep_symbols: bool = True):
    """Truncate JSONL files at startup so we start clean."""
    for name in ["events.jsonl", "signals.jsonl", "orders.jsonl",
                 "order_results.jsonl", "ticks.jsonl", "bars.jsonl"]:
        p = RUN_DIR / name
        try:
            p.write_text("")
        except Exception:
            pass
    for pat in ("snapshot_*.json", "rolling_*.json", "last_bar_*.json"):
        for p in RUN_DIR.glob(pat):
            try:
                p.unlink()
            except Exception:
                pass
    pos = RUN_DIR / "positions.json"
    if pos.exists():
        pos.unlink()


def banner(msg: str):
    log.info("=" * 60)
    log.info(msg)
    log.info("=" * 60)


# ------------------------------------------------------------------
# command: discover
# ------------------------------------------------------------------
def cmd_discover(args):
    from mt5_autoconnect import connect, disconnect
    if not connect():
        log.error("MT5 not available")
        return 1
    specs = discover(source=args.source,
                     include_patterns=args.include,
                     exclude_patterns=args.exclude)
    log.info(f"discovered {len(specs)} symbols")
    disconnect()
    return 0

# ------------------------------------------------------------------
# command: live
# ------------------------------------------------------------------
def cmd_live(args):
    banner("BreakX Live")
    app = load_config()
    if args.no_metrics:
        app.prometheus.enabled = False

    # decide symbol list
    specs = read_symbol_specs()
    symbols = args.symbols.split(",") if args.symbols else list(specs.keys())
    if not symbols:
        symbols = [s.strip() for s in
                   os.getenv("MT5_SYMBOLS",
                             os.getenv("MT5_SYMBOL", "BreakX600")).split(",")
                   if s.strip()]
    log.info(f"symbols: {symbols}")

    # metrics
    metrics = get_metrics(app.prometheus)
    if app.prometheus.enabled:
        metrics.start()

    # reset files
    if not args.keep:
        reset_run_files()

    # per-symbol configs
    configs = resolve_all(symbols, app,
                          broker_spec_lookup=lambda s: specs.get(s))
    for s, c in configs.items():
        log.info(f"  {s:12s} lots/str={c.base_lots_per_strength:.3f} "
                 f"stack={c.stack_children} ATR={c.atr:.5f} "
                 f"risk={c.max_risk_pct}%")

    # lazy imports
    from mt5_stream import MT5Streamer
    from brainx import BrainX
    from hermes import Hermes
    from monitor import run_monitor

    stop_event = threading.Event()

    streamer = MT5Streamer(symbols, app.mt5, metrics=metrics)
    brainx = BrainX(symbols, app, metrics=metrics)
    hermes = Hermes(configs, equity=app.runtime.equity, metrics=metrics)

    def _sig(*_):
        log.info("shutdown signal received")
        stop_event.set()
        streamer.stop(); brainx.stop(); hermes.stop()

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    # threads
    t_stream = threading.Thread(target=streamer.run, name="streamer", daemon=True)
    t_brain = threading.Thread(target=brainx.run, name="brainx", daemon=True)
    t_herm = threading.Thread(target=hermes.run, name="hermes", daemon=True)

    t_stream.start()
    time.sleep(1.0)         # let streamer seed the first snapshots
    t_brain.start()
    t_herm.start()

    log.info("all engines running — press Ctrl+C to stop")

    try:
        if args.no_monitor:
            while not stop_event.is_set():
                time.sleep(0.5)
        else:
            run_monitor()   # blocks; exits on Ctrl+C
    except KeyboardInterrupt:
        pass
    finally:
        _sig()
        for t in (t_stream, t_brain, t_herm):
            t.join(timeout=3)
        metrics.set_brainx_up(False)
        metrics.set_hermes_up(False)
        log.info("shutdown complete")
    return 0


# ------------------------------------------------------------------
# command: replay
# ------------------------------------------------------------------
def cmd_replay(args):
    banner(f"BreakX Replay — {args.csv}")
    app = load_config()
    if args.no_metrics:
        app.prometheus.enabled = False

    if not Path(args.csv).exists():
        log.error(f"CSV not found: {args.csv}")
        return 1

    symbols = [args.symbol] if args.symbol else ["BreakX600"]

    metrics = get_metrics(app.prometheus)
    if app.prometheus.enabled:
        metrics.start()

    if not args.keep:
        reset_run_files()

    specs = read_symbol_specs()
    configs = resolve_all(symbols, app,
                          broker_spec_lookup=lambda s: specs.get(s))

    from replay import run_replay
    from brainx import BrainX
    from hermes import Hermes
    from monitor import run_monitor

    stop_event = threading.Event()

    brainx = BrainX(symbols, app, metrics=metrics)
    hermes = Hermes(configs, equity=app.runtime.equity, metrics=metrics)

    def _replay_worker():
        run_replay(csv_path=args.csv,
                   symbol=args.symbol,
                   timeframe=app.mt5.timeframe,
                   speed=args.speed,
                   rolling_size=app.mt5.history_bars,
                   metrics=metrics)
        log.info("replay done — waiting 3s before shutdown")
        time.sleep(3)
        stop_event.set()

    def _sig(*_):
        log.info("shutdown signal received")
        stop_event.set()
        brainx.stop(); hermes.stop()

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    t_replay = threading.Thread(target=_replay_worker, name="replay", daemon=True)
    t_brain = threading.Thread(target=brainx.run, name="brainx", daemon=True)
    t_herm = threading.Thread(target=hermes.run, name="hermes", daemon=True)

    t_replay.start()
    time.sleep(1.0)
    t_brain.start()
    t_herm.start()

    try:
        if args.no_monitor:
            while not stop_event.is_set():
                time.sleep(0.5)
        else:
            # run monitor in main thread; stop when replay thread ends
            mon_thread = threading.Thread(target=run_monitor, daemon=True)
            mon_thread.start()
            while not stop_event.is_set():
                time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        _sig()
        for t in (t_replay, t_brain, t_herm):
            t.join(timeout=3)
        metrics.set_brainx_up(False)
        metrics.set_hermes_up(False)
        log.info("shutdown complete")
    return 0


# ------------------------------------------------------------------
# command: metrics (info only)
# ------------------------------------------------------------------
def cmd_metrics(args):
    app = load_config()
    print(f"Prometheus metrics endpoint: "
          f"http://{app.prometheus.host}:{app.prometheus.port}/metrics")
    print(f"namespace: {app.prometheus.namespace}")
    print("Add to prometheus.yml:")
    print(f"""
scrape_configs:
  - job_name: {app.prometheus.namespace}
    static_configs:
      - targets: ['<host>:{app.prometheus.port}']
""")
    return 0


# ------------------------------------------------------------------
# main
# ------------------------------------------------------------------
def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    ap = argparse.ArgumentParser(prog="run.py",
                                 description="BreakX stack orchestrator")
    sub = ap.add_subparsers(dest="cmd", required=True)

    # discover
    p_disc = sub.add_parser("discover", help="scan MT5 Market Watch")
    p_disc.add_argument("--source", choices=["market_watch", "all"],
                        default="market_watch")
    p_disc.add_argument("--include", nargs="*", default=None)
    p_disc.add_argument("--exclude", nargs="*", default=None)
    p_disc.set_defaults(func=cmd_discover)

    # live
    p_live = sub.add_parser("live", help="run live (MT5 or synthetic)")
    p_live.add_argument("--symbols", default=None,
                        help="comma-separated symbol list")
    p_live.add_argument("--no-monitor", action="store_true",
                        help="run headless (no Rich TUI)")
    p_live.add_argument("--no-metrics", action="store_true",
                        help="disable Prometheus")
    p_live.add_argument("--keep", action="store_true",
                        help="do NOT reset run/ files")
    p_live.set_defaults(func=cmd_live)

    # replay
    p_rep = sub.add_parser("replay", help="run historical CSV through pipeline")
    p_rep.add_argument("csv", help="path to CSV file")
    p_rep.add_argument("--symbol", default="BreakX600")
    p_rep.add_argument("--speed", type=float, default=20.0,
                       help="bars per second")
    p_rep.add_argument("--no-monitor", action="store_true")
    p_rep.add_argument("--no-metrics", action="store_true")
    p_rep.add_argument("--keep", action="store_true")
    p_rep.set_defaults(func=cmd_replay)

    # metrics
    p_met = sub.add_parser("metrics", help="print metrics endpoint info")
    p_met.set_defaults(func=cmd_metrics)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
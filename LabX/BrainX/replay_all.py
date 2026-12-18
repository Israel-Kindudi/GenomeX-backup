"""
replay_all.py — batch replay with dashboard.

Usage:
  python replay_all.py "C:\...\data\clean" --speed 5000
  python replay_all.py "C:\...\data\clean" --only "BreakX,FlipX" --speed 2000
  python replay_all.py "C:\...\data\clean" --headless
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import threading
import time
from pathlib import Path

from config_loader import load_config, resolve_all
from metrics import get_metrics
from event_bus import EventBus
from replay import run_replay
from brainx import BrainX
from hermes import Hermes

RUN_DIR = Path("./run")
RUN_DIR.mkdir(exist_ok=True)
RESULTS_DIR = RUN_DIR / "results"
RESULTS_DIR.mkdir(exist_ok=True)

log = logging.getLogger("replay_all")


def symbol_from_filename(name: str) -> str:
    base = Path(name).stem
    return re.sub(r"_M\d+$", "", base)


def reset_run_files():
    for f in ("events.jsonl", "signals.jsonl", "orders.jsonl",
              "order_results.jsonl", "ticks.jsonl", "bars.jsonl",
              "trades.jsonl"):
        (RUN_DIR / f).write_text("")
    for pat in ("snapshot_*.json", "rolling_*.json", "last_bar_*.json",
                "positions.json"):
        for p in RUN_DIR.glob(pat):
            try: p.unlink()
            except Exception: pass


def summarize_run(symbol: str, csv_path: Path, elapsed: float) -> dict:
    events_file = RUN_DIR / "events.jsonl"
    counters = {k: 0 for k in ("signals", "reject", "skip", "order_ok",
                               "order_err", "position_open_intent",
                               "position_close_intent", "sl_move_intent",
                               "partial_close_intent")}
    realized_pnl = 0.0
    if events_file.exists():
        for line in events_file.read_text().splitlines():
            try:
                rec = json.loads(line)
            except Exception:
                continue
            k = rec.get("kind")
            if k == "order_result":
                if rec["payload"].get("ok"): counters["order_ok"] += 1
                else: counters["order_err"] += 1
            elif k in counters:
                counters[k] += 1
            elif k == "backtest_trade_closed":
                realized_pnl += float(rec["payload"].get("pnl", 0))

    final_equity = 10000.0
    pos_file = RUN_DIR / "positions.json"
    if pos_file.exists():
        try:
            final_equity = json.loads(pos_file.read_text()).get("equity", final_equity)
        except Exception:
            pass

    return {
        "symbol": symbol, "csv": str(csv_path),
        "elapsed_s": round(elapsed, 2),
        "signals": counters["signals"],
        "rejects": counters["reject"],
        "skips": counters["skip"],
        "orders_ok": counters["order_ok"],
        "orders_err": counters["order_err"],
        "positions_opened": counters["position_open_intent"],
        "positions_closed": counters["position_close_intent"],
        "sl_moves": counters["sl_move_intent"],
        "partial_closes": counters["partial_close_intent"],
        "realized_pnl": realized_pnl,
        "final_equity": final_equity,
    }


def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    ap = argparse.ArgumentParser()
    ap.add_argument("data_dir")
    ap.add_argument("--pattern", default="*_M1.csv")
    ap.add_argument("--speed", type=float, default=2000.0)
    ap.add_argument("--only", default=None)
    ap.add_argument("--headless", action="store_true")
    args = ap.parse_args()

    data_dir = Path(args.data_dir)
    if not data_dir.exists():
        raise SystemExit(f"data dir not found: {data_dir}")

    csvs = sorted(data_dir.glob(args.pattern))
    if args.only:
        filters = [s.strip().lower() for s in args.only.split(",")]
        csvs = [c for c in csvs if any(f in c.name.lower() for f in filters)]
    if not csvs:
        raise SystemExit(f"no CSV matching {args.pattern}")

    log.info(f"found {len(csvs)} files to replay")

    app = load_config()
    app.prometheus.enabled = False

    reset_run_files()

    dashboard_stop = threading.Event()
    t_dash = None

    if not args.headless:
        from replay_dashboard import run_dashboard

        def _dashboard_worker():
            try:
                run_dashboard(refresh_hz=app.runtime.monitor_refresh_hz,
                              stop_flag=dashboard_stop.is_set)
            except KeyboardInterrupt:
                pass
            except Exception:
                log.exception("dashboard crashed")

        t_dash = threading.Thread(target=_dashboard_worker,
                                  daemon=True, name="dashboard")
        t_dash.start()
        time.sleep(0.5)

    metrics = get_metrics()      # ← no-op since prometheus disabled
    batch_started = time.time()
    all_stats = []

    try:
        for idx, csv_path in enumerate(csvs):
            symbol = symbol_from_filename(csv_path.name)
            log.info(f"=== [{idx+1}/{len(csvs)}] replay {symbol} ===")

            reset_run_files()
            configs = resolve_all([symbol], app)

            brainx = BrainX([symbol], app, metrics=metrics)
            hermes = Hermes(configs, equity=app.runtime.equity,
                            metrics=metrics)

            t_brain = threading.Thread(target=brainx.run, daemon=True)
            t_herm = threading.Thread(target=hermes.run, daemon=True)
            t_brain.start(); t_herm.start()

            t0 = time.time()
            try:
                run_replay(
                    csv_path=str(csv_path), symbol=symbol,
                    timeframe=app.mt5.timeframe, speed=args.speed,
                    rolling_size=app.mt5.history_bars, metrics=metrics,
                    files_total=len(csvs), files_done=idx,
                    file_idx=idx, batch_started_at=batch_started,
                    starting_equity=app.runtime.equity,
                )
            except Exception:
                log.exception(f"replay failed: {csv_path.name}")
            elapsed = time.time() - t0

            time.sleep(0.3)
            brainx.stop(); hermes.stop()
            t_brain.join(timeout=2); t_herm.join(timeout=2)

            stats = summarize_run(symbol, csv_path, elapsed)
            all_stats.append(stats)
            (RESULTS_DIR / f"{symbol}.json").write_text(
                json.dumps(stats, indent=2))
            log.info(f"=== {symbol}: realized_pnl={stats['realized_pnl']:+.2f} "
                     f"equity={stats['final_equity']:.2f} "
                     f"trades={stats['positions_closed']} "
                     f"signals={stats['signals']} ===")

    except KeyboardInterrupt:
        log.warning("interrupted by user")
    finally:
        # always cleanly shut down the dashboard
        if not args.headless:
            time.sleep(1.0)
            dashboard_stop.set()
            if t_dash is not None:
                t_dash.join(timeout=3)

    # summary
    log.info("=" * 100)
    log.info(f"{'symbol':28s} {'trades':>7s} {'pnl':>12s} "
             f"{'equity':>12s} {'signals':>8s}")
    log.info("-" * 100)
    for s in all_stats:
        log.info(f"{s['symbol'][:28]:28s} "
                 f"{s['positions_closed']:>7d} "
                 f"{s['realized_pnl']:>+12.2f} "
                 f"{s['final_equity']:>12.2f} "
                 f"{s['signals']:>8d}")
    log.info("=" * 100)
    log.info(f"results in {RESULTS_DIR}")
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    ap = argparse.ArgumentParser()
    ap.add_argument("data_dir")
    ap.add_argument("--pattern", default="*_M1.csv")
    ap.add_argument("--speed", type=float, default=2000.0)
    ap.add_argument("--only", default=None)
    ap.add_argument("--headless", action="store_true",
                    help="no dashboard, log only")
    args = ap.parse_args()

    data_dir = Path(args.data_dir)
    if not data_dir.exists():
        raise SystemExit(f"data dir not found: {data_dir}")

    csvs = sorted(data_dir.glob(args.pattern))
    if args.only:
        filters = [s.strip().lower() for s in args.only.split(",")]
        csvs = [c for c in csvs if any(f in c.name.lower() for f in filters)]
    if not csvs:
        raise SystemExit(f"no CSV matching {args.pattern}")

    log.info(f"found {len(csvs)} files to replay")

    app = load_config()
    app.prometheus.enabled = False    # avoid port conflicts in batch mode

    # reset files once
    reset_run_files()

    # start dashboard in a separate thread (unless headless)
    dashboard_stop = threading.Event()
    if not args.headless:
        from replay_dashboard import run_dashboard

        def _dashboard_worker():
            try:
                run_dashboard(refresh_hz=app.runtime.monitor_refresh_hz,
                              stop_flag=dashboard_stop.is_set)
            except Exception:
                log.exception("dashboard crashed")

        t_dash = threading.Thread(target=_dashboard_worker, daemon=True)
        t_dash.start()
        time.sleep(0.5)

    metrics = get_metrics(app.prometheus)
    batch_started = time.time()
    all_stats = []

    for idx, csv_path in enumerate(csvs):
        symbol = symbol_from_filename(csv_path.name)
        log.info(f"=== [{idx+1}/{len(csvs)}] replay {symbol} ===")

        # fresh pipeline for each file
        reset_run_files()
        configs = resolve_all([symbol], app)

        brainx = BrainX([symbol], app, metrics=metrics)
        hermes = Hermes(configs, equity=app.runtime.equity, metrics=metrics)

        t_brain = threading.Thread(target=brainx.run, daemon=True)
        t_herm = threading.Thread(target=hermes.run, daemon=True)
        t_brain.start(); t_herm.start()

        t0 = time.time()
        try:
            run_replay(
                csv_path=str(csv_path), symbol=symbol,
                timeframe=app.mt5.timeframe, speed=args.speed,
                rolling_size=app.mt5.history_bars, metrics=metrics,
                files_total=len(csvs), files_done=idx,
                file_idx=idx, batch_started_at=batch_started,
                starting_equity=app.runtime.equity,
            )
        except Exception:
            log.exception(f"replay failed: {csv_path.name}")
        elapsed = time.time() - t0

        time.sleep(0.5)
        brainx.stop(); hermes.stop()
        t_brain.join(timeout=2); t_herm.join(timeout=2)

        stats = summarize_run(symbol, csv_path, elapsed)
        all_stats.append(stats)
        (RESULTS_DIR / f"{symbol}.json").write_text(json.dumps(stats, indent=2))
        log.info(f"=== {symbol}: realized_pnl={stats['realized_pnl']:+.2f} "
                 f"equity={stats['final_equity']:.2f} "
                 f"trades={stats['positions_closed']} "
                 f"signals={stats['signals']} ===")

    # done → let dashboard linger a moment, then stop
    if not args.headless:
        time.sleep(3.0)
        dashboard_stop.set()
        time.sleep(0.5)

    log.info("=" * 100)
    log.info(f"{'symbol':28s} {'trades':>7s} {'wins':>5s} {'pnl':>10s} "
             f"{'equity':>12s} {'signals':>8s}")
    log.info("-" * 100)
    for s in all_stats:
        log.info(f"{s['symbol'][:28]:28s} "
                 f"{s['positions_closed']:>7d} "
                 f"{'':>5s} "
                 f"{s['realized_pnl']:>+10.2f} "
                 f"{s['final_equity']:>12.2f} "
                 f"{s['signals']:>8d}")
    log.info("=" * 100)
    log.info(f"results in {RESULTS_DIR}")


if __name__ == "__main__":
    main()
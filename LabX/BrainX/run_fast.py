"""run_fast_all.py — fast batch replay with dashboard."""
import argparse, json, logging, re, threading, time
from pathlib import Path

from config_loader import load_config
from replay import load_csv
from fast_replay import run_fast
from replay_dashboard import run_dashboard

RUN_DIR = Path("./run"); RUN_DIR.mkdir(exist_ok=True)
RESULTS_DIR = RUN_DIR / "results"; RESULTS_DIR.mkdir(exist_ok=True)
log = logging.getLogger("fast_all")


def sym_from_name(name):
    return re.sub(r"_M\d+$", "", Path(name).stem)


def reset_run_files():
    for f in ("events.jsonl", "positions.json", "replay_status.json",
              "trades.jsonl", "signals.jsonl", "orders.jsonl",
              "order_results.jsonl"):
        (RUN_DIR / f).write_text("")
    for pat in ("snapshot_*.json", "rolling_*.json"):
        for p in RUN_DIR.glob(pat):
            try: p.unlink()
            except Exception: pass


def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("data_dir")
    ap.add_argument("--pattern", default="*_M1.csv")
    ap.add_argument("--only", default=None)
    ap.add_argument("--speed", type=float, default=0.0,
                    help="0 = max speed")
    ap.add_argument("--headless", action="store_true")
    args = ap.parse_args()

    d = Path(args.data_dir)
    csvs = sorted(d.glob(args.pattern))
    if args.only:
        f = [s.strip().lower() for s in args.only.split(",")]
        csvs = [c for c in csvs if any(x in c.name.lower() for x in f)]
    log.info(f"found {len(csvs)} files")

    app = load_config()
    app.prometheus.enabled = False
    reset_run_files()

    stop = threading.Event()
    t_dash = None
    if not args.headless:
        def _dash():
            try:
                run_dashboard(refresh_hz=8, stop_flag=stop.is_set)
            except Exception:
                log.exception("dashboard crashed")
        t_dash = threading.Thread(target=_dash, daemon=True)
        t_dash.start()
        time.sleep(0.5)

    batch_started = time.time()
    results = []
    try:
        for idx, csv_path in enumerate(csvs):
            symbol = sym_from_name(csv_path.name)
            log.info(f"=== [{idx+1}/{len(csvs)}] {symbol} ===")
            t0 = time.time()
            try:
                r = run_fast(
                    str(csv_path), symbol, app,
                    speed=args.speed,
                    files_total=len(csvs), files_done=idx,
                    file_idx=idx, batch_started_at=batch_started,
                )
                if r:
                    r["elapsed_s"] = round(time.time() - t0, 2)
                    r["bars_per_sec"] = int(r["bars"] / r["elapsed_s"]) \
                        if r["elapsed_s"] > 0 else 0
                    results.append(r)
                    (RESULTS_DIR / f"{symbol}.json").write_text(
                        json.dumps(r, indent=2))
                    log.info(
                        f"=== {symbol}: {r['bars']:,} bars in "
                        f"{r['elapsed_s']}s ({r['bars_per_sec']:,}/s) · "
                        f"trades={r['trades']} win%={100*r['wins']/max(1,r['trades']):.1f} · "
                        f"pnl={r['realized_pnl']:+.2f} ===")
            except Exception:
                log.exception(f"failed: {csv_path.name}")
    finally:
        if t_dash:
            time.sleep(1.0)
            stop.set()
            t_dash.join(timeout=3)

    log.info("=" * 110)
    log.info(f"{'symbol':28s} {'bars':>10s} {'sec':>6s} {'bars/s':>10s} "
             f"{'trades':>7s} {'win%':>6s} {'pnl':>12s} {'equity':>12s}")
    log.info("-" * 110)
    for r in results:
        log.info(f"{r['symbol'][:28]:28s} {r['bars']:>10,d} "
                 f"{r['elapsed_s']:>6.1f} {r['bars_per_sec']:>10,d} "
                 f"{r['trades']:>7d} "
                 f"{100*r['wins']/max(1,r['trades']):>6.1f} "
                 f"{r['realized_pnl']:>+12.2f} "
                 f"{r['final_equity']:>12.2f}")
    log.info("=" * 110)


if __name__ == "__main__":
    main()
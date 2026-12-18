"""
cli.py — Progressive training CLI with live progress.

Usage:
    python -m quant_ml.progressive.cli run            # auto-detect, train
    python -m quant_ml.progressive.cli run --limit 3  # batch limit
    python -m quant_ml.progressive.cli plan           # show plan
    python -m quant_ml.progressive.cli status         # show state
    python -m quant_ml.progressive.cli reset --all    # reset state
"""
import argparse
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

_PROJECT = Path(__file__).resolve().parents[2]
if str(_PROJECT) not in sys.path:
    sys.path.insert(0, str(_PROJECT))


# =============================================================================
# TERMINAL HELPERS
# =============================================================================
class Term:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    BLUE = "\033[34m"
    MAGENTA = "\033[35m"
    CYAN = "\033[36m"
    WHITE = "\033[37m"
    CLEAR_LINE = "\033[2K\r"


def _bar(current: int, total: int, width: int = 40, fill: str = "█", empty: str = "░") -> str:
    """ASCII progress bar."""
    if total <= 0:
        return empty * width
    pct = min(max(current / total, 0.0), 1.0)
    filled = int(pct * width)
    return fill * filled + empty * (width - filled)


def _fmt_duration(seconds: float) -> str:
    """Format seconds as 'Xm Ys' or 'Xs'."""
    if seconds < 60:
        return f"{seconds:.0f}s"
    minutes = int(seconds // 60)
    secs = int(seconds % 60)
    return f"{minutes}m{secs:02d}s"


def _print_progress(
    label: str,
    current: int,
    total: int,
    start_time: float,
    width: int = 30,
    extra: str = "",
):
    """Single-line live progress update."""
    elapsed = time.time() - start_time
    bar = _bar(current, total, width)
    pct = (current / total * 100) if total > 0 else 0

    # ETA
    if current > 0 and current < total:
        rate = current / max(elapsed, 1e-9)
        remaining = (total - current) / max(rate, 1e-9)
        eta = f" ETA {_fmt_duration(remaining)}"
    else:
        eta = ""

    line = (
        f"{Term.CLEAR_LINE}"
        f"{Term.CYAN}{label:<20}{Term.RESET} "
        f"[{bar}] "
        f"{Term.BOLD}{current}/{total}{Term.RESET} "
        f"({pct:>5.1f}%) "
        f"{Term.DIM}{_fmt_duration(elapsed)}{eta}{Term.RESET}"
    )
    if extra:
        line += f" {Term.YELLOW}{extra}{Term.RESET}"

    sys.stdout.write(line)
    sys.stdout.flush()


def _print_timer(start_time: float, label: str = "Elapsed"):
    """Print elapsed time without newline (for updating)."""
    elapsed = time.time() - start_time
    sys.stdout.write(f"{Term.CLEAR_LINE}{Term.DIM}{label}: {_fmt_duration(elapsed)}{Term.RESET}")
    sys.stdout.flush()


def _print_spinner(message: str, duration: float, chars="⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"):
    """Print a spinner while something's running (blocking)."""
    start = time.time()
    i = 0
    while time.time() - start < duration:
        sys.stdout.write(f"{Term.CLEAR_LINE}{Term.CYAN}{chars[i % len(chars)]}{Term.RESET} {message}")
        sys.stdout.flush()
        time.sleep(0.1)
        i += 1
    sys.stdout.write(Term.CLEAR_LINE)
    sys.stdout.flush()


# =============================================================================
# RUN COMMAND — WITH LIVE PROGRESS
# =============================================================================
def cmd_run(args):
    from quant_ml.progressive.trainer import ProgressiveTrainer, ProgressiveConfig
    from quant_ml.progressive.discovery import (
        discover_all, list_strategies_from_engine, find_mt5_file,
    )
    from quant_ml.progressive.state import TrainingState

    config = ProgressiveConfig(
        state_path=args.state or "data/models/training_state.json",
        models_root=args.models_root or "data/models",
        folds=args.folds,
        hpo=args.hpo,
        hpo_trials=args.hpo_trials,
        force_retrain=args.force,
        max_cells_per_run=args.limit,
        strategies_per_cell=args.strategies_per_cell,
        symbols=args.symbols.split(",") if args.symbols else None,
        timeframes=args.timeframes.split(",") if args.timeframes else None,
    )

    # --- Header
    print(f"{Term.BOLD}{Term.CYAN}{'═' * 76}{Term.RESET}")
    print(f"{Term.BOLD}{Term.CYAN}  PROGRESSIVE TRAINING{Term.RESET}  {Term.DIM}{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}{Term.RESET}")
    print(f"{Term.BOLD}{Term.CYAN}{'═' * 76}{Term.RESET}")
    print()

    run_start = time.time()

    # --- Step 1: Discovery
    print(f"{Term.BOLD}[1/4]{Term.RESET} Discovering data and workloads...")
    t0 = time.time()
    universe = discover_all()
    strategies = list_strategies_from_engine()
    legacy_count = len([s for s in strategies if not s.startswith("quantX:")])
    quantx_count = len(strategies) - legacy_count

    print(f"  {Term.GREEN}✓{Term.RESET} Data:       {Term.BOLD}{len(universe.mt5_files)}{Term.RESET} CSVs, "
          f"{len(universe.live_sessions)} live sessions, {len(universe.backtest_results)} backtests")
    print(f"  {Term.GREEN}✓{Term.RESET} Universe:   {Term.BOLD}{len(universe.symbols)}{Term.RESET} symbols × "
          f"{len(universe.timeframes)} timeframes")
    print(f"  {Term.GREEN}✓{Term.RESET} Strategies: {Term.BOLD}{len(strategies)}{Term.RESET} "
          f"(legacy={legacy_count}, quantX={quantx_count})")
    print(f"  {Term.DIM}({_fmt_duration(time.time() - t0)}){Term.RESET}")
    print()

    # --- Step 2: Planning
    print(f"{Term.BOLD}[2/4]{Term.RESET} Planning cells...")
    t0 = time.time()

    trainer = ProgressiveTrainer(config)
    symbols = config.symbols or universe.symbols
    timeframes = config.timeframes or universe.timeframes

    cells_to_train = []
    cells_up_to_date = []

    for symbol in symbols:
        for tf in timeframes:
            csv_path = find_mt5_file(symbol, tf)
            if csv_path is None:
                continue

            cell_strategies = trainer._pick_strategies(strategies, symbol, tf)
            if not cell_strategies:
                continue

            cell_state = trainer.state.get("|".join(cell_strategies), symbol, tf)
            current_hash = trainer._compute_hash(csv_path, len(cell_strategies))
            current_rows = trainer._count_rows(csv_path)

            if cell_state and cell_state.is_up_to_date(current_hash, current_rows):
                if not config.force_retrain:
                    cells_up_to_date.append({
                        "symbol": symbol, "tf": tf, "strategies": cell_strategies,
                    })
                    continue

            cells_to_train.append({
                "symbol": symbol,
                "tf": tf,
                "csv_path": csv_path,
                "strategies": cell_strategies,
                "current_hash": current_hash,
                "current_rows": current_rows,
            })

    if config.max_cells_per_run:
        cells_to_train = cells_to_train[:config.max_cells_per_run]

    print(f"  {Term.GREEN}✓{Term.RESET} Pending:    {Term.BOLD}{Term.YELLOW}{len(cells_to_train)}{Term.RESET} cells need training")
    print(f"  {Term.GREEN}✓{Term.RESET} Up to date: {Term.BOLD}{len(cells_up_to_date)}{Term.RESET} cells already trained")
    if config.max_cells_per_run:
        print(f"  {Term.DIM}(limited to {config.max_cells_per_run} this run){Term.RESET}")
    print(f"  {Term.DIM}({_fmt_duration(time.time() - t0)}){Term.RESET}")
    print()

    if not cells_to_train:
        print(f"{Term.GREEN}{Term.BOLD}  ✓ Nothing to train — all cells up to date{Term.RESET}")
        return 0

    # --- Step 3: Training with progress
    print(f"{Term.BOLD}[3/4]{Term.RESET} Training {Term.BOLD}{len(cells_to_train)}{Term.RESET} cell(s)...")
    print()

    trained_count = 0
    failed_count = 0
    results = []

    training_start = time.time()
    total_cells = len(cells_to_train)

    for idx, cell in enumerate(cells_to_train, 1):
        cell_label = f"{cell['symbol']}/{cell['tf']}"
        cell_start = time.time()

        # Progress bar line
        _print_progress(
            label=f"Cell {idx}/{total_cells}",
            current=idx - 1,
            total=total_cells,
            start_time=training_start,
            extra=f"▶ {cell_label}",
        )

        try:
            # Train silently (trainer logs to file, not stdout during run)
            import contextlib
            import io
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                result = trainer._train_cell(cell)

            cell_duration = time.time() - cell_start

            if result["status"] == "trained":
                trained_count += 1
                results.append({
                    "cell": cell_label,
                    "status": "trained",
                    "duration": cell_duration,
                    "version": result["version"],
                    "dsr": result.get("deflated_sharpe", 0),
                    "edge": result.get("mean_edge", 0),
                })
                # Final progress for this cell
                _print_progress(
                    label=f"Cell {idx}/{total_cells}",
                    current=idx,
                    total=total_cells,
                    start_time=training_start,
                    extra=f"✓ {cell_label} ({_fmt_duration(cell_duration)}) DSR={result.get('deflated_sharpe', 0):.2f}",
                )
            else:
                failed_count += 1
                results.append({
                    "cell": cell_label,
                    "status": "failed",
                    "duration": cell_duration,
                    "error": result.get("error", "unknown"),
                })
                _print_progress(
                    label=f"Cell {idx}/{total_cells}",
                    current=idx,
                    total=total_cells,
                    start_time=training_start,
                    extra=f"✗ {cell_label} ({_fmt_duration(cell_duration)})",
                )

        except Exception as e:
            failed_count += 1
            cell_duration = time.time() - cell_start
            trainer.state.mark_failed(
                "|".join(cell["strategies"]),
                cell["symbol"],
                cell["tf"],
                str(e),
            )
            trainer.state.save()

            results.append({
                "cell": cell_label,
                "status": "failed",
                "duration": cell_duration,
                "error": str(e)[:80],
            })
            _print_progress(
                label=f"Cell {idx}/{total_cells}",
                current=idx,
                total=total_cells,
                start_time=training_start,
                extra=f"✗ {cell_label}: {str(e)[:40]}",
            )

        # Newline to end the progress line cleanly
        sys.stdout.write("\n")
        sys.stdout.flush()

    total_duration = time.time() - training_start
    print()
    print(f"  {Term.DIM}({_fmt_duration(total_duration)}){Term.RESET}")
    print()

    # --- Step 4: Summary
    print(f"{Term.BOLD}[4/4]{Term.RESET} Run complete")
    print()
    print(f"{Term.BOLD}{Term.CYAN}{'─' * 76}{Term.RESET}")
    print(f"  {Term.GREEN}Trained:{Term.RESET}  {Term.BOLD}{trained_count}{Term.RESET}")
    print(f"  {Term.RED}Failed:{Term.RESET}   {Term.BOLD}{failed_count}{Term.RESET}")
    print(f"  {Term.DIM}Skipped:{Term.RESET}  {len(cells_up_to_date)}")
    print(f"  {Term.DIM}Total:{Term.RESET}    {_fmt_duration(time.time() - run_start)}")
    print(f"{Term.BOLD}{Term.CYAN}{'─' * 76}{Term.RESET}")
    print()

    if results:
        print(f"{Term.BOLD}  RESULTS:{Term.RESET}")
        print(f"  {Term.DIM}{'Cell':<20} {'Status':<10} {'Duration':<10} {'DSR':<8} {'Edge':<8}{Term.RESET}")
        for r in results:
            status_color = Term.GREEN if r["status"] == "trained" else Term.RED
            status_icon = "✓" if r["status"] == "trained" else "✗"
            dsr = f"{r.get('dsr', 0):.2f}" if "dsr" in r else "-"
            edge = f"{r.get('edge', 0):+.3f}" if "edge" in r else "-"
            print(f"  {r['cell']:<20} {status_color}{status_icon} {r['status']:<8}{Term.RESET} "
                  f"{_fmt_duration(r['duration']):<10} {dsr:<8} {edge:<8}")
        print()

    state_summary = trainer.state.summary()
    print(f"{Term.DIM}  State: {state_summary['total']} cells total "
          f"({state_summary['trained']} trained, {state_summary['pending']} pending, "
          f"{state_summary['failed']} failed){Term.RESET}")
    print(f"{Term.DIM}  Log:   {trainer.log_file}{Term.RESET}")
    print()
    print(f"{Term.BOLD}{Term.CYAN}{'═' * 76}{Term.RESET}")

    return 0 if failed_count == 0 else 1


# =============================================================================
# STATUS COMMAND
# =============================================================================
def cmd_status(args):
    from quant_ml.progressive.state import TrainingState
    from quant_ml.progressive.discovery import discover_all

    state = TrainingState(args.state or "data/models/training_state.json")
    universe = discover_all()

    print(f"{Term.BOLD}{Term.CYAN}{'═' * 76}{Term.RESET}")
    print(f"{Term.BOLD}{Term.CYAN}  PROGRESSIVE TRAINING STATUS{Term.RESET}")
    print(f"{Term.BOLD}{Term.CYAN}{'═' * 76}{Term.RESET}")
    print()

    print(f"  {Term.BOLD}DATA:{Term.RESET}")
    print(f"    {universe.summary()}")
    print()

    print(f"  {Term.BOLD}STATE:{Term.RESET}")
    summary = state.summary()
    print(f"    Total cells tracked: {Term.BOLD}{summary['total']}{Term.RESET}")

    # Status bar
    for status, count in sorted(summary["by_status"].items()):
        color = {
            "trained": Term.GREEN,
            "pending": Term.YELLOW,
            "failed": Term.RED,
            "stale": Term.MAGENTA,
        }.get(status, Term.DIM)
        bar = _bar(count, summary["total"], width=20, fill="█", empty="░")
        print(f"      {color}{status:<10}{Term.RESET} {bar} {count}")
    print()

    if state.cells:
        trained_cells = [c for c in state.cells.values() if c.status == "trained"]
        if trained_cells:
            # Sort by DSR descending
            trained_cells.sort(key=lambda c: c.last_deflated_sharpe, reverse=True)

            print(f"  {Term.BOLD}TRAINED CELLS ({len(trained_cells)}):{Term.RESET}")
            print(f"  {Term.DIM}{'Symbol':<18} {'TF':<5} {'DSR':<7} {'Edge':<8} {'WinRate':<8} {'Trades':<7} {'Signif':<8}{Term.RESET}")
            print(f"  {Term.DIM}{'─' * 68}{Term.RESET}")
            for cell in trained_cells[:20]:
                sig_icon = f"{Term.GREEN}✓{Term.RESET}" if cell.last_is_significant else f"{Term.RED}✗{Term.RESET}"
                dsr_color = Term.GREEN if cell.last_deflated_sharpe > 0.95 else Term.YELLOW
                print(f"  {cell.symbol:<18} {cell.timeframe:<5} "
                      f"{dsr_color}{cell.last_deflated_sharpe:<7.3f}{Term.RESET} "
                      f"{cell.last_oos_edge:+7.3f}  "
                      f"{cell.last_oos_win_rate*100:>6.1f}%  "
                      f"{cell.last_n_trades:<7} {sig_icon}")
            if len(trained_cells) > 20:
                print(f"  {Term.DIM}... and {len(trained_cells) - 20} more{Term.RESET}")
            print()

        # Failed cells
        failed_cells = [c for c in state.cells.values() if c.status == "failed"]
        if failed_cells:
            print(f"  {Term.BOLD}{Term.RED}FAILED CELLS ({len(failed_cells)}):{Term.RESET}")
            for cell in failed_cells[:10]:
                err = (cell.last_error or "")[:60]
                print(f"  {Term.RED}✗{Term.RESET} {cell.symbol}/{cell.timeframe:<5} "
                      f"{Term.DIM}{err}{Term.RESET}")
            if len(failed_cells) > 10:
                print(f"  {Term.DIM}... and {len(failed_cells) - 10} more{Term.RESET}")
            print()

    print(f"{Term.BOLD}{Term.CYAN}{'═' * 76}{Term.RESET}")
    return 0


# =============================================================================
# PLAN COMMAND
# =============================================================================
def cmd_plan(args):
    from quant_ml.progressive.discovery import (
        discover_all, list_strategies_from_engine, find_mt5_file,
    )
    from quant_ml.progressive.trainer import ProgressiveTrainer, ProgressiveConfig, HIGH_SIGNAL_STRATEGIES
    from quant_ml.progressive.state import TrainingState

    config = ProgressiveConfig(
        state_path=args.state or "data/models/training_state.json",
        force_retrain=False,
        max_cells_per_run=args.limit,
    )
    trainer = ProgressiveTrainer(config)

    print(f"{Term.BOLD}{Term.CYAN}{'═' * 76}{Term.RESET}")
    print(f"{Term.BOLD}{Term.CYAN}  TRAINING PLAN{Term.RESET}")
    print(f"{Term.BOLD}{Term.CYAN}{'═' * 76}{Term.RESET}")
    print()

    universe = discover_all()
    strategies = list_strategies_from_engine(verbose=False)
    legacy_count = len([s for s in strategies if not s.startswith("quantX:")])
    quantx_count = len(strategies) - legacy_count

    print(f"  {Term.BOLD}Universe:{Term.RESET}   {universe.summary()}")
    print(f"  {Term.BOLD}Strategies:{Term.RESET} {len(strategies)} (legacy={legacy_count}, quantX={quantx_count})")
    print(f"  {Term.BOLD}Pool:{Term.RESET}       {len([s for s in HIGH_SIGNAL_STRATEGIES if s in strategies])} signal-rich strategies available")
    print()

    if not strategies:
        print(f"  {Term.RED}✗ NO STRATEGIES FOUND — cannot plan{Term.RESET}")
        return 1

    planned = []
    up_to_date = 0
    no_data = 0

    for symbol in universe.symbols:
        for tf in universe.timeframes:
            csv_path = find_mt5_file(symbol, tf)
            if csv_path is None:
                no_data += 1
                continue

            cell_strategies = trainer._pick_strategies(strategies, symbol, tf)
            if not cell_strategies:
                continue

            cell_state = trainer.state.get("|".join(cell_strategies), symbol, tf)
            current_hash = trainer._compute_hash(csv_path, len(cell_strategies))
            current_rows = trainer._count_rows(csv_path)

            if cell_state and cell_state.is_up_to_date(current_hash, current_rows):
                up_to_date += 1
            else:
                planned.append({
                    "symbol": symbol,
                    "tf": tf,
                    "strategies": cell_strategies,
                    "state": cell_state.status if cell_state else "new",
                    "csv": csv_path,
                })

    if config.max_cells_per_run:
        planned = planned[:config.max_cells_per_run]

    print(f"  {Term.GREEN}✓{Term.RESET} Would train: {Term.BOLD}{Term.YELLOW}{len(planned)}{Term.RESET} cells")
    print(f"  {Term.GREEN}✓{Term.RESET} Up to date:  {Term.BOLD}{up_to_date}{Term.RESET} cells")
    if no_data:
        print(f"  {Term.DIM}○ {no_data} (symbol × timeframe) pairs without CSV files{Term.RESET}")
    print()

    if planned:
        print(f"  {Term.BOLD}{'Symbol':<18} {'TF':<5} {'State':<10} {'Strategies'}{Term.RESET}")
        print(f"  {Term.DIM}{'─' * 76}{Term.RESET}")
        for cell in planned[:30]:
            strat_short = ", ".join(s.replace("quantX: ", "") for s in cell["strategies"])
            if len(strat_short) > 40:
                strat_short = strat_short[:37] + "..."
            state_color = {
                "new": Term.GREEN,
                "failed": Term.RED,
                "pending": Term.YELLOW,
                "stale": Term.MAGENTA,
            }.get(cell["state"], Term.DIM)
            print(f"  {cell['symbol']:<18} {cell['tf']:<5} "
                  f"{state_color}{cell['state']:<10}{Term.RESET} "
                  f"{Term.DIM}{strat_short}{Term.RESET}")
        if len(planned) > 30:
            print(f"  {Term.DIM}... and {len(planned) - 30} more{Term.RESET}")
        print()

    # Estimate
    if planned:
        est_per_cell = 120  # ~2 min per cell (with 3 strategies)
        total_est = len(planned) * est_per_cell
        print(f"  {Term.DIM}Estimated time: {_fmt_duration(total_est)} "
              f"({_fmt_duration(est_per_cell)} per cell){Term.RESET}")
        print()

    print(f"{Term.BOLD}{Term.CYAN}{'═' * 76}{Term.RESET}")
    return 0


# =============================================================================
# RESET COMMAND
# =============================================================================
def cmd_reset(args):
    from quant_ml.progressive.state import TrainingState

    state = TrainingState(args.state or "data/models/training_state.json")

    if args.all:
        state.cells.clear()
        print(f"{Term.GREEN}✓{Term.RESET} Reset all cells")
    elif args.symbol and args.timeframe:
        keys = [k for k, v in state.cells.items()
                if v.symbol == args.symbol and v.timeframe == args.timeframe]
        for k in keys:
            state.cells.pop(k, None)
        print(f"{Term.GREEN}✓{Term.RESET} Reset {len(keys)} cells for {args.symbol}/{args.timeframe}")
    else:
        print(f"{Term.RED}✗{Term.RESET} Specify --all or --symbol and --timeframe")
        return 1

    state.save()
    return 0


# =============================================================================
# MAIN PARSER
# =============================================================================
def main():
    parser = argparse.ArgumentParser(
        description="Progressive auto-detect ML training",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Train all pending cells")
    p_run.add_argument("--state", default=None)
    p_run.add_argument("--models-root", default=None)
    p_run.add_argument("--force", action="store_true")
    p_run.add_argument("--limit", type=int, default=None)
    p_run.add_argument("--folds", type=int, default=3)
    p_run.add_argument("--hpo", action="store_true")
    p_run.add_argument("--hpo-trials", type=int, default=10)
    p_run.add_argument("--strategies-per-cell", type=int, default=3)
    p_run.add_argument("--symbols", default=None)
    p_run.add_argument("--timeframes", default=None)
    p_run.set_defaults(func=cmd_run)

    p_status = sub.add_parser("status", help="Show current training state")
    p_status.add_argument("--state", default=None)
    p_status.set_defaults(func=cmd_status)

    p_plan = sub.add_parser("plan", help="Show what would be trained")
    p_plan.add_argument("--state", default=None)
    p_plan.add_argument("--limit", type=int, default=None)
    p_plan.set_defaults(func=cmd_plan)

    p_reset = sub.add_parser("reset", help="Reset training state")
    p_reset.add_argument("--state", default=None)
    p_reset.add_argument("--all", action="store_true")
    p_reset.add_argument("--symbol", default=None)
    p_reset.add_argument("--timeframe", default=None)
    p_reset.set_defaults(func=cmd_reset)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
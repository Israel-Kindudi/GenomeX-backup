"""
scan_suite.py — Walk addon strategies across every symbol/timeframe in data/clean.

For each (strategy, symbol, timeframe):
  - Precompute indicators once.
  - Walk every bar.
  - Track position with gating (entry only when flat, exit only when in position).
  - Count actions, measure per-action signal frequency.
  - Capture errors and time cost.

Outputs:
  - Rich live dashboard during run.
  - CSV report at backtest_reports/experiments/addon_scan_<timestamp>.csv
  - JSON summary at backtest_reports/experiments/addon_scan_<timestamp>.json

Usage:
    python scripts/scan_suite.py
    python scripts/scan_suite.py --data-root data/clean --out backtest_reports/experiments
    python scripts/scan_suite.py --strategies ScalpingEMARibbon,TrendDonchianATR
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
import time
import traceback
from dataclasses import dataclass, asdict, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Type

# Repo root on sys.path
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import pandas as pd
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.progress import (
    Progress, BarColumn, TextColumn, TimeElapsedColumn,
    TimeRemainingColumn, MofNCompleteColumn, SpinnerColumn,
)
from rich.table import Table
from rich.text import Text

from strategies.research.mt5_loader import normalize_mt5_df
from strategies.registry_addons import ADDON_REGISTRY


console = Console()


# ---------- data structures ----------

@dataclass
class ScanResult:
    strategy: str
    symbol: str
    timeframe: str
    rows: int
    hold: int = 0
    buy: int = 0
    sell: int = 0
    close_long: int = 0
    close_short: int = 0
    skip: int = 0
    errors: int = 0
    seconds: float = 0.0
    error_msg: str = ""
    end_position: int = 0
    action_rate_pct: float = 0.0

    def to_row(self) -> dict:
        d = asdict(self)
        total = self.hold + self.buy + self.sell + self.close_long + self.close_short + self.skip + self.errors
        d["total_bars"] = total
        d["action_rate_pct"] = round(100.0 * (self.buy + self.sell) / max(total, 1), 3)
        return d


# ---------- discovery ----------

def discover_csvs(data_root: Path) -> List[tuple]:
    """
    Returns list of (path, symbol, timeframe) from OHLC_<symbol>_<tf>.csv naming.
    """
    out = []
    for p in sorted(data_root.glob("OHLC_*.csv")):
        stem = p.stem  # OHLC_BreakX 1200_M15
        if not stem.startswith("OHLC_"):
            continue
        rest = stem[len("OHLC_"):]
        if "_" not in rest:
            continue
        symbol, tf = rest.rsplit("_", 1)
        out.append((p, symbol, tf))
    return out


# ---------- core scan ----------

def scan_one(strategy_cls: Type, df: pd.DataFrame) -> ScanResult:
    """Walk every bar, gate by position state, count actions."""
    symbol = "?"
    tf = "?"

    t0 = time.perf_counter()

    result = ScanResult(strategy=symbol, symbol=symbol, timeframe=tf, rows=len(df))

    try:
        strat = strategy_cls()
        ind = strat.precompute_indicators(df)
    except Exception as e:
        result.errors = 1
        result.error_msg = f"precompute: {type(e).__name__}: {e}"
        result.seconds = time.perf_counter() - t0
        return result

    pos = 0

    for i in range(len(df)):
        try:
            sig = strat.generate_signal_with_indicators(df, ind, i)
        except Exception as e:
            result.errors += 1
            if not result.error_msg:
                result.error_msg = f"bar {i}: {type(e).__name__}: {e}"
            continue

        action = sig.get("action", "HOLD") if isinstance(sig, dict) else "HOLD"

        if action == "BUY":
            if pos == 0:
                pos = 1
                result.buy += 1
            else:
                result.skip += 1
        elif action == "SELL":
            if pos == 0:
                pos = -1
                result.sell += 1
            else:
                result.skip += 1
        elif action == "CLOSE_LONG":
            if pos == 1:
                pos = 0
                result.close_long += 1
            else:
                result.skip += 1
        elif action == "CLOSE_SHORT":
            if pos == -1:
                pos = 0
                result.close_short += 1
            else:
                result.skip += 1
        else:
            result.hold += 1

    result.end_position = pos
    result.seconds = time.perf_counter() - t0
    return result


# ---------- dashboard ----------

def make_table(results: List[ScanResult], total: int) -> Table:
    table = Table(title=f"Addon scan — {len(results)}/{total} complete", expand=True)
    table.add_column("Strategy", style="cyan", no_wrap=True)
    table.add_column("Symbol", style="magenta", no_wrap=True)
    table.add_column("TF", style="magenta", no_wrap=True)
    table.add_column("Rows", justify="right")
    table.add_column("BUY", justify="right", style="green")
    table.add_column("SELL", justify="right", style="red")
    table.add_column("Rate %", justify="right")
    table.add_column("Err", justify="right", style="yellow")
    table.add_column("Sec", justify="right")

    # show last N to keep the terminal readable
    for r in results[-20:]:
        total_bars = r.hold + r.buy + r.sell + r.close_long + r.close_short + r.skip + r.errors
        rate = 100.0 * (r.buy + r.sell) / max(total_bars, 1)
        rate_style = "green" if 0.5 <= rate <= 6.0 else ("yellow" if rate > 0 else "red")
        table.add_row(
            r.strategy[:22],
            r.symbol[:20],
            r.timeframe,
            f"{r.rows}",
            f"{r.buy}",
            f"{r.sell}",
            Text(f"{rate:.2f}", style=rate_style),
            f"{r.errors}",
            f"{r.seconds:.1f}",
        )
    return table


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-root", default="data/clean")
    ap.add_argument("--out", default="backtest_reports/experiments")
    ap.add_argument("--strategies", default="", help="comma-separated names; empty = all registered")
    ap.add_argument("--tail", type=int, default=0, help="if >0, only scan last N bars per file")
    args = ap.parse_args()

    data_root = Path(args.data_root)
    if not data_root.exists():
        console.print(f"[red]Data root not found:[/red] {data_root}")
        sys.exit(1)

    files = discover_csvs(data_root)
    if not files:
        console.print(f"[red]No OHLC_*.csv files found under[/red] {data_root}")
        sys.exit(1)

    if args.strategies:
        wanted = {s.strip() for s in args.strategies.split(",") if s.strip()}
        strategies = {k: v for k, v in ADDON_REGISTRY.items() if k in wanted}
    else:
        strategies = dict(ADDON_REGISTRY)

    if not strategies:
        console.print("[red]No strategies selected.[/red]")
        sys.exit(1)

    console.print(Panel.fit(
        f"[bold]Addon scan suite[/bold]\n"
        f"Data root:   {data_root}\n"
        f"Files:       {len(files)}\n"
        f"Strategies:  {len(strategies)}\n"
        f"Total runs:  {len(files) * len(strategies)}\n"
        f"Tail:        {args.tail if args.tail else 'full'}",
        title="Configuration",
    ))

    results: List[ScanResult] = []
    errors_log: List[dict] = []

    # Build list of (strategy, cls, path, symbol, tf)
    work = []
    for name, cls in strategies.items():
        for path, symbol, tf in files:
            work.append((name, cls, path, symbol, tf))

    progress = Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
        console=console,
    )
    task = progress.add_task("scanning", total=len(work))

    with Live(progress, console=console, refresh_per_second=8):
        for name, cls, path, symbol, tf in work:
            progress.update(task, description=f"{name} | {symbol} | {tf}")
            try:
                df = normalize_mt5_df(pd.read_csv(path))
                if args.tail and len(df) > args.tail:
                    df = df.tail(args.tail).copy()
            except Exception as e:
                errors_log.append({
                    "strategy": name, "symbol": symbol, "tf": tf,
                    "stage": "load", "error": f"{type(e).__name__}: {e}",
                    "trace": traceback.format_exc(),
                })
                progress.advance(task)
                continue

            try:
                r = scan_one(cls, df)
            except Exception as e:
                errors_log.append({
                    "strategy": name, "symbol": symbol, "tf": tf,
                    "stage": "scan", "error": f"{type(e).__name__}: {e}",
                    "trace": traceback.format_exc(),
                })
                progress.advance(task)
                continue

            r.strategy = name
            r.symbol = symbol
            r.timeframe = tf
            results.append(r)

            progress.advance(task)

            if len(results) % 10 == 0:
                progress.console.print(make_table(results, len(work)))

    # Final report
    console.rule("[bold]Scan complete[/bold]")

    df_report = pd.DataFrame([r.to_row() for r in results])
    if not df_report.empty:
        df_report = df_report.sort_values(
            ["strategy", "timeframe", "symbol"]
        ).reset_index(drop=True)

    summary = Table(title="Summary by strategy", expand=True)
    summary.add_column("Strategy")
    summary.add_column("Runs", justify="right")
    summary.add_column("Rows", justify="right")
    summary.add_column("BUY", justify="right")
    summary.add_column("SELL", justify="right")
    summary.add_column("Mean rate %", justify="right")
    summary.add_column("Errors", justify="right")

    for name in sorted({r.strategy for r in results}):
        subset = [r for r in results if r.strategy == name]
        tot_bars = sum(r.hold + r.buy + r.sell + r.close_long + r.close_short + r.skip + r.errors for r in subset)
        tot_buy = sum(r.buy for r in subset)
        tot_sell = sum(r.sell for r in subset)
        rate = 100.0 * (tot_buy + tot_sell) / max(tot_bars, 1)
        summary.add_row(
            name,
            f"{len(subset)}",
            f"{tot_bars}",
            f"{tot_buy}",
            f"{tot_sell}",
            f"{rate:.2f}",
            f"{sum(r.errors for r in subset)}",
        )

    console.print(summary)

    if errors_log:
        console.rule("[red]Errors[/red]")
        for e in errors_log[:20]:
            console.print(f"[red]{e['strategy']}[/red] {e['symbol']} {e['tf']} [{e['stage']}]: {e['error']}")

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    csv_path = out_dir / f"addon_scan_{ts}.csv"
    json_path = out_dir / f"addon_scan_{ts}.json"

    if not df_report.empty:
        df_report.to_csv(csv_path, index=False)

    payload = {
        "timestamp": ts,
        "data_root": str(data_root),
        "files": len(files),
        "strategies": list(strategies.keys()),
        "rows": [r.to_row() for r in results],
        "errors": errors_log,
    }
    json_path.write_text(json.dumps(payload, indent=2, default=str))

    console.print(f"\n[green]Wrote[/green] {csv_path}")
    console.print(f"[green]Wrote[/green] {json_path}")


if __name__ == "__main__":
    main()
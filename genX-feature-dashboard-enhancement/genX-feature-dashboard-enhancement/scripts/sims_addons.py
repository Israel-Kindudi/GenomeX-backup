"""
sim_addons.py — SL/TP-aware trade simulator for addon strategies.

For each (strategy, file):
  - Precompute indicators once.
  - Walk every bar.
  - On BUY/SELL: record entry, SL, TP, and open a virtual trade.
  - On subsequent bars: check if SL or TP was hit.
  - On CLOSE_*: exit at bar close.
  - Record trade outcome, then resume.

Outputs per (strategy, symbol, tf):
  trades, win_rate, avg_win, avg_loss, profit_factor,
  total_pnl (price units), max_dd, avg_hold_bars, trades_per_1k_bars

Usage:
    python scripts/sim_addons.py
    python scripts/sim_addons.py --data-root data/clean --tail 20000
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass, asdict, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Type

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import numpy as np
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


@dataclass
class SimResult:
    strategy: str
    symbol: str
    timeframe: str
    rows: int
    trades: int = 0
    wins: int = 0
    losses: int = 0
    total_pnl: float = 0.0
    gross_win: float = 0.0
    gross_loss: float = 0.0
    max_dd: float = 0.0
    avg_hold_bars: float = 0.0
    seconds: float = 0.0
    errors: int = 0
    error_msg: str = ""

    def to_row(self) -> dict:
        d = asdict(self)
        d["win_rate"] = round(self.wins / self.trades, 4) if self.trades else 0.0
        d["profit_factor"] = round(self.gross_win / abs(self.gross_loss), 3) if self.gross_loss < 0 else float("inf")
        d["trades_per_1k"] = round(1000 * self.trades / self.rows, 3) if self.rows else 0.0
        return d


def discover_csvs(data_root: Path) -> List[tuple]:
    out = []
    for p in sorted(data_root.glob("OHLC_*.csv")):
        stem = p.stem
        if not stem.startswith("OHLC_") or "_" not in stem[len("OHLC_"):]:
            continue
        rest = stem[len("OHLC_"):]
        symbol, tf = rest.rsplit("_", 1)
        out.append((p, symbol, tf))
    return out


def simulate_one(strategy_cls: Type, df: pd.DataFrame, strategy_name: str) -> SimResult:
    res = SimResult(strategy=strategy_name, symbol="?", timeframe="?", rows=len(df))
    t0 = time.perf_counter()

    try:
        strat = strategy_cls()
        ind = strat.precompute_indicators(df)
    except Exception as e:
        res.errors = 1
        res.error_msg = f"precompute: {type(e).__name__}: {e}"
        res.seconds = time.perf_counter() - t0
        return res

    # Use OHLC arrays
    cols = {c.lower(): c for c in df.columns}
    highs = df[cols["high"]].values
    lows = df[cols["low"]].values
    closes = df[cols["close"]].values

    pnl_curve = [0.0]
    pos = 0            # 0 flat, +1 long, -1 short
    entry = 0.0
    sl = 0.0
    tp = 0.0
    entry_bar = 0
    hold_bars = []

    for i in range(len(df)):
        # If in a position, check SL/TP hit BEFORE looking at new signals
        if pos != 0:
            hi = highs[i]
            lo = lows[i]
            hit_price = None
            if pos == 1:
                if lo <= sl:
                    hit_price = sl
                elif hi >= tp:
                    hit_price = tp
            else:
                if hi >= sl:
                    hit_price = sl
                elif lo <= tp:
                    hit_price = tp

            if hit_price is not None:
                pnl = (hit_price - entry) if pos == 1 else (entry - hit_price)
                res.trades += 1
                res.total_pnl += pnl
                if pnl > 0:
                    res.wins += 1
                    res.gross_win += pnl
                else:
                    res.losses += 1
                    res.gross_loss += pnl
                pnl_curve.append(res.total_pnl)
                hold_bars.append(i - entry_bar)
                pos = 0
                continue

        # Generate signal
        try:
            sig = strat.generate_signal_with_indicators(df, ind, i)
        except Exception as e:
            res.errors += 1
            if not res.error_msg:
                res.error_msg = f"bar {i}: {type(e).__name__}: {e}"
            continue

        action = sig.get("action", "HOLD") if isinstance(sig, dict) else "HOLD"

        if action == "BUY" and pos == 0:
            pos = 1
            entry = float(sig["entry"])
            sl = float(sig["stop_loss"])
            tp = float(sig["take_profit"])
            entry_bar = i
        elif action == "SELL" and pos == 0:
            pos = -1
            entry = float(sig["entry"])
            sl = float(sig["stop_loss"])
            tp = float(sig["take_profit"])
            entry_bar = i
        elif action == "CLOSE_LONG" and pos == 1:
            price = closes[i]
            pnl = price - entry
            res.trades += 1
            res.total_pnl += pnl
            if pnl > 0:
                res.wins += 1
                res.gross_win += pnl
            else:
                res.losses += 1
                res.gross_loss += pnl
            pnl_curve.append(res.total_pnl)
            hold_bars.append(i - entry_bar)
            pos = 0
        elif action == "CLOSE_SHORT" and pos == -1:
            price = closes[i]
            pnl = entry - price
            res.trades += 1
            res.total_pnl += pnl
            if pnl > 0:
                res.wins += 1
                res.gross_win += pnl
            else:
                res.losses += 1
                res.gross_loss += pnl
            pnl_curve.append(res.total_pnl)
            hold_bars.append(i - entry_bar)
            pos = 0

    # Force close at end
    if pos != 0 and len(df) > 0:
        price = closes[-1]
        pnl = (price - entry) if pos == 1 else (entry - price)
        res.trades += 1
        res.total_pnl += pnl
        if pnl > 0:
            res.wins += 1
            res.gross_win += pnl
        else:
            res.losses += 1
            res.gross_loss += pnl
        pnl_curve.append(res.total_pnl)
        hold_bars.append(len(df) - 1 - entry_bar)

    # Max drawdown on trade PnL curve
    if pnl_curve:
        arr = np.array(pnl_curve)
        peak = np.maximum.accumulate(arr)
        dd = arr - peak
        res.max_dd = float(dd.min())

    res.avg_hold_bars = float(np.mean(hold_bars)) if hold_bars else 0.0
    res.seconds = time.perf_counter() - t0
    return res


def make_summary_table(results: List[SimResult]) -> Table:
    t = Table(title="Trade simulation summary", expand=True)
    t.add_column("Strategy", style="cyan")
    t.add_column("Trades", justify="right")
    t.add_column("Win %", justify="right")
    t.add_column("PF", justify="right")
    t.add_column("PnL", justify="right")
    t.add_column("Max DD", justify="right")
    t.add_column("Avg hold", justify="right")
    t.add_column("Trd/1k", justify="right")

    for name in sorted({r.strategy for r in results}):
        subset = [r for r in results if r.strategy == name]
        trades = sum(r.trades for r in subset)
        wins = sum(r.wins for r in subset)
        gw = sum(r.gross_win for r in subset)
        gl = sum(r.gross_loss for r in subset)
        total_pnl = sum(r.total_pnl for r in subset)
        max_dd = min((r.max_dd for r in subset), default=0.0)
        rows = sum(r.rows for r in subset)
        avg_hold = np.mean([r.avg_hold_bars for r in subset]) if subset else 0.0
        pf = gw / abs(gl) if gl < 0 else float("inf")
        wr = 100.0 * wins / trades if trades else 0.0
        tpr = 1000 * trades / rows if rows else 0.0
        t.add_row(
            name[:24],
            f"{trades}",
            f"{wr:.1f}",
            f"{pf:.2f}",
            f"{total_pnl:+.1f}",
            f"{max_dd:.1f}",
            f"{avg_hold:.0f}",
            f"{tpr:.2f}",
        )
    return t


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-root", default="data/clean")
    ap.add_argument("--out", default="backtest_reports/experiments")
    ap.add_argument("--strategies", default="")
    ap.add_argument("--tail", type=int, default=0)
    args = ap.parse_args()

    data_root = Path(args.data_root)
    files = discover_csvs(data_root)
    if not files:
        console.print(f"[red]No OHLC_*.csv under {data_root}[/red]")
        sys.exit(1)

    if args.strategies:
        wanted = {s.strip() for s in args.strategies.split(",") if s.strip()}
        strategies = {k: v for k, v in ADDON_REGISTRY.items() if k in wanted}
    else:
        strategies = dict(ADDON_REGISTRY)

    console.print(Panel.fit(
        f"[bold]Trade simulator[/bold]\n"
        f"Data root:   {data_root}\n"
        f"Files:       {len(files)}\n"
        f"Strategies:  {len(strategies)}\n"
        f"Total runs:  {len(files) * len(strategies)}\n"
        f"Tail:        {args.tail if args.tail else 'full'}",
        title="Configuration",
    ))

    work = []
    for name, cls in strategies.items():
        for path, symbol, tf in files:
            work.append((name, cls, path, symbol, tf))

    results: List[SimResult] = []

    progress = Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
        console=console,
    )
    task = progress.add_task("simulating", total=len(work))

    with Live(progress, console=console, refresh_per_second=8):
        for name, cls, path, symbol, tf in work:
            progress.update(task, description=f"{name} | {symbol} | {tf}")
            try:
                df = normalize_mt5_df(pd.read_csv(path))
                if args.tail and len(df) > args.tail:
                    df = df.tail(args.tail).copy()
            except Exception:
                progress.advance(task)
                continue

            r = simulate_one(cls, df, name)
            r.symbol = symbol
            r.timeframe = tf
            results.append(r)
            progress.advance(task)

    console.rule("[bold]Simulation complete[/bold]")
    console.print(make_summary_table(results))

    df_rep = pd.DataFrame([r.to_row() for r in results])
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"addon_sim_{ts}.csv"
    json_path = out_dir / f"addon_sim_{ts}.json"
    df_rep.to_csv(csv_path, index=False)
    json_path.write_text(json.dumps([r.to_row() for r in results], indent=2, default=str))
    console.print(f"\n[green]Wrote[/green] {csv_path}")
    console.print(f"[green]Wrote[/green] {json_path}")


if __name__ == "__main__":
    main()
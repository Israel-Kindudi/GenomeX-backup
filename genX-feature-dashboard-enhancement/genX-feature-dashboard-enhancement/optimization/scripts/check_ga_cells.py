#!/usr/bin/env python
"""
Comprehensive cell coverage scan for GA v1 design.

Scans every (strategy, symbol) cell in live trades. Reports:
- Total coverage per strategy (all symbols)
- Total coverage per symbol (all strategies)
- Every (strategy, symbol) cell ranked by trade count
- Which cells meet thresholds for GA training

Use this to pick the target set for the GA based on data availability,
not wishful thinking.
"""

import os
import json
import sys
from collections import defaultdict

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pandas as pd
import numpy as np
from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich import box

console = Console()

TRADES_FILE = "research_data/trades.jsonl"

# Thresholds for GA trainability
MIN_OK = 200        # comfortable: 120 train / 40 valid / 40 test
MIN_THIN = 100      # workable: 60 train / 20 valid / 20 test
MIN_MARGINAL = 60   # risky: 36 train / 12 valid / 12 test


def load_trades():
    if not os.path.exists(TRADES_FILE):
        console.print(f"[red]✗ {TRADES_FILE} not found[/red]")
        return pd.DataFrame()
    records = []
    with open(TRADES_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except Exception:
                continue
    if not records:
        return pd.DataFrame()
    df = pd.DataFrame(records)
    df = df[(df["status"] == "closed") & df["pnl"].notna()].copy()
    df = df[df["entry_time"].notna()].copy()
    df["entry_time"] = pd.to_datetime(df["entry_time"], errors="coerce")
    return df


def agg_cell(sub):
    """Aggregate stats for one cell."""
    if sub.empty:
        return None
    pnl = sub["pnl"].astype(float)
    return {
        "n": len(sub),
        "win_rate": float((pnl > 0).mean() * 100),
        "total_pnl": float(pnl.sum()),
        "avg_pnl": float(pnl.mean()),
        "std_pnl": float(pnl.std()) if len(pnl) > 1 else 0.0,
        "sharpe_pt": float(pnl.mean() / pnl.std()) if len(pnl) > 1 and pnl.std() > 0 else 0.0,
    }


def classification(n):
    if n >= MIN_OK:
        return "[green]OK[/green]"
    if n >= MIN_THIN:
        return "[yellow]thin[/yellow]"
    if n >= MIN_MARGINAL:
        return "[magenta]marginal[/magenta]"
    return "[red]too small[/red]"


def main():
    df = load_trades()
    if df.empty:
        console.print("[red]No trades loaded.[/red]")
        return 1

    console.print()
    console.rule("[bold cyan]🧬 FULL CELL COVERAGE SCAN[/bold cyan]")
    console.print(f"[cyan]Total closed trades:[/cyan] {len(df):,}")
    console.print(f"[cyan]Unique strategies:[/cyan] {df['strategy'].nunique()}")
    console.print(f"[cyan]Unique symbols:[/cyan] {df['symbol'].nunique()}")
    console.print()

    # ------------------------------------------------------------------------
    # 1. Per-strategy totals
    # ------------------------------------------------------------------------
    console.rule("[bold]1. Coverage per strategy (all symbols)")
    strat_table = Table(box=box.ROUNDED, header_style="bold cyan")
    strat_table.add_column("Strategy", style="cyan")
    strat_table.add_column("Symbols", justify="right")
    strat_table.add_column("Total trades", justify="right")
    strat_table.add_column("Win %", justify="right")
    strat_table.add_column("Total PnL", justify="right")
    strat_table.add_column("Best cell n", justify="right")
    strat_table.add_column("Best cell")

    strat_summary = []
    for strat in df["strategy"].unique():
        sub = df[df["strategy"] == strat]
        pnl = sub["pnl"].astype(float)
        # best cell
        best_n = 0
        best_cell = ""
        for sym in sub["symbol"].unique():
            cell = sub[sub["symbol"] == sym]
            if len(cell) > best_n:
                best_n = len(cell)
                best_cell = str(sym)
        strat_table.add_row(
            str(strat)[:40],
            str(sub["symbol"].nunique()),
            f"{len(sub):,}",
            f"{(pnl > 0).mean()*100:.1f}%",
            f"${pnl.sum():+,.0f}",
            f"{best_n}",
            str(best_cell)[:25],
        )
        strat_summary.append((strat, len(sub), best_n, best_cell))

    console.print(strat_table)
    console.print()

    # ------------------------------------------------------------------------
    # 2. Per-symbol totals
    # ------------------------------------------------------------------------
    console.rule("[bold]2. Coverage per symbol (all strategies)")
    sym_table = Table(box=box.ROUNDED, header_style="bold cyan")
    sym_table.add_column("Symbol", style="cyan")
    sym_table.add_column("Strategies", justify="right")
    sym_table.add_column("Total trades", justify="right")
    sym_table.add_column("Win %", justify="right")
    sym_table.add_column("Total PnL", justify="right")

    for sym in sorted(df["symbol"].unique(), key=lambda s: -len(df[df["symbol"] == s])):
        sub = df[df["symbol"] == sym]
        pnl = sub["pnl"].astype(float)
        sym_table.add_row(
            str(sym)[:30],
            str(sub["strategy"].nunique()),
            f"{len(sub):,}",
            f"{(pnl > 0).mean()*100:.1f}%",
            f"${pnl.sum():+,.0f}",
        )
    console.print(sym_table)
    console.print()

    # ------------------------------------------------------------------------
    # 3. Every (strategy, symbol) cell, ranked by n
    # ------------------------------------------------------------------------
    console.rule("[bold]3. All (strategy, symbol) cells ranked by trade count")

    cells = []
    for (strat, sym), sub in df.groupby(["strategy", "symbol"]):
        stats = agg_cell(sub)
        if stats is None:
            continue
        cells.append({"strategy": strat, "symbol": sym, **stats})

    cells_df = pd.DataFrame(cells).sort_values("n", ascending=False).reset_index(drop=True)

    cell_table = Table(box=box.ROUNDED, header_style="bold cyan")
    cell_table.add_column("Rank", justify="right", style="dim", width=5)
    cell_table.add_column("Strategy", style="cyan", no_wrap=False)
    cell_table.add_column("Symbol")
    cell_table.add_column("n", justify="right")
    cell_table.add_column("Win %", justify="right")
    cell_table.add_column("Total PnL", justify="right")
    cell_table.add_column("Avg PnL", justify="right")
    cell_table.add_column("Sharpe/trade", justify="right")
    cell_table.add_column("Verdict", justify="center")

    for i, row in cells_df.iterrows():
        n = int(row["n"])
        total_pnl = row["total_pnl"]
        pnl_color = "green" if total_pnl > 0 else "red"
        sharpe = row["sharpe_pt"]
        sharpe_color = "green" if sharpe > 0.1 else ("red" if sharpe < -0.1 else "yellow")
        cell_table.add_row(
            str(i + 1),
            str(row["strategy"])[:42],
            str(row["symbol"])[:20],
            f"{n}",
            f"{row['win_rate']:.1f}%",
            f"[{pnl_color}]${total_pnl:+,.0f}[/{pnl_color}]",
            f"${row['avg_pnl']:+.2f}",
            f"[{sharpe_color}]{sharpe:+.3f}[/{sharpe_color}]",
            classification(n),
        )

    console.print(cell_table)
    console.print()

    # ------------------------------------------------------------------------
    # 4. GA training candidates by threshold
    # ------------------------------------------------------------------------
    console.rule("[bold]4. GA training candidates by threshold")
    console.print()

    for threshold, label in [
        (MIN_OK, f"≥{MIN_OK} (comfortable)"),
        (MIN_THIN, f"≥{MIN_THIN} (workable)"),
        (MIN_MARGINAL, f"≥{MIN_MARGINAL} (marginal)"),
    ]:
        qual = cells_df[cells_df["n"] >= threshold]
        console.print(f"[bold]{label}:[/bold] {len(qual)} cells")
        for _, row in qual.head(20).iterrows():
            console.print(
                f"  • {row['strategy'][:42]:<42} × {row['symbol'][:20]:<20}  "
                f"n={int(row['n']):>4}  sharpe/trade={row['sharpe_pt']:+.3f}  "
                f"total=${row['total_pnl']:+,.0f}"
            )
        console.print()

    # ------------------------------------------------------------------------
    # 5. Recommendations
    # ------------------------------------------------------------------------
    console.rule("[bold]5. Summary")

    n_ok = int((cells_df["n"] >= MIN_OK).sum())
    n_thin = int((cells_df["n"] >= MIN_THIN).sum())
    n_marg = int((cells_df["n"] >= MIN_MARGINAL).sum())

    summary = Panel.fit(
        f"[bold]Cell counts by threshold[/bold]\n"
        f"  Cells ≥ {MIN_OK} (comfortable):  [green]{n_ok}[/green]\n"
        f"  Cells ≥ {MIN_THIN} (workable):      [yellow]{n_thin}[/yellow]\n"
        f"  Cells ≥ {MIN_MARGINAL} (marginal):  [magenta]{n_marg}[/magenta]\n"
        f"  Total cells:                    {len(cells_df)}\n\n"
        f"[dim]A cell with n trades splits as: 60% train / 20% valid / 20% test[/dim]\n"
        f"[dim]GA needs at least 60 train trades to be reliable[/dim]",
        border_style="cyan",
    )
    console.print(summary)
    console.print()

    # Best N cells, explicitly
    if n_thin > 0:
        console.print("[bold green]Recommended GA v1 target set (cells ≥ 100 trades):[/bold green]")
        best = cells_df[cells_df["n"] >= MIN_THIN].head(12)
        for i, row in best.iterrows():
            console.print(
                f"  {i+1:>2}. {row['strategy'][:40]:<40} × {row['symbol'][:18]:<18}  "
                f"n={int(row['n']):>4}  sharpe/trade={row['sharpe_pt']:+.3f}"
            )
    else:
        console.print("[yellow]⚠️ No cells with ≥100 trades.[/yellow]")
        console.print("[yellow]   Options: use backtest data, or train on (strategy, regime) granularity.[/yellow]")

    # Save for later reference
    ts = pd.Timestamp.now().strftime("%Y%m%d_%H%M%S")
    out = f"mining_results/cell_coverage_{ts}.csv"
    os.makedirs("mining_results", exist_ok=True)
    cells_df.to_csv(out, index=False)
    console.print()
    console.print(f"[dim]Full cell table saved to: {out}[/dim]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
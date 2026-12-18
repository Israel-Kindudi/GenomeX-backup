#!/usr/bin/env python
"""
Strategy bias inventory — counts BUY vs SELL signals per strategy
across all backtest reports. Flags long-only strategies.
"""

import os
import glob
import sys
from collections import defaultdict

import pandas as pd
from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich import box

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

console = Console()

BACKTEST_DIR = "backtest_reports"


def main():
    if not os.path.exists(BACKTEST_DIR):
        console.print(f"[red]✗ {BACKTEST_DIR} not found.[/red]")
        return 1

    files = glob.glob(os.path.join(BACKTEST_DIR, "*_trades.csv"))
    if not files:
        console.print(f"[red]✗ No *_trades.csv files in {BACKTEST_DIR}.[/red]")
        return 1

    console.print(f"[cyan]Scanning {len(files):,} files…[/cyan]")

    # Aggregate per strategy
    agg = defaultdict(lambda: {"BUY": 0, "SELL": 0, "files": 0})

    for f in files:
        # Parse strategy name from filename
        # Format: <Strategy>_<Symbol>_PERIOD_data_<TF>_<DATE>_<TIME>_trades.csv
        base = os.path.basename(f)
        if "_PERIOD_data_" not in base:
            continue
        strategy = base.split("_PERIOD_data_")[0]
        # Strip leading path artifacts, keep just the strategy name
        # e.g. "Scalping (default)" from "Scalping (default)_BreakX 1200"
        if "_" in strategy:
            # Try to split at the last underscore that separates strategy from symbol
            # Strategy names contain spaces; symbols start with capital letters
            # Heuristic: if the strategy name matches a known prefix, use it
            for prefix in [
                "Scalping RSI+VWMA", "Scalping BB+MACD+TM", "Scalping DMI+MACD",
                "Scalping HMA+Stoch", "Scalping VWAP+StochRSI", "Scalping",
                "Trend Following ADX", "Trend Following",
                "Trend VWMA+SOTT", "Trend PMax+NSM", "Trend Aroon+RSI+SMA",
            ]:
                if strategy.startswith(prefix):
                    strategy = prefix
                    break

        try:
            df = pd.read_csv(f, usecols=["Direction"])
        except Exception:
            continue

        for d in df["Direction"].dropna().astype(str):
            d_upper = d.upper()
            if d_upper == "BUY":
                agg[strategy]["BUY"] += 1
            elif d_upper == "SELL":
                agg[strategy]["SELL"] += 1

        agg[strategy]["files"] += 1

    if not agg:
        console.print("[yellow]No data aggregated.[/yellow]")
        return 0

    # Build sorted table
    rows = []
    for strat, stats in agg.items():
        b = stats["BUY"]
        s = stats["SELL"]
        total = b + s
        if total == 0:
            continue
        sell_pct = 100.0 * s / total
        rows.append({
            "strategy": strat,
            "files": stats["files"],
            "buy": b,
            "sell": s,
            "total": total,
            "sell_pct": sell_pct,
        })
    rows.sort(key=lambda r: r["sell_pct"])

    # Render
    console.print()
    console.rule("[bold cyan]🧬 STRATEGY DIRECTIONAL BIAS INVENTORY[/bold cyan]")

    t = Table(box=box.ROUNDED, header_style="bold cyan")
    t.add_column("Strategy", style="cyan", no_wrap=False)
    t.add_column("Files", justify="right", style="dim")
    t.add_column("BUY", justify="right", style="green")
    t.add_column("SELL", justify="right", style="red")
    t.add_column("Total", justify="right")
    t.add_column("SELL %", justify="right")
    t.add_column("Verdict", justify="center")

    long_only = []
    symmetric = []
    for r in rows:
        pct = r["sell_pct"]
        if pct < 5:
            verdict = "[red]🔴 LONG-ONLY[/red]"
            long_only.append(r)
        elif pct < 20:
            verdict = "[red]⚠️ Heavily long[/red]"
            long_only.append(r)
        elif pct > 95:
            verdict = "[blue]🔵 SHORT-ONLY[/blue]"
        elif 40 <= pct <= 60:
            verdict = "[green]✅ Symmetric[/green]"
            symmetric.append(r)
        else:
            verdict = "[yellow]· Asymmetric[/yellow]"

        t.add_row(
            r["strategy"][:45],
            f"{r['files']:,}",
            f"{r['buy']:,}",
            f"{r['sell']:,}",
            f"{r['total']:,}",
            f"{pct:.1f}%",
            verdict,
        )

    console.print(t)

    # Summary
    console.print()
    console.print(f"[bold]Total strategies:[/bold] {len(rows)}")
    console.print(f"[bold red]Long-only (SELL < 5%):[/bold red] {sum(1 for r in rows if r['sell_pct'] < 5)}")
    console.print(f"[bold red]Heavily long (5-20%):[/bold red] {sum(1 for r in rows if 5 <= r['sell_pct'] < 20)}")
    console.print(f"[bold green]Symmetric (40-60%):[/bold green] {sum(1 for r in rows if 40 <= r['sell_pct'] <= 60)}")

    if long_only:
        console.print()
        console.print(Panel.fit(
            "[bold red]Strategies needing SELL patch:[/bold red]\n" +
            "\n".join(f"  • {r['strategy']}" for r in long_only),
            border_style="red",
        ))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
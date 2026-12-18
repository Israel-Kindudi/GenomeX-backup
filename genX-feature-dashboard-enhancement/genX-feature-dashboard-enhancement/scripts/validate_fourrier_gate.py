#!/usr/bin/env python
"""
Phase 1 validation of the LabX Fourrier gate.

For each closed live trade, recompute the Fourrier predictor's
regime_up_next_5 at trade entry time and answer:

  "If we had only taken trades where p(regime_up_next_5) > threshold
   matched the trade direction, what would PnL be?"

Only applies to symbols with trained models: BreakX 600, BreakX 1200, GainX 999.
"""

import os
import sys
import json
import argparse
from datetime import datetime

import pandas as pd
import numpy as np

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, MofNCompleteColumn
from rich import box

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

# Add LabX to path
LABX_ROOT = r"C:\Users\PC\GenomeX\LabX\Fourrier"
if LABX_ROOT not in sys.path:
    sys.path.insert(0, LABX_ROOT)

from predictor import FourrierPredictor

console = Console()

TRADES_FILE = "research_data/trades.jsonl"

# Symbol name normalization: GenX uses "BreakX 600" style
MODEL_SYMBOLS = {"BreakX 600", "BreakX 1200", "GainX 999"}


def load_live_trades():
    if not os.path.exists(TRADES_FILE):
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
    df["entry_time"] = pd.to_datetime(df["entry_time"], errors="coerce")
    df = df[(df["status"] == "closed") & df["pnl"].notna()].copy()
    df = df[df["entry_time"].notna()].copy()
    return df


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--threshold", type=float, default=0.5,
                    help="Minimum p(regime_up_next_5) to allow BUY (and max to allow SELL)")
    ap.add_argument("--limit", type=int, default=None,
                    help="Limit number of trades (for fast testing)")
    args = ap.parse_args()

    console.print()
    console.rule("[bold cyan]🔬 FOURRIER GATE — PHASE 1 VALIDATION[/bold cyan]")

    trades = load_live_trades()
    if trades.empty:
        console.print("[red]No live trades loaded.[/red]")
        return 1

    # Filter to symbols with models
    trades = trades[trades["symbol"].isin(MODEL_SYMBOLS)].copy()
    console.print(f"[cyan]Loaded {len(trades):,} closed live trades on model-covered symbols[/cyan]")

    if args.limit:
        trades = trades.head(args.limit)
        console.print(f"[dim]Limited to {len(trades):,} trades[/dim]")

    if trades.empty:
        console.print("[yellow]No trades on symbols with models.[/yellow]")
        return 0

    console.print("[dim]Loading Fourrier predictor…[/dim]")
    predictor = FourrierPredictor()
    console.print(f"[green]✓ Models loaded for: {predictor.available_symbols()}[/green]")

    # Run predictions
    p_ups = []
    with Progress(
        SpinnerColumn(),
        TextColumn("[cyan]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Predicting…", total=len(trades))
        for _, row in trades.iterrows():
            try:
                preds = predictor.predict(row["symbol"], row["entry_time"])
                p_up = preds.get("regime_up_next_5")
                p_ups.append(p_up if p_up is not None else np.nan)
            except Exception:
                p_ups.append(np.nan)
            progress.advance(task)

    trades["p_regime_up"] = p_ups

    # Report coverage
    covered = trades["p_regime_up"].notna().sum()
    console.print(f"\n[cyan]Predictions computed for {covered:,}/{len(trades):,} trades[/cyan]")
    if covered == 0:
        console.print("[red]No predictions produced — cannot validate.[/red]")
        return 1

    # Compute gate decision: allow BUY if p > threshold; allow SELL if p < (1 - threshold)
    def gate_action(row):
        if pd.isna(row["p_regime_up"]):
            return "no_pred"
        direction = row.get("action", "BUY")
        if direction == "BUY":
            return "allow" if row["p_regime_up"] > args.threshold else "block"
        else:  # SELL
            return "allow" if row["p_regime_up"] < (1 - args.threshold) else "block"

    trades["gate"] = trades.apply(gate_action, axis=1)

    # Aggregate
    def agg(sub, label):
        if sub.empty:
            return None
        pnl = sub["pnl"].astype(float)
        return {
            "label": label,
            "n": len(sub),
            "win_rate": float((pnl > 0).mean() * 100),
            "total_pnl": float(pnl.sum()),
            "avg_pnl": float(pnl.mean()),
            "std_pnl": float(pnl.std()) if len(pnl) > 1 else 0.0,
        }

    baseline = agg(trades, "All trades")
    allowed = agg(trades[trades["gate"] == "allow"], "Allowed by gate")
    blocked = agg(trades[trades["gate"] == "block"], "Blocked by gate")
    nopred = agg(trades[trades["gate"] == "no_pred"], "No prediction")

    # Rich summary
    console.print()
    t = Table(title=f"Gate Results (threshold={args.threshold})", box=box.ROUNDED)
    t.add_column("Category", style="cyan")
    t.add_column("Trades", justify="right")
    t.add_column("Win %", justify="right")
    t.add_column("Total PnL", justify="right")
    t.add_column("Avg PnL", justify="right")
    t.add_column("Std PnL", justify="right")
    for r in [baseline, allowed, blocked, nopred]:
        if r is None:
            continue
        color = "green" if r["total_pnl"] > 0 else "red"
        t.add_row(
            r["label"],
            f"{r['n']:,}",
            f"{r['win_rate']:.1f}%",
            f"[{color}]${r['total_pnl']:+,.2f}[/{color}]",
            f"[{color}]${r['avg_pnl']:+.2f}[/{color}]",
            f"${r['std_pnl']:.2f}",
        )
    console.print(t)

    # By symbol
    console.print()
    sym_table = Table(title="By symbol", box=box.ROUNDED)
    sym_table.add_column("Symbol", style="cyan")
    sym_table.add_column("Trades", justify="right")
    sym_table.add_column("Baseline PnL", justify="right")
    sym_table.add_column("Allowed PnL", justify="right")
    sym_table.add_column("Blocked PnL", justify="right")
    sym_table.add_column("Delta", justify="right", style="bold")
    for sym in sorted(trades["symbol"].unique()):
        sub = trades[trades["symbol"] == sym]
        base = sub["pnl"].sum()
        allow = sub[sub["gate"] == "allow"]["pnl"].sum()
        block = sub[sub["gate"] == "block"]["pnl"].sum()
        delta = allow - base
        color = "green" if delta > 0 else "red"
        sym_table.add_row(
            sym,
            f"{len(sub):,}",
            f"${base:+,.2f}",
            f"${allow:+,.2f}",
            f"${block:+,.2f}",
            f"[{color}]${delta:+,.2f}[/{color}]",
        )
    console.print(sym_table)

    # By strategy
    console.print()
    strat_table = Table(title="By strategy", box=box.ROUNDED)
    strat_table.add_column("Strategy", style="cyan")
    strat_table.add_column("Trades", justify="right")
    strat_table.add_column("Baseline PnL", justify="right")
    strat_table.add_column("Allowed PnL", justify="right")
    strat_table.add_column("Delta", justify="right", style="bold")
    for strat in sorted(trades["strategy"].unique()):
        sub = trades[trades["strategy"] == strat]
        if len(sub) < 5:
            continue
        base = sub["pnl"].sum()
        allow = sub[sub["gate"] == "allow"]["pnl"].sum()
        delta = allow - base
        color = "green" if delta > 0 else "red"
        strat_table.add_row(
            strat[:40],
            f"{len(sub):,}",
            f"${base:+,.2f}",
            f"${allow:+,.2f}",
            f"[{color}]${delta:+,.2f}[/{color}]",
        )
    console.print(strat_table)

    # Verdict
    console.print()
    if allowed and baseline:
        delta = allowed["total_pnl"] - baseline["total_pnl"]
        pct = (delta / abs(baseline["total_pnl"])) * 100 if baseline["total_pnl"] else 0
        if delta > 0:
            verdict = f"[green]✅ Gate improves PnL by ${delta:+,.2f} ({pct:+.1f}%)[/green]"
        elif delta < 0:
            verdict = f"[red]❌ Gate hurts PnL by ${delta:+,.2f} ({pct:+.1f}%)[/red]"
        else:
            verdict = "[yellow]Gate has no effect[/yellow]"
        console.print(Panel.fit(verdict, border_style="cyan"))

    # Save result
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = f"mining_results/fourrier_validation_{ts}.json"
    os.makedirs("mining_results", exist_ok=True)
    with open(out, "w") as f:
        json.dump({
            "threshold": args.threshold,
            "baseline": baseline,
            "allowed": allowed,
            "blocked": blocked,
            "no_pred": nopred,
        }, f, indent=2)
    console.print(f"\n[dim]Saved: {out}[/dim]")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
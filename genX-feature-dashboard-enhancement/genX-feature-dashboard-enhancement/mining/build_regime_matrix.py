#!/usr/bin/env python
"""
Build the Strategy × Regime matrix from live trades.

Uses the `regime` field already stored on each live trade (Option B).
Fast: pure groupby on research_data/trades.jsonl.

Outputs:
  - Rich table printed to terminal
  - mining_results/regime_matrix_YYYYMMDD_HHMMSS.parquet

Companion: build_regime_matrix_session.py (uses the new session-aware detector).
"""

import os
import sys
import json
from datetime import datetime

import pandas as pd
import numpy as np

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich import box

# Project root on path
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

console = Console()

TRADES_FILE = "research_data/trades.jsonl"
OUT_DIR     = "mining_results"

# Minimum trades per cell to trust the aggregate
MIN_TRADES_PER_CELL = 20


# ============================================================================
# LOAD
# ============================================================================
def load_live_trades(path=TRADES_FILE) -> pd.DataFrame:
    """Read live trades from trades.jsonl (JSONL, one per line)."""
    if not os.path.exists(path):
        console.print(f"[red]✗ {path} not found.[/red]")
        return pd.DataFrame()

    records = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    if not records:
        return pd.DataFrame()

    df = pd.DataFrame(records)
    df["entry_time"] = pd.to_datetime(df["entry_time"], errors="coerce")
    df["exit_time"]  = pd.to_datetime(df["exit_time"],  errors="coerce")

    # Normalize direction field name
    if "action" in df.columns:
        df["direction"] = df["action"]

    # Derive holding time and hour
    if {"entry_time", "exit_time"}.issubset(df.columns):
        df["holding_minutes"] = (
            (df["exit_time"] - df["entry_time"]).dt.total_seconds() / 60
        )
    if "entry_time" in df.columns:
        df["hour_utc"] = df["entry_time"].dt.hour

    return df


# ============================================================================
# AGGREGATE
# ============================================================================
def aggregate_strategy_regime(df: pd.DataFrame) -> pd.DataFrame:
    """
    Group by (strategy, regime) → win rate, avg pnl, total pnl, count, sharpe-like.
    """
    closed = df[df["status"] == "closed"].copy()
    closed = closed[closed["pnl"].notna()]

    if closed.empty:
        return pd.DataFrame()

    # Sharpe-like: mean(pnl) / std(pnl) per trade (not annualized — for ranking only)
    def _sharpe(x):
        if len(x) < 2 or x.std() == 0:
            return np.nan
        return x.mean() / x.std()

    g = closed.groupby(["strategy", "regime"]).agg(
        trades=("pnl", "count"),
        win_rate=("pnl", lambda x: (x > 0).mean() * 100),
        avg_pnl=("pnl", "mean"),
        total_pnl=("pnl", "sum"),
        std_pnl=("pnl", "std"),
        per_trade_sharpe=("pnl", _sharpe),
        avg_hold_min=("holding_minutes", "mean"),
    ).reset_index()

    g["win_rate"]        = g["win_rate"].round(2)
    g["avg_pnl"]         = g["avg_pnl"].round(3)
    g["total_pnl"]       = g["total_pnl"].round(2)
    g["per_trade_sharpe"]= g["per_trade_sharpe"].round(3)
    g["avg_hold_min"]    = g["avg_hold_min"].round(1)

    return g


def aggregate_regime_only(df: pd.DataFrame) -> pd.DataFrame:
    """Same but collapsed across strategies — pure regime view."""
    closed = df[df["status"] == "closed"].copy()
    closed = closed[closed["pnl"].notna()]
    if closed.empty:
        return pd.DataFrame()

    g = closed.groupby("regime").agg(
        trades=("pnl", "count"),
        win_rate=("pnl", lambda x: (x > 0).mean() * 100),
        avg_pnl=("pnl", "mean"),
        total_pnl=("pnl", "sum"),
        std_pnl=("pnl", "std"),
    ).reset_index()

    g["per_trade_sharpe"] = (g["avg_pnl"] / g["std_pnl"]).round(3)
    g["win_rate"]  = g["win_rate"].round(2)
    g["avg_pnl"]   = g["avg_pnl"].round(3)
    g["total_pnl"] = g["total_pnl"].round(2)
    return g.sort_values("total_pnl", ascending=False)


def aggregate_strategy_only(df: pd.DataFrame) -> pd.DataFrame:
    """Collapsed across regimes — strategy view."""
    closed = df[df["status"] == "closed"].copy()
    closed = closed[closed["pnl"].notna()]
    if closed.empty:
        return pd.DataFrame()

    g = closed.groupby("strategy").agg(
        trades=("pnl", "count"),
        win_rate=("pnl", lambda x: (x > 0).mean() * 100),
        avg_pnl=("pnl", "mean"),
        total_pnl=("pnl", "sum"),
        std_pnl=("pnl", "std"),
    ).reset_index()

    g["per_trade_sharpe"] = (g["avg_pnl"] / g["std_pnl"]).round(3)
    g["win_rate"]  = g["win_rate"].round(2)
    g["avg_pnl"]   = g["avg_pnl"].round(3)
    g["total_pnl"] = g["total_pnl"].round(2)
    return g.sort_values("total_pnl", ascending=False)


# ============================================================================
# RENDER
# ============================================================================
def render_summary(df, closed_count, open_count, unrecognized_regime):
    summary = Table(show_header=False, box=box.ROUNDED, padding=(0, 2))
    summary.add_column("Metric", style="bold cyan")
    summary.add_column("Value", justify="right")
    summary.add_row("Total live trades",  f"{len(df):,}")
    summary.add_row("Closed",             f"{closed_count:,}")
    summary.add_row("Open",               f"{open_count:,}")
    if unrecognized_regime:
        summary.add_row(
            "Unknown regime",
            f"[yellow]{unrecognized_regime:,}[/yellow]",
        )
    console.print(summary)


def render_table(title, df, color="cyan"):
    if df.empty:
        console.print(f"[dim]No data for {title}[/dim]")
        return
    t = Table(title=title, box=box.ROUNDED, header_style=f"bold {color}")
    for col in df.columns:
        justify = "right" if df[col].dtype.kind in "if" else "left"
        t.add_column(str(col), justify=justify, style="white")
    for _, row in df.iterrows():
        t.add_row(*[str(v) for v in row.values])
    console.print(t)


def render_matrix(df, top_n=30):
    """Strategy × regime heatmap-ish table."""
    if df.empty:
        console.print("[dim]No matrix data.[/dim]")
        return
    # Show only cells with enough trades
    trusted = df[df["trades"] >= MIN_TRADES_PER_CELL].copy()
    trusted = trusted.sort_values("per_trade_sharpe", ascending=False).head(top_n)

    if trusted.empty:
        console.print(
            f"[yellow]⚠️ No cells with ≥{MIN_TRADES_PER_CELL} trades.[/yellow]"
        )
        return

    t = Table(
        title=f"📊 Strategy × Regime (cells with ≥{MIN_TRADES_PER_CELL} trades)",
        box=box.ROUNDED,
        header_style="bold cyan",
    )
    t.add_column("Strategy",      style="cyan",   no_wrap=False)
    t.add_column("Regime",        style="yellow")
    t.add_column("Trades",        justify="right")
    t.add_column("Win%",          justify="right", style="green")
    t.add_column("Avg PnL",       justify="right")
    t.add_column("Total PnL",     justify="right", style="bold")
    t.add_column("Per-trade Sharpe", justify="right", style="magenta")
    t.add_column("Avg Hold (m)",  justify="right", style="dim")

    for _, r in trusted.iterrows():
        sharpe = r["per_trade_sharpe"]
        if pd.isna(sharpe):
            sharpe_str = "—"
        else:
            color = "green" if sharpe > 0.1 else ("red" if sharpe < -0.1 else "yellow")
            sharpe_str = f"[{color}]{sharpe:.3f}[/{color}]"

        t.add_row(
            str(r["strategy"]),
            str(r["regime"]),
            f"{int(r['trades']):,}",
            f"{r['win_rate']:.1f}%",
            f"${r['avg_pnl']:+.3f}",
            f"${r['total_pnl']:+.2f}",
            sharpe_str,
            f"{r['avg_hold_min']:.0f}",
        )
    console.print(t)


# ============================================================================
# MAIN
# ============================================================================
def main():
    console.print()
    console.rule("[bold cyan]🧬 STRATEGY × REGIME MATRIX[/bold cyan]")

    df = load_live_trades()
    if df.empty:
        console.print("[red]No trades loaded. Aborting.[/red]")
        return 1

    if "regime" not in df.columns:
        console.print(
            "[red]No `regime` column in trades.jsonl. "
            "Regime detection may not have been enabled in live runs.[/red]"
        )
        return 1

    closed = df[df["status"] == "closed"]
    open_  = df[df["status"] == "open"]

    # Regime fill for missing values
    df["regime"] = df["regime"].fillna("UNKNOWN")
    unrecognized = (df["regime"] == "UNKNOWN").sum()

    render_summary(df, len(closed), len(open_), unrecognized)

    # --- 1. Pure regime view ---
    regime_agg = aggregate_regime_only(df)
    console.print()
    render_table("📊 Regime performance (all strategies combined)", regime_agg, "green")

    # --- 2. Pure strategy view ---
    strat_agg = aggregate_strategy_only(df)
    console.print()
    render_table("📊 Strategy performance (all regimes combined)", strat_agg, "cyan")

    # --- 3. Full matrix ---
    matrix = aggregate_strategy_regime(df)
    console.print()
    render_matrix(matrix)

    # --- 4. Save matrix ---
    if not matrix.empty:
        os.makedirs(OUT_DIR, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = os.path.join(OUT_DIR, f"regime_matrix_{ts}.parquet")
        matrix.to_parquet(out_path, index=False, compression="zstd")
        console.print()
        console.print(Panel.fit(
            f"[green]✅ Saved:[/green] {out_path}",
            border_style="green",
        ))

    # --- 5. Signal summary ---
    console.print()
    _print_signal_summary(regime_agg, strat_agg, matrix)

    return 0


def _print_signal_summary(regime_agg, strat_agg, matrix):
    """
    Print a short verdict: is regime separation meaningful?
    """
    console.rule("[bold cyan]🎯 SIGNAL SUMMARY[/bold cyan]")

    # Regime spread: max-min of per-trade Sharpe across regimes
    if not regime_agg.empty and len(regime_agg) >= 2:
        sharpes = regime_agg["per_trade_sharpe"].dropna()
        if len(sharpes) >= 2:
            spread = sharpes.max() - sharpes.min()
            verdict = (
                "[green]STRONG[/green]"   if spread > 0.3 else
                "[yellow]MODERATE[/yellow]" if spread > 0.15 else
                "[red]WEAK[/red]"
            )
            console.print(
                f"  Regime per-trade Sharpe spread: [bold]{spread:.3f}[/bold]  →  {verdict}"
            )

    # Strategy spread
    if not strat_agg.empty and len(strat_agg) >= 2:
        sharpes = strat_agg["per_trade_sharpe"].dropna()
        if len(sharpes) >= 2:
            spread = sharpes.max() - sharpes.min()
            verdict = (
                "[green]STRONG[/green]"   if spread > 0.3 else
                "[yellow]MODERATE[/yellow]" if spread > 0.15 else
                "[red]WEAK[/red]"
            )
            console.print(
                f"  Strategy per-trade Sharpe spread: [bold]{spread:.3f}[/bold]  →  {verdict}"
            )

    # Interaction strength: how many cells are "flipped" (positive in one regime, negative in another)
    if not matrix.empty:
        trusted = matrix[matrix["trades"] >= MIN_TRADES_PER_CELL]
        if not trusted.empty:
            pos = (trusted["per_trade_sharpe"] > 0.1).sum()
            neg = (trusted["per_trade_sharpe"] < -0.1).sum()
            total = len(trusted)
            console.print(
                f"  Trusted cells (≥{MIN_TRADES_PER_CELL} trades): "
                f"[bold]{total}[/bold]  "
                f"([green]{pos} positive[/green], [red]{neg} negative[/red])"
            )

    console.print()
    console.print(
        "[dim]Interpretation: if regime Sharpe spread > 0.3 AND matrix has many "
        "flipped cells, regime gating has real edge. Otherwise skip ahead.[/dim]"
    )
    console.print()


if __name__ == "__main__":
    raise SystemExit(main())
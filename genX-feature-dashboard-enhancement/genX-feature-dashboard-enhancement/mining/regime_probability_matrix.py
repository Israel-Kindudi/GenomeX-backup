#!/usr/bin/env python
"""
Build the hierarchical Regime Probability Matrix from live trades.

Levels (most specific → coarsest):
  L4: (strategy, symbol, regime, session)
  L3: (strategy, symbol, regime)
  L2: (strategy, symbol)
  L1: (strategy, regime, session)

Each cell carries: n, win_rate, mean/std pnl, sharpe, t-stat, p-value,
size multiplier (>=1.0), and tier label.

Output: mining_results/regime_probability_matrix.json

The live engine walks L4 → L3 → L2 → L1 → default 1.0 and takes the first
cell that meets its level's min-n threshold.

Safe defaults: any cell failing the p<0.05 threshold gets multiplier 1.0.
"""

import os
import sys
import json
import argparse
from datetime import datetime

import pandas as pd
import numpy as np
from scipy import stats

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich import box

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

console = Console()

TRADES_FILE = "research_data/trades.jsonl"
OUT_JSON    = "mining_results/regime_probability_matrix.json"

# Per-level minimum trades to accept a cell
LEVEL_MIN_N = {
    "L4_strategy_symbol_regime_session": 30,
    "L3_strategy_symbol_regime":         30,
    "L2_strategy_symbol":                40,
    "L1_strategy_regime_session":        50,
}

LEVEL_LABELS = {
    "L4_strategy_symbol_regime_session": "L4 (strategy × symbol × regime × session)",
    "L3_strategy_symbol_regime":         "L3 (strategy × symbol × regime)",
    "L2_strategy_symbol":                "L2 (strategy × symbol)",
    "L1_strategy_regime_session":        "L1 (strategy × regime × session)",
}


# ============================================================================
# MULTIPLIER TIERS
# ============================================================================
def compute_multiplier(p_value: float, n: int, mean_pnl: float,
                        max_cap: float = 1.50) -> float:
    if mean_pnl <= 0:
        return 1.0
    if n < 50 or p_value >= 0.05:
        return 1.0
    if n >= 500 and p_value < 0.0001:
        return min(1.50, max_cap)
    if n >= 200 and p_value < 0.001:
        return min(1.30, max_cap)
    if n >= 100 and p_value < 0.01:
        return min(1.15, max_cap)
    return 1.0


def tier_label(p_value, n, mean_pnl, multiplier):
    if mean_pnl <= 0:
        return "no_boost_negative"
    if multiplier == 1.0:
        return "no_boost_insufficient_evidence"
    return f"boost_{multiplier:.2f}"


# ============================================================================
# LOAD
# ============================================================================
def load_live_trades(path=TRADES_FILE) -> pd.DataFrame:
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
    df = df[(df.get("status") == "closed") & df["pnl"].notna()].copy()
    df = df[df.get("regime").notna() & df.get("session").notna()].copy()
    df = df[(df["regime"] != "UNKNOWN") & (df["session"] != "UNKNOWN")].copy()
    df = df[df["symbol"].notna()].copy()
    return df


# ============================================================================
# CELL COMPUTATION
# ============================================================================
def compute_cell(g: pd.DataFrame, level: str, max_cap: float) -> dict:
    n = len(g)
    pnl = g["pnl"].astype(float)
    mean = float(pnl.mean())
    std = float(pnl.std(ddof=1)) if n > 1 else 0.0
    win_rate = float((pnl > 0).mean() * 100)
    sharpe = float(mean / std) if std > 0 else 0.0

    if std > 0 and n > 1:
        t_stat = mean / (std / np.sqrt(n))
        p_value = float(2 * (1 - stats.t.cdf(abs(t_stat), df=n - 1)))
    else:
        t_stat = 0.0
        p_value = 1.0

    multiplier = compute_multiplier(p_value, n, mean, max_cap)

    # Collect the identity fields present at this level
    identity = {}
    for field in ("strategy", "symbol", "regime", "session"):
        if field in g.columns:
            # All rows should share the value since we grouped by it
            identity[field] = str(g[field].iloc[0])
        else:
            identity[field] = None

    return {
        "level": level,
        **identity,
        "n": n,
        "win_rate": round(win_rate, 2),
        "mean_pnl": round(mean, 4),
        "std_pnl": round(std, 4),
        "sharpe": round(sharpe, 4),
        "t_stat": round(t_stat, 4),
        "p_value": round(p_value, 6),
        "multiplier": round(multiplier, 3),
        "tier": tier_label(p_value, n, mean, multiplier),
    }


def cell_key(level: str, identity: dict) -> str:
    """Stable JSON key for a cell, e.g. 'Scalping DMI+MACD||PainX 1200||WEAK_TREND||LONDON'."""
    fields = {
        "L4_strategy_symbol_regime_session": ("strategy", "symbol", "regime", "session"),
        "L3_strategy_symbol_regime":         ("strategy", "symbol", "regime"),
        "L2_strategy_symbol":                ("strategy", "symbol"),
        "L1_strategy_regime_session":        ("strategy", "regime", "session"),
    }[level]
    return "||".join(str(identity.get(f) or "") for f in fields)


def compute_level(df: pd.DataFrame, level: str, group_cols, min_n: int,
                   max_cap: float) -> dict:
    cells = {}
    if df.empty:
        return cells

    groups = df.groupby(group_cols, dropna=False)
    for _, g in groups:
        n = len(g)
        if n < min_n:
            continue
        cell = compute_cell(g, level, max_cap)
        cells[cell_key(level, cell)] = cell
    return cells


# ============================================================================
# BUILD
# ============================================================================
def build_matrix(df: pd.DataFrame, max_cap: float) -> dict:
    levels = {}

    level_specs = [
        ("L4_strategy_symbol_regime_session",
         ["strategy", "symbol", "regime", "session"]),
        ("L3_strategy_symbol_regime",
         ["strategy", "symbol", "regime"]),
        ("L2_strategy_symbol",
         ["strategy", "symbol"]),
        ("L1_strategy_regime_session",
         ["strategy", "regime", "session"]),
    ]

    for level, cols in level_specs:
        min_n = LEVEL_MIN_N[level]
        cells = compute_level(df, level, cols, min_n, max_cap)
        levels[level] = {
            "min_n": min_n,
            "cell_count": len(cells),
            "cells": cells,
        }

    return {
        "generated_at": datetime.now().isoformat(),
        "source_trades": int(len(df)),
        "max_cap": max_cap,
        "levels": levels,
        "lookup_order": [
            "L4_strategy_symbol_regime_session",
            "L3_strategy_symbol_regime",
            "L2_strategy_symbol",
            "L1_strategy_regime_session",
        ],
    }


# ============================================================================
# RENDER
# ============================================================================
def render_summary(matrix: dict):
    console.print()
    summary = Table(show_header=False, box=box.ROUNDED, padding=(0, 2))
    summary.add_column("Metric", style="bold cyan")
    summary.add_column("Value", justify="right")
    summary.add_row("Source trades", f"{matrix['source_trades']:,}")
    summary.add_row("Max cap", f"{matrix['max_cap']:.2f}")
    summary.add_row("Generated at", matrix["generated_at"])
    console.print(summary)

    # Per-level breakdown
    breakdown = Table(title="Levels", box=box.ROUNDED)
    breakdown.add_column("Level", style="cyan")
    breakdown.add_column("Min n", justify="right")
    breakdown.add_column("Cells", justify="right")
    breakdown.add_column("Boosted", justify="right", style="green")
    breakdown.add_column("Blockable (p<0.05, mean<0)", justify="right", style="red")
    for level, data in matrix["levels"].items():
        cells = data["cells"]
        boosted = sum(1 for c in cells.values() if c["multiplier"] > 1.0)
        blockable = sum(
            1 for c in cells.values()
            if c["p_value"] < 0.05 and c["mean_pnl"] < 0
        )
        breakdown.add_row(
            LEVEL_LABELS[level],
            str(data["min_n"]),
            str(data["cell_count"]),
            str(boosted),
            str(blockable),
        )
    console.print(breakdown)

    # Show top boosted cells across all levels
    all_boosted = []
    for level, data in matrix["levels"].items():
        for key, cell in data["cells"].items():
            if cell["multiplier"] > 1.0:
                all_boosted.append(cell)
    if all_boosted:
        console.print()
        t = Table(title="🚀 Boosted cells across all levels",
                  box=box.ROUNDED, header_style="bold green")
        t.add_column("Level")
        t.add_column("Strategy", style="cyan")
        t.add_column("Symbol")
        t.add_column("Regime")
        t.add_column("Session")
        t.add_column("n", justify="right")
        t.add_column("Sharpe", justify="right")
        t.add_column("p", justify="right")
        t.add_column("Mult", justify="right")
        for c in sorted(all_boosted, key=lambda x: -x["multiplier"]):
            t.add_row(
                c["level"].split("_")[0],
                str(c.get("strategy") or "")[:30],
                str(c.get("symbol") or ""),
                str(c.get("regime") or ""),
                str(c.get("session") or ""),
                f"{c['n']}",
                f"{c['sharpe']:+.3f}",
                f"{c['p_value']:.4f}",
                f"[green]{c['multiplier']:.2f}[/green]",
            )
        console.print(t)


def save_matrix(matrix: dict, path: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(matrix, f, indent=2)
    os.replace(tmp, path)
    console.print()
    console.print(Panel.fit(f"[green]✅ Saved:[/green] {path}", border_style="green"))


# ============================================================================
# MAIN
# ============================================================================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-cap", type=float, default=1.50)
    ap.add_argument("--out", type=str, default=OUT_JSON)
    args = ap.parse_args()

    console.print()
    console.rule("[bold cyan]🧮 HIERARCHICAL REGIME PROBABILITY MATRIX[/bold cyan]")

    df = load_live_trades()
    if df.empty:
        console.print("[red]No live trades with regime + session labels found.[/red]")
        return 1

    console.print(f"[cyan]Loaded {len(df):,} labeled closed live trades[/cyan]")

    matrix = build_matrix(df, max_cap=args.max_cap)
    render_summary(matrix)
    save_matrix(matrix, args.out)

    total_boosted = sum(
        1 for level in matrix["levels"].values()
        for c in level["cells"].values()
        if c["multiplier"] > 1.0
    )
    if total_boosted == 0:
        console.print()
        console.print(Panel.fit(
            "[yellow]⚠️  No cells qualified for a multiplier > 1.0 at any level.[/yellow]\n"
            "[dim]Expected with current data — no cell meets p<0.01 AND n≥100\n"
            "AND positive mean PnL. Stacking will be a no-op until data grows.[/dim]",
            border_style="yellow",
        ))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
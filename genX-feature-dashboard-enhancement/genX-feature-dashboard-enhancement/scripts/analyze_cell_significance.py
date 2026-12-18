#!/usr/bin/env python
"""
Hierarchical significance analysis.

For each level (L4 → L1), compute cell-level t-tests and report which
cells are statistically significant (|t| > threshold, n >= min_n).

Answers: "at what specificity does the data support action?"

Output: mining_results/actionable_cells_<level>_<timestamp>.parquet per level
"""

import os
import sys
import argparse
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

LEVEL_SPECS = [
    ("L4", ["strategy", "symbol", "regime", "session"], 30),
    ("L3", ["strategy", "symbol", "regime"],            30),
    ("L2", ["strategy", "symbol"],                       40),
    ("L1", ["strategy", "regime", "session"],            50),
]


def load_live_trades():
    if not os.path.exists(TRADES_FILE):
        console.print(f"[red]✗ {TRADES_FILE} not found.[/red]")
        return pd.DataFrame()
    records = []
    with open(TRADES_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(__import__("json").loads(line))
            except Exception:
                continue
    if not records:
        return pd.DataFrame()
    df = pd.DataFrame(records)
    df = df[(df.get("status") == "closed") & df["pnl"].notna()].copy()
    df = df[df.get("regime").notna() & df.get("session").notna()].copy()
    df = df[(df["regime"] != "UNKNOWN") & (df["session"] != "UNKNOWN")].copy()
    df = df[df["symbol"].notna()].copy()
    return df


def analyze_level(df, level, group_cols, min_n, t_threshold):
    groups = df.groupby(group_cols, dropna=False)
    rows = []
    for key, g in groups:
        n = len(g)
        if n < min_n:
            continue
        pnl = g["pnl"].astype(float)
        mean = float(pnl.mean())
        std = float(pnl.std(ddof=1)) if n > 1 else 0.0
        if std == 0 or np.isnan(std):
            continue
        t = mean / (std / np.sqrt(n))
        p = float(2 * (1 - stats.t.cdf(abs(t), df=n - 1)))
        win_rate = float((pnl > 0).mean() * 100)
        sharpe = mean / std
        ci_low, ci_high = stats.t.interval(0.95, df=n - 1, loc=mean,
                                             scale=std / np.sqrt(n))
        row = {
            "level": level,
            "n": n,
            "win_rate": round(win_rate, 2),
            "mean_pnl": round(mean, 3),
            "std_pnl": round(std, 3),
            "sharpe": round(sharpe, 3),
            "t_stat": round(t, 3),
            "p_value": round(p, 6),
            "ci_low": round(ci_low, 3),
            "ci_high": round(ci_high, 3),
            "significant": (abs(t) > t_threshold),
            "direction": "positive" if mean > 0 else "negative",
        }
        if isinstance(key, tuple):
            for col, val in zip(group_cols, key):
                row[col] = val
        else:
            row[group_cols[0]] = key
        rows.append(row)
    return pd.DataFrame(rows)


def render_level(level, df_level, t_threshold):
    if df_level.empty:
        console.print(f"[dim]{level}: no cells met min-n threshold.[/dim]")
        return

    sig = df_level[df_level["significant"]]
    pos = sig[sig["direction"] == "positive"]
    neg = sig[sig["direction"] == "negative"]

    console.print()
    console.rule(f"[bold cyan]Level {level}[/bold cyan]")
    console.print(
        f"  Cells with sufficient data: [bold]{len(df_level)}[/bold]\n"
        f"  Significant (|t|>{t_threshold}): [bold]{len(sig)}[/bold]  "
        f"([green]{len(pos)} positive[/green], [red]{len(neg)} negative[/red])"
    )

    def show(title, sub, color):
        if sub.empty:
            return
        display_cols = ["strategy", "symbol", "regime", "session"]
        display_cols = [c for c in display_cols if c in sub.columns]
        t = Table(title=title, box=box.ROUNDED, header_style=f"bold {color}")
        for c in display_cols:
            t.add_column(c.replace("_", " ").title(), style="cyan")
        t.add_column("n", justify="right")
        t.add_column("Win%", justify="right")
        t.add_column("Sharpe", justify="right")
        t.add_column("t", justify="right")
        t.add_column("p", justify="right")
        for _, r in sub.sort_values("t_stat", key=lambda s: s.abs(), ascending=False).head(15).iterrows():
            t.add_row(
                *[str(r.get(c, ""))[:28] for c in display_cols],
                f"{int(r['n'])}",
                f"{r['win_rate']:.1f}%",
                f"[{'green' if r['sharpe'] > 0 else 'red'}]{r['sharpe']:+.3f}[/]",
                f"{r['t_stat']:+.2f}",
                f"{r['p_value']:.4f}",
            )
        console.print(t)

    show(f"✅ Actionable POSITIVE ({level})", pos, "green")
    show(f"🛑 Actionable NEGATIVE ({level})", neg, "red")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--t", type=float, default=2.0,
                    help="Minimum |t| (default: 2.0)")
    ap.add_argument("--save", action="store_true",
                    help="Save per-level parquet files")
    args = ap.parse_args()

    console.print()
    console.rule("[bold cyan]🔬 HIERARCHICAL SIGNIFICANCE ANALYSIS[/bold cyan]")

    df = load_live_trades()
    if df.empty:
        console.print("[red]No trades loaded.[/red]")
        return 1

    console.print(f"[cyan]Loaded {len(df):,} labeled closed live trades[/cyan]")

    summary_rows = []
    all_results = {}

    for level, cols, min_n in LEVEL_SPECS:
        df_level = analyze_level(df, level, cols, min_n, args.t)
        all_results[level] = df_level
        render_level(level, df_level, args.t)

        if not df_level.empty:
            sig = df_level[df_level["significant"]]
            summary_rows.append({
                "level": level,
                "min_n": min_n,
                "cells": len(df_level),
                "sig_positive": int((sig["direction"] == "positive").sum()),
                "sig_negative": int((sig["direction"] == "negative").sum()),
            })

    console.print()
    console.rule("[bold cyan]📊 SUMMARY ACROSS LEVELS[/bold cyan]")
    if summary_rows:
        t = Table(box=box.ROUNDED)
        t.add_column("Level", style="cyan")
        t.add_column("Min n", justify="right")
        t.add_column("Cells", justify="right")
        t.add_column("+ Sig", justify="right", style="green")
        t.add_column("- Sig", justify="right", style="red")
        for r in summary_rows:
            t.add_row(
                r["level"], str(r["min_n"]), str(r["cells"]),
                str(r["sig_positive"]), str(r["sig_negative"]),
            )
        console.print(t)

    # Verdict: which level to act on
    console.print()
    best_pos_level = None
    best_pos_count = 0
    for r in summary_rows:
        if r["sig_positive"] > best_pos_count:
            best_pos_count = r["sig_positive"]
            best_pos_level = r["level"]

    if best_pos_count > 0:
        console.print(
            f"[green]✅ Highest actionable positives at level "
            f"[bold]{best_pos_level}[/bold] ({best_pos_count} cells).[/green]"
        )
    else:
        console.print(
            "[yellow]⚠️ No level has significant positive cells. "
            "Focus on blocklist + data accumulation.[/yellow]"
        )

    if args.save:
        ts = pd.Timestamp.now().strftime("%Y%m%d_%H%M%S")
        os.makedirs("mining_results", exist_ok=True)
        for level, df_level in all_results.items():
            if not df_level.empty:
                path = f"mining_results/actionable_cells_{level}_{ts}.parquet"
                df_level.to_parquet(path, index=False, compression="zstd")
                console.print(f"[dim]Saved: {path}[/dim]")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
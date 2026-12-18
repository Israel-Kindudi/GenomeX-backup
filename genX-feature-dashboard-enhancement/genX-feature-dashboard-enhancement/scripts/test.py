#!/usr/bin/env python
"""
Filter the strategy × regime × session matrix to only statistically meaningful cells.

For each cell, compute:
  - t-statistic of mean PnL vs zero
  - p-value
  - 95% confidence interval on mean
A cell is "actionable" if:
  - n >= MIN_N
  - |t-stat| > T_THRESHOLD
"""

import os, sys, argparse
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

MIN_N = 30
T_THRESHOLD = 2.0


def load_latest_matrix():
    files = sorted([f for f in os.listdir("mining_results")
                    if f.startswith("regime_matrix_session_") and f.endswith(".parquet")])
    if not files:
        console.print("[red]No regime_matrix_session_*.parquet found.[/red]")
        return None
    path = os.path.join("mining_results", files[-1])
    console.print(f"[cyan]Loading {path}[/cyan]")
    return pd.read_parquet(path)


def analyze_cells(df):
    min_n = MIN_N
    t_threshold = T_THRESHOLD

    df = df[df["pnl"].notna() & df["regime_new"].notna() & df["session"].notna()].copy()

    groups = df.groupby(["strategy", "regime_new", "session"])
    rows = []

    for (strat, regime, session), g in groups:
        n = len(g)
        if n < 5:
            continue
        mean = g["pnl"].mean()
        std = g["pnl"].std()
        if std == 0 or np.isnan(std):
            continue
        t = mean / (std / np.sqrt(n))
        p = 2 * (1 - stats.t.cdf(abs(t), df=n - 1))
        ci_low, ci_high = stats.t.interval(
            0.95, df=n - 1, loc=mean, scale=std / np.sqrt(n)
        )
        sharpe = mean / std
        rows.append({
            "strategy": strat,
            "regime": regime,
            "session": session,
            "n": n,
            "win_rate": round(100 * (g["pnl"] > 0).mean(), 2),
            "mean_pnl": round(mean, 3),
            "std_pnl": round(std, 3),
            "sharpe": round(sharpe, 3),
            "t_stat": round(t, 3),
            "p_value": round(p, 4),
            "ci_low": round(ci_low, 3),
            "ci_high": round(ci_high, 3),
            "significant": (n >= min_n and abs(t) > t_threshold),
            "direction": "positive" if mean > 0 else "negative",
        })

    if not rows:
        return pd.DataFrame()

    return pd.DataFrame(rows).sort_values("t_stat", key=lambda s: s.abs(), ascending=False)


def render(df):
    if df.empty:
        console.print("[yellow]No cells with sufficient data.[/yellow]")
        return

    sig = df[df["significant"]].copy()
    console.print(f"\n[bold]Total cells analyzed:[/bold] {len(df)}")
    console.print(f"[bold green]Statistically significant (n≥{MIN_N}, |t|>{T_THRESHOLD}):[/bold green] {len(sig)}")

    pos = sig[sig["direction"] == "positive"].sort_values("sharpe", ascending=False)
    neg = sig[sig["direction"] == "negative"].sort_values("sharpe")

    def render_cells(title, cells, color):
        if cells.empty:
            console.print(f"[dim]No {color} cells.[/dim]")
            return
        t = Table(title=title, box=box.ROUNDED, header_style=f"bold {color}")
        t.add_column("Strategy", style="cyan")
        t.add_column("Regime")
        t.add_column("Session")
        t.add_column("n", justify="right")
        t.add_column("Win%", justify="right")
        t.add_column("Sharpe", justify="right")
        t.add_column("t", justify="right")
        t.add_column("p", justify="right")
        t.add_column("95% CI", justify="right")
        for _, r in cells.iterrows():
            t.add_row(
                str(r["strategy"])[:40],
                str(r["regime"]),
                str(r["session"]),
                f"{int(r['n'])}",
                f"{r['win_rate']:.1f}%",
                f"[{'green' if r['sharpe'] > 0 else 'red'}]{r['sharpe']:+.3f}[/]",
                f"{r['t_stat']:+.2f}",
                f"{r['p_value']:.3f}",
                f"[{r['ci_low']:+.2f}, {r['ci_high']:+.2f}]",
            )
        console.print(t)

    render_cells("✅ Actionable POSITIVE cells", pos, "green")
    render_cells("🛑 Actionable NEGATIVE cells (blocklist candidates)", neg, "red")


def save(df):
    ts = pd.Timestamp.now().strftime("%Y%m%d_%H%M%S")
    path = f"mining_results/actionable_cells_{ts}.parquet"
    df.to_parquet(path, index=False, compression="zstd")
    console.print(Panel.fit(f"[green]✅ Saved:[/green] {path}", border_style="green"))


def main():
    global MIN_N, T_THRESHOLD

    ap = argparse.ArgumentParser()
    ap.add_argument("--min-n", type=int, default=30,
                    help="Minimum trades per cell (default: 30)")
    ap.add_argument("--t", type=float, default=2.0,
                    help="Minimum |t-stat| (default: 2.0)")
    args = ap.parse_args()

    MIN_N = args.min_n
    T_THRESHOLD = args.t

    df = load_latest_matrix()
    if df is None:
        return 1

    results = analyze_cells(df)
    render(results)
    save(results)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
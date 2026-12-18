"""
Compare live session performance with and without ML filtering.
Reads from live_results/, computes:
- Win rate with filter enabled vs disabled
- PnL comparison
- Number of trades taken/rejected
"""

import os
import sys
import json
import glob
from collections import defaultdict

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pandas as pd
from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich import box

console = Console()


def load_all_sessions():
    sessions = []
    base = "live_results"
    if not os.path.exists(base):
        return sessions
    for folder in sorted(os.listdir(base)):
        if not folder.startswith("session_"):
            continue
        path = os.path.join(base, folder)
        trades_file = os.path.join(path, "trades.json")
        if not os.path.exists(trades_file):
            continue
        try:
            with open(trades_file) as f:
                trades = json.load(f)
        except:
            continue
        sessions.append({'id': folder, 'trades': trades})
    return sessions


def compute_stats(trades):
    closed = [t for t in trades if t.get('status') == 'closed' and t.get('pnl') is not None]
    if not closed:
        return None
    wins = [t for t in closed if t['pnl'] > 0]
    losses = [t for t in closed if t['pnl'] < 0]
    total_pnl = sum(t['pnl'] for t in closed)
    return {
        'trades': len(closed),
        'wins': len(wins),
        'losses': len(losses),
        'win_rate': len(wins) / len(closed) * 100,
        'total_pnl': total_pnl,
        'avg_pnl': total_pnl / len(closed),
        'avg_win': sum(t['pnl'] for t in wins) / len(wins) if wins else 0,
        'avg_loss': sum(t['pnl'] for t in losses) / len(losses) if losses else 0,
    }


def main():
    sessions = load_all_sessions()
    if not sessions:
        console.print("[red]No sessions found.[/red]")
        return

    # Assume sessions with 'ml_' prefix used ML filter
    filtered = [s for s in sessions if 'ml' in s['id'].lower()]
    unfiltered = [s for s in sessions if 'ml' not in s['id'].lower()]

    console.print()
    console.rule("[bold cyan]📊 ML FILTER COMPARISON[/bold cyan]", style="cyan")

    summary = Table(title="Filtered vs Unfiltered", box=box.ROUNDED)
    summary.add_column("Metric", style="bold cyan")
    summary.add_column("Without ML", justify="right", style="yellow")
    summary.add_column("With ML", justify="right", style="green")
    summary.add_column("Delta", justify="right", style="magenta")

    def _aggregate(session_list):
        all_trades = []
        for s in session_list:
            all_trades.extend(s['trades'])
        return compute_stats(all_trades)

    stats_u = _aggregate(unfiltered)
    stats_f = _aggregate(filtered)

    if not stats_u and not stats_f:
        console.print("[yellow]No closed trades to compare.[/yellow]")
        return

    def _fmt(v, fmt=".2f", prefix=""):
        return f"{prefix}{v:{fmt}}" if v is not None else "-"

    if stats_u and stats_f:
        rows = [
            ("Trades", stats_u['trades'], stats_f['trades'], 'd'),
            ("Win Rate", stats_u['win_rate'], stats_f['win_rate'], '.1f'),
            ("Total PnL", stats_u['total_pnl'], stats_f['total_pnl'], '.2f'),
            ("Avg PnL", stats_u['avg_pnl'], stats_f['avg_pnl'], '.2f'),
            ("Avg Win", stats_u['avg_win'], stats_f['avg_win'], '.2f'),
            ("Avg Loss", stats_u['avg_loss'], stats_f['avg_loss'], '.2f'),
        ]
        for label, u, f, fmt in rows:
            u_str = _fmt(u, fmt, "$" if "PnL" in label or "Win" in label or "Loss" in label else "")
            f_str = _fmt(f, fmt, "$" if "PnL" in label or "Win" in label or "Loss" in label else "")
            delta = f - u if fmt != 'd' else f - u
            delta_str = f"{delta:+.2f}" if fmt != 'd' else f"{delta:+d}"
            summary.add_row(label, u_str, f_str, delta_str)
    else:
        summary.add_row("Status",
                        "No data" if not stats_u else "",
                        "No data" if not stats_f else "",
                        "")

    console.print(summary)

    # Per-session table
    table = Table(title="Per-Session Stats", box=box.ROUNDED)
    table.add_column("Session", style="cyan")
    table.add_column("Type", style="dim")
    table.add_column("Trades", justify="right")
    table.add_column("Win %", justify="right", style="green")
    table.add_column("PnL", justify="right", style="yellow")

    for s in sessions:
        stats = compute_stats(s['trades'])
        if not stats:
            continue
        stype = "ML" if 'ml' in s['id'].lower() else "Standard"
        style = "green" if stats['total_pnl'] > 0 else "red"
        table.add_row(
            s['id'][:30],
            stype,
            str(stats['trades']),
            f"{stats['win_rate']:.1f}%",
            f"[{style}]${stats['total_pnl']:.2f}[/{style}]",
        )

    console.print(table)
    console.rule(style="dim")
    console.print()


if __name__ == "__main__":
    main()
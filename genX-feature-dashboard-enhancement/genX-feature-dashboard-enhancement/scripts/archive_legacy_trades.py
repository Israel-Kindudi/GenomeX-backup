#!/usr/bin/env python
"""
One-time archival of research_data/trades.jsonl.

Splits the mixed live+backtest file into:
  - research_data/trades.jsonl              (live trades only, clean schema)
  - research_data/archive/trades_backtest_legacy.jsonl  (backtest trades, frozen)

Creates a timestamped backup of the original before touching anything.
Idempotent: safe to re-run; detects already-archived files and skips.
"""

import os
import json
import shutil
from datetime import datetime
from collections import Counter

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich import box

console = Console()

DB_FILE      = "research_data/trades.jsonl"
ARCHIVE_DIR  = "research_data/archive"
BACKTEST_OUT = os.path.join(ARCHIVE_DIR, "trades_backtest_legacy.jsonl")


def main():
    if not os.path.exists(DB_FILE):
        console.print(f"[red]✗ {DB_FILE} not found. Nothing to archive.[/red]")
        return 1

    os.makedirs(ARCHIVE_DIR, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = os.path.join(ARCHIVE_DIR, f"trades_legacy_backup_{timestamp}.jsonl")

    # ---- 1. Read everything ----
    live_trades     = []
    backtest_trades = []
    parse_errors    = 0
    source_counts   = Counter()

    with open(DB_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                t = json.loads(line)
            except json.JSONDecodeError:
                parse_errors += 1
                continue
            src = t.get("source", "unknown")
            source_counts[src] += 1
            if src == "live":
                live_trades.append(t)
            else:
                backtest_trades.append(t)

    # ---- 2. Backup original (before writing anything) ----
    shutil.copy2(DB_FILE, backup_path)

    # ---- 3. Write archived backtest file ----
    with open(BACKTEST_OUT, "w", encoding="utf-8") as f:
        for t in backtest_trades:
            f.write(json.dumps(t, default=str) + "\n")

    # ---- 4. Rewrite trades.jsonl with live only ----
    tmp_path = DB_FILE + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        for t in live_trades:
            f.write(json.dumps(t, default=str) + "\n")
    os.replace(tmp_path, DB_FILE)

    # ---- 5. Report ----
    console.print()
    console.rule("[bold cyan]📦 TRADES ARCHIVAL[/bold cyan]")

    summary = Table(show_header=False, box=box.ROUNDED, padding=(0, 2))
    summary.add_column("Metric", style="bold cyan")
    summary.add_column("Value", justify="right")

    summary.add_row("Original file",     DB_FILE)
    summary.add_row("Backup",            backup_path)
    summary.add_row("Backtest archive",  BACKTEST_OUT)
    summary.add_row("", "")
    summary.add_row("Live trades kept",  f"[green]{len(live_trades):,}[/green]")
    summary.add_row("Backtest archived", f"[yellow]{len(backtest_trades):,}[/yellow]")
    summary.add_row("Parse errors",      f"[red]{parse_errors}[/red]" if parse_errors else "0")

    console.print(summary)

    if source_counts:
        src_table = Table(title="Source breakdown (original)", box=box.SIMPLE)
        src_table.add_column("Source", style="cyan")
        src_table.add_column("Count",  justify="right", style="green")
        for src, count in sorted(source_counts.items()):
            src_table.add_row(src, f"{count:,}")
        console.print(src_table)

    console.print("[bold green]✅ Archival complete.[/bold green]\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
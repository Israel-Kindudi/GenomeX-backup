#!/usr/bin/env python
"""
Readiness checker: tell us when the research DB is populated enough to run mining.
"""

import os
import json
import sys
from collections import Counter
from datetime import datetime

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich import box

console = Console()

def check():
    db_file = "research_data/trades.jsonl"
    if not os.path.exists(db_file):
        console.print("[red]❌ No trades.jsonl found.[/red]")
        return False

    count = 0
    sources = Counter()
    symbols = Counter()
    strategies = Counter()
    pnl_present = 0

    with open(db_file, 'r') as f:
        for line in f:
            try:
                t = json.loads(line.strip())
                count += 1
                sources[t.get('source', 'unknown')] += 1
                symbols[t.get('symbol', 'unknown')] += 1
                strategies[t.get('strategy', 'unknown')] += 1
                if t.get('pnl') is not None:
                    pnl_present += 1
            except:
                continue

    panel = Panel(
        f"[bold cyan]📊 Research Database Status[/bold cyan]\n\n"
        f"Total records: [bold green]{count:,}[/bold green]\n"
        f"Records with PnL: [green]{pnl_present:,}[/green]\n"
        f"Unique symbols: [yellow]{len(symbols)}[/yellow]\n"
        f"Unique strategies: [yellow]{len(strategies)}[/yellow]",
        box=box.DOUBLE,
        border_style="cyan"
    )
    console.print(panel)

    src_table = Table(title="Sources", box=box.ROUNDED)
    src_table.add_column("Source", style="cyan")
    src_table.add_column("Count", justify="right", style="green")
    for s, c in sources.most_common():
        src_table.add_row(s, f"{c:,}")
    console.print(src_table)

    # Readiness thresholds
    ready_for_pipeline = count >= 1000 and pnl_present >= 500
    ready_for_predictor = count >= 5000 and pnl_present >= 3000
    ready_for_surrogate = count >= 10000

    console.print("\n[bold]Readiness:[/bold]")
    console.print(f"  Mining pipeline:    {'[green]✅ READY[/green]' if ready_for_pipeline else '[yellow]⏳ Not yet[/yellow]'}")
    console.print(f"  Trade predictor:    {'[green]✅ READY[/green]' if ready_for_predictor else '[yellow]⏳ Not yet[/yellow]'}")
    console.print(f"  Surrogate training: {'[green]✅ READY[/green]' if ready_for_surrogate else '[yellow]⏳ Not yet[/yellow]'}")
    return ready_for_pipeline


if __name__ == "__main__":
    ok = check()
    sys.exit(0 if ok else 1)
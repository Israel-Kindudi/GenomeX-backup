#!/usr/bin/env python
"""
Validate research_data/trades.jsonl — enforces the live-only schema.

Exits non-zero on any violation, so it can be wired into CI or
run as a pre-flight check before research pipelines.

Usage:
  python scripts/validate_trades_jsonl.py
  python scripts/validate_trades_jsonl.py --strict-symbols
"""

import os
import sys
import json
import argparse
from collections import Counter

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich import box

# Project root on path
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from config import ASSETS  # canonical symbol list

console = Console()

DB_FILE = "research_data/trades.jsonl"

REQUIRED_FIELDS = {"ticket", "strategy", "symbol", "action", "entry_time", "status", "source"}
VALID_ACTIONS   = {"BUY", "SELL"}
VALID_STATUSES  = {"open", "closed", "stale"}


def validate(strict_symbols: bool = False) -> int:
    if not os.path.exists(DB_FILE):
        console.print(f"[red]✗ {DB_FILE} not found.[/red]")
        return 1

    errors      = []
    warnings    = []
    total       = 0
    source_ctr  = Counter()
    strategy_ctr = Counter()
    symbol_ctr  = Counter()
    action_ctr  = Counter()

    known_symbols = set(ASSETS)

    with open(DB_FILE, "r", encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            total += 1
            try:
                t = json.loads(line)
            except json.JSONDecodeError as e:
                errors.append(f"L{lineno}: invalid JSON ({e})")
                continue

            # Required fields
            missing = REQUIRED_FIELDS - t.keys()
            if missing:
                errors.append(f"L{lineno}: missing fields {sorted(missing)}")
                continue

            # source must be 'live'
            src = t["source"]
            source_ctr[src] += 1
            if src != "live":
                errors.append(
                    f"L{lineno}: source={src!r} (expected 'live'); "
                    f"backtest data must not be in trades.jsonl"
                )

            # no _PERIOD_data leakage
            if "_PERIOD_data" in t.get("strategy", ""):
                errors.append(f"L{lineno}: strategy contains '_PERIOD_data' → {t['strategy']!r}")
            if "_PERIOD_data" in t.get("symbol", ""):
                errors.append(f"L{lineno}: symbol contains '_PERIOD_data' → {t['symbol']!r}")

            strategy_ctr[t["strategy"]] += 1
            symbol_ctr[t["symbol"]]     += 1
            action_ctr[t["action"]]     += 1

            # action
            if t["action"] not in VALID_ACTIONS:
                errors.append(f"L{lineno}: invalid action {t['action']!r}")

            # status
            if t["status"] not in VALID_STATUSES:
                errors.append(f"L{lineno}: invalid status {t['status']!r}")

            # symbol (warning unless strict)
            if t["symbol"] not in known_symbols:
                msg = f"L{lineno}: symbol {t['symbol']!r} not in config.ASSETS"
                (errors if strict_symbols else warnings).append(msg)

    # ---- Report ----
    console.print()
    console.rule("[bold cyan]🔎 trades.jsonl VALIDATION[/bold cyan]")

    summary = Table(show_header=False, box=box.ROUNDED, padding=(0, 2))
    summary.add_column("Metric", style="bold cyan")
    summary.add_column("Value", justify="right")
    summary.add_row("File",           DB_FILE)
    summary.add_row("Total records",  f"{total:,}")
    summary.add_row("Errors",         f"[red]{len(errors)}[/red]" if errors else "[green]0[/green]")
    summary.add_row("Warnings",       f"[yellow]{len(warnings)}[/yellow]" if warnings else "0")
    console.print(summary)

    if source_ctr:
        t = Table(title="Sources", box=box.SIMPLE)
        t.add_column("Source", style="cyan")
        t.add_column("Count", justify="right")
        for k, v in source_ctr.most_common():
            style = "green" if k == "live" else "red"
            t.add_row(f"[{style}]{k}[/{style}]", f"{v:,}")
        console.print(t)

    if action_ctr:
        t = Table(title="Actions (bias check)", box=box.SIMPLE)
        t.add_column("Action", style="cyan")
        t.add_column("Count", justify="right")
        for k, v in action_ctr.most_common():
            pct = 100 * v / max(1, total)
            t.add_row(k, f"{v:,}  ({pct:.1f}%)")
        console.print(t)

    if errors:
        console.print(Panel(
            "\n".join(errors[:20]) + ("\n…" if len(errors) > 20 else ""),
            title="[red]ERRORS[/red]", border_style="red",
        ))

    if warnings:
        console.print(Panel(
            "\n".join(warnings[:10]) + ("\n…" if len(warnings) > 10 else ""),
            title="[yellow]WARNINGS[/yellow]", border_style="yellow",
        ))

    return 0 if not errors else 2


def main():
    ap = argparse.ArgumentParser(description="Validate research_data/trades.jsonl")
    ap.add_argument("--strict-symbols", action="store_true",
                    help="Treat unknown symbols as errors instead of warnings")
    args = ap.parse_args()
    return validate(strict_symbols=args.strict_symbols)


if __name__ == "__main__":
    raise SystemExit(main())
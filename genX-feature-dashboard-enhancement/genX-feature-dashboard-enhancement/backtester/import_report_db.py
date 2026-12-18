#!/usr/bin/env python
"""
Bridge: Import all backtest reports into the research database.
Reads CSV trade logs from backtest_reports/ and appends them to research_data/trades.jsonl.

Enhanced with:
- Rich terminal animations
- Per-file micro progress bars
- Live trade replay streaming
- Animated counters and stats
- Rolling trade feed
"""

import os
import sys
import json
import glob
import uuid
import time
import re
import pandas as pd
from datetime import datetime
from collections import deque
from threading import Thread, Event

from rich.console import Console, Group
from rich.table import Table
from rich.panel import Panel
from rich.progress import (
    Progress, BarColumn, TextColumn, TimeElapsedColumn,
    SpinnerColumn, MofNCompleteColumn, TaskProgressColumn,
)
from rich.live import Live
from rich.layout import Layout
from rich.text import Text
from rich.align import Align
from rich import box
from rich.style import Style

# Add project root
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

console = Console()


# ============================================================================
# PARSER
# ============================================================================
def parse_report_filename(filename):
    basename = os.path.basename(filename)
    stem = basename.replace('_trades.csv', '')

    ts_match = re.search(r'(\d{8}_\d{6})$', stem)
    timestamp = ts_match.group(1) if ts_match else None
    if ts_match:
        stem = stem[:ts_match.start()].rstrip('_')

    tf_match = re.search(r'_(M1|M5|M15|M30|H1|H4|D1|W1|MN1)$', stem)
    timeframe = tf_match.group(1) if tf_match else 'M5'
    if tf_match:
        stem = stem[:tf_match.start()].rstrip('_')

    if '_' in stem:
        strategy, symbol = stem.rsplit('_', 1)
    else:
        strategy, symbol = stem, 'Unknown'

    return strategy.strip(), symbol.strip(), timeframe, timestamp


# ============================================================================
# IMPORT
# ============================================================================
def import_trade_csv(csv_path, existing_tickets):
    try:
        df = pd.read_csv(csv_path)
    except Exception as e:
        return [], str(e)

    if df.empty:
        return [], "empty CSV"

    strategy, symbol, timeframe, timestamp = parse_report_filename(csv_path)

    new_trades = []
    for idx, row in df.iterrows():
        trade = row.to_dict()

        if 'Direction' in trade:
            trade['action'] = trade.pop('Direction')
        elif 'type' in trade:
            trade['action'] = trade.pop('type')

        if 'Entry Price' in trade:
            trade['entry_price'] = trade.pop('Entry Price')
        if 'Exit Price' in trade:
            trade['exit_price'] = trade.pop('Exit Price')
        if 'Volume' in trade:
            trade['volume'] = trade.pop('Volume')
        if 'PnL' in trade:
            trade['pnl'] = trade.pop('PnL')
        if 'Reason' in trade:
            trade['close_reason'] = trade.pop('Reason')
        if 'entry_date' in trade:
            trade['entry_time'] = str(trade.pop('entry_date'))
        if 'exit_date' in trade:
            trade['exit_time'] = str(trade.pop('exit_date'))

        uid = f"BT_{strategy}_{symbol}_{timeframe}_{uuid.uuid4().hex[:8]}"
        if uid in existing_tickets:
            continue
        trade['ticket'] = uid

        trade['strategy'] = strategy
        trade['symbol'] = symbol
        trade['timeframe'] = timeframe
        trade['source'] = 'backtest'
        trade['status'] = 'closed'
        trade['lot'] = trade.get('volume', 0.01)
        trade['imported_at'] = datetime.now().isoformat()

        for k, v in list(trade.items()):
            if hasattr(v, 'item'):
                trade[k] = v.item()
            elif isinstance(v, float) and pd.isna(v):
                trade[k] = None

        new_trades.append(trade)
        existing_tickets.add(uid)

    return new_trades, None


# ============================================================================
# DASHBOARD
# ============================================================================
class ImportDashboard:
    def __init__(self):
        self.started_at = datetime.now()
        self.total_files = 0
        self.processed_files = 0
        self.total_trades = 0
        self.failed = 0
        self.current_file = ""
        self.current_file_trades = 0
        self.current_file_target = 0
        self.recent_imports = deque(maxlen=10)
        self.trade_feed = deque(maxlen=12)       # latest trades for replay
        self.errors = deque(maxlen=8)
        self.throughput_history = deque(maxlen=20)  # trades per second samples

    # ---------- helpers ----------
    def _format_elapsed(self):
        elapsed = (datetime.now() - self.started_at).total_seconds()
        mins = int(elapsed // 60)
        secs = int(elapsed % 60)
        if mins > 0:
            return f"{mins}m {secs}s"
        return f"{secs}s"

    def _throughput(self):
        """Calculate average trades per second."""
        elapsed = (datetime.now() - self.started_at).total_seconds()
        if elapsed <= 0:
            return 0.0
        return self.total_trades / elapsed

    def _sparkline(self, values, width=20):
        """Mini sparkline from a list of numbers."""
        if len(values) < 2:
            return "─" * width
        vs = list(values)[-width:]
        mn, mx = min(vs), max(vs)
        if mx == mn:
            return "─" * len(vs)
        blocks = "▁▂▃▄▅▆▇█"
        return "".join(blocks[int((v - mn) / (mx - mn) * (len(blocks) - 1))] for v in vs)

    # ---------- panels ----------
    def _header(self):
        return Panel(
            Align.center(Text("🌉 GENX BRIDGE — Backtest Reports → Research DB",
                              style="bold cyan")),
            box=box.DOUBLE,
            border_style="cyan",
            height=3,
        )

    def _overall_progress(self):
        pct = (self.processed_files / self.total_files * 100) if self.total_files else 0
        width = 60
        filled = int(width * pct / 100)
        color = "green" if pct >= 100 else "cyan" if pct >= 50 else "yellow"
        bar = "█" * filled + "░" * (width - filled)

        text = Text()
        text.append(f"[{bar}] ", style=color)
        text.append(f"{self.processed_files}/{self.total_files} ", style="bold white")
        text.append(f"({pct:.1f}%)", style="dim")

        return Panel(Align.center(text), title="📊 Overall Progress",
                     border_style=color, height=5)

    def _per_file_progress(self):
        if self.current_file_target == 0:
            return Panel(Align.center(Text("—", style="dim")),
                         title="📁 Current File", border_style="dim", height=5)

        width = 40
        filled = int(width * min(1.0, self.current_file_trades / self.current_file_target))
        bar = "▓" * filled + "░" * (width - filled)
        name = self.current_file
        if len(name) > 55:
            name = name[:52] + "..."

        text = Text()
        text.append(f"{name}\n", style="bold cyan")
        text.append(f"[{bar}] ", style="magenta")
        text.append(f"{self.current_file_trades}/{self.current_file_target}", style="bold")

        return Panel(text, title="📁 Current File", border_style="yellow", height=5)

    def _stats(self):
        table = Table(show_header=False, box=box.SIMPLE, padding=(0, 2))
        table.add_column("Metric", style="bold cyan")
        table.add_column("Value")

        table.add_row("📁 Files",
                      f"[green]{self.processed_files}[/green] / {self.total_files}")
        table.add_row("❌ Failed",
                      f"[red]{self.failed}[/red]" if self.failed else "0")
        table.add_row("📊 Trades",
                      f"[bold green]{self.total_trades:,}[/bold green]")
        table.add_row("⚡ Rate",
                      f"[yellow]{self._throughput():.1f}[/yellow] trades/s")
        table.add_row("⏱️  Elapsed", self._format_elapsed())

        # Sparkline of throughput over time
        self.throughput_history.append(self._throughput())
        spark = self._sparkline(self.throughput_history, 20)
        table.add_row("📈 Trend", f"[cyan]{spark}[/cyan]")

        return Panel(table, title="📈 Stats", border_style="green", height=10)

    def _trade_feed(self):
        table = Table(show_header=True, box=box.MINIMAL, padding=(0, 1),
                      header_style="bold cyan")
        table.add_column("Symbol", style="cyan", width=10)
        table.add_column("Dir", justify="center", width=5)
        table.add_column("Entry", justify="right", width=10)
        table.add_column("Exit", justify="right", width=10)
        table.add_column("PnL", justify="right", width=8)
        table.add_column("Reason", width=6)

        if not self.trade_feed:
            table.add_row("[dim]Waiting...[/dim]", "", "", "", "", "")
        else:
            for t in list(self.trade_feed)[::-1]:
                action = t.get('action', '?')
                dir_style = "green" if action == 'BUY' else "red"
                pnl = t.get('pnl', 0) or 0
                pnl_style = "green" if pnl >= 0 else "red"

                # Format price
                symbol = t.get('symbol', '')
                ep = t.get('entry_price', 0) or 0
                xp = t.get('exit_price', 0) or 0
                if isinstance(ep, (int, float)):
                    ep_str = f"{ep:.2f}" if abs(ep) < 1e6 else f"{ep:.0f}"
                else:
                    ep_str = str(ep)
                if isinstance(xp, (int, float)):
                    xp_str = f"{xp:.2f}" if abs(xp) < 1e6 else f"{xp:.0f}"
                else:
                    xp_str = str(xp)

                reason = t.get('close_reason', '')
                reason_short = 'TP' if 'TP' in str(reason) else ('SL' if 'SL' in str(reason) else str(reason)[:4])

                table.add_row(
                    symbol[:10],
                    Text(action, style=dir_style),
                    ep_str,
                    xp_str,
                    Text(f"{pnl:+.2f}", style=pnl_style),
                    reason_short,
                )

        return Panel(table, title="💹 Live Trade Feed", border_style="magenta")

    def _recent_files(self):
        table = Table(show_header=False, box=box.SIMPLE, padding=(0, 1))
        table.add_column("File", style="cyan")

        if not self.recent_imports:
            table.add_row("[dim]Waiting for first file...[/dim]")
        else:
            for item in list(self.recent_imports)[::-1]:
                name = item['name']
                if len(name) > 50:
                    name = name[:47] + "..."
                c = item['count']
                c_style = "green" if c > 0 else "dim"
                table.add_row(f"[dim]•[/dim] {name} [bold {c_style}]+{c}[/bold {c_style}]")

        return Panel(table, title="📋 Recent Files", border_style="blue", height=12)

    def _errors(self):
        table = Table(show_header=False, box=box.SIMPLE, padding=(0, 1))
        table.add_column("Error", style="red")

        if not self.errors:
            table.add_row("[dim]No errors[/dim]")
        else:
            for err in list(self.errors)[::-1]:
                if len(err) > 70:
                    err = err[:67] + "..."
                table.add_row(f"⚠️ {err}")

        return Panel(table, title="⚠️ Errors",
                     border_style="red" if self.errors else "dim", height=8)

    # ---------- layout ----------
    def render(self):
        layout = Layout()
        layout.split(
            Layout(name="header", size=3),
            Layout(name="progress", size=5),
            Layout(name="current", size=5),
            Layout(name="body"),
            Layout(name="footer", size=3),
        )
        layout["body"].split_row(
            Layout(name="left", ratio=1),
            Layout(name="center", ratio=3),
            Layout(name="right", ratio=1),
        )
        layout["left"].split(
            Layout(name="stats"),
            Layout(name="errors"),
        )
        layout["right"].update(self._recent_files())

        layout["header"].update(self._header())
        layout["progress"].update(self._overall_progress())
        layout["current"].update(self._per_file_progress())
        layout["left"]["stats"].update(self._stats())
        layout["left"]["errors"].update(self._errors())
        layout["center"].update(self._trade_feed())
        layout["footer"].update(
            Panel(
                Align.center(Text("Press Ctrl+C to abort", style="dim")),
                box=box.SIMPLE,
                border_style="dim",
            )
        )
        return layout


# ============================================================================
# MAIN
# ============================================================================
    # ---- DEPRECATED ----
  
def main():
    DEPRECATED = True
    if DEPRECATED:
            console.print()
            console.print("[yellow]⚠️  import_report_db.py is DEPRECATED.[/yellow]")
            console.print()
            console.print("   Backtest data is now read live from backtest_reports/*.csv")
            console.print("   via [cyan]dashboard.utils.backtest_loader[/cyan].")
            console.print("   Writing backtest trades into research_data/trades.jsonl")
            console.print("   caused schema drift between live and backtest records.")
            console.print()
            console.print("   To force-run anyway, set [bold]DEPRECATED = False[/bold] in this file.")
            console.print()
            return
    reports_dir = "backtest_reports"
    db_dir = "research_data"
    db_file = os.path.join(db_dir, "trades.jsonl")

    os.makedirs(db_dir, exist_ok=True)

    trade_csvs = sorted(glob.glob(os.path.join(reports_dir, "*_trades.csv")))
    if not trade_csvs:
        console.print(f"[red]❌ No *_trades.csv files found in {reports_dir}/[/red]")
        return

    existing_tickets = set()
    if os.path.exists(db_file):
        with open(db_file, 'r') as f:
            for line in f:
                try:
                    t = json.loads(line.strip())
                    if 'ticket' in t:
                        existing_tickets.add(t['ticket'])
                except:
                    continue

    dashboard = ImportDashboard()
    dashboard.total_files = len(trade_csvs)

    console.clear()
    console.print(f"[cyan]Found {len(trade_csvs)} trade CSV files[/cyan]")
    console.print(f"[cyan]Existing tickets in DB: {len(existing_tickets)}[/cyan]")
    console.print("[dim]Starting import…[/dim]\n")
    time.sleep(1)

    with Live(dashboard.render(), refresh_per_second=8, screen=True) as live:
        try:
            for i, csv_path in enumerate(trade_csvs, 1):
                basename = os.path.basename(csv_path)
                dashboard.current_file = basename
                dashboard.current_file_trades = 0
                dashboard.current_file_target = 0

                # Read the CSV to know target count (for per-file progress)
                try:
                    df_preview = pd.read_csv(csv_path)
                    dashboard.current_file_target = len(df_preview)
                except Exception:
                    dashboard.current_file_target = 1

                live.update(dashboard.render())

                trades, error = import_trade_csv(csv_path, existing_tickets)

                if error:
                    dashboard.failed += 1
                    dashboard.errors.append(f"{basename}: {error}")
                else:
                    # Stream each trade into the feed (replay effect)
                    for t in trades:
                        dashboard.trade_feed.append(t)
                        dashboard.current_file_trades += 1
                        dashboard.total_trades += 1
                        live.update(dashboard.render())
                        time.sleep(0.005)  # 5ms per trade → slow-motion replay

                    if trades:
                        with open(db_file, 'a') as f:
                            for t in trades:
                                json.dump(t, f, default=str)
                                f.write('\n')

                    dashboard.recent_imports.append({
                        'name': basename,
                        'count': len(trades),
                    })

                dashboard.processed_files = i
                live.update(dashboard.render())

        except KeyboardInterrupt:
            dashboard.errors.append("Interrupted by user")

    # ---------- final summary ----------
    console.clear()
    total_lines = 0
    if os.path.exists(db_file):
        with open(db_file, 'r') as f:
            for _ in f:
                total_lines += 1

    summary = Table(title="✅ Import Complete", box=box.DOUBLE, border_style="green")
    summary.add_column("Metric", style="bold cyan")
    summary.add_column("Value", justify="right")

    summary.add_row("Files processed", f"[green]{dashboard.processed_files}[/green]")
    summary.add_row("Files failed", f"[red]{dashboard.failed}[/red]" if dashboard.failed else "0")
    summary.add_row("Trades imported", f"[bold green]{dashboard.total_trades:,}[/bold green]")
    summary.add_row("Total DB records", f"[bold cyan]{total_lines:,}[/bold cyan]")
    summary.add_row("Time elapsed", dashboard._format_elapsed())
    summary.add_row("Average rate", f"[yellow]{dashboard._throughput():.1f}[/yellow] trades/s")
    summary.add_row("Database", db_file)
    console.print(summary)

    # Source breakdown
    if os.path.exists(db_file):
        sources = {}
        with open(db_file, 'r') as f:
            for line in f:
                try:
                    t = json.loads(line.strip())
                    src = t.get('source', 'unknown')
                    sources[src] = sources.get(src, 0) + 1
                except:
                    continue

        breakdown = Table(title="📊 Sources", box=box.ROUNDED)
        breakdown.add_column("Source", style="cyan")
        breakdown.add_column("Count", justify="right", style="green")
        for src, count in sorted(sources.items()):
            breakdown.add_row(src, f"{count:,}")
        console.print(breakdown)

    console.print("\n[bold green]✅ Bridge complete.[/bold green]")


if __name__ == "__main__":
    main()
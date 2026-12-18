#!/usr/bin/env python
"""
GenX Real-Time Monitor – Enhanced Terminal Dashboard
Displays live market conditions, volatility, trend, regime, and parameter tracking.

Run in a separate terminal while the live engine is running:
    python monitor.py
"""

import os
import sys
import json
import time
from datetime import datetime
from collections import deque

from rich.live import Live
from rich.table import Table
from rich.panel import Panel
from rich.layout import Layout
from rich.console import Console, Group
from rich.text import Text
from rich.align import Align
from rich.progress import Progress, BarColumn, TextColumn
from rich import box
import pandas as pd
import numpy as np

# Add project root
project_root = os.path.dirname(os.path.abspath(__file__))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from config import ALL_SYMBOLS
from mt5_connection import MT5Connection
from mining.market_regime_detector_live import LiveRegimeDetector

console = Console()


class Monitor:
    def __init__(self, refresh_interval=2):
        self.refresh_interval = refresh_interval
        self.session_id = None
        self.last_events = []
        self.trades = []
        self.equity_data = []
        self.open_positions = {}
        self.last_trade_count = 0
        self._stop = False
        self.regime_detector = LiveRegimeDetector()

    def _get_latest_session(self):
        base_dir = "live_results"
        if not os.path.exists(base_dir):
            return None
        sessions = [f for f in os.listdir(base_dir) if f.startswith("session_")]
        if not sessions:
            return None
        sessions.sort(reverse=True)
        return sessions[0]

    def _load_data(self):
        """Reload latest session data."""
        self.session_id = self._get_latest_session()
        if not self.session_id:
            return
        base = os.path.join("live_results", self.session_id)
        events_file = os.path.join(base, "events.jsonl")
        trades_file = os.path.join(base, "trades.json")

        # Read events
        if os.path.exists(events_file):
            events = []
            with open(events_file, 'r') as f:
                for line in f:
                    try:
                        events.append(json.loads(line.strip()))
                    except:
                        continue
            self.last_events = events

            equity = []
            for e in events:
                if e.get('type') == 'equity':
                    data = e['data']
                    equity.append({
                        'timestamp': e['timestamp'],
                        'equity': data.get('equity', 0),
                        'balance': data.get('balance', 0),
                        'open_positions': data.get('open_positions', 0)
                    })
            self.equity_data = equity

        # Read trades
        if os.path.exists(trades_file):
            try:
                with open(trades_file, 'r') as f:
                    trades = json.load(f)
                self.trades = trades
            except:
                pass

    def _get_market_data(self):
        """Fetch current market data from MT5 (or reuse from engine if unavailable)."""
        try:
            conn = MT5Connection()
            if not conn.connect():
                return {}
            market_data = {}
            for symbol in ALL_SYMBOLS:
                tick = conn.get_current_tick(symbol)
                if not tick:
                    continue
                # Fetch some OHLC for regime detection
                mt5_sym = conn.resolve_genx_symbol(symbol) or symbol
                df = conn.get_historical_data(mt5_sym, 5, 200)  # 5 = M5
                regime_name = "Unknown"
                atr_ratio = 0.0
                adx = 0.0
                if df is not None and not df.empty:
                    df.rename(columns={
                        'open': 'Open', 'high': 'High',
                        'low': 'Low', 'close': 'Close'
                    }, inplace=True)
                    regime, metrics = self.regime_detector.detect(df)
                    regime_name = regime.name
                    atr_ratio = metrics.get('atr_ratio', 0.0)
                    adx = metrics.get('adx', 0.0)

                market_data[symbol] = {
                    'bid': tick['bid'],
                    'ask': tick['ask'],
                    'spread': tick['ask'] - tick['bid'],
                    'regime': regime_name,
                    'atr': atr_ratio,
                    'adx': adx,
                }
            conn.disconnect()
            return market_data
        except Exception as e:
            console.log(f"[red]Market data error: {e}[/red]")
            return {}

    # ========================================================================
    # RENDERING HELPERS
    # ========================================================================
    def _equity_sparkline(self, width=60):
        """Create a sparkline from equity data."""
        if len(self.equity_data) < 2:
            return Text("No equity data", style="dim")
        values = [e['equity'] for e in self.equity_data[-width:]]
        min_v, max_v = min(values), max(values)
        if max_v == min_v:
            return Text("─" * len(values), style="cyan")
        blocks = "▁▂▃▄▅▆▇█"
        result = []
        for v in values:
            idx = int((v - min_v) / (max_v - min_v) * (len(blocks) - 1))
            result.append(blocks[idx])
        text = Text("".join(result), style="green")
        return text

    def _regime_style(self, regime_name):
        if regime_name == 'STRONG_TREND_UP':
            return "bold green"
        elif regime_name == 'STRONG_TREND_DOWN':
            return "bold red"
        elif regime_name == 'HIGH_VOLATILITY':
            return "bold magenta"
        elif regime_name == 'RANGING':
            return "bold yellow"
        else:
            return "dim"

    def _build_header(self):
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        title = Text("🧬 GENX LIVE MONITOR", style="bold cyan")
        subtitle = Text(f"Session: {self.session_id or 'N/A'}   |   Time: {now}", style="dim")
        return Panel(
            Align.center(Group(title, subtitle)),
            box=box.DOUBLE,
            border_style="cyan",
            height=4
        )

    def _build_stats(self):
        # Closed trades metrics
        total_pnl = 0.0
        total_wins = 0
        total_losses = 0
        for t in self.trades:
            if t.get('status') == 'closed' and t.get('pnl') is not None:
                total_pnl += t['pnl']
                if t['pnl'] > 0:
                    total_wins += 1
                elif t['pnl'] < 0:
                    total_losses += 1
        total_closed = total_wins + total_losses
        win_rate = (total_wins / total_closed * 100) if total_closed > 0 else 0

        # Open positions
        open_count = len([t for t in self.trades if t.get('status') == 'open'])

        # Equity
        equity = self.equity_data[-1]['equity'] if self.equity_data else 0
        balance = self.equity_data[-1]['balance'] if self.equity_data else 0
        open_pnl = equity - balance

        # Colours
        pnl_style = "green" if total_pnl >= 0 else "red"
        open_style = "green" if open_pnl >= 0 else "red"

        table = Table(show_header=False, box=box.SIMPLE, padding=(0, 2))
        table.add_column("Metric", style="bold cyan")
        table.add_column("Value")

        table.add_row("💰 Total PnL", Text(f"${total_pnl:,.2f}", style=pnl_style))
        table.add_row("📊 Trades", f"{total_closed} closed / {open_count} open")
        table.add_row("🎯 Win Rate", f"{win_rate:.1f}%")
        table.add_row("💵 Equity", f"${equity:,.2f}")
        table.add_row("📈 Open PnL", Text(f"${open_pnl:,.2f}", style=open_style))
        table.add_row("📉 Equity Curve", self._equity_sparkline(40))

        return Panel(table, title="📊 Session Stats", border_style="green")

    def _build_symbols(self, market_data):
        table = Table(title="📈 Symbol Watch", box=box.ROUNDED, show_lines=False)
        table.add_column("Symbol", style="bold cyan", no_wrap=True)
        table.add_column("Bid", style="green", justify="right")
        table.add_column("Ask", style="red", justify="right")
        table.add_column("Spread", style="yellow", justify="right")
        table.add_column("ATR", style="magenta", justify="right")
        table.add_column("Regime", justify="center")

        for symbol in ALL_SYMBOLS:
            data = market_data.get(symbol)
            if not data:
                table.add_row(symbol, "-", "-", "-", "-", "-")
                continue
            regime = data['regime']
            regime_style = self._regime_style(regime)
            regime_text = Text(regime, style=regime_style)
            table.add_row(
                symbol,
                f"{data['bid']:.2f}",
                f"{data['ask']:.2f}",
                f"{data['spread']:.2f}",
                f"{data['atr']:.4f}",
                regime_text
            )
        return table

    def _build_open_positions(self, market_data):
        """Build the open positions table aggregated by symbol."""
        table = Table(title="🟢 Open Positions", box=box.ROUNDED, show_lines=False)
        table.add_column("Symbol", style="bold cyan", no_wrap=True)
        table.add_column("Count", style="yellow", justify="center")
        table.add_column("Dir", justify="center")
        table.add_column("Strategies", style="dim")
        table.add_column("Avg Entry", justify="right")
        table.add_column("Current", justify="right")
        table.add_column("Total PnL", justify="right")

        # Filter open positions
        open_trades = [t for t in self.trades if t.get('status') == 'open']

        # Aggregate by symbol
        aggregated = {}
        for t in open_trades:
            symbol = t.get('symbol', '')
            if symbol not in aggregated:
                aggregated[symbol] = {
                    'count': 0,
                    'buy_count': 0,
                    'sell_count': 0,
                    'entry_sum': 0.0,
                    'lot_sum': 0.0,
                    'strategies': set(),
                    'total_pnl': 0.0,
                }
            agg = aggregated[symbol]
            agg['count'] += 1
            if t.get('action') == 'BUY':
                agg['buy_count'] += 1
            elif t.get('action') == 'SELL':
                agg['sell_count'] += 1
            entry = t.get('entry_price', 0)
            lot = t.get('lot', 0.01)
            agg['entry_sum'] += entry * lot
            agg['lot_sum'] += lot
            if t.get('strategy'):
                agg['strategies'].add(t['strategy'])

            # Compute live PnL for this position
            market = market_data.get(symbol, {})
            current_price = market.get('bid', entry)
            if t.get('action') == 'BUY':
                pnl = (current_price - entry) * lot * 100000
            else:
                pnl = (entry - current_price) * lot * 100000
            agg['total_pnl'] += pnl

        # Sort by PnL descending
        sorted_symbols = sorted(aggregated.items(), key=lambda x: x[1]['total_pnl'], reverse=True)

        for symbol, agg in sorted_symbols:
            # Determine dominant direction
            if agg['buy_count'] > agg['sell_count']:
                dir_text = Text(f"BUY x{agg['buy_count']}", style="green")
            elif agg['sell_count'] > agg['buy_count']:
                dir_text = Text(f"SELL x{agg['sell_count']}", style="red")
            else:
                dir_text = Text(f"BUY {agg['buy_count']} / SELL {agg['sell_count']}", style="yellow")

            # Average entry (weighted by lot)
            avg_entry = agg['entry_sum'] / agg['lot_sum'] if agg['lot_sum'] > 0 else 0

            # Current price
            market = market_data.get(symbol, {})
            current_price = market.get('bid', avg_entry)

            # Total PnL
            pnl = agg['total_pnl']
            pnl_style = "green" if pnl >= 0 else "red"

            # Truncate strategies list
            strategies_str = ", ".join(sorted(agg['strategies']))
            if len(strategies_str) > 30:
                strategies_str = strategies_str[:27] + "..."

            table.add_row(
                symbol,
                str(agg['count']),
                dir_text,
                strategies_str,
                f"{avg_entry:.2f}",
                f"{current_price:.2f}",
                Text(f"${pnl:.2f}", style=pnl_style),
            )

        if not sorted_symbols:
            table.add_row("—", "0", "—", "No open positions", "—", "—", "—")

        return table

    def _build_recent_trades(self):
        table = Table(title="📋 Recent Trades", box=box.ROUNDED, show_lines=False)
        table.add_column("Time", style="dim")
        table.add_column("Symbol", style="bold cyan")
        table.add_column("Dir", justify="center")
        table.add_column("PnL", justify="right")
        table.add_column("Status", style="dim")

        closed = [t for t in self.trades if t.get('status') == 'closed' and t.get('pnl') is not None]
        for t in closed[-10:][::-1]:
            pnl = t.get('pnl', 0)
            pnl_style = "green" if pnl >= 0 else "red"
            dir_style = "green" if t.get('action') == 'BUY' else "red"
            entry_time = t.get('entry_time', '')
            if entry_time:
                try:
                    entry_time = datetime.fromisoformat(entry_time).strftime("%H:%M:%S")
                except:
                    pass
            table.add_row(
                entry_time,
                t.get('symbol', ''),
                Text(t.get('action', ''), style=dir_style),
                Text(f"${pnl:.2f}", style=pnl_style),
                t.get('status', '')
            )
        return table

    def _build_parameters(self):
        """Show key engine parameters (from config if available)."""
        try:
            with open("utils/live_config_interactive.json", 'r') as f:
                config = json.load(f)
        except:
            config = {}

        table = Table(show_header=False, box=box.SIMPLE, padding=(0, 2))
        table.add_column("Parameter", style="bold cyan")
        table.add_column("Value", style="yellow")

        table.add_row("Mode", "🔴 REAL" if not config.get('demo', True) else "🟢 DEMO")
        table.add_row("Risk per trade", f"{config.get('risk', 1.0)}%")
        table.add_row("Max positions", str(config.get('max_positions', 7)))
        table.add_row("Max per strategy", str(config.get('max_per_strategy', 3)))
        table.add_row("Use optimized", "✅" if config.get('use_optimized', False) else "❌")
        table.add_row("Breakeven trigger", f"{config.get('breakeven_trigger', 0.4)*100:.0f}% of TP")
        table.add_row("Profit lock", f"{config.get('profit_lock_fraction', 0.5)*100:.0f}%")
        table.add_row("Regime detection", "✅" if config.get('use_regime_detection', True) else "❌")
        return Panel(table, title="⚙️ Engine Parameters", border_style="blue")

    # ========================================================================
    # LAYOUT
    # ========================================================================
    def build_layout(self):
        self._load_data()
        market_data = self._get_market_data()

        layout = Layout()
        layout.split(
            Layout(name="header", size=4),
            Layout(name="body"),
            Layout(name="footer", size=3),
        )
        layout["body"].split_row(
            Layout(name="left", ratio=2),
            Layout(name="right", ratio=3),
        )
        layout["left"].split(
            Layout(name="stats", size=11),
            Layout(name="params", size=12),
        )
        layout["right"].split(
            Layout(name="symbols", ratio=2),
            Layout(name="open_positions", ratio=2),
            Layout(name="recent_trades", ratio=2),
        )

        layout["header"].update(self._build_header())
        layout["left"]["stats"].update(self._build_stats())
        layout["left"]["params"].update(self._build_parameters())
        layout["right"]["symbols"].update(self._build_symbols(market_data))
        layout["right"]["open_positions"].update(self._build_open_positions(market_data))
        layout["right"]["recent_trades"].update(self._build_recent_trades())
        layout["footer"].update(
            Panel(
                Align.center(Text("Press Ctrl+C to exit", style="dim")),
                box=box.SIMPLE,
                border_style="dim"
            )
        )
        return layout

    def run(self):
        with Live(self.build_layout(), refresh_per_second=1/self.refresh_interval, screen=True) as live:
            while not self._stop:
                live.update(self.build_layout())
                time.sleep(self.refresh_interval)

    def stop(self):
        self._stop = True


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="GenX Real-Time Monitor")
    parser.add_argument("--interval", type=int, default=2, help="Refresh interval in seconds")
    args = parser.parse_args()

    monitor = Monitor(refresh_interval=args.interval)
    try:
        monitor.run()
    except KeyboardInterrupt:
        monitor.stop()
        console.print("\n[yellow]Monitor stopped.[/yellow]")
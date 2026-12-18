#!/usr/bin/env python
"""
GenX Real-Time Monitor – Enhanced Terminal Dashboard
Displays live market conditions, volatility, trend, regime, and parameter tracking.

Supports both Synthetic Indices and Forex pairs with correct decimal formatting.

Run in a separate terminal while the live engine is running:
    python monitor.py
"""

import os
import sys
import json
import time
from datetime import datetime

from rich.live import Live
from rich.table import Table
from rich.panel import Panel
from rich.layout import Layout
from rich.console import Console, Group
from rich.text import Text
from rich.align import Align
from rich import box

# Add project root
project_root = os.path.dirname(os.path.abspath(__file__))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from config import ALL_SYMBOLS
from mt5_connection import MT5Connection
from mining.regime_detector_live import LiveRegimeDetector

console = Console()

# ============================================================================
# FOREX CLASSIFICATION & PRICE FORMATTING
# ============================================================================
FOREX_SYMBOLS = {
    'EURUSD', 'GBPUSD', 'USDJPY', 'USDCHF', 'AUDUSD',
    'NZDUSD', 'USDCAD', 'EURGBP', 'EURJPY', 'GBPJPY',
    'AUDJPY', 'EURAUD', 'EURCHF', 'GBPCHF',
    'XAUUSD', 'XAGUSD',
}


def is_forex_symbol(symbol: str) -> bool:
    """Check if a symbol is a Forex pair or metal."""
    return symbol.upper() in FOREX_SYMBOLS


def format_price(symbol: str, price: float) -> str:
    """Format price with correct decimal places based on symbol type."""
    if price is None or price == 0:
        return "-"
    s = symbol.upper()
    # JPY pairs use 3 decimals
    if s.endswith('JPY'):
        return f"{price:.3f}"
    # Gold: 2 decimals
    if s == 'XAUUSD':
        return f"{price:.2f}"
    # Silver: 3 decimals
    if s == 'XAGUSD':
        return f"{price:.3f}"
    # Other Forex pairs: 5 decimals
    if is_forex_symbol(s):
        return f"{price:.5f}"
    # Synthetic indices: 2 decimals
    return f"{price:.2f}"


def format_spread(symbol: str, spread: float) -> str:
    """Format spread with correct precision."""
    if spread is None:
        return "-"
    s = symbol.upper()
    if s.endswith('JPY'):
        return f"{spread:.3f}"
    if s == 'XAUUSD':
        return f"{spread:.2f}"
    if s == 'XAGUSD':
        return f"{spread:.3f}"
    if is_forex_symbol(s):
        # Spread is usually in pipettes (5th decimal)
        return f"{spread:.5f}"
    return f"{spread:.2f}"


# ============================================================================
# MONITOR
# ============================================================================
class Monitor:
    def __init__(self, refresh_interval=2, terminal_path=None):
        self.refresh_interval = refresh_interval
        self.terminal_path = terminal_path
        self.session_id = None
        self.trades = []
        self.equity_data = []
        self._stop = False
        self.regime_detector = LiveRegimeDetector()

        # Persistent MT5 connection
        self.conn = MT5Connection(terminal_path=terminal_path)
        self.conn_ready = False

        # Market data cache
        self._market_cache = {}
        self._market_cache_time = 0

    # ========================================================================
    # MT5 CONNECTION
    # ========================================================================
    def ensure_connection(self):
        if self.conn_ready and self.conn.is_connected():
            return True
        try:
            self.conn_ready = self.conn.connect()
            return self.conn_ready
        except Exception as e:
            console.log(f"[red]MT5 connection error: {e}[/red]")
            self.conn_ready = False
            return False

    # ========================================================================
    # DATA LOADING
    # ========================================================================
    def _get_latest_session(self):
        base_dir = "live_results"
        if not os.path.exists(base_dir):
            return None
        sessions = [f for f in os.listdir(base_dir) if f.startswith("session_")]
        if not sessions:
            return None
        sessions.sort(reverse=True)
        return sessions[0]

    def _load_session_data(self):
        """Load trades and equity from the latest session."""
        self.session_id = self._get_latest_session()
        if not self.session_id:
            return
        base = os.path.join("live_results", self.session_id)

        # Load trades
        trades_file = os.path.join(base, "trades.json")
        if os.path.exists(trades_file):
            try:
                with open(trades_file, 'r') as f:
                    self.trades = json.load(f)
            except:
                pass

        # Load equity from events.jsonl
        events_file = os.path.join(base, "events.jsonl")
        if os.path.exists(events_file):
            equity = []
            with open(events_file, 'r') as f:
                for line in f:
                    try:
                        e = json.loads(line.strip())
                        if e.get('type') == 'equity':
                            data = e['data']
                            equity.append({
                                'timestamp': e['timestamp'],
                                'equity': data.get('equity', 0),
                                'balance': data.get('balance', 0),
                                'open_positions': data.get('open_positions', 0)
                            })
                    except:
                        continue
            self.equity_data = equity

    def _get_mt5_state(self):
        """Return live MT5 account state with positions."""
        if not self.ensure_connection():
            return None

        try:
            import MetaTrader5 as mt5
            account = mt5.account_info()
            if account is None:
                return None

            positions = mt5.positions_get()
            positions_list = []
            if positions is not None:
                for p in positions:
                    positions_list.append({
                        'ticket': p.ticket,
                        'symbol': self.conn.resolve_mt5_symbol(p.symbol) or p.symbol,
                        'mt5_symbol': p.symbol,
                        'type': 'BUY' if p.type == mt5.ORDER_TYPE_BUY else 'SELL',
                        'volume': p.volume,
                        'price_open': p.price_open,
                        'price_current': p.price_current,
                        'profit': p.profit,
                        'sl': p.sl,
                        'tp': p.tp,
                        'comment': p.comment,
                        'time': p.time,
                    })

            return {
                'balance': account.balance,
                'equity': account.equity,
                'margin': account.margin,
                'free_margin': account.margin_free,
                'floating_pnl': account.equity - account.balance,
                'positions': positions_list,
            }
        except Exception as e:
            console.log(f"[red]Error reading MT5: {e}[/red]")
            return None

    def _get_market_data(self):
        """Fetch current market data for all symbols from MT5."""
        if not self.ensure_connection():
            return {}

        now = time.time()
        if now - self._market_cache_time < 5 and self._market_cache:
            return self._market_cache

        market_data = {}
        try:
            for symbol in ALL_SYMBOLS:
                tick = self.conn.get_current_tick(symbol)
                if not tick:
                    continue
                mt5_sym = self.conn.resolve_genx_symbol(symbol) or symbol
                df = self.conn.get_historical_data(mt5_sym, 5, 200)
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
        except Exception as e:
            console.log(f"[red]Market data error: {e}[/red]")

        self._market_cache = market_data
        self._market_cache_time = now
        return market_data

    # ========================================================================
    # RENDERING HELPERS
    # ========================================================================
    def _equity_sparkline(self, width=40):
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
        return Text("".join(result), style="green")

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

    # ========================================================================
    # PANELS
    # ========================================================================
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

    def _build_stats(self, mt5_state):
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

        if mt5_state:
            equity = mt5_state['equity']
            balance = mt5_state['balance']
            open_pnl = mt5_state['floating_pnl']
            open_count = len(mt5_state['positions'])
        else:
            equity = self.equity_data[-1]['equity'] if self.equity_data else 0
            balance = self.equity_data[-1]['balance'] if self.equity_data else 0
            open_pnl = equity - balance
            open_count = 0

        pnl_style = "green" if total_pnl >= 0 else "red"
        open_style = "green" if open_pnl >= 0 else "red"

        table = Table(show_header=False, box=box.SIMPLE, padding=(0, 2))
        table.add_column("Metric", style="bold cyan")
        table.add_column("Value")

        table.add_row("💰 Closed PnL", Text(f"${total_pnl:,.2f}", style=pnl_style))
        table.add_row("📊 Trades", f"{total_closed} closed / {open_count} open")
        table.add_row("🎯 Win Rate", f"{win_rate:.1f}%")
        table.add_row("💵 Balance", f"${balance:,.2f}")
        table.add_row("📊 Equity", f"${equity:,.2f}")
        table.add_row("📈 Floating PnL", Text(f"${open_pnl:,.2f}", style=open_style))
        table.add_row("📉 Equity Curve", self._equity_sparkline(30))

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
            regime_text = Text(regime, style=self._regime_style(regime))
            table.add_row(
                symbol,
                format_price(symbol, data['bid']),
                format_price(symbol, data['ask']),
                format_spread(symbol, data['spread']),
                f"{data['atr']:.4f}",
                regime_text
            )
        return table

    def _build_open_positions(self, mt5_state):
        table = Table(title="🟢 Open Positions (MT5)", box=box.ROUNDED, show_lines=False)
        table.add_column("Symbol", style="bold cyan", no_wrap=True)
        table.add_column("Cnt", style="yellow", justify="center")
        table.add_column("Dir", justify="center")
        table.add_column("Vol", justify="right")
        table.add_column("Avg Entry", justify="right")
        table.add_column("Current", justify="right")
        table.add_column("PnL", justify="right")

        if not mt5_state or not mt5_state['positions']:
            table.add_row("—", "0", "—", "—", "—", "—", "—")
            return table

        aggregated = {}
        for p in mt5_state['positions']:
            symbol = p['symbol']
            if symbol not in aggregated:
                aggregated[symbol] = {
                    'count': 0,
                    'buy_count': 0,
                    'sell_count': 0,
                    'entry_sum': 0.0,
                    'vol_sum': 0.0,
                    'pnl': 0.0,
                    'current_price': p['price_current'],
                }
            agg = aggregated[symbol]
            agg['count'] += 1
            if p['type'] == 'BUY':
                agg['buy_count'] += 1
            else:
                agg['sell_count'] += 1
            agg['entry_sum'] += p['price_open'] * p['volume']
            agg['vol_sum'] += p['volume']
            agg['pnl'] += p['profit']
            agg['current_price'] = p['price_current']

        sorted_symbols = sorted(aggregated.items(), key=lambda x: x[1]['pnl'], reverse=True)

        for symbol, agg in sorted_symbols:
            if agg['buy_count'] > agg['sell_count']:
                dir_text = Text(f"BUY x{agg['buy_count']}", style="green")
            elif agg['sell_count'] > agg['buy_count']:
                dir_text = Text(f"SELL x{agg['sell_count']}", style="red")
            else:
                dir_text = Text(f"B {agg['buy_count']} / S {agg['sell_count']}", style="yellow")

            avg_entry = agg['entry_sum'] / agg['vol_sum'] if agg['vol_sum'] > 0 else 0
            pnl = agg['pnl']
            pnl_style = "green" if pnl >= 0 else "red"

            table.add_row(
                symbol,
                str(agg['count']),
                dir_text,
                f"{agg['vol_sum']:.2f}",
                format_price(symbol, avg_entry),
                format_price(symbol, agg['current_price']),
                Text(f"${pnl:+.2f}", style=pnl_style),
            )

        return table

    def _build_recent_trades(self):
        table = Table(title="📋 Recent Closed Trades", box=box.ROUNDED, show_lines=False)
        table.add_column("Time", style="dim")
        table.add_column("Symbol", style="bold cyan")
        table.add_column("Dir", justify="center")
        table.add_column("Entry", justify="right")
        table.add_column("Exit", justify="right")
        table.add_column("PnL", justify="right")
        table.add_column("Reason", style="dim")

        closed = [t for t in self.trades if t.get('status') == 'closed' and t.get('pnl') is not None]
        for t in closed[-12:][::-1]:
            pnl = t.get('pnl', 0)
            pnl_style = "green" if pnl >= 0 else "red"
            dir_style = "green" if t.get('action') == 'BUY' else "red"
            entry_time = t.get('entry_time', '')
            if entry_time:
                try:
                    entry_time = datetime.fromisoformat(entry_time).strftime("%H:%M:%S")
                except:
                    pass
            reason = t.get('close_reason', '')
            if reason:
                reason = reason[:18]
            symbol = t.get('symbol', '')
            table.add_row(
                entry_time,
                symbol,
                Text(t.get('action', ''), style=dir_style),
                format_price(symbol, t.get('entry_price', 0)),
                format_price(symbol, t.get('exit_price', 0)),
                Text(f"${pnl:+.2f}", style=pnl_style),
                reason
            )
        return table

    def _build_parameters(self):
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
        table.add_row("Breakeven", f"{config.get('breakeven_trigger', 0.4)*100:.0f}% of TP")
        table.add_row("Profit lock", f"{config.get('profit_lock_fraction', 0.5)*100:.0f}%")
        table.add_row("Regime detection", "✅" if config.get('use_regime_detection', True) else "❌")
        return Panel(table, title="⚙️ Engine Parameters", border_style="blue")

    # ========================================================================
    # LAYOUT
    # ========================================================================
    def build_layout(self):
        self._load_session_data()
        mt5_state = self._get_mt5_state()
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
            Layout(name="stats", size=14),
            Layout(name="params", size=12),
        )
        layout["right"].split(
            Layout(name="symbols", ratio=3),
            Layout(name="open_positions", ratio=2),
            Layout(name="recent_trades", ratio=2),
        )

        layout["header"].update(self._build_header())
        layout["left"]["stats"].update(self._build_stats(mt5_state))
        layout["left"]["params"].update(self._build_parameters())
        layout["right"]["symbols"].update(self._build_symbols(market_data))
        layout["right"]["open_positions"].update(self._build_open_positions(mt5_state))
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
        self.ensure_connection()
        with Live(self.build_layout(), refresh_per_second=1/self.refresh_interval, screen=True) as live:
            while not self._stop:
                live.update(self.build_layout())
                time.sleep(self.refresh_interval)

    def stop(self):
        self._stop = True
        try:
            self.conn.disconnect()
        except:
            pass


# ============================================================================
# MAIN
# ============================================================================
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="GenX Real-Time Monitor")
    parser.add_argument("--interval", type=int, default=2, help="Refresh interval in seconds")
    parser.add_argument("--terminal", type=str, default=None, help="Path to MT5 terminal executable")
    args = parser.parse_args()

    monitor = Monitor(refresh_interval=args.interval, terminal_path=args.terminal)
    try:
        monitor.run()
    except KeyboardInterrupt:
        monitor.stop()
        console.print("\n[yellow]Monitor stopped.[/yellow]")
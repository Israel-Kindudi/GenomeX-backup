"""
Feature Engineering for Trade Data – Vectorized & Fast.
Computes indicators once per symbol, then joins to trades.
Includes live Rich terminal dashboard during processing.
"""

import os
import sys

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pandas as pd
import numpy as np
import time
from collections import Counter
from functools import lru_cache

from rich.console import Console, Group
from rich.table import Table
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.live import Live
from rich.layout import Layout
from rich.text import Text
from rich.align import Align
from rich import box

console = Console()


# ===========================================================================
# SYMBOL CLASSIFICATION
# ===========================================================================
FOREX_SYMBOLS = {
    'EURUSD', 'GBPUSD', 'USDJPY', 'USDCHF', 'AUDUSD',
    'NZDUSD', 'USDCAD', 'EURGBP', 'EURJPY', 'GBPJPY',
    'AUDJPY', 'EURAUD', 'EURCHF', 'GBPCHF',
}
METAL_SYMBOLS = {'XAUUSD', 'XAGUSD'}


def classify_symbol(symbol: str) -> str:
    s = str(symbol).upper()
    if s in METAL_SYMBOLS:
        return 'metal'
    if s in FOREX_SYMBOLS:
        return 'jpy' if s.endswith('JPY') else 'forex'
    return 'synthetic'


# ===========================================================================
# VECTORIZED INDICATORS
# ===========================================================================
def compute_atr_series(high, low, close, period=14):
    tr = np.maximum(
        high - low,
        np.maximum(abs(high - np.roll(close, 1)), abs(low - np.roll(close, 1)))
    )
    tr[0] = high[0] - low[0]
    return pd.Series(tr).rolling(period).mean()


def compute_rsi_series(close, period=14):
    delta = pd.Series(close).diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = -delta.clip(upper=0).rolling(period).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - 100 / (1 + rs)


def compute_ema_series(close, period):
    return pd.Series(close).ewm(span=period, adjust=False).mean()


def compute_adx_proxy_series(close, period=14):
    ema_fast = compute_ema_series(close, 10)
    ema_slow = compute_ema_series(close, 30)
    slope = (ema_fast - ema_slow) / ema_slow.replace(0, np.nan)
    return slope.abs() * 1000


def compute_bb_width_series(close, period=20, std_mult=2.0):
    ma = pd.Series(close).rolling(period).mean()
    sd = pd.Series(close).rolling(period).std()
    upper = ma + std_mult * sd
    lower = ma - std_mult * sd
    return (upper - lower) / ma.replace(0, np.nan)


def compute_realized_vol_series(close, period=20):
    returns = pd.Series(close).pct_change()
    return returns.rolling(period).std() * 100


# ===========================================================================
# PRE-COMPUTE PER SYMBOL (cached)
# ===========================================================================
@lru_cache(maxsize=64)
def _precompute_symbol_indicators(symbol: str, price_data_path: str):
    try:
        pdf = pd.read_csv(price_data_path)
    except Exception:
        return None

    pdf.columns = [c.capitalize() for c in pdf.columns]
    if 'Date' not in pdf.columns:
        for col in pdf.columns:
            if col.lower() in ['time', 'datetime']:
                pdf = pdf.rename(columns={col: 'Date'})
                break
    if 'Date' not in pdf.columns:
        return None

    pdf['Date'] = pd.to_datetime(pdf['Date'], errors='coerce')
    pdf = pdf.dropna(subset=['Date', 'Open', 'High', 'Low', 'Close'])
    pdf = pdf.sort_values('Date').reset_index(drop=True)

    high = pdf['High'].values
    low = pdf['Low'].values
    close = pdf['Close'].values

    pdf['vol_atr'] = compute_atr_series(high, low, close, 14)
    pdf['vol_atr_pct'] = pdf['vol_atr'] / pdf['Close'] * 100
    pdf['vol_bb_width'] = compute_bb_width_series(close, 20)
    pdf['vol_realized'] = compute_realized_vol_series(close, 20)

    pdf['trend_rsi'] = compute_rsi_series(close, 14)
    pdf['trend_adx'] = compute_adx_proxy_series(close, 14)
    ema_fast = compute_ema_series(close, 10)
    ema_slow = compute_ema_series(close, 30)
    pdf['trend_ema_slope'] = (ema_fast - ema_slow) / ema_slow.replace(0, np.nan)

    cond_up = (pdf['Close'] > ema_fast) & (ema_fast > ema_slow)
    cond_dn = (pdf['Close'] < ema_fast) & (ema_fast < ema_slow)
    pdf['trend_ma_align'] = np.where(cond_up, 1, np.where(cond_dn, -1, 0))

    return pdf[['Date', 'vol_atr', 'vol_atr_pct', 'vol_bb_width', 'vol_realized',
                'trend_rsi', 'trend_adx', 'trend_ema_slope', 'trend_ma_align']]


# ===========================================================================
# LIVE DASHBOARD
# ===========================================================================
class FeatureDashboard:
    """Live dashboard for feature engineering."""

    STEPS = [
        "⏰ Time features",
        "🌍 Symbol classification",
        "📐 Trade metrics",
        "📊 Volatility",
        "📈 Trend",
        "🌊 Regime",
        "🧬 DNA",
        "🎛️ Strategy params",
        "🎯 Direction & Outcome",
        "🚪 Exit reasons",
        "🔢 Encodings",
    ]

    def __init__(self, total_rows):
        self.total_rows = total_rows
        self.current_step = 0
        self.step_features = {}  # {step: [feature names]}
        self.step_times = {}     # {step: seconds}
        self.started_at = time.time()
        self.symbols_processed = 0
        self.total_symbols = 0
        self.messages = []       # recent log messages

    def set_total_symbols(self, n):
        self.total_symbols = n

    def mark_step(self, step_index, features, elapsed):
        self.current_step = step_index + 1
        self.step_features[self.STEPS[step_index]] = features
        self.step_times[self.STEPS[step_index]] = elapsed

    def log(self, msg):
        self.messages.append((time.time(), msg))
        self.messages = self.messages[-8:]

    def _elapsed(self):
        s = int(time.time() - self.started_at)
        m, s = divmod(s, 60)
        return f"{m}m {s}s" if m else f"{s}s"

    def _header(self):
        return Panel(
            Align.center(Text("🔧 BUILDING FEATURES…", style="bold cyan")),
            box=box.DOUBLE, border_style="cyan", height=3,
        )

    def _progress(self):
        pct = self.current_step / len(self.STEPS)
        width = 50
        filled = int(width * pct)
        bar = "█" * filled + "░" * (width - filled)
        text = Text()
        text.append(f"[{bar}] ", style="green")
        text.append(f"{self.current_step}/{len(self.STEPS)} ", style="bold white")
        text.append(f"({pct * 100:.0f}%)", style="dim")
        return Panel(Align.center(text), box=box.SIMPLE, border_style="green", height=3)

    def _steps_panel(self):
        table = Table(box=box.SIMPLE, show_header=False, padding=(0, 2))
        table.add_column("Step")

        for i, step in enumerate(self.STEPS):
            n_feats = len(self.step_features.get(step, []))
            t = self.step_times.get(step, 0)
            if i < self.current_step:
                if n_feats > 0:
                    table.add_row(f"[green]✓[/green] {step} [dim]({n_feats} feats, {t:.2f}s)[/dim]")
                else:
                    table.add_row(f"[dim]✓ {step} (no new feats)[/dim]")
            elif i == self.current_step:
                table.add_row(f"[yellow]⠋[/yellow] {step} [dim](running…)[/dim]")
            else:
                table.add_row(f"[dim]○ {step}[/dim]")
        return Panel(table, title="📋 Steps", border_style="blue")

    def _stats_panel(self):
        table = Table(box=box.SIMPLE, show_header=False, padding=(0, 2))
        table.add_column("Metric", style="bold cyan")
        table.add_column("Value", justify="right")
        table.add_row("Rows", f"{self.total_rows:,}")
        table.add_row("Symbols", f"{self.symbols_processed}/{self.total_symbols}" if self.total_symbols else "-")
        table.add_row("Elapsed", self._elapsed())
        return Panel(table, title="📊 Stats", border_style="green")

    def _log_panel(self):
        table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
        table.add_column("Message", style="dim")
        if not self.messages:
            table.add_row("Waiting…")
        else:
            for ts, msg in self.messages:
                table.add_row(msg)
        return Panel(table, title="📣 Log", border_style="magenta")

    def render(self):
        layout = Layout()
        layout.split(
            Layout(name="header", size=3),
            Layout(name="progress", size=3),
            Layout(name="body"),
        )
        layout["body"].split_row(
            Layout(name="left", ratio=2),
            Layout(name="right", ratio=1),
        )
        layout["left"].update(self._steps_panel())
        layout["right"].split(
            Layout(name="stats", size=8),
            Layout(name="log", ratio=1),
        )
        layout["right"]["stats"].update(self._stats_panel())
        layout["right"]["log"].update(self._log_panel())
        layout["header"].update(self._header())
        layout["progress"].update(self._progress())
        return layout


# ===========================================================================
# FEATURE ENGINEER (FAST + LIVE DASHBOARD)
# ===========================================================================
class TradeFeatureEngineer:
    def __init__(self, trades_df, price_data=None, dna_data=None,
                 regime_data=None, verbose=True, live_dashboard=True):
        self.df = trades_df.copy()
        self.price_data = price_data or {}
        self.dna_data = dna_data or {}
        self.regime_data = regime_data or {}
        self.verbose = verbose
        self.live_dashboard = live_dashboard
        self.timings = {}

    def add_features(self):
        df = self.df.copy()
        initial_cols = set(df.columns)
        reports = []

        dashboard = FeatureDashboard(total_rows=len(df))
        dashboard.set_total_symbols(len(self.price_data))

        # Context manager: use Live only if enabled
        live = Live(dashboard.render(), refresh_per_second=8,
                    screen=False, transient=False) if self.live_dashboard else None

        if live:
            live.start()

        def _step(idx, step_name, fn):
            """Run a feature step with live dashboard update."""
            t0 = time.time()
            before = set(df.columns)
            if live:
                dashboard.current_step = idx
                dashboard.log(f"[cyan]→ {step_name}[/cyan]")
                live.update(dashboard.render())

            # Run the step
            fn()

            added = list(set(df.columns) - before)
            elapsed = time.time() - t0
            dashboard.mark_step(idx, added, elapsed)
            if added:
                reports.append((step_name, added))
            self.timings[step_name] = elapsed

            if live:
                dashboard.log(f"[green]✓ {step_name}[/green] ({len(added)} feats, {elapsed:.2f}s)")
                live.update(dashboard.render())

        try:
            # ================================================================
            # 1. TIME FEATURES
            # ================================================================
            def _time_features():
                if 'entry_time' in df.columns:
                    df['entry_time'] = pd.to_datetime(df['entry_time'], errors='coerce')
                    df['entry_hour'] = df['entry_time'].dt.hour
                    df['entry_day'] = df['entry_time'].dt.dayofweek
                    df['entry_month'] = df['entry_time'].dt.month
                    df['entry_is_weekend'] = df['entry_day'].isin([5, 6]).astype(int)
                if 'exit_time' in df.columns:
                    df['exit_time'] = pd.to_datetime(df['exit_time'], errors='coerce')
                    df['holding_minutes'] = (df['exit_time'] - df['entry_time']).dt.total_seconds() / 60
                    df['holding_minutes'] = df['holding_minutes'].fillna(0).clip(lower=0)
            _step(0, "⏰ Time features", _time_features)

            # ================================================================
            # 2. SYMBOL CLASSIFICATION
            # ================================================================
            def _symbol_class():
                if 'symbol' in df.columns:
                    df['symbol_type'] = df['symbol'].apply(classify_symbol)
                    df['is_forex'] = (df['symbol_type'].isin(['forex', 'jpy'])).astype(int)
                    df['is_metal'] = (df['symbol_type'] == 'metal').astype(int)
                    df['is_synthetic'] = (df['symbol_type'] == 'synthetic').astype(int)
                    df['is_jpy'] = (df['symbol_type'] == 'jpy').astype(int)
            _step(1, "🌍 Symbol classification", _symbol_class)

            # ================================================================
            # 3. TRADE METRICS
            # ================================================================
            def _trade_metrics():
                if 'pnl' in df.columns and 'lot' in df.columns:
                    df['pnl_per_lot'] = df['pnl'] / df['lot'].replace(0, np.nan)
                if 'entry_price' in df.columns and 'sl' in df.columns:
                    df['sl_distance_abs'] = (df['entry_price'] - df['sl']).abs()
                    df['sl_distance_pct'] = df['sl_distance_abs'] / df['entry_price'] * 100
                if 'entry_price' in df.columns and 'tp' in df.columns:
                    df['tp_distance_abs'] = (df['tp'] - df['entry_price']).abs()
                    df['tp_distance_pct'] = df['tp_distance_abs'] / df['entry_price'] * 100
                if 'sl_distance_pct' in df.columns and 'tp_distance_pct' in df.columns:
                    df['rr_ratio'] = df['tp_distance_pct'] / df['sl_distance_pct'].replace(0, np.nan)
                if 'entry_price' in df.columns:
                    df['log_entry_price'] = np.log1p(df['entry_price'])
            _step(2, "📐 Trade metrics", _trade_metrics)

            # ================================================================
            # 4. VOLATILITY + 5. TREND (vectorized, combined)
            # ================================================================
            def _volatility_and_trend():
                if not (self.price_data and 'symbol' in df.columns and 'entry_time' in df.columns):
                    return
                context_frames = []
                processed = 0
                for symbol, pdf in self.price_data.items():
                    if isinstance(pdf, str):
                        indicators = _precompute_symbol_indicators(symbol, pdf)
                    else:
                        tmp_path = f"/tmp/_fe_{symbol}.csv"
                        pdf.to_csv(tmp_path, index=False)
                        indicators = _precompute_symbol_indicators(symbol, tmp_path)

                    if indicators is None or indicators.empty:
                        continue

                    sym_trades = df[df['symbol'] == symbol].copy()
                    if sym_trades.empty:
                        continue

                    sym_trades = sym_trades.sort_values('entry_time')
                    indicators = indicators.sort_values('Date')

                    merged = pd.merge_asof(
                        sym_trades[['entry_time']].reset_index(),
                        indicators,
                        left_on='entry_time',
                        right_on='Date',
                        direction='backward',
                    )
                    context_frames.append(merged.set_index('index'))
                    processed += 1
                    dashboard.symbols_processed = processed

                if context_frames:
                    context = pd.concat(context_frames)
                    for col in ['vol_atr', 'vol_atr_pct', 'vol_bb_width', 'vol_realized',
                                'trend_rsi', 'trend_adx', 'trend_ema_slope', 'trend_ma_align']:
                        if col in context.columns:
                            df.loc[context.index, col] = context[col]
            _step(3, "📊 Volatility", _volatility_and_trend)
            # Mark trend step as done too
            dashboard.mark_step(4, [], self.timings.get("📊 Volatility", 0))

            # ================================================================
            # 6. REGIME
            # ================================================================
            def _regime():
                REGIME_CODES = {
                    'STRONG_TREND_UP': 1, 'STRONG_TREND_DOWN': 2, 'WEAK_TREND': 3,
                    'RANGING': 4, 'HIGH_VOLATILITY': 5, 'UNKNOWN': 0,
                }
                if 'regime' in df.columns:
                    df['regime_code'] = df['regime'].map(REGIME_CODES).fillna(0).astype(int)
                    df['is_uptrend'] = (df['regime'] == 'STRONG_TREND_UP').astype(int)
                    df['is_downtrend'] = (df['regime'] == 'STRONG_TREND_DOWN').astype(int)
                    df['is_ranging'] = (df['regime'] == 'RANGING').astype(int)
                    df['is_volatile'] = (df['regime'] == 'HIGH_VOLATILITY').astype(int)
                elif self.regime_data and 'symbol' in df.columns:
                    df['regime'] = df['symbol'].map(self.regime_data)
                    df['regime_code'] = df['regime'].map(REGIME_CODES).fillna(0).astype(int)
            _step(5, "🌊 Regime", _regime)

            # ================================================================
            # 7. DNA
            # ================================================================
            def _dna():
                if not (self.dna_data and 'symbol' in df.columns):
                    return
                def _get(sym, chrom, metric):
                    d = self.dna_data.get(sym, {})
                    return d.get('dna', {}).get(chrom, {}).get(metric, np.nan)
                df['dna_volatility'] = df['symbol'].apply(lambda s: _get(s, 'chromosome_i', 'std_return'))
                df['dna_kurtosis'] = df['symbol'].apply(lambda s: _get(s, 'chromosome_i', 'excess_kurtosis'))
                df['dna_hurst'] = df['symbol'].apply(lambda s: _get(s, 'chromosome_ii', 'hurst_exponent'))
            _step(6, "🧬 DNA", _dna)

            # ================================================================
            # 8. STRATEGY PARAMS
            # ================================================================
            def _strategy_params():
                if 'confidence' in df.columns:
                    df['signal_confidence'] = pd.to_numeric(df['confidence'], errors='coerce')
                if 'signal_reason' in df.columns:
                    df['has_buy_signal'] = df['signal_reason'].fillna('').str.contains('Buy', case=False).astype(int)
                    df['has_sell_signal'] = df['signal_reason'].fillna('').str.contains('Sell', case=False).astype(int)
                    import re as _re
                    def _extract_rsi(s):
                        m = _re.search(r'RSI:\s*([\d.]+)', str(s))
                        return float(m.group(1)) if m else np.nan
                    df['signal_rsi'] = df['signal_reason'].apply(_extract_rsi)
                for col in df.columns:
                    if col.startswith('param_'):
                        df[col] = pd.to_numeric(df[col], errors='coerce')
            _step(7, "🎛️ Strategy params", _strategy_params)

            # ================================================================
            # 9. DIRECTION & OUTCOME
            # ================================================================
            def _direction_outcome():
                if 'action' in df.columns:
                    df['is_buy'] = (df['action'] == 'BUY').astype(int)
                    df['is_sell'] = (df['action'] == 'SELL').astype(int)
                if 'pnl' in df.columns:
                    df['is_win'] = (df['pnl'] > 0).astype(int)
                    df['is_loss'] = (df['pnl'] < 0).astype(int)
                    if 'entry_price' in df.columns and 'lot' in df.columns:
                        notional = df['entry_price'] * df['lot']
                        df['pnl_pct'] = (df['pnl'] / notional.replace(0, np.nan)) * 100
            _step(8, "🎯 Direction & Outcome", _direction_outcome)

            # ================================================================
            # 10. EXIT REASONS
            # ================================================================
            def _exit_reasons():
                if 'close_reason' in df.columns:
                    df['is_tp'] = df['close_reason'].fillna('').str.contains('TP', case=False).astype(int)
                    df['is_sl'] = df['close_reason'].fillna('').str.contains('SL', case=False).astype(int)
                    df['is_stale'] = df['close_reason'].fillna('').str.lower().str.contains('stale').astype(int)
            _step(9, "🚪 Exit reasons", _exit_reasons)

            # ================================================================
            # 11. ENCODINGS
            # ================================================================
            def _encodings():
                for col in ['strategy', 'symbol', 'timeframe', 'regime']:
                    if col in df.columns and f'{col}_code' not in df.columns:
                        df[f'{col}_code'] = df[col].astype('category').cat.codes
            _step(10, "🔢 Encodings", _encodings)

        finally:
            if live:
                dashboard.current_step = len(dashboard.STEPS)
                dashboard.log("[bold green]✅ Feature engineering complete![/bold green]")
                live.update(dashboard.render())
                time.sleep(0.8)
                live.stop()

        self.df = df

        if self.verbose:
            self._print_report(df, initial_cols, reports)

        return df

    # ------------------------------------------------------------------------
    # FINAL RICH REPORT
    # ------------------------------------------------------------------------
    def _print_report(self, df, initial_cols, reports):
        total_new = len(set(df.columns) - initial_cols)

        console.print()
        console.rule("[bold cyan]🔧 FEATURE ENGINEERING — COMPLETE[/bold cyan]", style="cyan")

        # Summary
        summary = Table(show_header=False, box=box.ROUNDED, padding=(0, 2))
        summary.add_column("Metric", style="bold cyan")
        summary.add_column("Value", justify="right", style="green")
        summary.add_row("Rows processed", f"{len(df):,}")
        summary.add_row("Columns before", str(len(initial_cols)))
        summary.add_row("New features added", f"[bold green]{total_new}[/bold green]")
        summary.add_row("Columns after", str(len(df.columns)))
        summary.add_row("Total time", f"{sum(self.timings.values()):.2f}s")
        console.print(summary)

        # Timings
        timings_table = Table(title="⏱️ Timings", box=box.ROUNDED)
        timings_table.add_column("Step", style="cyan")
        timings_table.add_column("Time (s)", justify="right", style="yellow")
        for step, t in sorted(self.timings.items(), key=lambda x: -x[1]):
            timings_table.add_row(step, f"{t:.3f}")
        console.print(timings_table)

        # Symbol type breakdown
        if 'symbol_type' in df.columns:
            types_table = Table(title="🌍 Symbol Types", box=box.ROUNDED)
            types_table.add_column("Type", style="cyan")
            types_table.add_column("Count", justify="right", style="yellow")
            types_table.add_column("Pct", justify="right", style="dim")
            total = len(df)
            for t, c in Counter(df['symbol_type']).most_common():
                types_table.add_row(t, f"{c:,}", f"{c / total * 100:.1f}%")
            console.print(types_table)

        # Quick stats
        stats_table = Table(title="📊 Quick Stats", box=box.ROUNDED)
        stats_table.add_column("Feature", style="cyan")
        stats_table.add_column("Mean", justify="right", style="green")
        stats_table.add_column("Std", justify="right", style="yellow")
        stats_table.add_column("Min", justify="right", style="dim")
        stats_table.add_column("Max", justify="right", style="dim")
        for col in ['vol_atr_pct', 'vol_bb_width', 'vol_realized',
                    'trend_ema_slope', 'trend_adx', 'trend_rsi',
                    'holding_minutes', 'sl_distance_pct', 'rr_ratio']:
            if col in df.columns:
                s = pd.to_numeric(df[col], errors='coerce').dropna()
                if len(s) > 0:
                    stats_table.add_row(
                        col, f"{s.mean():.4f}", f"{s.std():.4f}",
                        f"{s.min():.4f}", f"{s.max():.4f}",
                    )
        console.print(stats_table)

        # Win rate by regime
        if 'is_win' in df.columns and 'regime' in df.columns:
            wr_table = Table(title="🌊 Win Rate by Regime", box=box.ROUNDED)
            wr_table.add_column("Regime", style="cyan")
            wr_table.add_column("Trades", justify="right")
            wr_table.add_column("Win %", justify="right", style="green")
            wr_table.add_column("Avg PnL", justify="right", style="yellow")
            for r in df['regime'].dropna().unique():
                sub = df[df['regime'] == r]
                if len(sub) == 0:
                    continue
                wr = sub['is_win'].mean() * 100
                ap = pd.to_numeric(sub.get('pnl', []), errors='coerce').mean()
                wr_table.add_row(r, f"{len(sub):,}", f"{wr:.1f}%", f"${ap:.2f}")
            console.print(wr_table)

        console.rule(style="dim")
        console.print()


# ===========================================================================
# TEST
# ===========================================================================
if __name__ == "__main__":
    from research.database import ResearchDatabase
    import glob as _glob
    import json as _json

    db = ResearchDatabase()
    trades = db.read_all_trades()
    if trades.empty:
        console.print("[red]No trades in DB.[/red]")
        raise SystemExit

    price_data = {}
    for f in _glob.glob("data/*.csv")[:30]:
        symbol = os.path.basename(f).split('_')[0]
        price_data[symbol] = f  # pass path, not DataFrame, so it gets cached

    dna_data = {}
    for f in _glob.glob("dna_results/*_DNA.json"):
        try:
            with open(f) as fh:
                d = _json.load(fh)
                dna_data[d.get('symbol', '')] = d
        except:
            pass

    eng = TradeFeatureEngineer(
        trades,
        price_data=price_data,
        dna_data=dna_data,
        verbose=True,
        live_dashboard=True,
    )
    out = eng.add_features()
    console.print(f"[green]✅ Final shape: {out.shape}[/green]")
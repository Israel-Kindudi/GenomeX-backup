"""
run_concurrent_backtest.py — Concurrent multi-market backtest engine.

Runs backtests across FOREX, CRYPTO, SYNTHETICS, METALS, INDICES simultaneously
using per-market thread pools. Handles all discovered strategies from the
registry, uses real MT5 CSV data, and produces DEPLOY/WATCH/KILL/SKIP verdicts
based on out-of-sample performance with a 70/30 walk-forward split.

Features:
  - Auto-discovers and classifies symbols into markets
  - Per-market worker pools (isolated execution)
  - Thread-safe progress tracking with locks
  - Live dashboard: per-market progress, verdicts, current jobs
  - Real MT5 CSV loading with spread-aware cost model
  - 70/30 train/OOS split — the real edge test
  - Buy-and-hold baseline comparison
  - Signal pre-check to skip dead strategies early
  - Graceful skip on missing data, exceptions, 0-trade backtests
  - Full JSON export of all results

Usage:
    python run_concurrent_backtest.py
    python run_concurrent_backtest.py --markets synthetic,crypto
    python run_concurrent_backtest.py --strategy donchian_breakout
    python run_concurrent_backtest.py --symbol XAUUSD_i
    python run_concurrent_backtest.py --workers-per-market 6
    python run_concurrent_backtest.py --limit 20
"""
import argparse
import json
import threading
import time
import traceback
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

try:
    from rich.console import Console
    from rich.layout import Layout
    from rich.live import Live
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
    from rich.align import Align
    from rich import box
    HAS_RICH = True
except ImportError:
    HAS_RICH = False

console = Console() if HAS_RICH else None


# =============================================================================
# CONFIG
# =============================================================================

DATA_DIRS = [
    r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\data\forex_data",
    r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\data\clean",
]

DEFAULT_TIMEFRAME = 'M5'
TRAIN_PCT = 0.70
MIN_TRADES = 10

DEPLOY_MIN_SHARPE_OOS = 0.5
DEPLOY_MIN_RETURN_OOS = 0.0
KILL_MAX_SHARPE_OOS = -0.3

DEFAULT_WORKERS = {
    'forex': 2,
    'crypto': 2,
    'synthetic': 3,
    'metal': 2,
    'index': 2,
    'stock': 2,
    'other': 1,
}


# =============================================================================
# MARKET CLASSIFICATION
# =============================================================================

FOREX_PAIRS = {'USD', 'EUR', 'GBP', 'JPY', 'AUD', 'NZD', 'CAD', 'CHF',
               'TRY', 'MXN', 'THB', 'SEK', 'NOK', 'SGD', 'HKD', 'ZAR'}
CRYPTO_PATTERNS = ['BTC', 'ETH', 'BCH', 'LTC', 'DASH', 'XRP', 'SOL',
                    'ADA', 'DOT', 'DOGE', 'USDT', 'USDC', 'BNB']
METAL_PATTERNS = ['XAU', 'XAG', 'XPD', 'XPT', 'GOLD', 'SILVER']
INDEX_PATTERNS = ['NDX', 'SPX', 'US30', 'GER', 'UK100', 'JPX', 'STX',
                   'DAX', 'CAC', 'FTSE', 'NKY', 'HSI']
STOCK_PATTERNS = ['Apple', 'Alphabet', 'Amazon', 'Microsoft', 'Tesla',
                   'NVIDIA', 'Facebook', 'Netflix', 'Intel', 'IBM', 'Oracle',
                   'Disney', 'Coca-Cola', 'McDonalds', 'Starbucks', 'Pepsi',
                   'PayPal', 'Mastercard', 'Goldmans', 'JPMorgan',
                   'Citigroup', 'BankAmerica', 'Qualcomm', 'TSMC', 'EA',
                   'eBay', 'Alibaba', 'Meta', 'Visa', 'Boeing']
SYNTHETIC_PATTERNS = ['BreakX', 'FiboX', 'FlipX', 'GainX', 'PainX',
                       'PlusX', 'SwitchX', 'TrendX',
                       'FX Vol', 'SFX Vol', 'Vol ']


def classify_market(symbol: str) -> str:
    sym = symbol.strip()
    for pat in SYNTHETIC_PATTERNS:
        if pat.lower() in sym.lower():
            return 'synthetic'
    for pat in METAL_PATTERNS:
        if pat in sym.upper():
            return 'metal'
    for pat in CRYPTO_PATTERNS:
        if pat in sym.upper():
            return 'crypto'
    for pat in INDEX_PATTERNS:
        if pat in sym.upper():
            return 'index'
    if sym in STOCK_PATTERNS:
        return 'stock'
    clean = sym.replace('_i', '').replace('_', '')
    if len(clean) == 6:
        base, quote = clean[:3], clean[3:]
        if base in FOREX_PAIRS and quote in FOREX_PAIRS:
            return 'forex'
    return 'other'


# =============================================================================
# DATA STRUCTURES
# =============================================================================

class Verdict(Enum):
    DEPLOY = "DEPLOY"
    WATCH = "WATCH"
    KILL = "KILL"
    SKIP = "SKIP"


@dataclass
class SymbolInfo:
    symbol: str
    path: Path
    market: str
    timeframe: str
    size_mb: float


@dataclass
class BacktestResult:
    strategy: str
    symbol: str
    market: str
    timeframe: str
    status: str = "pending"
    skip_reason: str = ""
    error: str = ""
    n_bars: int = 0
    n_signals: int = 0
    train_trades: int = 0
    train_return_pct: float = 0.0
    train_sharpe: float = 0.0
    oos_trades: int = 0
    oos_return_pct: float = 0.0
    oos_sharpe: float = 0.0
    oos_max_dd_pct: float = 0.0
    oos_win_rate_pct: float = 0.0
    bh_return_pct: float = 0.0
    verdict: Verdict = Verdict.SKIP
    verdict_reason: str = ""
    elapsed_s: float = 0.0


# =============================================================================
# THREAD-SAFE PROGRESS TRACKER
# =============================================================================

class ProgressTracker:
    def __init__(self, total_jobs: int):
        self._lock = threading.Lock()
        self.total_jobs = total_jobs
        self.completed = 0
        self.start_time = time.time()
        self.results: List[BacktestResult] = []
        self.market_completed: Dict[str, int] = defaultdict(int)
        self.market_total: Dict[str, int] = defaultdict(int)
        self.current_jobs: Dict[str, Tuple[str, str]] = {}
        self.current_start: Dict[str, float] = {}
        self.error_count = 0
        self.skip_count = 0
        self.kill_count = 0
        self.watch_count = 0
        self.deploy_count = 0

    def register_market(self, market: str, count: int):
        with self._lock:
            self.market_total[market] = count

    def set_current(self, market: str, strategy: str, symbol: str):
        with self._lock:
            self.current_jobs[market] = (strategy, symbol)
            self.current_start[market] = time.time()

    def complete(self, result: BacktestResult):
        with self._lock:
            self.results.append(result)
            self.completed += 1
            self.market_completed[result.market] += 1
            if result.status == 'error':
                self.error_count += 1
            if result.verdict == Verdict.DEPLOY:
                self.deploy_count += 1
            elif result.verdict == Verdict.WATCH:
                self.watch_count += 1
            elif result.verdict == Verdict.KILL:
                self.kill_count += 1
            elif result.verdict == Verdict.SKIP:
                self.skip_count += 1
            self.current_jobs.pop(result.market, None)
            self.current_start.pop(result.market, None)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                'total': self.total_jobs,
                'completed': self.completed,
                'elapsed': time.time() - self.start_time,
                'market_completed': dict(self.market_completed),
                'market_total': dict(self.market_total),
                'current_jobs': dict(self.current_jobs),
                'current_start': dict(self.current_start),
                'deploy': self.deploy_count,
                'watch': self.watch_count,
                'kill': self.kill_count,
                'skip': self.skip_count,
                'errors': self.error_count,
            }


# =============================================================================
# DISCOVERY
# =============================================================================

def discover_symbols(symbol_filter: Optional[List[str]] = None,
                      timeframe: str = 'M5') -> List[SymbolInfo]:
    result = []
    seen = set()
    for data_dir in DATA_DIRS:
        root = Path(data_dir)
        if not root.exists():
            continue
        for csv in sorted(root.rglob(f"OHLC_*_{timeframe}.csv")):
            stem = csv.stem
            if stem.startswith('OHLC_'):
                stem = stem[5:]
            for tf in ['M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1']:
                stem = stem.replace(f"_{tf}", "")
            symbol = stem.strip()
            if symbol in seen:
                continue
            seen.add(symbol)
            if symbol_filter and symbol not in symbol_filter:
                continue
            market = classify_market(symbol)
            size_mb = csv.stat().st_size / (1024 * 1024)
            result.append(SymbolInfo(
                symbol=symbol, path=csv, market=market,
                timeframe=timeframe, size_mb=size_mb,
            ))
    return result


# =============================================================================
# BACKTEST PRIMITIVES
# =============================================================================

def load_csv(path: Path) -> Optional[pd.DataFrame]:
    try:
        from quant_bt.data.mt5_loader import MT5CSVLoader, LoadConfig
        return MT5CSVLoader(LoadConfig()).load(path)
    except Exception:
        return None


def split_train_oos(df: pd.DataFrame, train_pct: float = TRAIN_PCT):
    split_idx = int(len(df) * train_pct)
    return df.iloc[:split_idx].copy(), df.iloc[split_idx:].copy()


def buy_and_hold_return(df: pd.DataFrame) -> float:
    if len(df) < 2:
        return 0.0
    return (df['close'].iloc[-1] / df['close'].iloc[0] - 1) * 100


def generate_signals_count(df: pd.DataFrame, strategy_name: str) -> int:
    try:
        from quant_strategies.strategies import get_strategy
        from quant_strategies.core.base import StrategyConfig
        cfg = StrategyConfig(name=strategy_name)
        strat = get_strategy(strategy_name, cfg)
        sig = strat.generate_signals(df.copy())
        if sig is None or 'signal' not in sig.columns:
            return -1
        return int(sig['signal'].isin([1, -1]).sum())
    except Exception:
        return -1


def run_backtest(df: pd.DataFrame, strategy_name: str,
                 initial_capital: float = 10000.0) -> dict:
    from quant_bt.engine.event_driven import EventDrivenBacktester
    from quant_bt.portfolio.manager import PortfolioConfig
    from quant_bt.execution.costs import MT5SpreadCostModel, FixedCostModel
    from quant_bt.execution.simulator import ExecutionConfig
    from quant_bt.adapters.rule_strategy import RuleStrategyAdapter

    adapter = RuleStrategyAdapter(
        strategy_name=strategy_name,
        stop_loss_pct=1.0, take_profit_pct=2.0,
    )
    cost_model = (MT5SpreadCostModel()
                  if 'spread' in df.columns or 'spread_price' in df.columns
                  else FixedCostModel(commission_bps=5.0, slippage_bps=2.0))

    bt = EventDrivenBacktester(
        portfolio_config=PortfolioConfig(
            initial_capital=initial_capital,
            max_open_positions=1,
            risk_per_trade_pct=1.0,
            max_position_pct=1.0,
        ),
        cost_model=cost_model,
        execution_config=ExecutionConfig(),
    )
    result = bt.run(df, adapter, symbol=df.attrs.get('symbol', 'TEST'))
    return {
        'n_trades': len(result.trades),
        'return_pct': result.metrics.get('total_return_pct', 0.0),
        'sharpe': result.metrics.get('sharpe', 0.0),
        'max_dd_pct': result.metrics.get('max_drawdown_pct', 0.0),
        'win_rate_pct': result.metrics.get('win_rate_pct', 0.0),
    }


def compute_verdict(result: BacktestResult) -> Tuple[Verdict, str]:
    if result.status == 'skip':
        return Verdict.SKIP, result.skip_reason
    if result.status == 'error':
        return Verdict.SKIP, f"error: {result.error}"
    if result.oos_trades < MIN_TRADES:
        return Verdict.SKIP, f"only {result.oos_trades} OOS trades (< {MIN_TRADES})"
    if result.oos_sharpe < KILL_MAX_SHARPE_OOS:
        return Verdict.KILL, f"OOS Sharpe {result.oos_sharpe:.2f} < {KILL_MAX_SHARPE_OOS}"
    if result.oos_return_pct < 0:
        return Verdict.KILL, f"OOS return {result.oos_return_pct:+.2f}% < 0"
    if (result.oos_sharpe >= DEPLOY_MIN_SHARPE_OOS and
        result.oos_return_pct > DEPLOY_MIN_RETURN_OOS):
        if result.oos_return_pct > result.bh_return_pct:
            return Verdict.DEPLOY, (
                f"Sharpe {result.oos_sharpe:.2f}, "
                f"ret {result.oos_return_pct:+.2f}% (beats B&H "
                f"{result.bh_return_pct:+.2f}%)"
            )
        return Verdict.WATCH, (
            f"Positive but trails B&H "
            f"({result.oos_return_pct:+.2f}% < {result.bh_return_pct:+.2f}%)"
        )
    return Verdict.WATCH, (
        f"Sharpe {result.oos_sharpe:.2f} < {DEPLOY_MIN_SHARPE_OOS}"
    )


# =============================================================================
# WORKER
# =============================================================================

def execute_job(symbol_info: SymbolInfo, strategy_name: str,
                initial_capital: float,
                tracker: ProgressTracker) -> BacktestResult:
    tracker.set_current(symbol_info.market, strategy_name, symbol_info.symbol)
    result = BacktestResult(
        strategy=strategy_name,
        symbol=symbol_info.symbol,
        market=symbol_info.market,
        timeframe=symbol_info.timeframe,
    )
    t0 = time.time()

    try:
        df = load_csv(symbol_info.path)
        if df is None or len(df) < 1000:
            result.status = 'skip'
            result.skip_reason = "load failed or data < 1000 bars"
            return result

        df.attrs['symbol'] = symbol_info.symbol
        result.n_bars = len(df)

        n_signals = generate_signals_count(df, strategy_name)
        if n_signals < 0:
            result.status = 'skip'
            result.skip_reason = "signal generation failed"
            return result
        if n_signals == 0:
            result.status = 'skip'
            result.skip_reason = f"0 signals on {len(df)} bars"
            return result
        result.n_signals = n_signals

        train_df, oos_df = split_train_oos(df)

        try:
            tm = run_backtest(train_df, strategy_name, initial_capital)
            result.train_trades = tm['n_trades']
            result.train_return_pct = tm['return_pct']
            result.train_sharpe = tm['sharpe']
        except Exception as e:
            result.status = 'error'
            result.error = f"train: {type(e).__name__}: {e}"
            return result

        try:
            om = run_backtest(oos_df, strategy_name, initial_capital)
            result.oos_trades = om['n_trades']
            result.oos_return_pct = om['return_pct']
            result.oos_sharpe = om['sharpe']
            result.oos_max_dd_pct = om['max_dd_pct']
            result.oos_win_rate_pct = om['win_rate_pct']
        except Exception as e:
            result.status = 'error'
            result.error = f"OOS: {type(e).__name__}: {e}"
            return result

        result.bh_return_pct = buy_and_hold_return(oos_df)
        result.status = 'ok'
        verdict, reason = compute_verdict(result)
        result.verdict = verdict
        result.verdict_reason = reason

    except Exception as e:
        result.status = 'error'
        result.error = f"{type(e).__name__}: {e}"
        result.verdict_reason = traceback.format_exc()[-300:]
    finally:
        result.elapsed_s = time.time() - t0

    return result


# =============================================================================
# PER-MARKET POOL
# =============================================================================

def run_market_pool(market: str,
                    jobs: List[Tuple[SymbolInfo, str]],
                    workers: int,
                    initial_capital: float,
                    tracker: ProgressTracker,
                    results_container: List[BacktestResult],
                    results_lock: threading.Lock):
    with ThreadPoolExecutor(max_workers=workers,
                             thread_name_prefix=f"{market}_") as executor:
        futures = {
            executor.submit(execute_job, si, strat, initial_capital, tracker): (si, strat)
            for si, strat in jobs
        }
        for future in as_completed(futures):
            try:
                result = future.result()
            except Exception as e:
                si, strat = futures[future]
                result = BacktestResult(
                    strategy=strat, symbol=si.symbol, market=market,
                    timeframe=si.timeframe, status='error',
                    error=f"worker crash: {type(e).__name__}: {e}",
                )
            tracker.complete(result)
            with results_lock:
                results_container.append(result)


# =============================================================================
# LIVE DASHBOARD
# =============================================================================

def build_dashboard(tracker: ProgressTracker) -> Layout:
    snap = tracker.snapshot()

    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="progress", size=3),
        Layout(name="markets", size=12),
        Layout(name="verdicts", size=8),
    )

    header = Text()
    header.append("  CONCURRENT BACKTEST  ", style="bold white on dark_blue")
    header.append(f"  {snap['completed']}/{snap['total']} jobs  ",
                   style="bold cyan")
    header.append(f"  {snap['elapsed']:.0f}s", style="dim")
    if snap['completed'] > 5:
        rate = snap['completed'] / max(snap['elapsed'], 1)
        remaining = max(0, snap['total'] - snap['completed'])
        eta = remaining / rate if rate > 0 else 0
        header.append(f"  ETA {eta:.0f}s", style="yellow")
    layout["header"].update(Panel(
        Align.center(header), box=box.ROUNDED, border_style="blue",
    ))

    if snap['total'] > 0:
        pct = snap['completed'] / snap['total']
        bar_width = 60
        filled = int(pct * bar_width)
        bar = "█" * filled + "░" * (bar_width - filled)
        pt = Text()
        pt.append(f" {pct*100:5.1f}% ", style="bold cyan")
        pt.append(bar, style="green")
        layout["progress"].update(Panel(
            pt, box=box.SIMPLE, border_style="green",
        ))

    market_table = Table(box=box.SIMPLE_HEAD, show_header=True,
                          header_style="bold cyan")
    market_table.add_column("Market", style="bold")
    market_table.add_column("Progress", justify="right")
    market_table.add_column("Bar", justify="left")
    market_table.add_column("Current Job", style="dim", max_width=35)

    for market in sorted(snap['market_total'].keys()):
        total = snap['market_total'][market]
        done = snap['market_completed'].get(market, 0)
        if total == 0:
            continue
        pct = done / total
        bar_filled = int(pct * 18)
        bar_str = "█" * bar_filled + "░" * (18 - bar_filled)
        current = snap['current_jobs'].get(market, ("", ""))
        cur_str = "idle" if current == ("", "") else f"{current[0]} @ {current[1]}"
        market_table.add_row(
            market, f"{done}/{total}",
            Text(bar_str, style="green" if pct >= 1.0 else "cyan"),
            cur_str,
        )

    layout["markets"].update(Panel(
        market_table, title="[bold]PER-MARKET PROGRESS[/bold]",
        box=box.ROUNDED, border_style="cyan",
    ))

    verdict_table = Table.grid(padding=(0, 3))
    verdict_table.add_column(style="bold")
    verdict_table.add_column(justify="right")
    verdict_table.add_row(Text("DEPLOY", style="bold green"),
                            Text(str(snap['deploy']), style="bold green"))
    verdict_table.add_row(Text("WATCH", style="bold yellow"),
                            Text(str(snap['watch']), style="bold yellow"))
    verdict_table.add_row(Text("KILL", style="bold red"),
                            Text(str(snap['kill']), style="bold red"))
    verdict_table.add_row(Text("SKIP", style="dim"),
                            Text(str(snap['skip']), style="dim"))
    verdict_table.add_row(Text("ERROR", style="bold magenta"),
                            Text(str(snap['errors']), style="bold magenta"))
    layout["verdicts"].update(Panel(
        verdict_table, title="[bold]VERDICTS[/bold]",
        box=box.ROUNDED, border_style="cyan",
    ))

    return layout


# =============================================================================
# FINAL REPORT
# =============================================================================

def print_final_report(results: List[BacktestResult], out_dir: Path,
                       total_elapsed: float):
    console.print()
    console.rule("[bold cyan]BACKTEST COMPLETE[/bold cyan]")

    counts = {v: 0 for v in Verdict}
    for r in results:
        counts[r.verdict] += 1

    overall = Table(title="Overall Summary", box=box.ROUNDED)
    overall.add_column("Verdict", style="bold")
    overall.add_column("Count", justify="right")
    overall.add_row("DEPLOY", Text(str(counts[Verdict.DEPLOY]),
                                     style="bold green"))
    overall.add_row("WATCH", Text(str(counts[Verdict.WATCH]),
                                    style="bold yellow"))
    overall.add_row("KILL", Text(str(counts[Verdict.KILL]),
                                   style="bold red"))
    overall.add_row("SKIP", Text(str(counts[Verdict.SKIP]), style="dim"))
    overall.add_row("Total", str(len(results)))
    if total_elapsed > 0:
        overall.add_row("Runtime",
                         f"{total_elapsed:.0f}s "
                         f"({len(results)/total_elapsed:.1f} jobs/s)")
    console.print(overall)

    by_market = defaultdict(list)
    for r in results:
        by_market[r.market].append(r)

    if by_market:
        console.print()
        market_table = Table(title="Per-Market Results", box=box.ROUNDED)
        market_table.add_column("Market", style="bold")
        market_table.add_column("Jobs", justify="right")
        market_table.add_column("Deploy", justify="right", style="green")
        market_table.add_column("Watch", justify="right", style="yellow")
        market_table.add_column("Kill", justify="right", style="red")
        market_table.add_column("Skip", justify="right", style="dim")
        market_table.add_column("Avg Sharpe", justify="right")

        for market, mres in sorted(by_market.items()):
            m_counts = {v: 0 for v in Verdict}
            for r in mres:
                m_counts[r.verdict] += 1
            sharpes = [r.oos_sharpe for r in mres
                       if r.status == 'ok' and r.oos_trades > 0]
            avg_sharpe = float(np.mean(sharpes)) if sharpes else 0.0
            market_table.add_row(
                market, str(len(mres)),
                str(m_counts[Verdict.DEPLOY]),
                str(m_counts[Verdict.WATCH]),
                str(m_counts[Verdict.KILL]),
                str(m_counts[Verdict.SKIP]),
                f"{avg_sharpe:+.2f}",
            )
        console.print(market_table)

    deploy = [r for r in results if r.verdict == Verdict.DEPLOY]
    if deploy:
        console.print()
        top = sorted(deploy, key=lambda r: r.oos_sharpe, reverse=True)
        table = Table(title=f"DEPLOY Candidates ({len(top)})", box=box.ROUNDED)
        table.add_column("Strategy", style="bold white")
        table.add_column("Symbol", style="cyan")
        table.add_column("Market")
        table.add_column("TF", style="dim")
        table.add_column("OOS Trades", justify="right")
        table.add_column("OOS Ret", justify="right", style="green")
        table.add_column("Sharpe", justify="right")
        table.add_column("MaxDD", justify="right", style="red")
        table.add_column("B&H", justify="right", style="dim")

        for r in top[:25]:
            table.add_row(
                r.strategy, r.symbol, r.market, r.timeframe,
                str(r.oos_trades),
                f"{r.oos_return_pct:+.2f}%",
                f"{r.oos_sharpe:.2f}",
                f"{r.oos_max_dd_pct:.2f}%",
                f"{r.bh_return_pct:+.2f}%",
            )
        console.print(table)

    kills = [r for r in results if r.verdict == Verdict.KILL]
    if kills:
        console.print()
        console.print(f"[bold red]KILL LIST ({len(kills)}):[/bold red]")
        kill_by_strategy = defaultdict(list)
        for r in kills:
            kill_by_strategy[r.strategy].append(r.symbol)
        for strat, symbols in sorted(kill_by_strategy.items(),
                                       key=lambda x: -len(x[1]))[:20]:
            console.print(f"  [red]✗[/red] {strat:30s} "
                          f"({len(symbols)} symbols)")

    skips = [r for r in results if r.verdict == Verdict.SKIP]
    if skips:
        console.print()
        console.print(f"[dim]SKIPPED ({len(skips)}):[/dim]")
        reason_counts = defaultdict(int)
        for r in skips:
            reason = r.skip_reason or r.verdict_reason or "unknown"
            key = reason.split('(')[0].strip()
            reason_counts[key] += 1
        for reason, count in sorted(reason_counts.items(),
                                      key=lambda x: -x[1])[:8]:
            console.print(f"  [dim]○ {count:3d} × {reason}[/dim]")

    out_json = out_dir / "backtest_results.json"
    with open(out_json, 'w') as f:
        json.dump([
            {
                'strategy': r.strategy, 'symbol': r.symbol,
                'market': r.market, 'timeframe': r.timeframe,
                'status': r.status, 'verdict': r.verdict.value,
                'verdict_reason': r.verdict_reason,
                'skip_reason': r.skip_reason,
                'n_bars': r.n_bars, 'n_signals': r.n_signals,
                'train_trades': r.train_trades,
                'train_return_pct': round(r.train_return_pct, 3),
                'train_sharpe': round(r.train_sharpe, 3),
                'oos_trades': r.oos_trades,
                'oos_return_pct': round(r.oos_return_pct, 3),
                'oos_sharpe': round(r.oos_sharpe, 3),
                'oos_max_dd_pct': round(r.oos_max_dd_pct, 3),
                'oos_win_rate_pct': round(r.oos_win_rate_pct, 2),
                'bh_return_pct': round(r.bh_return_pct, 3),
                'elapsed_s': round(r.elapsed_s, 2),
            }
            for r in results
        ], f, indent=2)

    console.print()
    console.print(f"[dim]Results: {out_json}[/dim]")
    console.print()

    if counts[Verdict.DEPLOY] > 0:
        console.print(Panel(
            f"[bold green]{counts[Verdict.DEPLOY]} strategies show real OOS edge[/bold green]\n\n"
            f"[white]DEPLOY to paper trading. Run for 2-4 weeks. Then live.[/white]",
            title="[bold]NEXT STEPS[/bold]",
            border_style="green",
        ))
    elif counts[Verdict.WATCH] > 0:
        console.print(Panel(
            f"[bold yellow]{counts[Verdict.WATCH]} strategies need attention[/bold yellow]\n\n"
            f"[white]They show OOS edge but underperform B&H or lack Sharpe.\n"
            f"Options: reduce costs, longer timeframe, ensemble with others.[/white]",
            title="[bold]NEXT STEPS[/bold]",
            border_style="yellow",
        ))
    else:
        console.print(Panel(
            "[bold red]No strategies with real OOS edge[/bold red]\n\n"
            "[white]95% of strategies fail OOS. Options:\n"
            "  1. Fix buggy strategies (pmax_nsm_trend, weltrade_moment_matrix)\n"
            "  2. Reduce costs (maker orders, better broker)\n"
            "  3. Longer timeframe (H1, H4) — less noise\n"
            "  4. Ensemble combinations[/white]",
            title="[bold]VERDICT[/bold]",
            border_style="red",
        ))


# =============================================================================
# MAIN
# =============================================================================

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--symbol', default=None)
    parser.add_argument('--strategy', default=None)
    parser.add_argument('--timeframe', default=DEFAULT_TIMEFRAME)
    parser.add_argument('--markets', default=None,
                        help='Comma-separated market filter')
    parser.add_argument('--workers-per-market', type=int, default=None)
    parser.add_argument('--capital', type=float, default=10000.0)
    parser.add_argument('--out-dir', default='results')
    parser.add_argument('--limit', type=int, default=None)
    args = parser.parse_args()

    if not HAS_RICH:
        console_log = print
    else:
        console_log = console.print

    symbol_filter = [args.symbol] if args.symbol else None
    symbols = discover_symbols(symbol_filter, args.timeframe)
    if not symbols:
        print("[ERROR] No CSVs found in configured directories.")
        return

    if args.markets:
        allowed = set(args.markets.split(','))
        symbols = [s for s in symbols if s.market in allowed]
        if not symbols:
            print(f"[ERROR] No symbols match markets: {args.markets}")
            return

    from quant_strategies.strategies import STRATEGY_REGISTRY
    all_strategies = list(STRATEGY_REGISTRY.keys())
    strategies = [args.strategy] if args.strategy else all_strategies

    market_jobs: Dict[str, List[Tuple[SymbolInfo, str]]] = defaultdict(list)
    for si in symbols:
        for strat in strategies:
            market_jobs[si.market].append((si, strat))

    total_jobs = sum(len(j) for j in market_jobs.values())
    if args.limit:
        trimmed = {}
        remaining = args.limit
        for market in sorted(market_jobs.keys()):
            if remaining <= 0:
                break
            jobs = market_jobs[market]
            trimmed[market] = jobs[:remaining]
            remaining -= len(trimmed[market])
        market_jobs = trimmed
        total_jobs = sum(len(j) for j in market_jobs.values())

    workers = {}
    for market in market_jobs:
        if args.workers_per_market:
            workers[market] = args.workers_per_market
        else:
            workers[market] = DEFAULT_WORKERS.get(market, 2)

    print()
    print("=" * 60)
    print("  CONCURRENT MULTI-MARKET BACKTEST")
    print("=" * 60)
    print(f"  Symbols:    {len(symbols)}")
    print(f"  Strategies: {len(strategies)}")
    print(f"  Total jobs: {total_jobs}")
    print(f"  Timeframe:  {args.timeframe}")
    print(f"  Train/OOS:  {TRAIN_PCT*100:.0f}% / {(1-TRAIN_PCT)*100:.0f}%")
    print(f"  Min trades: {MIN_TRADES}")
    print()
    print("  Worker allocation:")
    for market in sorted(market_jobs.keys()):
        n_jobs = len(market_jobs[market])
        n_workers = min(workers[market], n_jobs)
        print(f"    {market:12s} {n_jobs:4d} jobs x {n_workers} workers")
    print()

    tracker = ProgressTracker(total_jobs)
    for market, jobs in market_jobs.items():
        tracker.register_market(market, len(jobs))

    out_dir = Path(args.out_dir) / datetime.now().strftime('%Y%m%d_%H%M%S')
    out_dir.mkdir(parents=True, exist_ok=True)

    results: List[BacktestResult] = []
    results_lock = threading.Lock()
    all_threads = []
    start = time.time()

    if HAS_RICH:
        with Live(build_dashboard(tracker), console=console,
                  refresh_per_second=4, screen=False) as live:
            for market, jobs in market_jobs.items():
                t = threading.Thread(
                    target=run_market_pool,
                    args=(market, jobs, workers[market], args.capital,
                          tracker, results, results_lock),
                    name=f"pool_{market}", daemon=True,
                )
                t.start()
                all_threads.append(t)

            while any(t.is_alive() for t in all_threads):
                live.update(build_dashboard(tracker))
                time.sleep(0.5)
            live.update(build_dashboard(tracker))
    else:
        for market, jobs in market_jobs.items():
            t = threading.Thread(
                target=run_market_pool,
                args=(market, jobs, workers[market], args.capital,
                      tracker, results, results_lock),
                name=f"pool_{market}", daemon=True,
            )
            t.start()
            all_threads.append(t)

        while any(t.is_alive() for t in all_threads):
            snap = tracker.snapshot()
            print(f"[{snap['completed']}/{snap['total']}] "
                  f"{snap['elapsed']:.0f}s", end='\r')
            time.sleep(1)
        print()

    total_elapsed = time.time() - start
    print_final_report(results, out_dir, total_elapsed)


if __name__ == '__main__':
    main()
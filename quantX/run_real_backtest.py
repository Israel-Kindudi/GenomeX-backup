"""
run_real_backtest.py — Real-data backtest with walk-forward validation.

For each (strategy, symbol) pair:
  - Loads real MT5 CSV
  - Splits 70/30 train/OOS
  - Backtests both splits
  - Compares to buy-and-hold baseline
  - Produces DEPLOY/WATCH/KILL verdict

Usage:
    python run_real_backtest.py
    python run_real_backtest.py --symbol XAUUSD_i
    python run_real_backtest.py --strategy donchian_breakout
    python run_real_backtest.py --timeframe M5 --min-trades 5
"""
import argparse
import json
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from rich.console import Console
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.progress import (
    Progress, BarColumn, TextColumn, TimeElapsedColumn,
    TimeRemainingColumn, SpinnerColumn, MofNCompleteColumn,
)
from rich.table import Table
from rich.text import Text
from rich.align import Align
from rich import box

console = Console()


# =============================================================================
# CONFIG
# =============================================================================

DATA_DIRS = [
    r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\data\forex_data",
    r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\data\clean",
]

# Symbols to test (leave empty for auto-discovery of all)
DEFAULT_SYMBOLS = ['XAUUSD_i', 'EURUSD_i', 'GBPUSD_i', 'USDJPY_i', 'BTCUSD']

DEFAULT_TIMEFRAME = 'M5'

# Train/OOS split point (0.7 = 70% train, 30% OOS)
TRAIN_PCT = 0.70

# Minimum trades for statistical validity
MIN_TRADES = 10

# Verdict thresholds
DEPLOY_MIN_SHARPE_OOS = 0.5     # Sharpe on OOS must exceed this
DEPLOY_MIN_RETURN_OOS = 0.0     # OOS return must be positive
KILL_MAX_SHARPE_OOS = -0.3      # Negative OOS Sharpe = kill


class Verdict(Enum):
    DEPLOY = "DEPLOY"
    WATCH = "WATCH"
    KILL = "KILL"
    SKIP = "SKIP"


@dataclass
class BacktestResult:
    strategy: str
    symbol: str
    timeframe: str
    status: str = "pending"          # pending | ok | skip | error
    skip_reason: str = ""
    error: str = ""
    
    # Bar counts
    n_bars_train: int = 0
    n_bars_oos: int = 0
    n_signals: int = 0
    
    # Train metrics
    train_trades: int = 0
    train_return_pct: float = 0.0
    train_sharpe: float = 0.0
    train_max_dd_pct: float = 0.0
    
    # OOS metrics (the real test)
    oos_trades: int = 0
    oos_return_pct: float = 0.0
    oos_sharpe: float = 0.0
    oos_max_dd_pct: float = 0.0
    oos_win_rate_pct: float = 0.0
    
    # Baseline
    bh_return_pct: float = 0.0   # Buy-and-hold on OOS period
    
    # Verdict
    verdict: Verdict = Verdict.SKIP
    verdict_reason: str = ""
    
    elapsed_s: float = 0.0


# =============================================================================
# DATA DISCOVERY & LOADING
# =============================================================================

def discover_csvs(symbol_filter: Optional[List[str]] = None,
                   timeframe: str = 'M5') -> List[tuple]:
    """Find (symbol, path) pairs across all data dirs."""
    result = []
    seen = set()
    
    for data_dir in DATA_DIRS:
        root = Path(data_dir)
        if not root.exists():
            continue
        pattern = f"OHLC_*_{timeframe}.csv"
        for csv in sorted(root.rglob(pattern)):
            # Extract symbol
            stem = csv.stem
            if stem.startswith('OHLC_'):
                stem = stem[5:]
            # Strip timeframe suffix
            for tf in ['M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1']:
                stem = stem.replace(f"_{tf}", "")
            symbol = stem.strip()
            if symbol in seen:
                continue
            seen.add(symbol)
            
            if symbol_filter and symbol not in symbol_filter:
                continue
            
            result.append((symbol, csv))
    
    return result


def load_csv(path: Path) -> Optional[pd.DataFrame]:
    """Load real MT5 CSV."""
    try:
        from quant_bt.data.mt5_loader import MT5CSVLoader, LoadConfig
        df = MT5CSVLoader(LoadConfig()).load(path)
        return df
    except Exception as e:
        print(f"  [load] Failed {path.name}: {e}")
        return None


def split_train_oos(df: pd.DataFrame, train_pct: float = 0.70):
    """Split into train and out-of-sample."""
    n = len(df)
    split_idx = int(n * train_pct)
    return df.iloc[:split_idx].copy(), df.iloc[split_idx:].copy()


def buy_and_hold_return(df: pd.DataFrame) -> float:
    """Buy-and-hold return over the given dataframe."""
    if len(df) < 2:
        return 0.0
    return (df['close'].iloc[-1] / df['close'].iloc[0] - 1) * 100


# =============================================================================
# BACKTEST EXECUTION
# =============================================================================

def run_backtest(df: pd.DataFrame, strategy_name: str,
                 initial_capital: float = 10000.0) -> dict:
    """Run a single backtest, return metrics dict."""
    from quant_bt.engine.event_driven import EventDrivenBacktester
    from quant_bt.portfolio.manager import PortfolioConfig
    from quant_bt.execution.costs import MT5SpreadCostModel, FixedCostModel
    from quant_bt.execution.simulator import ExecutionConfig
    from quant_bt.adapters.rule_strategy import RuleStrategyAdapter
    
    adapter = RuleStrategyAdapter(
        strategy_name=strategy_name,
        stop_loss_pct=1.0,
        take_profit_pct=2.0,
    )
    
    # Use MT5 spread cost if available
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
        'profit_factor': result.metrics.get('profit_factor', 0.0),
    }


def generate_signals_count(df: pd.DataFrame, strategy_name: str) -> int:
    """Quick count of signals — for skip detection before expensive backtest."""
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


# =============================================================================
# VERDICT LOGIC
# =============================================================================

def compute_verdict(result: BacktestResult) -> tuple:
    """
    Determine DEPLOY / WATCH / KILL based on real OOS performance.
    """
    # Skip if we couldn't even generate signals
    if result.status == 'skip':
        return Verdict.SKIP, result.skip_reason
    
    if result.status == 'error':
        return Verdict.SKIP, f"error: {result.error}"
    
    # Not enough trades to judge
    if result.oos_trades < MIN_TRADES:
        return Verdict.SKIP, f"only {result.oos_trades} OOS trades (< {MIN_TRADES})"
    
    # Kill if OOS is clearly negative
    if result.oos_sharpe < KILL_MAX_SHARPE_OOS:
        return Verdict.KILL, f"OOS Sharpe {result.oos_sharpe:.2f} < {KILL_MAX_SHARPE_OOS}"
    
    if result.oos_return_pct < 0:
        return Verdict.KILL, f"OOS return {result.oos_return_pct:+.2f}% < 0"
    
    # Deploy if strong OOS performance
    if (result.oos_sharpe >= DEPLOY_MIN_SHARPE_OOS and
        result.oos_return_pct > DEPLOY_MIN_RETURN_OOS):
        
        # Bonus: beats buy-and-hold
        if result.oos_return_pct > result.bh_return_pct:
            return Verdict.DEPLOY, (
                f"OOS Sharpe {result.oos_sharpe:.2f}, "
                f"return {result.oos_return_pct:+.2f}% "
                f"(beats B&H {result.bh_return_pct:+.2f}%)"
            )
        else:
            return Verdict.WATCH, (
                f"OOS positive but trails B&H "
                f"({result.oos_return_pct:+.2f}% < {result.bh_return_pct:+.2f}%)"
            )
    
    return Verdict.WATCH, (
        f"OOS Sharpe {result.oos_sharpe:.2f} below threshold "
        f"{DEPLOY_MIN_SHARPE_OOS}"
    )


# =============================================================================
# ORCHESTRATOR
# =============================================================================

class BacktestRunner:
    def __init__(self, csvs: List[tuple], strategies: List[str],
                 initial_capital: float = 10000.0):
        self.csvs = csvs
        self.strategies = strategies
        self.initial_capital = initial_capital
        self.results: List[BacktestResult] = []
        self.total_jobs = len(csvs) * len(strategies)
        self.completed = 0
        self.current_pair = ("", "")
        self.start_time = time.time()
        self.current_start = time.time()
    
    def run_one(self, symbol: str, csv_path: Path,
                strategy_name: str) -> BacktestResult:
        """Run one (symbol, strategy) pair."""
        result = BacktestResult(
            strategy=strategy_name,
            symbol=symbol,
            timeframe=csv_path.stem.split('_')[-1],
        )
        t0 = time.time()
        
        try:
            # Load data
            df = load_csv(csv_path)
            if df is None or len(df) < 1000:
                result.status = 'skip'
                result.skip_reason = f"insufficient data ({len(df) if df is not None else 0} bars)"
                return result
            
            df.attrs['symbol'] = symbol
            result.n_bars_train_full = len(df)
            
            # Quick signal count check before expensive backtest
            n_signals = generate_signals_count(df, strategy_name)
            if n_signals < 0:
                result.status = 'skip'
                result.skip_reason = "signal generation failed (missing data or bug)"
                return result
            if n_signals == 0:
                result.status = 'skip'
                result.skip_reason = f"0 signals on {len(df)} bars"
                return result
            result.n_signals = n_signals
            
            # Split train/OOS
            train_df, oos_df = split_train_oos(df, TRAIN_PCT)
            result.n_bars_train = len(train_df)
            result.n_bars_oos = len(oos_df)
            
            # Train backtest
            try:
                train_metrics = run_backtest(train_df, strategy_name, 
                                              self.initial_capital)
                result.train_trades = train_metrics['n_trades']
                result.train_return_pct = train_metrics['return_pct']
                result.train_sharpe = train_metrics['sharpe']
                result.train_max_dd_pct = train_metrics['max_dd_pct']
            except Exception as e:
                result.status = 'error'
                result.error = f"train backtest: {type(e).__name__}: {e}"
                return result
            
            # OOS backtest (THE REAL TEST)
            try:
                oos_metrics = run_backtest(oos_df, strategy_name,
                                            self.initial_capital)
                result.oos_trades = oos_metrics['n_trades']
                result.oos_return_pct = oos_metrics['return_pct']
                result.oos_sharpe = oos_metrics['sharpe']
                result.oos_max_dd_pct = oos_metrics['max_dd_pct']
                result.oos_win_rate_pct = oos_metrics['win_rate_pct']
            except Exception as e:
                result.status = 'error'
                result.error = f"OOS backtest: {type(e).__name__}: {e}"
                return result
            
            # Buy-and-hold baseline on OOS period
            result.bh_return_pct = buy_and_hold_return(oos_df)
            
            result.status = 'ok'
            verdict, reason = compute_verdict(result)
            result.verdict = verdict
            result.verdict_reason = reason
            
        except Exception as e:
            result.status = 'error'
            result.error = f"{type(e).__name__}: {e}"
        
        finally:
            result.elapsed_s = time.time() - t0
        
        return result


def build_dashboard(runner: BacktestRunner) -> Layout:
    """Live dashboard during the run."""
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="progress", size=3),
        Layout(name="current", size=5),
        Layout(name="stats", ratio=1),
    )
    
    # Header
    elapsed = time.time() - runner.start_time
    header_text = Text()
    header_text.append("  REAL BACKTEST  ", style="bold white on dark_blue")
    header_text.append(f"  {runner.completed}/{runner.total_jobs} jobs  ",
                        style="bold cyan")
    header_text.append(f"  elapsed {elapsed:.0f}s", style="dim")
    layout["header"].update(Panel(
        Align.center(header_text), box=box.ROUNDED, border_style="blue",
    ))
    
    # Progress bar
    if runner.total_jobs > 0:
        pct = runner.completed / runner.total_jobs
        bar_width = 60
        filled = int(pct * bar_width)
        bar = "█" * filled + "░" * (bar_width - filled)
        progress_text = Text()
        progress_text.append(f" {pct*100:5.1f}% ", style="bold cyan")
        progress_text.append(bar, style="green")
        layout["progress"].update(Panel(
            progress_text, box=box.SIMPLE, border_style="green",
        ))
    
    # Current job
    if runner.current_pair != ("", ""):
        cur_text = Text()
        cur_text.append("  Now testing:  ", style="dim")
        cur_text.append(runner.current_pair[1], style="bold yellow")
        cur_text.append("  on  ", style="dim")
        cur_text.append(runner.current_pair[0], style="bold cyan")
        current_elapsed = time.time() - runner.current_start
        cur_text.append(f"  ({current_elapsed:.1f}s)", style="dim")
        layout["current"].update(Panel(
            cur_text, box=box.ROUNDED, border_style="yellow",
        ))
    
    # Stats summary
    if runner.results:
        # Count by verdict
        counts = {v: 0 for v in Verdict}
        for r in runner.results:
            counts[r.verdict] += 1
        
        stats_table = Table.grid(padding=(0, 2))
        stats_table.add_column(style="bold")
        stats_table.add_column(justify="right")
        stats_table.add_row("DEPLOY",
            Text(str(counts[Verdict.DEPLOY]), style="bold green"))
        stats_table.add_row("WATCH",
            Text(str(counts[Verdict.WATCH]), style="bold yellow"))
        stats_table.add_row("KILL",
            Text(str(counts[Verdict.KILL]), style="bold red"))
        stats_table.add_row("SKIP",
            Text(str(counts[Verdict.SKIP]), style="dim"))
        
        layout["stats"].update(Panel(
            stats_table, title="[bold]VERDICTS[/bold]",
            box=box.ROUNDED, border_style="cyan",
        ))
    
    return layout


def print_final_report(results: List[BacktestResult], out_dir: Path):
    """Final summary after all jobs complete."""
    console.print()
    console.rule("[bold cyan]REAL BACKTEST COMPLETE[/bold cyan]")
    
    # --- Verdict summary
    counts = {v: 0 for v in Verdict}
    for r in results:
        counts[r.verdict] += 1
    
    summary = Table(title="Verdict Summary", box=box.ROUNDED)
    summary.add_column("Verdict", style="bold")
    summary.add_column("Count", justify="right")
    summary.add_column("Meaning", style="dim")
    
    summary.add_row("DEPLOY", Text(str(counts[Verdict.DEPLOY]), 
                                     style="bold green"),
                     "Positive OOS edge, deploy to paper")
    summary.add_row("WATCH", Text(str(counts[Verdict.WATCH]), 
                                    style="bold yellow"),
                     "OOS positive but weak or underperforms B&H")
    summary.add_row("KILL", Text(str(counts[Verdict.KILL]), 
                                   style="bold red"),
                     "Negative OOS — remove from library")
    summary.add_row("SKIP", Text(str(counts[Verdict.SKIP]), 
                                   style="dim"),
                     "Insufficient data or no signals")
    summary.add_row("TOTAL", str(len(results)))
    
    console.print(summary)
    
    # --- Top performers (DEPLOY only)
    deploy = [r for r in results if r.verdict == Verdict.DEPLOY]
    if deploy:
        console.print()
        top = sorted(deploy, key=lambda r: r.oos_sharpe, reverse=True)
        table = Table(
            title=f"Top DEPLOY candidates ({len(top)})",
            box=box.ROUNDED, show_lines=False,
        )
        table.add_column("Strategy", style="bold white")
        table.add_column("Symbol", style="cyan")
        table.add_column("TF", style="dim")
        table.add_column("OOS Trades", justify="right")
        table.add_column("OOS Return", justify="right", style="green")
        table.add_column("OOS Sharpe", justify="right")
        table.add_column("OOS MaxDD", justify="right", style="red")
        table.add_column("B&H", justify="right", style="dim")
        table.add_column("Win%", justify="right")
        
        for r in top[:20]:
            table.add_row(
                r.strategy,
                r.symbol,
                r.timeframe,
                str(r.oos_trades),
                f"{r.oos_return_pct:+.2f}%",
                f"{r.oos_sharpe:.2f}",
                f"{r.oos_max_dd_pct:.2f}%",
                f"{r.bh_return_pct:+.2f}%",
                f"{r.oos_win_rate_pct:.1f}%",
            )
        console.print(table)
    
    # --- Kill list
    kills = [r for r in results if r.verdict == Verdict.KILL]
    if kills:
        console.print()
        console.print(f"[bold red]KILL LIST ({len(kills)}):[/bold red]")
        for r in kills[:30]:
            console.print(f"  [red]✗[/red] {r.strategy:30s} @ {r.symbol:15s} — "
                          f"{r.verdict_reason}")
        if len(kills) > 30:
            console.print(f"  ... and {len(kills) - 30} more")
    
    # --- Skip reasons breakdown
    skips = [r for r in results if r.verdict == Verdict.SKIP]
    if skips:
        console.print()
        console.print(f"[dim]Skipped ({len(skips)}):[/dim]")
        skip_reasons = {}
        for r in skips:
            reason = r.skip_reason or r.verdict_reason
            # Group by reason pattern
            key = reason.split('(')[0].strip() if '(' in reason else reason
            skip_reasons[key] = skip_reasons.get(key, 0) + 1
        for reason, count in sorted(skip_reasons.items(), 
                                     key=lambda x: -x[1])[:10]:
            console.print(f"  [dim]○ {count:3d} × {reason}[/dim]")
    
    # --- Save results
    out_json = out_dir / "backtest_results.json"
    with open(out_json, 'w') as f:
        json.dump([
            {
                'strategy': r.strategy,
                'symbol': r.symbol,
                'timeframe': r.timeframe,
                'status': r.status,
                'verdict': r.verdict.value,
                'verdict_reason': r.verdict_reason,
                'skip_reason': r.skip_reason,
                'n_bars_train': r.n_bars_train,
                'n_bars_oos': r.n_bars_oos,
                'n_signals': r.n_signals,
                'train_trades': r.train_trades,
                'train_return_pct': round(r.train_return_pct, 3),
                'train_sharpe': round(r.train_sharpe, 3),
                'oos_trades': r.oos_trades,
                'oos_return_pct': round(r.oos_return_pct, 3),
                'oos_sharpe': round(r.oos_sharpe, 3),
                'oos_max_dd_pct': round(r.oos_max_dd_pct, 3),
                'oos_win_rate_pct': round(r.oos_win_rate_pct, 2),
                'bh_return_pct': round(r.bh_return_pct, 3),
            }
            for r in results
        ], f, indent=2)
    
    console.print()
    console.print(f"[dim]Full results: {out_json}[/dim]")
    
    # --- Final recommendation
    console.print()
    if counts[Verdict.DEPLOY] > 0:
        console.print(Panel(
            f"[bold green]{counts[Verdict.DEPLOY]} strategies "
            f"showed real OOS edge[/bold green]\n\n"
            f"[white]These have positive out-of-sample Sharpe and return.\n"
            f"Deploy to paper trading for 2-4 weeks before considering live.[/white]",
            title="[bold]NEXT STEPS[/bold]",
            border_style="green",
        ))
    else:
        console.print(Panel(
            "[bold red]No strategies showed real OOS edge[/bold red]\n\n"
            "[white]This is NORMAL. 95%+ of strategies fail OOS.\n"
            "Options:\n"
            "  1. Fix the buggy strategies (pmax_nsm_trend, weltrade_moment_matrix)\n"
            "  2. Reduce costs (use maker orders, better broker)\n"
            "  3. Try longer timeframes (H1, H4) — less noise, more signal\n"
            "  4. Combine strategies into an ensemble\n"
            "  5. Accept fewer strategies and focus on the WATCH list[/white]",
            title="[bold]VERDICT[/bold]",
            border_style="red",
        ))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--symbol', default=None,
                        help='Filter to one symbol')
    parser.add_argument('--strategy', default=None,
                        help='Filter to one strategy')
    parser.add_argument('--timeframe', default=DEFAULT_TIMEFRAME)
    parser.add_argument('--capital', type=float, default=10000.0)
    parser.add_argument('--out-dir', default='results')
    parser.add_argument('--limit', type=int, default=None,
                        help='Limit number of (symbol,strategy) pairs')
    args = parser.parse_args()
    
    # --- Discover symbols
    symbol_filter = [args.symbol] if args.symbol else None
    csvs = discover_csvs(symbol_filter, args.timeframe)
    if not csvs:
        console.print("[bold red]No CSVs found.[/bold red]")
        return
    
    # --- Discover strategies
    from quant_strategies.strategies import STRATEGY_REGISTRY
    all_strategies = list(STRATEGY_REGISTRY.keys())
    if args.strategy:
        strategies = [args.strategy]
    else:
        strategies = all_strategies
    
    # --- Build job list
    jobs = []
    for symbol, path in csvs:
        for strat in strategies:
            jobs.append((symbol, path, strat))
    
    if args.limit:
        jobs = jobs[:args.limit]
    
    console.print()
    console.print(f"[bold cyan]REAL BACKTEST[/bold cyan]")
    console.print(f"  {len(csvs)} symbols × {len(strategies)} strategies "
                  f"= {len(jobs)} total jobs")
    console.print(f"  Timeframe: {args.timeframe}")
    console.print(f"  Train/OOS: {TRAIN_PCT*100:.0f}% / {(1-TRAIN_PCT)*100:.0f}%")
    console.print(f"  Min trades: {MIN_TRADES}")
    console.print()
    
    # --- Prepare output
    out_dir = Path(args.out_dir) / datetime.now().strftime('%Y%m%d_%H%M%S')
    out_dir.mkdir(parents=True, exist_ok=True)
    
    # --- Run with live UI
    runner = BacktestRunner(csvs, strategies, args.capital)
    runner.total_jobs = len(jobs)
    
    with Live(build_dashboard(runner), console=console, 
              refresh_per_second=4, screen=False) as live:
        for symbol, csv_path, strategy_name in jobs:
            runner.current_pair = (symbol, strategy_name)
            runner.current_start = time.time()
            live.update(build_dashboard(runner))
            
            result = runner.run_one(symbol, csv_path, strategy_name)
            runner.results.append(result)
            runner.completed += 1
            
            live.update(build_dashboard(runner))
    
    # --- Final report
    print_final_report(runner.results, out_dir)


if __name__ == '__main__':
    main()
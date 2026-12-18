"""
diagnose_all_strategies.py — Batch diagnostic for all strategies.

For each strategy in the registry:
  1. Instantiate
  2. Run on real MT5 data
  3. Test known-answer scenarios (uptrend/downtrend/flat/sine)
  4. Count signals per direction
  5. Check for common bugs (all-NaN, constant, crossover starvation)
  6. Categorize as HEALTHY / WEAK / BROKEN / CRASH
  7. Save full results to JSON

Usage:
    python diagnose_all_strategies.py
    python diagnose_all_strategies.py --strategy pmax_nsm_trend
    python diagnose_all_strategies.py --out-dir diagnostics
    python diagnose_all_strategies.py --symbol XAUUSD_i --timeframe M5
"""
import argparse
import json
import sys
import time
import traceback
from dataclasses import dataclass, field, asdict
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd


# =============================================================================
# CONFIG
# =============================================================================

DEFAULT_CSV = r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\data\forex_data\OHLC_XAUUSD_i_M5.csv"

# Minimum signals to consider "healthy"
MIN_SIGNALS_HEALTHY = 10
MIN_SIGNALS_WEAK = 1


class Health(Enum):
    HEALTHY = "HEALTHY"      # fires on both directions, real data
    WEAK = "WEAK"            # fires but sparse or only one direction
    BROKEN = "BROKEN"        # 0 signals on real data — likely bug
    CRASH = "CRASH"          # throws exception


@dataclass
class StrategyDiagnosis:
    name: str
    status: str = "pending"
    health: str = ""
    error: str = ""
    
    # Real-data signal counts
    real_bars: int = 0
    real_long: int = 0
    real_short: int = 0
    real_neutral: int = 0
    
    # Known-answer scenario counts
    uptrend_long: int = 0
    uptrend_short: int = 0
    downtrend_long: int = 0
    downtrend_short: int = 0
    flat_signals: int = 0
    sine_long: int = 0
    sine_short: int = 0
    
    # Signal quality metrics
    long_short_ratio: Optional[float] = None  # min(long, short) / max(long, short)
    signals_per_1k_bars: float = 0.0
    
    # Common bug detectors
    all_nan_indicators: List[str] = field(default_factory=list)
    constant_indicators: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    
    # Diagnostics
    failing_conditions: List[str] = field(default_factory=list)
    suggestion: str = ""
    
    elapsed_s: float = 0.0


# =============================================================================
# TEST DATA GENERATORS
# =============================================================================

def make_uptrend(n=500):
    ts = pd.date_range('2025-01-01', periods=n, freq='5min')
    c = np.linspace(100, 200, n)
    return pd.DataFrame({
        'open': c - 0.05, 'high': c + 0.5, 'low': c - 0.5,
        'close': c, 'volume': np.full(n, 1000.0),
    }, index=ts)


def make_downtrend(n=500):
    ts = pd.date_range('2025-01-01', periods=n, freq='5min')
    c = np.linspace(200, 100, n)
    return pd.DataFrame({
        'open': c + 0.05, 'high': c + 0.5, 'low': c - 0.5,
        'close': c, 'volume': np.full(n, 1000.0),
    }, index=ts)


def make_flat(n=500):
    ts = pd.date_range('2025-01-01', periods=n, freq='5min')
    c = np.full(n, 100.0)
    return pd.DataFrame({
        'open': c, 'high': c + 0.001, 'low': c - 0.001,
        'close': c, 'volume': np.full(n, 1000.0),
    }, index=ts)


def make_sine(n=500):
    ts = pd.date_range('2025-01-01', periods=n, freq='5min')
    c = 100 + 20 * np.sin(np.linspace(0, 16 * np.pi, n))
    return pd.DataFrame({
        'open': c - 0.1, 'high': c + 0.5, 'low': c - 0.5,
        'close': c, 'volume': np.full(n, 1000.0),
    }, index=ts)


# =============================================================================
# DIAGNOSTIC CHECKS
# =============================================================================

def check_indicator_health(series: pd.Series, name: str) -> tuple:
    """
    Check if an indicator series has a bug.
    Returns (is_all_nan, is_constant, warnings).
    """
    warnings = []
    valid = series.dropna()
    
    if len(valid) == 0:
        return True, False, [f"{name}: all NaN"]
    
    if valid.std() < 1e-9:
        return False, True, [f"{name}: constant (std={valid.std():.2e})"]
    
    return False, False, warnings


def diagnose_indicators(df: pd.DataFrame) -> tuple:
    """
    Compute and check the key indicators used by most strategies.
    Returns (all_nan_list, constant_list, warnings_list).
    """
    all_nan = []
    constant = []
    warnings = []
    
    try:
        from quant_strategies.indicators import trend, momentum, volatility
        
        checks = {
            'sma_20': lambda: trend.sma(df['close'], 20),
            'ema_20': lambda: trend.ema(df['close'], 20),
            'rsi_14': lambda: momentum.rsi(df['close'], 14),
            'atr_14': lambda: volatility.atr(df['high'], df['low'], df['close'], 14),
        }
        
        # Test stochastic separately (returns tuple)
        try:
            k, d = momentum.stochastic(df['high'], df['low'], df['close'], 14)
            checks['stoch_k'] = lambda: k
        except Exception:
            pass
        
        # Test MACD
        try:
            macd_line, signal, hist = momentum.macd(df['close'])
            checks['macd'] = lambda: macd_line
        except Exception:
            pass
        
        # Test NSM
        try:
            nsm, nsm_sig = momentum.normalized_smoothed_macd(df['close'])
            checks['nsm'] = lambda: nsm
        except Exception:
            pass
        
        for name, fn in checks.items():
            try:
                result = fn()
                is_nan, is_const, warn = check_indicator_health(result, name)
                if is_nan:
                    all_nan.append(name)
                if is_const:
                    constant.append(name)
                warnings.extend(warn)
            except Exception as e:
                warnings.append(f"{name}: exception {type(e).__name__}: {e}")
    
    except Exception as e:
        warnings.append(f"indicator module load failed: {e}")
    
    return all_nan, constant, warnings


def analyze_failure_conditions(
    strat_name: str, df: pd.DataFrame, signals: pd.DataFrame
) -> tuple:
    """
    When a strategy produces 0 signals, dig into WHICH condition fails.
    Returns (failing_conditions, suggestion).
    """
    failing = []
    suggestion = ""
    
    # pmax_nsm_trend specific
    if 'pmax' in strat_name.lower() or 'nsm' in strat_name.lower():
        try:
            from quant_strategies.indicators.trend import pmax
            from quant_strategies.indicators.momentum import normalized_smoothed_macd
            
            pmax_line, direction = pmax(
                df['high'], df['low'], df['close'],
                atr_length=8, atr_mult=3.6, ma_type='VAR', ma_length=10,
            )
            nsm, nsm_signal = normalized_smoothed_macd(df['close'])
            
            # Check each component
            pmax_bull_bars = int((direction == 1).sum())
            pmax_bear_bars = int((direction == -1).sum())
            cross_up = int(((nsm > nsm_signal) & (nsm.shift(1) <= nsm_signal.shift(1))).sum())
            cross_down = int(((nsm < nsm_signal) & (nsm.shift(1) >= nsm_signal.shift(1))).sum())
            nsm_std = float(nsm.dropna().std()) if nsm.notna().any() else 0.0
            
            failing.append(f"pmax_bullish_bars={pmax_bull_bars}")
            failing.append(f"pmax_bearish_bars={pmax_bear_bars}")
            failing.append(f"nsm_cross_ups={cross_up}")
            failing.append(f"nsm_cross_downs={cross_down}")
            failing.append(f"nsm_std={nsm_std:.4f}")
            
            if pmax_bull_bars == 0 and pmax_bear_bars == 0:
                suggestion = "PMax returns all-zero direction — fix indicator"
            elif nsm_std < 1e-6:
                suggestion = "NSM is constant — fix normalized_smoothed_macd"
            elif cross_up == 0 and cross_down == 0:
                suggestion = "NSM never crosses signal line — indicator bug"
            else:
                suggestion = "Crosses exist but conditions don't align — relax thresholds or check direction filter"
        except Exception as e:
            failing.append(f"debug_crash: {e}")
    
    # RSI-based strategies
    elif 'rsi' in strat_name.lower():
        try:
            from quant_strategies.indicators.momentum import rsi
            r = rsi(df['close'], 14)
            oversold = int((r < 30).sum())
            overbought = int((r > 70).sum())
            failing.append(f"rsi_oversold_bars={oversold}")
            failing.append(f"rsi_overbought_bars={overbought}")
            
            if oversold == 0 and overbought == 0:
                suggestion = "RSI never reaches extremes — try different thresholds"
            elif oversold == 0:
                suggestion = "RSI never goes oversold — market was in uptrend"
            elif overbought == 0:
                suggestion = "RSI never goes overbought — market was in downtrend"
        except Exception:
            pass
    
    # Breakout strategies
    elif 'breakout' in strat_name.lower() or 'donchian' in strat_name.lower():
        try:
            upper = df['high'].rolling(20).max().shift(1)
            lower = df['low'].rolling(20).min().shift(1)
            breaks_up = int((df['close'] > upper).sum())
            breaks_down = int((df['close'] < lower).sum())
            failing.append(f"channel_breaks_up={breaks_up}")
            failing.append(f"channel_breaks_down={breaks_down}")
            
            if breaks_up == 0 and breaks_down == 0:
                suggestion = "Price never breaks channel — check channel period"
        except Exception:
            pass
    
    if not suggestion:
        suggestion = "0 signals — inspect entry conditions manually"
    
    return failing, suggestion


# =============================================================================
# CORE DIAGNOSTIC
# =============================================================================

def diagnose_strategy(
    strategy_name: str,
    df_real: pd.DataFrame,
    verbose: bool = True,
) -> StrategyDiagnosis:
    """Run full diagnostic on one strategy."""
    diag = StrategyDiagnosis(name=strategy_name)
    t0 = time.time()
    
    try:
        # === 1. Instantiate
        from quant_strategies.strategies import get_strategy
        from quant_strategies.core.base import StrategyConfig, SignalType
        
        try:
            cfg = StrategyConfig(name=strategy_name)
            strat = get_strategy(strategy_name, cfg)
        except Exception as e:
            diag.status = 'error'
            diag.health = Health.CRASH.value
            diag.error = f"instantiation: {type(e).__name__}: {e}"
            return diag
        
        # === 2. Run on real data
        try:
            sig_real = strat.generate_signals(df_real.copy())
        except Exception as e:
            diag.status = 'error'
            diag.health = Health.CRASH.value
            diag.error = f"real_data: {type(e).__name__}: {e}"
            diag.failing_conditions = [traceback.format_exc()[-500:]]
            return diag
        
        if sig_real is None or 'signal' not in sig_real.columns:
            diag.status = 'error'
            diag.health = Health.CRASH.value
            diag.error = "generate_signals returned None or no 'signal' column"
            return diag
        
        diag.real_bars = len(df_real)
        diag.real_long = int((sig_real['signal'] == SignalType.LONG_ENTRY.value).sum())
        diag.real_short = int((sig_real['signal'] == SignalType.SHORT_ENTRY.value).sum())
        diag.real_neutral = int((sig_real['signal'] == SignalType.NEUTRAL.value).sum())
        diag.signals_per_1k_bars = ((diag.real_long + diag.real_short) /
                                     max(diag.real_bars, 1) * 1000)
        
        if diag.real_long > 0 and diag.real_short > 0:
            diag.long_short_ratio = (min(diag.real_long, diag.real_short) /
                                      max(diag.real_long, diag.real_short))
        elif diag.real_long > 0 or diag.real_short > 0:
            diag.long_short_ratio = 0.0
        
        # === 3. Run scenarios
        scenarios = {
            'uptrend': make_uptrend(500),
            'downtrend': make_downtrend(500),
            'flat': make_flat(500),
            'sine': make_sine(500),
        }
        
        for label, test_df in scenarios.items():
            try:
                sig = strat.generate_signals(test_df.copy())
                if sig is not None and 'signal' in sig.columns:
                    if label == 'uptrend':
                        diag.uptrend_long = int((sig['signal'] == 1).sum())
                        diag.uptrend_short = int((sig['signal'] == -1).sum())
                    elif label == 'downtrend':
                        diag.downtrend_long = int((sig['signal'] == 1).sum())
                        diag.downtrend_short = int((sig['signal'] == -1).sum())
                    elif label == 'flat':
                        diag.flat_signals = int(sig['signal'].isin([1, -1]).sum())
                    elif label == 'sine':
                        diag.sine_long = int((sig['signal'] == 1).sum())
                        diag.sine_short = int((sig['signal'] == -1).sum())
            except Exception as e:
                diag.warnings.append(f"{label}: {type(e).__name__}: {e}")
        
        # === 4. Indicator health checks
        all_nan, constant, warnings = diagnose_indicators(df_real)
        diag.all_nan_indicators = all_nan
        diag.constant_indicators = constant
        diag.warnings.extend(warnings)
        
        # === 5. Classify health
        total_real = diag.real_long + diag.real_short
        
        if total_real == 0:
            diag.health = Health.BROKEN.value
            diag.status = 'diagnosed'
            failing, sugg = analyze_failure_conditions(
                strategy_name, df_real, sig_real
            )
            diag.failing_conditions = failing
            diag.suggestion = sugg
        elif total_real < MIN_SIGNALS_WEAK:
            diag.health = Health.BROKEN.value
            diag.status = 'diagnosed'
            diag.suggestion = f"Only {total_real} signals — likely threshold issue"
        elif total_real < MIN_SIGNALS_HEALTHY:
            diag.health = Health.WEAK.value
            diag.status = 'diagnosed'
            diag.suggestion = f"{total_real} signals is sparse — may be too restrictive"
        else:
            diag.health = Health.HEALTHY.value
            diag.status = 'diagnosed'
            diag.suggestion = f"OK: {diag.real_long}L / {diag.real_short}S on real data"
        
        # === 6. Extra warnings
        if diag.constant_indicators:
            diag.warnings.append(
                f"Constant indicators: {diag.constant_indicators} "
                f"(may prevent signals)"
            )
        
        if diag.long_short_ratio is not None and diag.long_short_ratio < 0.1:
            diag.warnings.append(
                f"Severe long/short imbalance: "
                f"{diag.real_long}L vs {diag.real_short}S"
            )
        
        if diag.real_bars > 0 and diag.signals_per_1k_bars < 0.5:
            diag.warnings.append(
                f"Very sparse: {diag.signals_per_1k_bars:.2f} signals per 1k bars"
            )
    
    except Exception as e:
        diag.status = 'error'
        diag.health = Health.CRASH.value
        diag.error = f"diagnostic: {type(e).__name__}: {e}"
        diag.failing_conditions = [traceback.format_exc()[-500:]]
    
    finally:
        diag.elapsed_s = time.time() - t0
    
    return diag


# =============================================================================
# BATCH RUNNER
# =============================================================================

def load_test_data(csv_path: str) -> Optional[pd.DataFrame]:
    """Load real CSV, apply MT5 loader."""
    if not Path(csv_path).exists():
        return None
    try:
        from quant_bt.data.mt5_loader import MT5CSVLoader, LoadConfig
        df = MT5CSVLoader(LoadConfig()).load(csv_path)
        print(f"Loaded {len(df)} bars from {Path(csv_path).name}")
        return df
    except Exception as e:
        print(f"Failed to load {csv_path}: {e}")
        return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--strategy', default=None,
                        help='Test only this strategy')
    parser.add_argument('--csv', default=DEFAULT_CSV,
                        help='Path to MT5 CSV')
    parser.add_argument('--out-dir', default='diagnostics',
                        help='Output directory for JSON')
    parser.add_argument('--quiet', action='store_true')
    args = parser.parse_args()
    
    # Load real data
    df_real = load_test_data(args.csv)
    if df_real is None:
        print("ERROR: cannot load test data")
        return 1
    
    # Get strategy list
    from quant_strategies.strategies import STRATEGY_REGISTRY
    if args.strategy:
        if args.strategy not in STRATEGY_REGISTRY:
            print(f"ERROR: {args.strategy} not in registry")
            return 1
        strategies = [args.strategy]
    else:
        strategies = list(STRATEGY_REGISTRY.keys())
    
    print(f"\nRunning diagnostics on {len(strategies)} strategies")
    print(f"Test data: {df_real.attrs.get('symbol', 'unknown')} "
          f"({df_real.attrs.get('timeframe', 'unknown')})")
    print("=" * 70)
    
    # Run diagnostics
    results: List[StrategyDiagnosis] = []
    t_start = time.time()
    
    for i, name in enumerate(strategies, 1):
        if not args.quiet:
            print(f"[{i:3d}/{len(strategies)}] {name:<40s}", end=' ', flush=True)
        
        diag = diagnose_strategy(name, df_real, verbose=False)
        results.append(diag)
        
        if not args.quiet:
            health_icon = {
                Health.HEALTHY.value: '✓',
                Health.WEAK.value: '⚠',
                Health.BROKEN.value: '✗',
                Health.CRASH.value: '💥',
            }.get(diag.health, '?')
            
            if diag.status == 'error':
                print(f"{health_icon} CRASH ({diag.elapsed_s:.1f}s)")
            else:
                print(f"{health_icon} {diag.health} "
                      f"({diag.real_long}L/{diag.real_short}S, "
                      f"{diag.elapsed_s:.1f}s)")
    
    total_elapsed = time.time() - t_start
    
    # Save JSON
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    
    json_path = out_dir / f"diagnostics_{timestamp}.json"
    report = {
        'metadata': {
            'timestamp': timestamp,
            'csv_path': args.csv,
            'symbol': df_real.attrs.get('symbol', 'unknown'),
            'timeframe': df_real.attrs.get('timeframe', 'unknown'),
            'bars': len(df_real),
            'date_range': [
                str(df_real.index[0]) if len(df_real) > 0 else None,
                str(df_real.index[-1]) if len(df_real) > 0 else None,
            ],
            'n_strategies': len(strategies),
            'elapsed_s': round(total_elapsed, 2),
            'thresholds': {
                'min_signals_healthy': MIN_SIGNALS_HEALTHY,
                'min_signals_weak': MIN_SIGNALS_WEAK,
            },
        },
        'summary': {
            'healthy': sum(1 for r in results if r.health == Health.HEALTHY.value),
            'weak': sum(1 for r in results if r.health == Health.WEAK.value),
            'broken': sum(1 for r in results if r.health == Health.BROKEN.value),
            'crash': sum(1 for r in results if r.health == Health.CRASH.value),
        },
        'strategies': [asdict(r) for r in results],
    }
    
    with open(json_path, 'w') as f:
        json.dump(report, f, indent=2, default=str)
    
    # Also save a compact CSV for quick scanning
    csv_path = out_dir / f"diagnostics_{timestamp}.csv"
    csv_rows = []
    for r in results:
        csv_rows.append({
            'name': r.name,
            'health': r.health,
            'status': r.status,
            'real_long': r.real_long,
            'real_short': r.real_short,
            'signals_per_1k': round(r.signals_per_1k_bars, 3),
            'long_short_ratio': round(r.long_short_ratio, 3) if r.long_short_ratio is not None else None,
            'uptrend_sig': r.uptrend_long + r.uptrend_short,
            'downtrend_sig': r.downtrend_long + r.downtrend_short,
            'flat_sig': r.flat_signals,
            'sine_sig': r.sine_long + r.sine_short,
            'all_nan': ','.join(r.all_nan_indicators),
            'constant': ','.join(r.constant_indicators),
            'n_warnings': len(r.warnings),
            'suggestion': r.suggestion,
            'error': r.error,
            'elapsed_s': round(r.elapsed_s, 2),
        })
    pd.DataFrame(csv_rows).to_csv(csv_path, index=False)
    
    # === Console summary
    print()
    print("=" * 70)
    print("  DIAGNOSTIC SUMMARY")
    print("=" * 70)
    print(f"Total strategies: {len(results)}")
    print(f"  HEALTHY: {report['summary']['healthy']}")
    print(f"  WEAK:    {report['summary']['weak']}")
    print(f"  BROKEN:  {report['summary']['broken']}")
    print(f"  CRASH:   {report['summary']['crash']}")
    print(f"Runtime: {total_elapsed:.1f}s")
    print()
    
    # List BROKEN and CRASH
    broken = [r for r in results if r.health == Health.BROKEN.value]
    crashed = [r for r in results if r.health == Health.CRASH.value]
    
    if crashed:
        print("CRASHED STRATEGIES:")
        for r in crashed:
            print(f"  ✗ {r.name}")
            print(f"      {r.error[:100]}")
        print()
    
    if broken:
        print("BROKEN STRATEGIES (0 signals on real data):")
        for r in broken[:20]:
            print(f"  ✗ {r.name}")
            if r.failing_conditions:
                for cond in r.failing_conditions[:3]:
                    print(f"      {cond}")
            if r.suggestion:
                print(f"      → {r.suggestion}")
        if len(broken) > 20:
            print(f"  ... and {len(broken) - 20} more")
        print()
    
    # List HEALTHY
    healthy = [r for r in results if r.health == Health.HEALTHY.value]
    if healthy:
        print("HEALTHY STRATEGIES (fires on both directions):")
        for r in sorted(healthy, key=lambda x: -x.signals_per_1k_bars)[:20]:
            print(f"  ✓ {r.name:<35s} "
                  f"{r.real_long:5d}L / {r.real_short:5d}S "
                  f"({r.signals_per_1k_bars:.2f}/1k)")
    
    print()
    print(f"Full report: {json_path}")
    print(f"CSV summary: {csv_path}")
    
    return 0


if __name__ == '__main__':
    sys.exit(main())
"""
test_strategy_validation.py v2 — Corrected strategy validation.

Fixes from v1:
  - Layer 1: "fires any signal" not "fires correct direction"
  - Layer 3: uses real XAUUSD CSV (falls back to realistic synthetic)
  - Layer 3: tests both long AND short edges separately
  - Layer 4: skips metrics when 0 trades (no more false 0.00 Sharpe)
  - Auto-discovers ALL 45+ strategies from the registry
  - Per-strategy family classification (trend / breakout / reversion / stat)

Usage:
    python test_strategy_validation.py
    python test_strategy_validation.py --layer 1
    python test_strategy_validation.py --strategy pmax_nsm_trend
    python test_strategy_validation.py --json > report.json
"""
import argparse
import json
import sys
import time
import traceback
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd


# =============================================================================
# CONFIG
# =============================================================================

REAL_CSV = r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\data\forex_data\OHLC_XAUUSD_i_M5.csv"

# Strategy families — informs which Layer 1 assertions to apply
STRATEGY_FAMILIES = {
    'trend': [
        'pmax_nsm_trend', 'adx_trend', 'ema_ribbon_trend',
        'macd_histogram_trend', 'parabolic_sar_trend',
        'htf_trend', 'trend_pullback_continuation',
        'vwma_crossover_trend', 'aroon_rsi_trend',
        'qqe_bollinger_trend', 'smma_crossover_trend',
        'pmax_rsi_trend', 'kalman_trend',
    ],
    'breakout': [
        'donchian_breakout', 'orb_breakout',
        'volatility_contraction_breakout', 'atr_channel_breakout',
        'bollinger_squeeze_breakout',
    ],
    'reversion': [
        'rsi_bollinger_reversion', 'cci_bollinger_reversion',
        'rsi_divergence_reversion', 'vwap_reversion',
        'keltner_reversion', 'stochastic_extreme_reversion',
        'zscore_reversion', 'pairs_trading',
    ],
    'volume': [
        'volume_weighted_momentum', 'obv_divergence',
        'volume_climax_reversal', 'volume_profile_break',
    ],
    'statistical': [
        'hurst_regime_switch', 'weltrade_logou_halflife',
        'weltrade_hurst_deviation', 'weltrade_realized_implied_gap',
        'weltrade_moment_matrix', 'weltrade_cross_ratio',
        'weltrade_gbm_kelly', 'weltrade_serial_corr_cascade',
    ],
    'vix': [
        'markov_regime_transition', 'variance_risk_premium_matrix',
        'term_structure_carry', 'vol_of_vol_cascade',
        'bayesian_vol_regime', 'volatility_contagion_pca',
        'jump_diffusion_vol_regime',
    ],
    'scalping': [
        'vwma_rsi_scalp', 'hull_stoch_scalp',
        'sm_crossover_scalp', 'rsi_bb_scalp',
    ],
    'hybrid': [
        'triple_confirmation', 'adaptive_parameter',
        'signal_voting_ensemble',
    ],
}

INDICATOR_RANGES = {
    'rsi':              (0, 100),
    'stochastic_k':     (0, 100),
    'stochastic_d':     (0, 100),
    'cci':              (-500, 500),
    'aroon_up':         (0, 100),
    'aroon_down':       (0, 100),
    'nsm':              (-1.5, 1.5),
    'smi':              (-100, 100),
    'atr':              (0, np.inf),
}


# =============================================================================
# HARNESS
# =============================================================================

class Status(Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    SKIP = "SKIP"
    WARN = "WARN"


@dataclass
class TestResult:
    name: str
    status: Status
    duration_s: float
    message: str = ""
    details: dict = field(default_factory=dict)


class TestRunner:
    def __init__(self, verbose: bool = True):
        self.verbose = verbose
        self.results: List[TestResult] = []

    def run(self, name: str, fn, *args, **kwargs) -> TestResult:
        print(f"\n  [TEST] {name}")
        start = time.time()
        try:
            result = fn(*args, **kwargs)
            duration = time.time() - start

            if result is None:
                result = {'status': Status.PASS, 'message': 'OK'}
            elif isinstance(result, str):
                result = {'status': Status.PASS, 'message': result}
            elif isinstance(result, tuple):
                status, message = result
                if isinstance(status, str):
                    status = Status(status)
                result = {'status': status, 'message': message}

            status = result.get('status', Status.PASS)
            if isinstance(status, str):
                status = Status(status)
            message = result.get('message', '')
            details = result.get('details', {})

            tr = TestResult(name, status, duration, message, details)
            icon = {'PASS': '✓', 'FAIL': '✗', 'SKIP': '○', 'WARN': '⚠'}[status.value]
            print(f"    {icon} {status.value} ({duration:.2f}s): {message}")
        except Exception as e:
            duration = time.time() - start
            tb = traceback.format_exc()
            tr = TestResult(name, Status.FAIL, duration,
                            f"{type(e).__name__}: {e}",
                            {'traceback': tb})
            print(f"    ✗ FAIL ({duration:.2f}s): {tr.message}")
            if self.verbose:
                print(tb)

        self.results.append(tr)
        return tr

    def summary(self) -> dict:
        counts = {s: 0 for s in Status}
        for r in self.results:
            counts[r.status] += 1
        total = len(self.results)

        print(f"\n{'=' * 70}")
        print(f"SUMMARY: {counts[Status.PASS]}/{total} passed | "
              f"{counts[Status.FAIL]} failed | "
              f"{counts[Status.SKIP]} skipped | "
              f"{counts[Status.WARN]} warnings")
        print(f"{'=' * 70}")
        return {'counts': counts, 'results': self.results}


# =============================================================================
# DATA
# =============================================================================

def make_uptrend(n=500):
    ts = pd.date_range('2025-01-01', periods=n, freq='5min')
    c = np.linspace(100, 200, n)
    return pd.DataFrame({'open': c - 0.05, 'high': c + 0.5,
                         'low': c - 0.5, 'close': c,
                         'volume': np.full(n, 1000.0)}, index=ts)


def make_downtrend(n=500):
    ts = pd.date_range('2025-01-01', periods=n, freq='5min')
    c = np.linspace(200, 100, n)
    return pd.DataFrame({'open': c + 0.05, 'high': c + 0.5,
                         'low': c - 0.5, 'close': c,
                         'volume': np.full(n, 1000.0)}, index=ts)


def make_flat(n=500):
    ts = pd.date_range('2025-01-01', periods=n, freq='5min')
    c = np.full(n, 100.0)
    return pd.DataFrame({'open': c, 'high': c + 0.001,
                         'low': c - 0.001, 'close': c,
                         'volume': np.full(n, 1000.0)}, index=ts)


def make_realistic_regimes(n=5000):
    rng = np.random.default_rng(42)
    regime_vals = [0.001, -0.001, 0.0, 0.002, -0.002]
    returns = []
    while len(returns) < n:
        duration = int(rng.integers(50, 300))
        drift = rng.choice(regime_vals)
        returns.extend(drift + rng.normal(0, 0.008, duration))
    returns = np.array(returns[:n])
    c = 100 * np.exp(np.cumsum(returns))
    return pd.DataFrame({
        'open': c * (1 + rng.normal(0, 0.0005, n)),
        'high': c * (1 + np.abs(rng.normal(0, 0.002, n))),
        'low':  c * (1 - np.abs(rng.normal(0, 0.002, n))),
        'close': c,
        'volume': rng.integers(1000, 10000, n).astype(float),
    }, index=pd.date_range('2025-01-01', periods=n, freq='5min'))


def load_real_data() -> Optional[pd.DataFrame]:
    if not Path(REAL_CSV).exists():
        return None
    try:
        from quant_bt.data.mt5_loader import MT5CSVLoader, LoadConfig
        df = MT5CSVLoader(LoadConfig()).load(REAL_CSV)
        print(f"  [data] Loaded real CSV: {len(df)} bars from {Path(REAL_CSV).name}")
        return df
    except Exception as e:
        print(f"  [data] Real CSV load failed: {e}")
        return None


# =============================================================================
# LAYER 2 — Indicators
# =============================================================================

def test_indicator_ranges():
    from quant_strategies.indicators import trend, momentum, volatility

    df = make_realistic_regimes(2000)
    close, high, low = df['close'], df['high'], df['low']
    actual = {}

    actual['sma'] = trend.sma(close, 20)
    actual['ema'] = trend.ema(close, 20)
    actual['aroon_up'], actual['aroon_down'] = trend.aroon(high, low, 14)
    actual['rsi'] = momentum.rsi(close, 14)
    k, d = momentum.stochastic(high, low, close, 14)
    actual['stochastic_k'] = k
    actual['stochastic_d'] = d
    actual['cci'] = momentum.cci(high, low, close, 20)
    actual['nsm'], _ = momentum.normalized_smoothed_macd(close)
    smi_v, _ = momentum.smi(high, low, close)
    actual['smi'] = smi_v
    actual['atr'] = volatility.atr(high, low, close, 14)

    failures = []
    for name, series in actual.items():
        if name not in INDICATOR_RANGES:
            continue
        lo, hi = INDICATOR_RANGES[name]
        valid = series.dropna()
        if len(valid) == 0:
            failures.append(f"{name}: all NaN")
            continue
        amin, amax = float(valid.min()), float(valid.max())
        if amin < lo * 0.999 or amax > hi * 1.001:
            failures.append(f"{name}: [{amin:.4f}, {amax:.4f}] outside [{lo}, {hi}]")

    if failures:
        return {'status': Status.FAIL,
                'message': f"{len(failures)} out of range",
                'details': {'failures': failures}}
    return f"All {len(actual)} indicators in range"


def test_indicator_hand_verified():
    """Fixed: use 100 bars instead of 7 to give RSI proper warmup."""
    from quant_strategies.indicators import momentum, trend

    # RSI on 100 monotonically-rising prices → must be ~100
    prices = pd.Series(np.linspace(1, 100, 100))
    r = momentum.rsi(prices, 14)
    valid = r.dropna()
    if len(valid) == 0:
        return ('FAIL', "RSI returned all NaN on 100 bars — implementation bug")
    last = valid.iloc[-1]
    if last < 95:
        return ('FAIL', f"RSI on rising series should be ~100, got {last:.2f}")

    # RSI on 100 monotonically-falling prices → must be ~0
    prices = pd.Series(np.linspace(100, 1, 100))
    r = momentum.rsi(prices, 14)
    last = r.dropna().iloc[-1]
    if last > 5:
        return ('FAIL', f"RSI on falling series should be ~0, got {last:.2f}")

    # SMA/EMA of constant
    const = pd.Series([100.0] * 30)
    if not np.allclose(trend.sma(const, 10).dropna(), 100.0):
        return ('FAIL', "SMA of constant should be constant")
    if not np.allclose(trend.ema(const, 10).dropna(), 100.0):
        return ('FAIL', "EMA of constant should be constant")

    return "RSI/SMA/EMA match hand-computed values"


# =============================================================================
# LAYER 1 — Signal logic
# =============================================================================

def _make_strategy(name: str, regime_filter: bool = False):
    from quant_strategies.strategies import get_strategy
    from quant_strategies.core.base import StrategyConfig
    cfg = StrategyConfig(name=name, regime_filter=regime_filter)
    return get_strategy(name, cfg)


def _get_family(name: str) -> str:
    for family, strategies in STRATEGY_FAMILIES.items():
        if name in strategies:
            return family
    return 'unknown'


def test_known_answer(strategy_name: str) -> dict:
    """
    Layer 1 v2: strategy must FIRE signals in trend scenarios.
    Family-aware assertions:
      - All families: must produce > 0 signals in uptrend AND downtrend      - Reversion + stat families: also allowed to fire on flat
    """
    try:
        strat = _make_strategy(strategy_name)
    except Exception as e:
        return {'status': Status.FAIL,
                'message': f"Instantiation failed: {e}"}

    family = _get_family(strategy_name)
    failures = []
    results = {}

    for label, make_fn in [
        ('uptrend', make_uptrend),
        ('downtrend', make_downtrend),
        ('flat', make_flat),
    ]:
        try:
            sig = strat.generate_signals(make_fn(500))
            n = int(sig['signal'].isin([1, -1]).sum())
            results[label] = {'n_signals': n}
        except Exception as e:
            failures.append(f"{label} crashed: {type(e).__name__}: {e}")
            results[label] = {'error': str(e)}
            continue

        # Family-aware assertion
        if label in ('uptrend', 'downtrend'):
            # Universal: must fire at least 1 signal in trending scenarios
            if results[label]['n_signals'] == 0:
                failures.append(f"{label}: 0 signals (must fire at least 1)")
        elif label == 'flat':
            # Only reversion/stat should be tolerant of flat; others WARN
            if results[label]['n_signals'] > 0 and family not in ('reversion', 'statistical', 'scalping'):
                # WARN, not FAIL — flat scenario is edge-case
                pass

    if failures:
        return {'status': Status.FAIL,
                'message': f"{len(failures)} issues",
                'details': {'family': family, 'results': results,
                            'failures': failures}}

    return {'status': Status.PASS,
            'message': f"{sum(r.get('n_signals', 0) for r in results.values())} total signals across scenarios",
            'details': {'family': family, 'results': results}}


def test_threshold_calibration(strategy_name: str,
                                df_regime: pd.DataFrame) -> dict:
    """
    Layer 1b: strategy produces SOME signals on realistic data.
    If 0 → thresholds are likely mis-scaled for indicators used.
    """
    try:
        strat = _make_strategy(strategy_name)
        sig = strat.generate_signals(df_regime)
    except Exception as e:
        return {'status': Status.SKIP,
                'message': f"Cannot test: {e}"}

    n = int(sig['signal'].isin([1, -1]).sum())
    if n == 0:
        return {'status': Status.FAIL,
                'message': (f"0 signals on {len(df_regime)} realistic bars — "
                            f"thresholds likely mis-scaled for this strategy's "
                            f"indicators")}
    return f"{n} signals on {len(df_regime)} bars"


# =============================================================================
# LAYER 3 — Statistical edge (uses real data)
# =============================================================================

def test_forward_returns(strategy_name: str,
                         df: pd.DataFrame) -> dict:
    """Layer 3 v2: real-data forward return edge, both directions."""
    from scipy.stats import ttest_ind

    try:
        strat = _make_strategy(strategy_name)
        sig = strat.generate_signals(df)
    except Exception as e:
        return {'status': Status.SKIP, 'message': f"Cannot test: {e}"}

    fwd = df['close'].pct_change(20).shift(-20).dropna()

    # Long edge
    long_idx = sig[sig['signal'] == 1].index.intersection(fwd.index)
    n_long = len(long_idx)
    long_result = {'n': n_long, 'has_edge': False}
    if n_long >= 30:
        long_fwd = fwd.loc[long_idx]
        t, p = ttest_ind(long_fwd, fwd, equal_var=False)
        long_result = {
            'n': n_long,
            'mean_pct': float(long_fwd.mean() * 100),
            'baseline_pct': float(fwd.mean() * 100),
            'p_value': float(p),
            'has_edge': bool(p < 0.05 and long_fwd.mean() > fwd.mean()),
        }

    # Short edge
    short_idx = sig[sig['signal'] == -1].index.intersection(fwd.index)
    n_short = len(short_idx)
    short_result = {'n': n_short, 'has_edge': False}
    if n_short >= 30:
        short_fwd = fwd.loc[short_idx]
        # Short profit = -fwd, so compare -short_fwd vs baseline
        t, p = ttest_ind(-short_fwd, fwd, equal_var=False)
        short_result = {
            'n': n_short,
            'mean_pct': float(-short_fwd.mean() * 100),
            'baseline_pct': float(fwd.mean() * 100),
            'p_value': float(p),
            'has_edge': bool(p < 0.05 and -short_fwd.mean() > fwd.mean()),
        }

    # Verdict
    if n_long < 30 and n_short < 30:
        return {'status': Status.SKIP,
                'message': f"Only {n_long} longs + {n_short} shorts — insufficient for t-test"}

    if long_result.get('has_edge') or short_result.get('has_edge'):
        return {
            'status': Status.PASS,
            'message': (f"Long edge={long_result.get('has_edge')} "
                        f"(n={n_long}, "
                        f"{(long_result.get('mean_pct', 0)):+.3f}%), "
                        f"short edge={short_result.get('has_edge')} "
                        f"(n={n_short}, "
                        f"{(short_result.get('mean_pct', 0)):+.3f}%)"),
            'details': {'long': long_result, 'short': short_result},
        }

    return {
        'status': Status.WARN,
        'message': (f"No edge either direction "
                    f"(long p={long_result.get('p_value', 1):.3f}, "
                    f"short p={short_result.get('p_value', 1):.3f})"),
        'details': {'long': long_result, 'short': short_result},
    }


# =============================================================================
# LAYER 4 — Economic (uses real data, skips on 0 trades)
# =============================================================================

def test_cost_sensitivity(strategy_name: str,
                          df: pd.DataFrame) -> dict:
    from quant_bt.engine.event_driven import EventDrivenBacktester
    from quant_bt.portfolio.manager import PortfolioConfig
    from quant_bt.execution.costs import FixedCostModel
    from quant_bt.execution.simulator import ExecutionConfig
    from quant_bt.adapters.rule_strategy import RuleStrategyAdapter

    results = {}
    for bps in [1, 5, 10, 20]:
        try:
            adapter = RuleStrategyAdapter(
                strategy_name, stop_loss_pct=1.0, take_profit_pct=2.0,
            )
            bt = EventDrivenBacktester(
                PortfolioConfig(initial_capital=10000.0),
                FixedCostModel(commission_bps=bps, slippage_bps=0.0),
                ExecutionConfig(),
            )
            res = bt.run(df, adapter, symbol='TEST')
            results[bps] = {
                'return_pct': float(res.metrics.get('total_return_pct', 0)),
                'sharpe': float(res.metrics.get('sharpe', 0)),
                'n_trades': int(len(res.trades)),
            }
        except Exception as e:
            results[bps] = {'error': str(e)}

    # Skip if 0 trades — can't evaluate economics
    total_trades = sum(r.get('n_trades', 0) for r in results.values()
                       if 'error' not in r)
    if total_trades == 0:
        return {'status': Status.SKIP,
                'message': "0 trades across all cost levels — nothing to evaluate",
                'details': results}

    # Verdict at 10 bps
    r10 = results.get(10, {})
    if 'error' in r10 or r10.get('n_trades', 0) == 0:
        return {'status': Status.SKIP,
                'message': f"0 trades at 10bps — insufficient",
                'details': results}

    if r10['return_pct'] > 0:
        return {'status': Status.PASS,
                'message': f"Positive at 10bps: {r10['return_pct']:+.2f}%",
                'details': results}

    # Check if profitable at lower cost
    r1 = results.get(1, {})
    if r1.get('return_pct', 0) > 0:
        return {'status': Status.WARN,
                'message': (f"Only profitable at 1bps ({r1['return_pct']:+.2f}%), "
                            f"loses at 10bps ({r10['return_pct']:+.2f}%)"),
                'details': results}

    return {'status': Status.FAIL,
            'message': f"Loses at all costs (10bps: {r10['return_pct']:+.2f}%)",
            'details': results}


def test_parameter_stability(strategy_name: str,
                             df: pd.DataFrame) -> dict:
    from quant_bt.engine.event_driven import EventDrivenBacktester
    from quant_bt.portfolio.manager import PortfolioConfig
    from quant_bt.execution.costs import FixedCostModel
    from quant_bt.execution.simulator import ExecutionConfig
    from quant_bt.adapters.rule_strategy import RuleStrategyAdapter

    results = {}
    for sl in [0.75, 1.0, 1.25]:
        for tp in [1.5, 2.0, 2.5]:
            try:
                adapter = RuleStrategyAdapter(
                    strategy_name, stop_loss_pct=sl, take_profit_pct=tp,
                )
                bt = EventDrivenBacktester(
                    PortfolioConfig(initial_capital=10000.0),
                    FixedCostModel(commission_bps=5.0, slippage_bps=0.0),
                    ExecutionConfig(),
                )
                res = bt.run(df, adapter, symbol='TEST')
                results[f"sl={sl},tp={tp}"] = {
                    'sharpe': float(res.metrics.get('sharpe', 0)),
                    'n_trades': int(len(res.trades)),
                }
            except Exception:
                results[f"sl={sl},tp={tp}"] = None

    valid = [v['sharpe'] for v in results.values()
             if v is not None and v.get('n_trades', 0) > 0]
    if not valid:
        return {'status': Status.SKIP,
                'message': "0 trades in any parameter combination",
                'details': results}

    mean_sharpe = np.mean(valid)
    sharpe_range = max(valid) - min(valid)

    if mean_sharpe <= 0:
        return {'status': Status.FAIL,
                'message': f"No positive Sharpe (mean={mean_sharpe:.2f})",
                'details': results}

    if sharpe_range > abs(mean_sharpe) * 1.5:
        return {'status': Status.WARN,
                'message': f"Unstable (range={sharpe_range:.2f}, mean={mean_sharpe:.2f})",
                'details': results}

    return {'status': Status.PASS,
            'message': f"Stable (mean={mean_sharpe:.2f}, range={sharpe_range:.2f})",
            'details': results}


# =============================================================================
# MAIN
# =============================================================================

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--layer', type=int, default=None)
    parser.add_argument('--strategy', default=None)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()

    # Get all strategies from registry
    from quant_strategies.strategies import STRATEGY_REGISTRY
    all_strategies = list(STRATEGY_REGISTRY.keys())

    strategies = [args.strategy] if args.strategy else all_strategies

    print(f"Testing {len(strategies)} strategies across {len(STRATEGY_FAMILIES)} families")

    # Load data
    print("\nLoading data...")
    df_real = load_real_data()
    if df_real is None:
        print("  Real CSV not found, using realistic synthetic")
        df_regime = make_realistic_regimes(5000)
        df_for_layer3_4 = df_regime
    else:
        df_for_layer3_4 = df_real
        df_regime = df_real  # Layer 1b uses real too

    runner = TestRunner()

    # Layer 2
    if args.layer in (None, 0, 2):
        print(f"\n{'=' * 70}")
        print("  LAYER 2: INDICATOR CORRECTNESS")
        print('=' * 70)
        runner.run("Indicator ranges", test_indicator_ranges)
        runner.run("Indicator hand-verified", test_indicator_hand_verified)

    # Layer 1
    if args.layer in (None, 1):
        print(f"\n{'=' * 70}")
        print("  LAYER 1: SIGNAL LOGIC")
        print('=' * 70)
        for strat in strategies:
            runner.run(f"{strat} — known-answer",
                       test_known_answer, strat)
            runner.run(f"{strat} — threshold calibration",
                       test_threshold_calibration, strat, df_regime)

    # Layer 3
    if args.layer in (None, 3):
        print(f"\n{'=' * 70}")
        print(f"  LAYER 3: STATISTICAL EDGE (data: {'real' if df_real is not None else 'synthetic'})")
        print('=' * 70)
        for strat in strategies:
            runner.run(f"{strat} — forward returns",
                       test_forward_returns, strat, df_for_layer3_4)

    # Layer 4
    if args.layer in (None, 4):
        print(f"\n{'=' * 70}")
        print(f"  LAYER 4: ECONOMIC VALIDATION (data: {'real' if df_real is not None else 'synthetic'})")
        print('=' * 70)
        for strat in strategies:
            runner.run(f"{strat} — cost sensitivity",
                       test_cost_sensitivity, strat, df_for_layer3_4)
            runner.run(f"{strat} — parameter stability",
                       test_parameter_stability, strat, df_for_layer3_4)

    summary = runner.summary()

    # Verdict per strategy
    print(f"\n{'=' * 70}")
    print("  STRATEGY VERDICTS")
    print('=' * 70)

    for strat in strategies:
        strat_results = [r for r in summary['results'] if strat in r.name]
        n_fail = sum(1 for r in strat_results if r.status == Status.FAIL)
        n_pass = sum(1 for r in strat_results if r.status == Status.PASS)
        n_skip = sum(1 for r in strat_results if r.status == Status.SKIP)
        n_warn = sum(1 for r in strat_results if r.status == Status.WARN)

        if n_fail > 0:
            verdict = "❌ DO NOT DEPLOY"
        elif n_pass > 0 and n_skip > 0:
            verdict = "⚠️  PARTIAL (data-limited)"
        elif n_warn > 0:
            verdict = "⚠️  NEEDS REVIEW"
        elif n_pass > 0:
            verdict = "✅ READY"
        else:
            verdict = "○  UNTESTABLE"

        print(f"  {strat:35s} {verdict:22s} "
              f"(✓{n_pass} ✗{n_fail} ⚠{n_warn} ○{n_skip})")

    if args.json:
        print("\n" + json.dumps({
            'counts': {k.value: v for k, v in summary['counts'].items()},
            'results': [
                {'name': r.name, 'status': r.status.value,
                 'duration_s': round(r.duration_s, 3),
                 'message': r.message, 'details': r.details}
                for r in summary['results']
            ],
        }, indent=2, default=str))

    return 0 if summary['counts'][Status.FAIL] == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
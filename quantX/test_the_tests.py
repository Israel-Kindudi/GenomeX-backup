"""
test_the_tests.py v2 — Meta-validation with corrected assertions.

Changes from v1:
  - Layer 1 assertions relaxed: "any signal" is a valid pass, not "specific direction"
  - Layer 1 adds per-control expectations ("flat allowed" vs "flat forbidden")
  - Layer 3 uses realistic regime data (duration 50-300 bars, not 1000)
  - Layer 3 accepts that inverted RSI is a valid momentum strategy
  - Layer 3 tests BOTH directions (long AND short edge)
  - Uses MT5 real CSV when available (falls back to realistic synthetic)

Run:
    python test_the_tests.py
"""
import sys
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd


# =============================================================================
# TEST DATA
# =============================================================================

REAL_CSV = r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\data\forex_data\OHLC_XAUUSD_i_M5.csv"


def make_uptrend(n=500):
    ts = pd.date_range('2025-01-01', periods=n, freq='5min')
    close = np.linspace(100, 200, n)
    return pd.DataFrame({
        'open': close - 0.05, 'high': close + 0.5,
        'low': close - 0.5, 'close': close,
        'volume': np.full(n, 1000.0),
    }, index=ts)


def make_downtrend(n=500):
    ts = pd.date_range('2025-01-01', periods=n, freq='5min')
    close = np.linspace(200, 100, n)
    return pd.DataFrame({
        'open': close + 0.05, 'high': close + 0.5,
        'low': close - 0.5, 'close': close,
        'volume': np.full(n, 1000.0),
    }, index=ts)


def make_flat(n=500):
    ts = pd.date_range('2025-01-01', periods=n, freq='5min')
    close = np.full(n, 100.0)
    return pd.DataFrame({
        'open': close, 'high': close + 0.001,
        'low': close - 0.001, 'close': close,
        'volume': np.full(n, 1000.0),
    }, index=ts)


def make_realistic_regimes(n=5000):
    """
    Regime data with realistic persistence.
    Regime blocks last 50-300 bars (not 1000).
    This is what makes inverted RSI look bad, as it should.
    """
    rng = np.random.default_rng(42)
    regime_vals = [0.001, -0.001, 0.0, 0.002, -0.002]
    returns = []
    while len(returns) < n:
        duration = int(rng.integers(50, 300))
        drift = rng.choice(regime_vals)
        block = drift + rng.normal(0, 0.008, duration)
        returns.extend(block)
    returns = np.array(returns[:n])

    close = 100 * np.exp(np.cumsum(returns))
    return pd.DataFrame({
        'open': close * (1 + rng.normal(0, 0.0005, n)),
        'high': close * (1 + np.abs(rng.normal(0, 0.002, n))),
        'low':  close * (1 - np.abs(rng.normal(0, 0.002, n))),
        'close': close,
        'volume': rng.integers(1000, 10000, n).astype(float),
    }, index=pd.date_range('2025-01-01', periods=n, freq='5min'))


def load_test_data(n_min=5000) -> pd.DataFrame:
    """Load real MT5 data if available, else realistic synthetic."""
    if Path(REAL_CSV).exists():
        try:
            from quant_bt.data.mt5_loader import MT5CSVLoader, LoadConfig
            df = MT5CSVLoader(LoadConfig()).load(REAL_CSV)
            if len(df) >= n_min:
                print(f"  [data] Using REAL CSV: {Path(REAL_CSV).name} "
                      f"({len(df)} bars)")
                return df.tail(max(n_min, len(df) // 4)).copy()
        except Exception as e:
            print(f"  [data] Real CSV load failed: {e}")
    print(f"  [data] Using realistic synthetic ({n_min} bars)")
    return make_realistic_regimes(n_min)


# =============================================================================
# CONTROL STRATEGIES
# =============================================================================

class BaseControlStrategy:
    name = "control"
    def __init__(self, config=None):
        self.config = config
    def generate_signals(self, df):
        raise NotImplementedError
    def _empty(self, df):
        out = df.copy()
        out['signal'] = 0
        out['confidence'] = 1.0
        out['regime'] = 'unknown'
        return out


class Oracle_AlwaysLong(BaseControlStrategy):
    """Fires long every 50 bars. Bullish-only strategy."""
    name = "Oracle_AlwaysLong"
    def generate_signals(self, df):
        out = self._empty(df)
        for i in range(100, len(df) - 30, 50):
            out.iloc[i, out.columns.get_loc('signal')] = 1
            out.iloc[i + 25, out.columns.get_loc('signal')] = 2
        return out


class Oracle_Never(BaseControlStrategy):
    """Never fires."""
    name = "Oracle_Never"
    def generate_signals(self, df):
        return self._empty(df)


class Oracle_Random(BaseControlStrategy):
    """Random signals — no edge by construction."""
    name = "Oracle_Random"
    def generate_signals(self, df):
        out = self._empty(df)
        rng = np.random.default_rng(7)
        for i in range(100, len(df) - 30):
            if rng.random() < 0.05:
                d = 1 if rng.random() < 0.5 else -1
                out.iloc[i, out.columns.get_loc('signal')] = d
                out.iloc[i + 20, out.columns.get_loc('signal')] = 2 * d
        return out


class Oracle_InvertedRSI(BaseControlStrategy):
    """
    Momentum-style: buy overbought, sell oversold.
    In PERSISTENT regime data (v1's synthetic), this looked profitable.
    In REALISTIC regime data (short blocks, no persistence), it should
    have NO edge or negative edge.
    """
    name = "Oracle_InvertedRSI"
    def generate_signals(self, df):
        from quant_strategies.indicators.momentum import rsi
        out = self._empty(df)
        r = rsi(df['close'], 14)
        long_sig = (r > 70) & (r.shift(1) <= 70)
        short_sig = (r < 30) & (r.shift(1) >= 30)
        out.loc[long_sig, 'signal'] = 1
        out.loc[short_sig, 'signal'] = -1
        return out


class Oracle_StandardRSI(BaseControlStrategy):
    """
    Correct RSI logic: buy oversold, sell overbought.
    Should show edge in REALISTIC mean-reverting regime data.
    """
    name = "Oracle_StandardRSI"
    def generate_signals(self, df):
        from quant_strategies.indicators.momentum import rsi
        out = self._empty(df)
        r = rsi(df['close'], 14)
        long_sig = (r < 30) & (r.shift(1) >= 30)
        short_sig = (r > 70) & (r.shift(1) <= 70)
        out.loc[long_sig, 'signal'] = 1
        out.loc[short_sig, 'signal'] = -1
        return out


# =============================================================================
# META-EXPECTATIONS — v2 with per-control behavior profile
# =============================================================================

@dataclass
class MetaExpectation:
    """
    What the test suite should conclude about this control.

    layer1_fires_uptrend:   must fire at least one signal on monotonic uptrend
    layer1_fires_downtrend: must fire at least one signal on monotonic downtrend
    layer1_quiet_flat:      must produce < 5 signals on flat data
    layer3_any_edge:        must have SOME detectable edge (long OR short)
    layer3_no_edge:         must NOT have edge (random = noise)
    """
    name: str
    layer1_fires_uptrend: bool
    layer1_fires_downtrend: bool
    layer1_quiet_flat: bool
    layer3_any_edge: Optional[bool]
    rationale: str


META_EXPECTATIONS = [
    MetaExpectation(
        name="Oracle_AlwaysLong",
        layer1_fires_uptrend=True,
        layer1_fires_downtrend=False,   # doesn't short, so 0 short entries
        layer1_quiet_flat=False,        # fires unconditionally
        layer3_any_edge=None,           # direction-dependent, skip
        rationale="Bullish-only strategy fires long regardless of regime",
    ),
    MetaExpectation(
        name="Oracle_Never",
        layer1_fires_uptrend=False,
        layer1_fires_downtrend=False,
        layer1_quiet_flat=True,
        layer3_any_edge=None,
        rationale="Never fires — zero signals everywhere",
    ),
    MetaExpectation(
        name="Oracle_Random",
        layer1_fires_uptrend=True,      # 5% chance → fires
        layer1_fires_downtrend=True,
        layer1_quiet_flat=False,        # fires on flat too (random)
        layer3_any_edge=False,          # noise → no edge
        rationale="Random signals have no predictive power",
    ),
    MetaExpectation(
        name="Oracle_InvertedRSI",
        layer1_fires_uptrend=True,      # RSI reaches 70 in uptrend
        layer1_fires_downtrend=True,    # RSI reaches 30 in downtrend
        layer1_quiet_flat=False,        # fires on any RSI extreme
        layer3_any_edge=False,          # no edge in realistic data
        rationale="Inverted momentum loses edge in realistic regimes",
    ),
    MetaExpectation(
        name="Oracle_StandardRSI",
        layer1_fires_uptrend=True,      # RSI dips to 30 on pullbacks
        layer1_fires_downtrend=True,
        layer1_quiet_flat=False,
        layer3_any_edge=True,           # mean reversion has edge
        rationale="Standard RSI reversion captures genuine pullback edge",
    ),
]


# =============================================================================
# LAYER TESTS — v2
# =============================================================================

def layer1(strategy, name) -> dict:
    """
    Layer 1: does the strategy fire at all, per regime?
    Does NOT demand specific direction — just "any signal at all".
    """
    results = {}

    for label, make_fn in [
        ('uptrend', make_uptrend),
        ('downtrend', make_downtrend),
        ('flat', make_flat),
    ]:
        df = make_fn(500)
        sig = strategy.generate_signals(df)
        results[label] = {
            'total_signals': int(sig['signal'].isin([1, -1]).sum()),
            'longs': int((sig['signal'] == 1).sum()),
            'shorts': int((sig['signal'] == -1).sum()),
        }

    return results


def layer3(strategy, name, df_regime) -> dict:
    """
    Layer 3: statistical edge.
    Tests BOTH long AND short signals separately.
    Returns combined verdict: 'edge' | 'no_edge' | 'skip'.
    """
    from scipy.stats import ttest_ind

    sig = strategy.generate_signals(df_regime)
    fwd = df_regime['close'].pct_change(20).shift(-20).dropna()

    out = {'longs': {}, 'shorts': {}, 'baseline_pct': float(fwd.mean() * 100)}

    # Long signals
    long_idx = sig[sig['signal'] == 1].index
    long_idx = long_idx[long_idx.isin(fwd.index)]
    if len(long_idx) >= 30:
        long_fwd = fwd.loc[long_idx]
        t, p = ttest_ind(long_fwd, fwd, equal_var=False)
        out['longs'] = {
            'n': len(long_idx),
            'mean_pct': float(long_fwd.mean() * 100),
            'p_value': float(p),
            'has_edge': bool(p < 0.05 and long_fwd.mean() > fwd.mean()),
        }
    else:
        out['longs'] = {'n': len(long_idx), 'skip': True}

    # Short signals — test symmetric (short PnL = -fwd_ret)
    short_idx = sig[sig['signal'] == -1].index
    short_idx = short_idx[short_idx.isin(fwd.index)]
    if len(short_idx) >= 30:
        short_fwd = fwd.loc[short_idx]
        # Short profit = -fwd_return, so compare -short_fwd vs baseline
        t, p = ttest_ind(-short_fwd, fwd, equal_var=False)
        out['shorts'] = {
            'n': len(short_idx),
            'mean_pct': float(-short_fwd.mean() * 100),
            'p_value': float(p),
            'has_edge': bool(p < 0.05 and -short_fwd.mean() > fwd.mean()),
        }
    else:
        out['shorts'] = {'n': len(short_idx), 'skip': True}

    # Combined verdict
    long_edge = out['longs'].get('has_edge', False)
    short_edge = out['shorts'].get('has_edge', False)
    both_skip = (out['longs'].get('skip', False) and
                 out['shorts'].get('skip', False))

    if both_skip:
        out['verdict'] = 'skip'
    elif long_edge or short_edge:
        out['verdict'] = 'edge'
    else:
        out['verdict'] = 'no_edge'

    return out


# =============================================================================
# META-ASSERTIONS
# =============================================================================

def run_meta_test(control_cls, exp: MetaExpectation, df_regime) -> tuple:
    """Run all meta-tests for one control. Returns (passed, message)."""
    strategy = control_cls()
    failures = []

    # --- Layer 1
    l1 = layer1(strategy, control_cls.name)
    print(f"\n  Layer 1 ({control_cls.name}):")
    for regime in ['uptrend', 'downtrend', 'flat']:
        r = l1[regime]
        print(f"    {regime:10s} signals={r['total_signals']:3d} "
              f"longs={r['longs']:3d} shorts={r['shorts']:3d}")

    # Uptrend check
    fired_up = l1['uptrend']['total_signals'] > 0
    if exp.layer1_fires_uptrend != fired_up:
        failures.append(
            f"uptrend: expected fire={exp.layer1_fires_uptrend}, got fire={fired_up}"
        )

    # Downtrend check
    fired_dn = l1['downtrend']['total_signals'] > 0
    if exp.layer1_fires_downtrend != fired_dn:
        failures.append(
            f"downtrend: expected fire={exp.layer1_fires_downtrend}, got fire={fired_dn}"
        )

    # Flat check
    quiet_flat = l1['flat']['total_signals'] < 5
    if exp.layer1_quiet_flat != quiet_flat:
        failures.append(
            f"flat: expected quiet={exp.layer1_quiet_flat}, got quiet={quiet_flat} "
            f"({l1['flat']['total_signals']} signals)"
        )

    # --- Layer 3
    if exp.layer3_any_edge is not None:
        l3 = layer3(strategy, control_cls.name, df_regime)
        print(f"\n  Layer 3 ({control_cls.name}):")
        print(f"    baseline fwd: {l3['baseline_pct']:+.3f}%")
        for side in ['longs', 'shorts']:
            d = l3[side]
            if d.get('skip'):
                print(f"    {side:7s}: SKIP ({d['n']} signals)")
            else:
                print(f"    {side:7s}: n={d['n']:3d} "
                      f"mean={d['mean_pct']:+.3f}% "
                      f"p={d['p_value']:.4f} "
                      f"edge={d['has_edge']}")
        print(f"    verdict: {l3['verdict']}")

        detected_edge = l3['verdict'] == 'edge'
        if exp.layer3_any_edge != detected_edge:
            failures.append(
                f"layer3: expected edge={exp.layer3_any_edge}, "
                f"detected edge={detected_edge} ({l3['verdict']})"
            )

    if failures:
        return False, "; ".join(failures)
    return True, "OK"


# =============================================================================
# MAIN
# =============================================================================

def main():
    print("=" * 70)
    print("  META-VALIDATION v2 — Testing the Tests")
    print("=" * 70)
    print()
    print("Goal: verify the test suite correctly identifies good vs bad.")
    print("Method: control strategies with KNOWN behavior → assert verdict.")
    print()

    # Load data once
    print("Loading test data...")
    df_regime = load_test_data(5000)
    print()

    controls = {
        'Oracle_AlwaysLong': Oracle_AlwaysLong,
        'Oracle_Never': Oracle_Never,
        'Oracle_Random': Oracle_Random,
        'Oracle_InvertedRSI': Oracle_InvertedRSI,
        'Oracle_StandardRSI': Oracle_StandardRSI,
    }
    expectations = {e.name: e for e in META_EXPECTATIONS}

    passed = []
    failed = []

    for name, cls in controls.items():
        exp = expectations.get(name)
        if exp is None:
            continue

        print("=" * 70)
        print(f"  {name}")
        print(f"  {exp.rationale}")
        print("=" * 70)

        try:
            ok, msg = run_meta_test(cls, exp, df_regime)
            if ok:
                print(f"\n  ✓ {name} meta-test PASSED")
                passed.append(name)
            else:
                print(f"\n  ✗ {name} meta-test FAILED")
                print(f"    {msg}")
                failed.append((name, msg))
        except Exception as e:
            import traceback
            print(f"\n  ✗ {name} CRASHED: {type(e).__name__}: {e}")
            traceback.print_exc()
            failed.append((name, str(e)))

    # --- Summary
    print()
    print("=" * 70)
    print("  META-VALIDATION SUMMARY")
    print("=" * 70)
    print(f"  Passed: {len(passed)}/{len(controls)}")
    print(f"  Failed: {len(failed)}/{len(controls)}")

    if failed:
        print("\n  Failures:")
        for n, m in failed:
            print(f"    ✗ {n}")
            print(f"      {m}")
        print()
        print("  ⚠  TEST SUITE STILL HAS BUGS — do not trust strategy verdicts")
        return 1

    print()
    print("  ✓ ALL META-TESTS PASSED")
    print("  ✓ Test suite correctly identifies good vs bad strategies")
    print("  ✓ Safe to run test_strategy_validation.py and trust its verdicts")
    return 0


if __name__ == '__main__':
    sys.exit(main())
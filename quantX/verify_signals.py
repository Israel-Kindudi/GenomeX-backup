"""
trace_zero_signals.py — Where do signals die?
"""
import pandas as pd
import numpy as np

CSV = r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\data\forex_data\OHLC_XAUUSD_i_M5.csv"

from quant_bt.data.mt5_loader import MT5CSVLoader, LoadConfig
df = MT5CSVLoader(LoadConfig()).load(CSV)
print(f"Loaded {len(df)} bars\n")

# ===== Test 1: With regime filter (default)
print("=" * 60)
print("TEST 1: regime_filter=True (default)")
print("=" * 60)

from quant_strategies.strategies import get_strategy
from quant_strategies.core.base import StrategyConfig

cfg1 = StrategyConfig(name='rsi_bollinger_reversion')
strat1 = get_strategy('rsi_bollinger_reversion', cfg1)
sig1 = strat1.generate_signals(df.copy())
print(f"Non-zero signals: {(sig1['signal'] != 0).sum()}")
print(f"Signal value counts:\n{sig1['signal'].value_counts().to_string()}\n")

# ===== Test 2: With regime filter OFF
print("=" * 60)
print("TEST 2: regime_filter=False")
print("=" * 60)

cfg2 = StrategyConfig(name='rsi_bollinger_reversion', regime_filter=False)
strat2 = get_strategy('rsi_bollinger_reversion', cfg2)
sig2 = strat2.generate_signals(df.copy())
print(f"Non-zero signals: {(sig2['signal'] != 0).sum()}")
print(f"Signal value counts:\n{sig2['signal'].value_counts().to_string()}\n")

# ===== Test 3: What regimes exist?
print("=" * 60)
print("TEST 3: Regime distribution")
print("=" * 60)

if 'regime' in sig1.columns:
    print(f"Regime counts:\n{sig1['regime'].value_counts().to_string()}")
    print()

# ===== Test 4: What's the config?
print("=" * 60)
print("TEST 4: Config")
print("=" * 60)
print(f"regime_filter: {cfg1.regime_filter}")
print(f"allowed_regimes: {cfg1.allowed_regimes}")
print(f"regime_lookback: {cfg1.regime_lookback}")
print()

# ===== Test 5: Raw strategy logic WITHOUT regime filter
print("=" * 60)
print("TEST 5: Compute RSI + BB directly")
print("=" * 60)

from quant_strategies.indicators.momentum import rsi
from quant_strategies.indicators.volatility import bollinger_bands

rsi_vals = rsi(df['close'], 4)
upper, mid, lower, _ = bollinger_bands(df['close'], 40, 2.0)

print(f"RSI-4 stats:")
print(f"  min: {rsi_vals.dropna().min():.2f}")
print(f"  max: {rsi_vals.dropna().max():.2f}")
print(f"  mean: {rsi_vals.dropna().mean():.2f}")
print(f"  oversold (<30) bars: {(rsi_vals < 30).sum()}")
print(f"  overbought (>70) bars: {(rsi_vals > 70).sum()}")
print()

print(f"BB(40,2) touch detection:")
print(f"  close <= lower: {(df['close'] <= lower).sum()}")
print(f"  close >= upper: {(df['close'] >= upper).sum()}")
print()

# Long entry: close <= lower AND rsi crosses above 30
rsi_cross_up = (rsi_vals > 30) & (rsi_vals.shift(1) <= 30)
long_entry_raw = (df['close'] <= lower) & rsi_cross_up
print(f"Raw long_entry condition: {long_entry_raw.sum()} bars")
print(f"  rsi_cross_up: {rsi_cross_up.sum()} bars")
print(f"  close<=lower: {(df['close'] <= lower).sum()} bars")
print(f"  both: {long_entry_raw.sum()} bars")

# ===== Test 6: RegimeDetector output
print()
print("=" * 60)
print("TEST 6: RegimeDetector direct call")
print("=" * 60)

from quant_strategies.core.regime import RegimeDetector, MarketRegime

detector = RegimeDetector(lookback=50)
regimes = detector.detect(df)
print(f"Regime distribution:")
print(regimes.value_counts().to_string())
print()

allowed = [r.value for r in cfg1.allowed_regimes]
print(f"Allowed regimes: {allowed}")
print()
mask = regimes.isin(cfg1.allowed_regimes)
print(f"Bars in allowed regimes: {mask.sum()} / {len(df)}")
print()

# ===== Test 7: Overlap analysis
print("=" * 60)
print("TEST 7: Do long entries fall in allowed regimes?")
print("=" * 60)

long_entry_series = long_entry_raw  # from test 5
n_entries = long_entry_series.sum()
if n_entries > 0:
    # Check how many long entries are in allowed regimes
    n_in_allowed = (long_entry_series & mask).sum()
    print(f"Long entries total: {n_entries}")
    print(f"Long entries in allowed regimes: {n_in_allowed}")
    print(f"Long entries BLOCKED by regime filter: {n_entries - n_in_allowed}")
    print()
    if n_in_allowed == 0:
        print("⚠ REGIME FILTER IS BLOCKING ALL ENTRIES")
        print("   → All entries happen in regimes like 'volatile' or 'quiet'")
        print("   → These are NOT in allowed_regimes list")
        print("   → FIX: add them to allowed_regimes, or disable regime filter")
    else:
        print(f"✓ {n_in_allowed} entries should survive the filter")
        print(f"   But the strategy still returns 0 — bug is elsewhere")
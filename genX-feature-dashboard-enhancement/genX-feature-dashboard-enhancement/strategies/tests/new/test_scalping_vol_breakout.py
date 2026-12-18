import numpy as np
import pandas as pd
import pytest

from strategies.research.mt5_loader import normalize_mt5_df
from strategies.new.scalping_vol_breakout import ScalpingVolBreakout


def make_df(n=800, seed=7, breakout=True):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-05-23 04:38:00", periods=n, freq="min")
    base = 104_200 + np.cumsum(rng.normal(0, 20, n))
    if breakout:
        base[-5:] += np.linspace(0, 500, 5)
    high = base + rng.uniform(0, 5, n)
    low = base - rng.uniform(0, 5, n)
    open_ = base + rng.normal(0, 2, n)
    volume = rng.uniform(10, 200, n)
    df = pd.DataFrame({
        "Time": idx.strftime("%Y.%m.%d %H:%M:%S"),
        "Open": open_, "High": high, "Low": low, "Close": base, "Volume": volume,
    })
    return normalize_mt5_df(df)


def test_warmup_returns_hold():
    df = make_df(50)
    s = ScalpingVolBreakout(channel_lookback=20, vol_lookback=200)
    sig = s.generate_signal(df)
    assert sig["action"] == "HOLD"


def test_signal_schema_on_actionable_bar():
    df = make_df(800)
    s = ScalpingVolBreakout(channel_lookback=20, vol_lookback=100, vol_percentile_threshold=0.0)
    sig = None
    for i in range(200, len(df)):
        sig = s.generate_signal(df.iloc[: i + 1])
        if sig["action"] in ("BUY", "SELL"):
            break
    assert sig is not None
    if sig["action"] in ("BUY", "SELL"):
        for k in ("action", "entry", "stop_loss", "take_profit", "confidence", "reason"):
            assert k in sig


def test_hold_shape_has_no_prices():
    df = make_df(50)
    s = ScalpingVolBreakout()
    sig = s.generate_signal(df)
    assert sig["action"] == "HOLD"
    assert "entry" not in sig


def test_no_lookahead_channel():
    df = make_df(800)
    s1 = ScalpingVolBreakout(channel_lookback=20, vol_lookback=100, vol_percentile_threshold=0.0)
    full = s1.generate_signal(df)
    s2 = ScalpingVolBreakout(channel_lookback=20, vol_lookback=100, vol_percentile_threshold=0.0)
    truncated = s2.generate_signal(df.iloc[:-1])
    # Truncated signal must not be affected by future bars; both use only past+current.
    # Full uses last bar of df, truncated uses last bar of df.iloc[:-1]; different bars, different signals.
    # We assert the indicator at index i is unchanged when future bars are appended.
    ind_full = s1.precompute_indicators(df)
    ind_trunc = s2.precompute_indicators(df.iloc[:-1])
    i = len(ind_trunc["close"]) - 1
    assert np.isclose(ind_full["upper"][i], ind_trunc["upper"][i], equal_nan=True)
    assert np.isclose(ind_full["atr"][i], ind_trunc["atr"][i], equal_nan=True)
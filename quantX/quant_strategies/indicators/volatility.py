# indicators/volatility.py
import pandas as pd
import numpy as np


def atr(high, low, close, period=14):
    tr = pd.concat([
        high - low,
        (high - close.shift()).abs(),
        (low - close.shift()).abs()
    ], axis=1).max(axis=1)
    return tr.ewm(alpha=1/period, adjust=False).mean()


def bollinger_bands(series, period=20, stdev=2.0):
    """Returns (upper, middle, lower, bandwidth)."""
    middle = series.rolling(period).mean()
    std = series.rolling(period).std()
    upper = middle + stdev * std
    lower = middle - stdev * std
    bandwidth = (upper - lower) / middle
    return upper, middle, lower, bandwidth


def vwap_bands(high, low, close, volume, period=20, mult=1.5):
    """VWAP with standard deviation bands."""
    tp = (high + low + close) / 3
    vwap = (tp * volume).rolling(period).sum() / volume.rolling(period).sum()
    
    # Variance
    variance = ((tp - vwap) ** 2 * volume).rolling(period).sum() / volume.rolling(period).sum()
    std = np.sqrt(variance)
    
    upper = vwap + mult * std
    lower = vwap - mult * std
    return upper, vwap, lower
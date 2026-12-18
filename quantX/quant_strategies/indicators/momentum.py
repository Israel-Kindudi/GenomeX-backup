# indicators/momentum.py
import pandas as pd
import numpy as np


def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/period, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def macd(series, fast=12, slow=26, signal=9):
    """Returns (macd_line, signal_line, histogram)."""
    ema_fast = series.ewm(span=fast, adjust=False).mean()
    ema_slow = series.ewm(span=slow, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    histogram = macd_line - signal_line
    return macd_line, signal_line, histogram


def normalized_smoothed_macd(series, fast=12, slow=26, signal=9, norm_period=100):
    """Normalized Smoothed MACD - scales to [-1, 1] range."""
    macd_line, signal_line, _ = macd(series, fast, slow, signal)
    macd_smooth = macd_line.ewm(span=signal, adjust=False).mean()
    
    # Normalize by rolling max absolute value
    norm_factor = macd_smooth.abs().rolling(norm_period).max()
    normalized = macd_smooth / norm_factor.replace(0, np.nan)
    norm_signal = signal_line / norm_factor.replace(0, np.nan)
    
    return normalized, norm_signal


def stochastic(high, low, close, k_period=14, k_smooth=3, d_smooth=3):
    """Returns (%K, %D)."""
    lowest = low.rolling(k_period).min()
    highest = high.rolling(k_period).max()
    k_raw = 100 * (close - lowest) / (highest - lowest).replace(0, np.nan)
    k = k_raw.rolling(k_smooth).mean()
    d = k.rolling(d_smooth).mean()
    return k, d


def stochastic_rsi(series, rsi_period=14, stoch_period=14, k_smooth=3, d_smooth=3):
    """Stochastic RSI."""
    rsi_vals = rsi(series, rsi_period)
    lowest = rsi_vals.rolling(stoch_period).min()
    highest = rsi_vals.rolling(stoch_period).max()
    stoch = 100 * (rsi_vals - lowest) / (highest - lowest).replace(0, np.nan)
    k = stoch.rolling(k_smooth).mean()
    d = k.rolling(d_smooth).mean()
    return k, d


def qqe(series, rsi_period=14, smooth=5, factor=4.236):
    """
    Quantitative Qualitative Estimation.
    Returns (fast_line, slow_line).
    """
    rsi_vals = rsi(series, rsi_period)
    rsi_smooth = rsi_vals.ewm(span=smooth, adjust=False).mean()
    
    # ATR of RSI
    atr_rsi = rsi_smooth.diff().abs().ewm(alpha=1/smooth, adjust=False).mean()
    wilders = atr_rsi.ewm(alpha=1/(smooth*2-1), adjust=False).mean() * factor
    
    fast = rsi_smooth.copy()
    slow = rsi_smooth.copy()
    
    for i in range(1, len(rsi_smooth)):
        if rsi_smooth.iloc[i] > slow.iloc[i-1] and rsi_smooth.iloc[i-1] > slow.iloc[i-1]:
            fast.iloc[i] = max(slow.iloc[i-1], rsi_smooth.iloc[i] - wilders.iloc[i])
        elif rsi_smooth.iloc[i] < slow.iloc[i-1] and rsi_smooth.iloc[i-1] < slow.iloc[i-1]:
            fast.iloc[i] = min(slow.iloc[i-1], rsi_smooth.iloc[i] + wilders.iloc[i])
        else:
            fast.iloc[i] = rsi_smooth.iloc[i]
        slow.iloc[i] = (fast.iloc[i-1] + fast.iloc[i]) / 2 if i > 0 else rsi_smooth.iloc[i]
    
    return fast, slow


def smi(high, low, close, k_period=14, d_period=3, ema_period=3):
    """Stochastic Momentum Index."""
    highest = high.rolling(k_period).max()
    lowest = low.rolling(k_period).min()
    center = (highest + lowest) / 2
    
    diff = close - center
    range_hl = highest - lowest
    
    # Smooth the range
    ema_range = range_hl.ewm(span=ema_period, adjust=False).mean()
    ema_diff = diff.ewm(span=ema_period, adjust=False).mean()
    
    smi_vals = 100 * ema_diff / (ema_range / 2).replace(0, np.nan)
    signal = smi_vals.ewm(span=d_period, adjust=False).mean()
    return smi_vals, signal


def didi_index(close, short=3, long=8):
    """Didi Index - returns (short_ma, long_ma)."""
    short_ma = sma(close, short)
    long_ma = sma(close, long)
    return short_ma, long_ma


def cci(high, low, close, period=20):
    """Commodity Channel Index."""
    tp = (high + low + close) / 3
    sma_tp = tp.rolling(period).mean()
    mad = tp.rolling(period).apply(lambda x: np.abs(x - x.mean()).mean(), raw=True)
    return (tp - sma_tp) / (0.015 * mad).replace(0, np.nan)
# indicators/trend.py
import pandas as pd
import numpy as np
from typing import Tuple


def sma(series: pd.Series, period: int) -> pd.Series:
    return series.rolling(period).mean()


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def smma(series: pd.Series, period: int) -> pd.Series:
    """Smoothed moving average (Wilder's)."""
    return series.ewm(alpha=1/period, adjust=False).mean()


def hma(series: pd.Series, period: int) -> pd.Series:
    """Hull Moving Average."""
    half = int(period / 2)
    sqrt_p = int(np.sqrt(period))
    wma_half = _wma(series, half)
    wma_full = _wma(series, period)
    return _wma(2 * wma_half - wma_full, sqrt_p)


def _wma(series: pd.Series, period: int) -> pd.Series:
    weights = np.arange(1, period + 1)
    return series.rolling(period).apply(
        lambda x: np.dot(x, weights) / weights.sum(), raw=True
    )


def vwma(series: pd.Series, volume: pd.Series, period: int) -> pd.Series:
    """Volume Weighted Moving Average."""
    pv = series * volume
    return pv.rolling(period).sum() / volume.rolling(period).sum()


def aroon(high: pd.Series, low: pd.Series, period: int = 14) -> Tuple[pd.Series, pd.Series]:
    """Returns (aroon_up, aroon_down)."""
    aroon_up = high.rolling(period + 1).apply(
        lambda x: 100 * (period - x.argmax()) / period, raw=True
    )
    aroon_down = low.rolling(period + 1).apply(
        lambda x: 100 * (period - x.argmin()) / period, raw=True
    )
    return aroon_up, aroon_down


def pmax(high, low, close, atr_length=8, atr_mult=3.6, ma_type='VAR', ma_length=10):
    """
    PMax indicator - modified Supertrend with multiple MA types.
    Returns (pmax_line, trend_direction) where direction: 1=up, -1=down
    """
    tr = pd.concat([
        high - low,
        (high - close.shift()).abs(),
        (low - close.shift()).abs()
    ], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1/atr_length, adjust=False).mean()
    
    if ma_type == 'VAR':
        ma = sma(close, ma_length)
    elif ma_type == 'EMA':
        ma = ema(close, ma_length)
    elif ma_type == 'SMMA':
        ma = smma(close, ma_length)
    elif ma_type == 'HMA':
        ma = hma(close, ma_length)
    else:
        ma = sma(close, ma_length)
    
    upper = ma + atr_mult * atr
    lower = ma - atr_mult * atr
    
    pmax_line = pd.Series(np.nan, index=close.index)
    direction = pd.Series(0, index=close.index)
    
    for i in range(1, len(close)):
        prev_dir = direction.iloc[i-1]
        if prev_dir <= 0:
            if close.iloc[i] > upper.iloc[i-1]:
                direction.iloc[i] = 1
                pmax_line.iloc[i] = lower.iloc[i]
            else:
                direction.iloc[i] = -1
                pmax_line.iloc[i] = upper.iloc[i]
        else:
            if close.iloc[i] < lower.iloc[i-1]:
                direction.iloc[i] = -1
                pmax_line.iloc[i] = upper.iloc[i]
            else:
                direction.iloc[i] = 1
                pmax_line.iloc[i] = lower.iloc[i]
    
    return pmax_line, direction
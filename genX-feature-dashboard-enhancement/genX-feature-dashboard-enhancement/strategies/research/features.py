"""
Vectorized, lookahead-free feature functions.

Rules:
- Every value at index i uses only data at index <= i.
- No centered windows. No mode='same'. No .shift(-n) except explicitly marked.
- Return pandas Series/DataFrame aligned to input index.
- Accept capitalized (Open/High/...) or lowercase (open/high/...) input.
"""

import numpy as np
import pandas as pd

from strategies.research.mt5_loader import ensure_ohlc


def log_returns(close: pd.Series) -> pd.Series:
    return np.log(close / close.shift(1))


def true_range(df: pd.DataFrame) -> pd.Series:
    d = ensure_ohlc(df)
    prev_close = d["close"].shift(1)
    tr = pd.concat(
        [
            d["high"] - d["low"],
            (d["high"] - prev_close).abs(),
            (d["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    return true_range(df).rolling(period, min_periods=period).mean()


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    up = delta.clip(lower=0.0)
    down = -delta.clip(upper=0.0)
    roll_up = up.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    roll_down = down.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = roll_up / roll_down.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def sma(close: pd.Series, period: int) -> pd.Series:
    return close.rolling(period, min_periods=period).mean()


def ema(close: pd.Series, period: int) -> pd.Series:
    return close.ewm(span=period, adjust=False, min_periods=period).mean()


def vwma(close: pd.Series, volume: pd.Series, period: int) -> pd.Series:
    """
    Trailing volume-weighted moving average. No lookahead.
    """
    pv = (close * volume).rolling(period, min_periods=period).sum()
    v = volume.rolling(period, min_periods=period).sum()
    return pv / v.replace(0, np.nan)


def vwma_of_series(x: pd.Series, volume: pd.Series, period: int) -> pd.Series:
    """
    Trailing VWMA of an arbitrary series (e.g. RSI). Lookahead-free.
    """
    return vwma(x, volume, period)


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9):
    ema_fast = ema(close, fast)
    ema_slow = ema(close, slow)
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    hist = macd_line - signal_line
    return macd_line, signal_line, hist


def stochastic(df: pd.DataFrame, k_period: int = 14, d_period: int = 3):
    d = ensure_ohlc(df)
    low_k = d["low"].rolling(k_period, min_periods=k_period).min()
    high_k = d["high"].rolling(k_period, min_periods=k_period).max()
    k = 100 * (d["close"] - low_k) / (high_k - low_k).replace(0, np.nan)
    d_line = k.rolling(d_period, min_periods=d_period).mean()
    return k, d_line


def rolling_high(high: pd.Series, period: int) -> pd.Series:
    return high.rolling(period, min_periods=period).max()


def rolling_low(low: pd.Series, period: int) -> pd.Series:
    return low.rolling(period, min_periods=period).min()


def realized_vol(close: pd.Series, period: int = 20, annualize: int = 252) -> pd.Series:
    r = log_returns(close)
    return r.rolling(period, min_periods=period).std() * np.sqrt(annualize)


def vol_percentile(close: pd.Series, vol_period: int = 20, lookback: int = 200) -> pd.Series:
    rv = realized_vol(close, vol_period)
    return rv.rolling(lookback, min_periods=lookback).rank(pct=True)


def volume_zscore(volume: pd.Series, period: int = 50) -> pd.Series:
    mean = volume.rolling(period, min_periods=period).mean()
    std = volume.rolling(period, min_periods=period).std()
    return (volume - mean) / std.replace(0, np.nan)


def enrich(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """
    Return a new DataFrame with all features attached. Never mutates input.
    Works with capitalized MT5 columns or lowercase.
    """
    d = ensure_ohlc(df)
    out = df.copy()

    out["log_ret"] = log_returns(d["close"])
    out["atr"] = atr(d, cfg.get("atr_period", 14))
    out["rsi"] = rsi(d["close"], cfg.get("rsi_period", 14))
    out["vwma"] = vwma(d["close"], d["volume"], cfg.get("vwma_period", 20))
    out["sma200"] = sma(d["close"], cfg.get("sma_200", 200))
    out["sma12"] = sma(d["close"], cfg.get("sma_12", 12))
    m_line, m_sig, m_hist = macd(
        d["close"],
        cfg.get("macd_fast", 12),
        cfg.get("macd_slow", 26),
        cfg.get("macd_signal", 9),
    )
    out["macd"] = m_line
    out["macd_signal"] = m_sig
    out["macd_hist"] = m_hist
    k, dl = stochastic(d, cfg.get("stoch_k", 14), cfg.get("stoch_d", 3))
    out["stoch_k"] = k
    out["stoch_d"] = dl
    out["realized_vol"] = realized_vol(d["close"], cfg.get("vol_period", 20))
    out["vol_pct"] = vol_percentile(d["close"], cfg.get("vol_period", 20), cfg.get("vol_lookback", 200))
    out["volume_z"] = volume_zscore(d["volume"], cfg.get("volume_z_period", 50))
    return out
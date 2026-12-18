"""
ScalpingRangeFade — fade the edges of a confirmed range.

Detect range: ADX below threshold.
Fade the top (SELL) or bottom (BUY) on rejection wick.
Exit via ATR SL/TP.
"""

import numpy as np
import pandas as pd

from strategies.base import BaseStrategy
from strategies.registry_addons import register_addon


def _atr(high, low, close, period):
    prev_close = np.concatenate([[np.nan], close[:-1]])
    tr = np.maximum.reduce([
        high - low,
        np.abs(high - prev_close),
        np.abs(low - prev_close),
    ])
    return pd.Series(tr).rolling(period, min_periods=period).mean().values


def _adx(high, low, close, period=14):
    up = np.diff(high, prepend=high[0])
    dn = -np.diff(low, prepend=low[0])
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    prev_close = np.concatenate([[np.nan], close[:-1]])
    tr = np.maximum.reduce([
        high - low,
        np.abs(high - prev_close),
        np.abs(low - prev_close),
    ])
    atr_ = pd.Series(tr).rolling(period, min_periods=period).mean().values
    plus_di = 100 * pd.Series(plus_dm).rolling(period, min_periods=period).mean().values / atr_
    minus_di = 100 * pd.Series(minus_dm).rolling(period, min_periods=period).mean().values / atr_
    dx = 100 * np.abs(plus_di - minus_di) / (plus_di + minus_di)
    return pd.Series(dx).rolling(period, min_periods=period).mean().values


def _ohlc(df):
    cols = {c.lower(): c for c in df.columns}
    return (
        df[cols.get("open", "Open")].values,
        df[cols.get("high", "High")].values,
        df[cols.get("low", "Low")].values,
        df[cols.get("close", "Close")].values,
    )


@register_addon
class ScalpingRangeFade(BaseStrategy):
    search_space = {
        "range_lookback": (20, 80),
        "adx_period": (10, 20),
        "adx_max": (15, 30),
        "atr_period": (10, 20),
        "stop_multiplier": (0.8, 2.0),
        "take_profit_multiplier": (0.8, 2.5),
        "wick_ratio": (0.3, 0.8),
    }
    timeframes = ("M5", "M15", "M30")
    regime = "range_bound"

    def __init__(
        self,
        range_lookback=40,
        adx_period=14,
        adx_max=22,
        atr_period=14,
        stop_multiplier=1.2,
        take_profit_multiplier=1.5,
        wick_ratio=0.5,
        symbol=None,
        **kwargs,
    ):
        super().__init__(
            range_lookback=range_lookback,
            adx_period=adx_period,
            adx_max=adx_max,
            atr_period=atr_period,
            stop_multiplier=stop_multiplier,
            take_profit_multiplier=take_profit_multiplier,
            wick_ratio=wick_ratio,
            symbol=symbol,
            **kwargs,
        )
        self._indicators = None
        self._df_len = 0

    def precompute_indicators(self, df):
        p = self.params
        o, h, l, c = _ohlc(df)
        upper = pd.Series(h).rolling(p["range_lookback"], min_periods=p["range_lookback"]).max().values
        lower = pd.Series(l).rolling(p["range_lookback"], min_periods=p["range_lookback"]).min().values
        return {
            "open": o, "high": h, "low": l, "close": c,
            "upper": upper, "lower": lower,
            "mid": (upper + lower) / 2.0,
            "adx": _adx(h, l, c, p["adx_period"]),
            "atr": _atr(h, l, c, p["atr_period"]),
        }

    def generate_signal_with_indicators(self, df, indicators, idx):
        p = self.params
        warmup = max(p["range_lookback"], p["adx_period"], p["atr_period"]) + 5
        if idx < warmup:
            return {"action": "HOLD", "confidence": 0, "reason": "Warmup"}

        n = len(indicators["close"])
        if idx >= n:
            idx = n - 1

        o = indicators["open"][idx]
        h = indicators["high"][idx]
        l = indicators["low"][idx]
        c = indicators["close"][idx]
        upper = indicators["upper"][idx - 1]
        lower = indicators["lower"][idx - 1]
        adx = indicators["adx"][idx]
        a = indicators["atr"][idx]

        if any(np.isnan(x) for x in (upper, lower, adx, a)) or a <= 0:
            return {"action": "HOLD", "confidence": 0, "reason": "NaN indicator"}

        if adx > p["adx_max"]:
            return {"action": "HOLD", "confidence": 0, "reason": "Trending"}

        rng = max(upper - lower, 1e-12)
        bar_range = max(h - l, 1e-12)
        upper_wick = h - max(o, c)
        lower_wick = min(o, c) - l
        upper_wick_ratio = upper_wick / bar_range
        lower_wick_ratio = lower_wick / bar_range

        near_upper = (h >= upper - 0.05 * rng) and (c < upper)
        near_lower = (l <= lower + 0.05 * rng) and (c > lower)

        if near_upper and upper_wick_ratio >= p["wick_ratio"]:
            entry = c
            sl = entry + p["stop_multiplier"] * a
            tp = entry - p["take_profit_multiplier"] * a
            return {
                "action": "SELL",
                "entry": float(entry),
                "stop_loss": float(sl),
                "take_profit": float(tp),
                "confidence": 65.0,
                "reason": f"Range top rejection ADX={adx:.1f}",
            }

        if near_lower and lower_wick_ratio >= p["wick_ratio"]:
            entry = c
            sl = entry - p["stop_multiplier"] * a
            tp = entry + p["take_profit_multiplier"] * a
            return {
                "action": "BUY",
                "entry": float(entry),
                "stop_loss": float(sl),
                "take_profit": float(tp),
                "confidence": 65.0,
                "reason": f"Range bottom rejection ADX={adx:.1f}",
            }

        return {"action": "HOLD", "confidence": 0, "reason": "No setup"}

    def generate_signal(self, df):
        if self._indicators is None or len(df) != self._df_len:
            self._indicators = self.precompute_indicators(df)
            self._df_len = len(df)
        return self.generate_signal_with_indicators(df, self._indicators, len(df) - 1)
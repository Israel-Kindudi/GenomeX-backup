"""
TrendDonchianATR — Donchian breakout with ATR confirmation.

Upper channel = N-bar high (excludes current bar).
Lower channel = N-bar low (excludes current bar).
BUY on close above upper, SELL on close below lower.
Requires ATR > average ATR (vol expansion).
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


def _ohlc(df):
    cols = {c.lower(): c for c in df.columns}
    return (
        df[cols.get("open", "Open")].values,
        df[cols.get("high", "High")].values,
        df[cols.get("low", "Low")].values,
        df[cols.get("close", "Close")].values,
    )


@register_addon
class TrendDonchianATR(BaseStrategy):
    search_space = {
        "channel_period": (20, 120),
        "atr_period": (10, 30),
        "atr_expansion_lookback": (5, 20),
        "atr_expansion_ratio": (1.0, 1.5),
        "stop_multiplier": (1.5, 4.0),
        "take_profit_multiplier": (2.0, 6.0),
    }
    timeframes = ("M30", "H1", "H4")
    regime = "trending"

    def __init__(
        self,
        channel_period=40,
        atr_period=14,
        atr_expansion_lookback=10,
        atr_expansion_ratio=1.1,
        stop_multiplier=2.5,
        take_profit_multiplier=4.0,
        symbol=None,
        **kwargs,
    ):
        super().__init__(
            channel_period=channel_period,
            atr_period=atr_period,
            atr_expansion_lookback=atr_expansion_lookback,
            atr_expansion_ratio=atr_expansion_ratio,
            stop_multiplier=stop_multiplier,
            take_profit_multiplier=take_profit_multiplier,
            symbol=symbol,
            **kwargs,
        )
        self._indicators = None
        self._df_len = 0

    def precompute_indicators(self, df):
        p = self.params
        o, h, l, c = _ohlc(df)
        upper = pd.Series(h).shift(1).rolling(p["channel_period"], min_periods=p["channel_period"]).max().values
        lower = pd.Series(l).shift(1).rolling(p["channel_period"], min_periods=p["channel_period"]).min().values
        atr = _atr(h, l, c, p["atr_period"])
        atr_avg = pd.Series(atr).rolling(p["atr_expansion_lookback"], min_periods=p["atr_expansion_lookback"]).mean().values
        return {
            "open": o, "high": h, "low": l, "close": c,
            "upper": upper, "lower": lower,
            "atr": atr, "atr_avg": atr_avg,
        }

    def generate_signal_with_indicators(self, df, indicators, idx):
        p = self.params
        warmup = max(p["channel_period"], p["atr_period"], p["atr_expansion_lookback"]) + 5
        if idx < warmup:
            return {"action": "HOLD", "confidence": 0, "reason": "Warmup"}

        n = len(indicators["close"])
        if idx >= n:
            idx = n - 1

        c = indicators["close"][idx]
        prev_c = indicators["close"][idx - 1]
        upper = indicators["upper"][idx]
        lower = indicators["lower"][idx]
        atr = indicators["atr"][idx]
        atr_avg = indicators["atr_avg"][idx]

        if any(np.isnan(x) for x in (upper, lower, atr, atr_avg)) or atr <= 0:
            return {"action": "HOLD", "confidence": 0, "reason": "NaN indicator"}

        if atr < atr_avg * p["atr_expansion_ratio"]:
            return {"action": "HOLD", "confidence": 0, "reason": "ATR not expanding"}

        if prev_c <= upper and c > upper:
            entry = c
            sl = entry - p["stop_multiplier"] * atr
            tp = entry + p["take_profit_multiplier"] * atr
            return {
                "action": "BUY",
                "entry": float(entry),
                "stop_loss": float(sl),
                "take_profit": float(tp),
                "confidence": 70.0,
                "reason": f"Donchian upper break {p['channel_period']}",
            }

        if prev_c >= lower and c < lower:
            entry = c
            sl = entry + p["stop_multiplier"] * atr
            tp = entry - p["take_profit_multiplier"] * atr
            return {
                "action": "SELL",
                "entry": float(entry),
                "stop_loss": float(sl),
                "take_profit": float(tp),
                "confidence": 70.0,
                "reason": f"Donchian lower break {p['channel_period']}",
            }

        return {"action": "HOLD", "confidence": 0, "reason": "No setup"}

    def generate_signal(self, df):
        if self._indicators is None or len(df) != self._df_len:
            self._indicators = self.precompute_indicators(df)
            self._df_len = len(df)
        return self.generate_signal_with_indicators(df, self._indicators, len(df) - 1)
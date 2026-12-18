"""
ScalpingEMARibbon — EMA ribbon pullback scalper.

Ribbon: EMA(fast) > EMA(mid) > EMA(slow) = bullish stack.
Pullback: price touches fast EMA then closes back above.
Entry on the reclaim bar. Inverse for bearish stack.
"""

import os
import sys

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import numpy as np
import pandas as pd

from strategies.base import BaseStrategy
from strategies.registry_addons import register_addon


def _ema(values, period):
    s = pd.Series(values, dtype=float)
    return s.ewm(span=period, adjust=False, min_periods=period).mean().values


def _atr(high, low, close, period):
    prev_close = np.concatenate([[np.nan], close[:-1]])
    tr = np.maximum.reduce([
        high - low,
        np.abs(high - prev_close),
        np.abs(low - prev_close),
    ])
    return pd.Series(tr, dtype=float).rolling(period, min_periods=period).mean().values


def _ohlc(df):
    cols = {c.lower(): c for c in df.columns}
    o = df[cols.get("open", "Open")].values
    h = df[cols.get("high", "High")].values
    l = df[cols.get("low", "Low")].values
    c = df[cols.get("close", "Close")].values
    return o, h, l, c


@register_addon
class ScalpingEMARibbon(BaseStrategy):
    search_space = {
        "ema_fast": (5, 15),
        "ema_mid": (15, 30),
        "ema_slow": (30, 80),
        "atr_period": (10, 25),
        "stop_multiplier": (0.8, 2.5),
        "take_profit_multiplier": (1.0, 3.0),
    }
    timeframes = ("M1", "M5", "M15")
    regime = "trending"

    def __init__(
        self,
        ema_fast=9,
        ema_mid=21,
        ema_slow=50,
        atr_period=14,
        stop_multiplier=1.5,
        take_profit_multiplier=2.0,
        symbol=None,
        **kwargs,
    ):
        super().__init__(
            ema_fast=ema_fast,
            ema_mid=ema_mid,
            ema_slow=ema_slow,
            atr_period=atr_period,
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
        return {
            "open": o, "high": h, "low": l, "close": c,
            "ema_fast": _ema(c, p["ema_fast"]),
            "ema_mid": _ema(c, p["ema_mid"]),
            "ema_slow": _ema(c, p["ema_slow"]),
            "atr": _atr(h, l, c, p["atr_period"]),
        }

    def generate_signal_with_indicators(self, df, indicators, idx):
        p = self.params
        warmup = max(p["ema_slow"], p["atr_period"]) + 5
        if idx < warmup:
            return {"action": "HOLD", "confidence": 0, "reason": "Warmup"}

        n = len(indicators["close"])
        if idx >= n:
            idx = n - 1

        c = indicators["close"]
        ef = indicators["ema_fast"]
        em = indicators["ema_mid"]
        es = indicators["ema_slow"]
        a = indicators["atr"]

        if any(np.isnan(x[idx]) for x in (ef, em, es, a)) or a[idx] <= 0:
            return {"action": "HOLD", "confidence": 0, "reason": "NaN indicator"}

        price = c[idx]
        fast = ef[idx]
        mid = em[idx]
        slow = es[idx]
        atr_v = a[idx]
        prev_price = c[idx - 1]
        prev_fast = ef[idx - 1]

        bullish_stack = fast > mid > slow
        bearish_stack = fast < mid < slow

        touched_fast = indicators["low"][idx] <= fast or indicators["low"][idx - 1] <= prev_fast

        if bullish_stack and touched_fast and prev_price <= prev_fast and price > fast:
            entry = price
            sl = entry - p["stop_multiplier"] * atr_v
            tp = entry + p["take_profit_multiplier"] * atr_v
            return {
                "action": "BUY",
                "entry": float(entry),
                "stop_loss": float(sl),
                "take_profit": float(tp),
                "confidence": 70.0,
                "reason": "EMA ribbon bullish pullback reclaim",
            }

        if bearish_stack and touched_fast and prev_price >= prev_fast and price < fast:
            entry = price
            sl = entry + p["stop_multiplier"] * atr_v
            tp = entry - p["take_profit_multiplier"] * atr_v
            return {
                "action": "SELL",
                "entry": float(entry),
                "stop_loss": float(sl),
                "take_profit": float(tp),
                "confidence": 70.0,
                "reason": "EMA ribbon bearish pullback reclaim",
            }

        return {"action": "HOLD", "confidence": 0, "reason": "No setup"}

    def generate_signal(self, df):
        if self._indicators is None or len(df) != self._df_len:
            self._indicators = self.precompute_indicators(df)
            self._df_len = len(df)
        return self.generate_signal_with_indicators(df, self._indicators, len(df) - 1)
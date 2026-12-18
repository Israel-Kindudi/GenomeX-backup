"""
Scalping Vol Breakout — volatility-expansion channel breakout.

Concept:
  - Rolling channel = highest high / lowest low over `channel_lookback` bars.
  - Trade only when realized-vol percentile >= `vol_percentile_threshold`.
  - BUY on close breaking above upper channel.
  - SELL on close breaking below lower channel.
  - Exit via ATR-multiple SL/TP + channel midline cross (CLOSE_*).

No lookahead. Trailing windows only.
"""

import numpy as np
import pandas as pd

from strategies.base import BaseStrategy
from strategies.research import features as F
from strategies.research.broker_specs import get_spec, validate_signal_prices
from strategies.registry_addons import register_addon


@register_addon
class ScalpingVolBreakout(BaseStrategy):
    search_space = {
        "channel_lookback": (10, 60),
        "vol_period": (10, 30),
        "vol_lookback": (100, 400),
        "vol_percentile_threshold": (0.5, 0.95),
        "atr_period": (10, 20),
        "stop_multiplier": (0.8, 2.5),
        "take_profit_multiplier": (1.0, 3.5),
        "use_midline_exit": (0, 1),
    }
    timeframes = ("M1", "M5", "M15", "M30", "H1")
    regime = "vol_expansion"

    def __init__(
        self,
        channel_lookback=20,
        vol_period=20,
        vol_lookback=200,
        vol_percentile_threshold=0.6,
        atr_period=14,
        stop_multiplier=1.5,
        take_profit_multiplier=2.0,
        use_midline_exit=1,
        symbol=None,
        **kwargs,
    ):
        super().__init__(
            channel_lookback=channel_lookback,
            vol_period=vol_period,
            vol_lookback=vol_lookback,
            vol_percentile_threshold=vol_percentile_threshold,
            atr_period=atr_period,
            stop_multiplier=stop_multiplier,
            take_profit_multiplier=take_profit_multiplier,
            use_midline_exit=use_midline_exit,
            symbol=symbol,
            **kwargs,
        )
        self._indicators = None
        self._df_len = 0
        self._last_position = 0  # +1 long, -1 short, 0 flat

    # ---- engine contract ----

    def precompute_indicators(self, df):
        p = self.params
        d = F.ensure_ohlc(df)

        upper = F.rolling_high(d["high"], p["channel_lookback"])
        lower = F.rolling_low(d["low"], p["channel_lookback"])
        mid = (upper + lower) / 2.0

        atr = F.atr(d, p["atr_period"])
        rv = F.realized_vol(d["close"], p["vol_period"])
        vol_pct = rv.rolling(p["vol_lookback"], min_periods=p["vol_lookback"]).rank(pct=True)

        return {
            "close": d["close"].values,
            "upper": upper.values,
            "lower": lower.values,
            "mid": mid.values,
            "atr": atr.values,
            "vol_pct": vol_pct.values,
        }

    def generate_signal_with_indicators(self, df, indicators, idx):
        p = self.params
        warmup = max(p["channel_lookback"], p["vol_lookback"], p["atr_period"]) + 5

        if idx < warmup:
            return {"action": "HOLD", "confidence": 0, "reason": "Warmup"}

        n = len(indicators["close"])
        if idx >= n:
            idx = n - 1

        close = indicators["close"]
        upper = indicators["upper"]
        lower = indicators["lower"]
        mid = indicators["mid"]
        atr = indicators["atr"]
        vol_pct = indicators["vol_pct"]

        c = close[idx]
        c_prev = close[idx - 1]
        u = upper[idx - 1]   # use prior bar's channel to avoid same-bar lookahead
        l = lower[idx - 1]
        m = mid[idx]
        a = atr[idx]
        vp = vol_pct[idx]

        if np.isnan(u) or np.isnan(l) or np.isnan(a) or np.isnan(vp) or a <= 0:
            return {"action": "HOLD", "confidence": 0, "reason": "NaN indicator"}

        # --- exits first ---
        if self._last_position == 1:
            if p["use_midline_exit"] and c < m:
                self._last_position = 0
                return {"action": "CLOSE_LONG", "confidence": 60, "reason": "Midline cross down"}
        elif self._last_position == -1:
            if p["use_midline_exit"] and c > m:
                self._last_position = 0
                return {"action": "CLOSE_SHORT", "confidence": 60, "reason": "Midline cross up"}

        # --- entries ---
        vol_ok = vp >= p["vol_percentile_threshold"]
        if not vol_ok:
            return {"action": "HOLD", "confidence": 0, "reason": "Low vol regime"}

        buy = c_prev <= u and c > u
        sell = c_prev >= l and c < l

        if not (buy or sell):
            return {"action": "HOLD", "confidence": 0, "reason": "No breakout"}

        if buy:
            entry = c
            sl = entry - p["stop_multiplier"] * a
            tp = entry + p["take_profit_multiplier"] * a
            action = "BUY"
            self._last_position = 1
        else:
            entry = c
            sl = entry + p["stop_multiplier"] * a
            tp = entry - p["take_profit_multiplier"] * a
            action = "SELL"
            self._last_position = -1

        symbol = p.get("symbol")
        if symbol:
            try:
                spec = get_spec(symbol)
                entry, sl, tp = validate_signal_prices(entry, sl, tp, spec)
            except (KeyError, ValueError) as e:
                self._last_position = 0
                return {"action": "HOLD", "confidence": 0, "reason": f"Broker constraint: {e}"}

        return {
            "action": action,
            "entry": float(entry),
            "stop_loss": float(sl),
            "take_profit": float(tp),
            "confidence": float(min(100.0, 40.0 + 60.0 * vp)),
            "reason": f"Vol breakout pct={vp:.2f}",
        }

    def generate_signal(self, df):
        if self._indicators is None or len(df) != self._df_len:
            self._indicators = self.precompute_indicators(df)
            self._df_len = len(df)
        return self.generate_signal_with_indicators(df, self._indicators, len(df) - 1)
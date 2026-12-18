"""
New strategy template.

Engine contract (matches strategies/scalping_rsi_vwma.py):
- precompute_indicators(df) -> dict of numpy arrays
- generate_signal_with_indicators(df, indicators, idx) -> dict
- generate_signal(df) -> dict (legacy fallback)

Signal schema (matches existing strategies):
- BUY / SELL:  {action, entry, stop_loss, take_profit, confidence, reason}
- CLOSE_*:     {action, confidence, reason}
- HOLD:        {action, confidence, reason}
"""

import numpy as np
import pandas as pd

from strategies.base import BaseStrategy
from strategies.research import features as F
from strategies.research.broker_specs import get_spec, validate_signal_prices
from strategies.registry_addons import register_addon


@register_addon
class TemplateStrategy(BaseStrategy):
    search_space = {
        "atr_period": (10, 20),
        "stop_multiplier": (0.8, 2.0),
        "take_profit_multiplier": (1.0, 3.0),
    }
    timeframes = ("M5", "M15")
    regime = "any"

    def __init__(
        self,
        atr_period=14,
        stop_multiplier=1.5,
        take_profit_multiplier=2.0,
        symbol=None,
        **kwargs,
    ):
        super().__init__(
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
        d = F.ensure_ohlc(df)
        out = {
            "atr": F.atr(d, p["atr_period"]).values,
            "close": d["close"].values,
            "high": d["high"].values,
            "low": d["low"].values,
        }
        # Add your indicators here, trailing only.
        return out

    def generate_signal_with_indicators(self, df, indicators, idx):
        p = self.params
        warmup = p["atr_period"] + 5
        if idx < warmup:
            return {"action": "HOLD", "confidence": 0, "reason": "Warmup"}

        if idx >= len(indicators["close"]):
            idx = len(indicators["close"]) - 1

        close = indicators["close"][idx]
        atr_val = indicators["atr"][idx]

        if np.isnan(atr_val) or atr_val <= 0:
            return {"action": "HOLD", "confidence": 0, "reason": "Invalid ATR"}

        # ---- Replace this block with real logic ----
        buy = False
        sell = False
        # --------------------------------------------

        if not (buy or sell):
            return {"action": "HOLD", "confidence": 0, "reason": "No setup"}

        if buy:
            entry = close
            sl = close - p["stop_multiplier"] * atr_val
            tp = close + p["take_profit_multiplier"] * atr_val
            action = "BUY"
        else:
            entry = close
            sl = close + p["stop_multiplier"] * atr_val
            tp = close - p["take_profit_multiplier"] * atr_val
            action = "SELL"

        # Broker spec validation
        symbol = p.get("symbol")
        if symbol:
            try:
                spec = get_spec(symbol)
                entry, sl, tp = validate_signal_prices(entry, sl, tp, spec)
            except (KeyError, ValueError) as e:
                return {"action": "HOLD", "confidence": 0, "reason": f"Broker constraint: {e}"}

        return {
            "action": action,
            "entry": float(entry),
            "stop_loss": float(sl),
            "take_profit": float(tp),
            "confidence": 50.0,
            "reason": "template",
        }

    def generate_signal(self, df):
        if self._indicators is None or len(df) != self._df_len:
            self._indicators = self.precompute_indicators(df)
            self._df_len = len(df)
        return self.generate_signal_with_indicators(df, self._indicators, len(df) - 1)
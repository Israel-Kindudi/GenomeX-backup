"""
MeanReversionOU — for slow mean-reverting synthetic marks.

DNA-informed:
- OU half-life ~ 8000 bars at M1 (hours-to-days).
- Vol clustering present -> gate entries by vol regime.
- Jumps are symmetric -> symmetric SL/TP, no directional bias.

Design:
- Compute rolling mean & std of log price over `lookback` bars.
- z = (log_price - rolling_mean) / rolling_std.
- BUY when z < -entry_z and vol_regime_ok.
- SELL when z > +entry_z and vol_regime_ok.
- Exit when z crosses exit_z (mean reversion) or ATR stop hits.
- Hold horizon is hours, not minutes. Do not scalp.

No lookahead. Trailing windows only.
"""

import numpy as np
import pandas as pd

from strategies.base import BaseStrategy
from strategies.research import features as F
from strategies.research.broker_specs import get_spec, validate_signal_prices
from strategies.registry_addons import register_addon


@register_addon
class MeanReversionOU(BaseStrategy):
    search_space = {
        "lookback": (120, 720),               # 2h to 12h at M1
        "entry_z": (1.5, 3.5),
        "exit_z": (0.1, 1.0),
        "atr_period": (14, 60),
        "atr_stop_mult": (1.5, 4.0),
        "vol_lookback": (200, 2000),
        "vol_pct_max": (0.5, 0.95),           # trade only in lower-vol regimes
        "use_exit_z": (0, 1),
    }
    timeframes = ("M1", "M5", "M15", "M30", "H1")
    regime = "mean_reverting"

    def __init__(
        self,
        lookback=480,
        entry_z=2.0,
        exit_z=0.3,
        atr_period=30,
        atr_stop_mult=2.5,
        vol_lookback=1000,
        vol_pct_max=0.8,
        use_exit_z=1,
        symbol=None,
        **kwargs,
    ):
        super().__init__(
            lookback=lookback,
            entry_z=entry_z,
            exit_z=exit_z,
            atr_period=atr_period,
            atr_stop_mult=atr_stop_mult,
            vol_lookback=vol_lookback,
            vol_pct_max=vol_pct_max,
            use_exit_z=use_exit_z,
            symbol=symbol,
            **kwargs,
        )
        self._indicators = None
        self._df_len = 0
        self._last_position = 0

    def precompute_indicators(self, df):
        p = self.params
        d = F.ensure_ohlc(df)
        log_price = np.log(d["close"])

        mean = log_price.rolling(p["lookback"], min_periods=p["lookback"]).mean()
        std = log_price.rolling(p["lookback"], min_periods=p["lookback"]).std()
        z = (log_price - mean) / std.replace(0, np.nan)

        atr = F.atr(d, p["atr_period"])
        rv = F.realized_vol(d["close"], 20)
        vol_pct = rv.rolling(p["vol_lookback"], min_periods=p["vol_lookback"]).rank(pct=True)

        return {
            "close": d["close"].values,
            "log_price": log_price.values,
            "mean": mean.values,
            "std": std.values,
            "z": z.values,
            "atr": atr.values,
            "vol_pct": vol_pct.values,
        }

    def generate_signal_with_indicators(self, df, indicators, idx):
        p = self.params
        warmup = max(p["lookback"], p["vol_lookback"], p["atr_period"]) + 5
        if idx < warmup:
            return {"action": "HOLD", "confidence": 0, "reason": "Warmup"}

        n = len(indicators["close"])
        if idx >= n:
            idx = n - 1

        c = indicators["close"][idx]
        z = indicators["z"][idx]
        a = indicators["atr"][idx]
        vp = indicators["vol_pct"][idx]

        if np.isnan(z) or np.isnan(a) or np.isnan(vp) or a <= 0:
            return {"action": "HOLD", "confidence": 0, "reason": "NaN indicator"}

        # --- Exits first ---
        if self._last_position == 1:
            if p["use_exit_z"] and z > -p["exit_z"]:
                self._last_position = 0
                return {"action": "CLOSE_LONG", "confidence": 60, "reason": f"z exit {z:.2f}"}
        elif self._last_position == -1:
            if p["use_exit_z"] and z < p["exit_z"]:
                self._last_position = 0
                return {"action": "CLOSE_SHORT", "confidence": 60, "reason": f"z exit {z:.2f}"}

        # --- Vol regime filter ---
        if vp > p["vol_pct_max"]:
            return {"action": "HOLD", "confidence": 0, "reason": f"High vol regime pct={vp:.2f}"}

        # --- Entries ---
        buy = z <= -p["entry_z"]
        sell = z >= p["entry_z"]
        if not (buy or sell):
            return {"action": "HOLD", "confidence": 0, "reason": f"z={z:.2f}"}

        if buy:
            entry = c
            sl = entry - p["atr_stop_mult"] * a
            tp = entry + p["atr_stop_mult"] * a  # symmetric
            action = "BUY"
            self._last_position = 1
        else:
            entry = c
            sl = entry + p["atr_stop_mult"] * a
            tp = entry - p["atr_stop_mult"] * a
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
            "confidence": float(min(100.0, 40.0 + 20.0 * abs(z))),
            "reason": f"z={z:.2f} vol_pct={vp:.2f}",
        }

    def generate_signal(self, df):
        if self._indicators is None or len(df) != self._df_len:
            self._indicators = self.precompute_indicators(df)
            self._df_len = len(df)
        return self.generate_signal_with_indicators(df, self._indicators, len(df) - 1)
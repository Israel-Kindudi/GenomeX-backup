"""
Live Market Regime Detection – lightweight, runs each cycle.

Classifies market state from recent OHLC bars.

Regimes (existing):
  HIGH_VOLATILITY, STRONG_TREND_UP, STRONG_TREND_DOWN,
  WEAK_TREND, RANGING, UNKNOWN

Sessions (new, orthogonal dimension):
  ASIAN, LONDON, NY_OVERLAP, NY_AFTERNOON, DEAD_ZONE

Additional features exposed in last_values:
  efficiency_ratio, vol_zscore, hour_utc, session
"""

import numpy as np
import pandas as pd
from enum import Enum
from datetime import datetime, timezone


class Regime(Enum):
    STRONG_TREND_UP = 1
    STRONG_TREND_DOWN = 2
    WEAK_TREND = 3
    RANGING = 4
    HIGH_VOLATILITY = 5
    UNKNOWN = 0


class Session(Enum):
    ASIAN = "ASIAN"            # 00:00 – 07:59 UTC
    LONDON = "LONDON"          # 08:00 – 12:59 UTC
    NY_OVERLAP = "NY_OVERLAP"  # 13:00 – 16:59 UTC  (highest liquidity)
    NY_AFTERNOON = "NY_AFTERNOON"  # 17:00 – 20:59 UTC
    DEAD_ZONE = "DEAD_ZONE"    # 21:00 – 23:59 UTC


def classify_session(dt_utc=None):
    """Return Session for a UTC datetime (defaults to now)."""
    if dt_utc is None:
        dt_utc = datetime.now(timezone.utc)
    h = dt_utc.hour
    if 0 <= h < 8:
        return Session.ASIAN
    if 8 <= h < 13:
        return Session.LONDON
    if 13 <= h < 17:
        return Session.NY_OVERLAP
    if 17 <= h < 21:
        return Session.NY_AFTERNOON
    return Session.DEAD_ZONE


class LiveRegimeDetector:
    def __init__(
        self,
        lookback: int = 100,
        adx_threshold: float = 25.0,
        weak_adx_threshold: float = 15.0,
        atr_ratio_threshold: float = 2.0,
        slope_threshold: float = 0.001,
        efficiency_period: int = 20,
        vol_zscore_period: int = 100,
    ):
        self.lookback = lookback
        self.adx_threshold = adx_threshold
        self.weak_adx_threshold = weak_adx_threshold
        self.atr_ratio_threshold = atr_ratio_threshold
        self.slope_threshold = slope_threshold
        self.efficiency_period = efficiency_period
        self.vol_zscore_period = vol_zscore_period

        self.regime = Regime.UNKNOWN
        self.session = Session.DEAD_ZONE
        self.last_values = {}

    # ------------------------------------------------------------------------
    # PUBLIC API (unchanged signature — backwards compatible)
    # ------------------------------------------------------------------------
    def detect(self, df, dt_utc=None):
        """
        Detect current market regime.

        Args:
            df: DataFrame with columns Close, High, Low (case-sensitive)
            dt_utc: optional datetime in UTC for session classification
                    (defaults to now)
        """
        if df is None or len(df) < self.lookback:
            self.session = classify_session(dt_utc)
            return Regime.UNKNOWN, {
                "regime": "UNKNOWN",
                "session": self.session.value,
            }

        try:
            close = df["Close"].astype(float).values
            high  = df["High"].astype(float).values
            low   = df["Low"].astype(float).values
        except KeyError:
            self.session = classify_session(dt_utc)
            return Regime.UNKNOWN, {"regime": "UNKNOWN", "session": self.session.value}

        if len(close) == 0 or close[-1] == 0:
            self.session = classify_session(dt_utc)
            return Regime.UNKNOWN, {"regime": "UNKNOWN", "session": self.session.value}

        # --- Existing metrics: ADX, ATR, slope ---
        adx_series = self._compute_adx(high, low, close, period=14)
        adx_value = float(adx_series[-1]) if len(adx_series) and not np.isnan(adx_series[-1]) else 0.0

        atr_series = self._compute_atr(high, low, close, period=14)
        atr_value = float(atr_series[-1]) if len(atr_series) and not np.isnan(atr_series[-1]) else 0.0
        atr_ratio_pct = (atr_value / close[-1]) * 100.0

        if len(close) >= 40:
            ma = pd.Series(close).rolling(20).mean().values
            prev = ma[-20]
            slope = (ma[-1] - prev) / prev if prev != 0 else 0.0
        else:
            slope = 0.0

        # --- NEW: Efficiency Ratio (Kaufman) ---
        efficiency_ratio = self._compute_efficiency_ratio(close, self.efficiency_period)

        # --- NEW: Volatility z-score ---
        vol_zscore = self._compute_vol_zscore(atr_series, self.vol_zscore_period)

        # --- Regime decision (existing logic, unchanged) ---
        if atr_ratio_pct > self.atr_ratio_threshold:
            regime = Regime.HIGH_VOLATILITY
        elif adx_value > self.adx_threshold:
            if slope > self.slope_threshold:
                regime = Regime.STRONG_TREND_UP
            elif slope < -self.slope_threshold:
                regime = Regime.STRONG_TREND_DOWN
            else:
                regime = Regime.WEAK_TREND
        elif adx_value > self.weak_adx_threshold:
            regime = Regime.WEAK_TREND
        else:
            regime = Regime.RANGING

        # --- Session ---
        self.session = classify_session(dt_utc)

        self.regime = regime
        self.last_values = {
            # existing
            "adx": round(adx_value, 2),
            "atr": round(atr_value, 5),
            "atr_ratio_pct": round(float(atr_ratio_pct), 4),
            "slope": round(float(slope), 5),
            "regime": regime.name,
            # new
            "session": self.session.value,
            "efficiency_ratio": round(float(efficiency_ratio), 4),
            "vol_zscore": round(float(vol_zscore), 3),
        }
        return regime, self.last_values

    def adjust_strategy_params(self, params, regime):
        """Regime-adjusted parameter tweaks (unchanged)."""
        adjusted = params.copy()
        if regime == Regime.HIGH_VOLATILITY:
            if "stop_multiplier" in adjusted:
                adjusted["stop_multiplier"] *= 1.5
            if "take_profit_multiplier" in adjusted:
                adjusted["take_profit_multiplier"] *= 1.3
        elif regime in (Regime.STRONG_TREND_UP, Regime.STRONG_TREND_DOWN):
            if "stop_multiplier" in adjusted:
                adjusted["stop_multiplier"] *= 0.8
            if "take_profit_multiplier" in adjusted:
                adjusted["take_profit_multiplier"] *= 1.2
        elif regime == Regime.RANGING:
            if "entry_threshold" in adjusted:
                adjusted["entry_threshold"] *= 1.2
        return adjusted

    # ------------------------------------------------------------------------
    # NEW FEATURE HELPERS
    # ------------------------------------------------------------------------
    def _compute_efficiency_ratio(self, close, period):
        """
        Kaufman Efficiency Ratio: |net change| / sum(|bar-to-bar change|).

        Range [0, 1]:
          1.0 = perfect trend (every bar same direction)
          0.0 = perfect chop (net zero, lots of movement)
        """
        if len(close) < period + 1:
            return 0.0
        window = close[-(period + 1):]
        net_change = abs(window[-1] - window[0])
        path = np.abs(np.diff(window)).sum()
        if path == 0:
            return 0.0
        return float(net_change / path)

    def _compute_vol_zscore(self, atr_series, period):
        """Z-score of current ATR vs. its own rolling history."""
        if atr_series is None or len(atr_series) < period:
            return 0.0
        recent = atr_series[-period:]
        mu = np.nanmean(recent)
        sd = np.nanstd(recent)
        if sd == 0 or np.isnan(sd):
            return 0.0
        return float((atr_series[-1] - mu) / sd)

    # ------------------------------------------------------------------------
    # EXISTING HELPERS (unchanged)
    # ------------------------------------------------------------------------
    def _compute_atr(self, high, low, close, period=14):
        n = len(close)
        if n < 2:
            return np.array([0.0])
        tr = np.zeros(n)
        tr[0] = high[0] - low[0]
        for i in range(1, n):
            tr[i] = max(
                high[i] - low[i],
                abs(high[i] - close[i - 1]),
                abs(low[i] - close[i - 1]),
            )
        return pd.Series(tr).ewm(alpha=1.0 / period, adjust=False).mean().values

    def _compute_adx(self, high, low, close, period=14):
        n = len(close)
        if n < period + 1:
            return np.full(n, np.nan)
        high = np.asarray(high, dtype=float)
        low = np.asarray(low, dtype=float)
        close = np.asarray(close, dtype=float)

        up_move = np.zeros(n)
        down_move = np.zeros(n)
        up_move[1:] = high[1:] - high[:-1]
        down_move[1:] = low[:-1] - low[1:]

        plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
        minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

        tr = np.zeros(n)
        tr[0] = high[0] - low[0]
        for i in range(1, n):
            tr[i] = max(
                high[i] - low[i],
                abs(high[i] - close[i - 1]),
                abs(low[i] - close[i - 1]),
            )

        alpha = 1.0 / period
        tr_s = pd.Series(tr).ewm(alpha=alpha, adjust=False).mean().values
        plus_dm_s = pd.Series(plus_dm).ewm(alpha=alpha, adjust=False).mean().values
        minus_dm_s = pd.Series(minus_dm).ewm(alpha=alpha, adjust=False).mean().values

        with np.errstate(divide="ignore", invalid="ignore"):
            plus_di = 100.0 * plus_dm_s / tr_s
            minus_di = 100.0 * minus_dm_s / tr_s
            plus_di = np.where(tr_s > 0, plus_di, 0.0)
            minus_di = np.where(tr_s > 0, minus_di, 0.0)
            dx = 100.0 * np.abs(plus_di - minus_di) / (plus_di + minus_di)
            dx = np.where((plus_di + minus_di) > 0, dx, 0.0)

        return pd.Series(dx).ewm(alpha=alpha, adjust=False).mean().values
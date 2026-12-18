# quant_strategies/core/regime.py
"""
Market regime detection.

Classifies each bar into a MarketRegime using:
  - Trend strength (normalized SMA slope)
  - Volatility percentile (ATR%)
  - Efficiency ratio (Kaufman)

Returns regime NAMES (strings) matching MarketRegime.value, e.g.:
    'trending_up', 'trending_down', 'ranging', 'volatile', 'quiet'

No project imports — only stdlib + pandas + numpy.
"""
from enum import Enum
import numpy as np
import pandas as pd


class MarketRegime(Enum):
    TRENDING_UP = "trending_up"
    TRENDING_DOWN = "trending_down"
    RANGING = "ranging"
    VOLATILE = "volatile"
    QUIET = "quiet"
    UNKNOWN = "unknown"


class RegimeDetector:
    """
    Classifies each bar into a MarketRegime.
    
    Returns a pd.Series of STRINGS (regime names), not enum objects.
    This is intentional — it makes downstream comparison with
    StrategyConfig.allowed_regimes straightforward after value
    normalization.
    """

    def __init__(self, lookback: int = 50):
        self.lookback = max(int(lookback), 20)

    def detect(self, df: pd.DataFrame) -> pd.Series:
        """
        Returns a Series of regime name strings, aligned with df.index.
        
        Never returns NaN — unknown regimes default to 'ranging'.
        """
        if len(df) < self.lookback:
            return pd.Series(
                MarketRegime.RANGING.value,
                index=df.index,
                dtype=object,
            )

        close = df['close'].astype(float)
        high = df['high'].astype(float) if 'high' in df.columns else close
        low = df['low'].astype(float) if 'low' in df.columns else close

        # --- 1. Trend strength: normalized SMA slope
        sma = close.rolling(self.lookback, min_periods=10).mean()
        prev_sma = sma.shift(self.lookback)
        slope = (sma - prev_sma) / prev_sma.abs().replace(0, np.nan)
        trend_strength = slope.abs().fillna(0.0)

        # --- 2. Volatility percentile
        tr = pd.concat([
            high - low,
            (high - close.shift()).abs(),
            (low - close.shift()).abs(),
        ], axis=1).max(axis=1)
        atr = tr.rolling(self.lookback, min_periods=10).mean()
        atr_pct = (atr / close.abs().replace(0, np.nan)).fillna(0.0)

        # Rank against longer history for stability
        vol_rank = atr_pct.rolling(
            self.lookback * 3, min_periods=self.lookback,
        ).rank(pct=True).fillna(0.5)

        # --- 3. Efficiency ratio (Kaufman)
        direction = (close - close.shift(self.lookback)).abs()
        volatility = close.diff().abs().rolling(
            self.lookback, min_periods=10,
        ).sum()
        efficiency = (direction / volatility.replace(0, np.nan)).fillna(0.0)

        # --- Classify: start with RANGING as default
        regime = pd.Series(
            MarketRegime.RANGING.value,
            index=df.index,
            dtype=object,
        )

        # Trending: strong directional bias AND high efficiency
        trending = (trend_strength > 0.01) & (efficiency > 0.30)
        regime[trending & (slope > 0)] = MarketRegime.TRENDING_UP.value
        regime[trending & (slope < 0)] = MarketRegime.TRENDING_DOWN.value

        # Volatility overrides — ONLY at extremes (top/bottom 10%)
        # Lower thresholds would starve strategies of trading opportunities.
        regime[vol_rank > 0.90] = MarketRegime.VOLATILE.value
        regime[vol_rank < 0.10] = MarketRegime.QUIET.value

        return regime
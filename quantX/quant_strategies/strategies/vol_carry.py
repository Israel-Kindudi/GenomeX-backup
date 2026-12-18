# strategies/vol_carry.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType
from quant_strategies.indicators.vol_matrix import term_structure_slope


class Term_Structure_Carry(BaseStrategy):
    """
    Trades the vol futures term structure slope.
    Front/back month spread (or VIX/VIX3M proxy).

    Symmetric:
      - Short vol when contango (positive slope) and steep
      - Long vol when backwardation (negative slope) and steep
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        slope_lookback = p.get('slope_lookback', 60)
        entry_z = p.get('entry_z', 1.0)
        exit_z = p.get('exit_z', 0.3)
        max_hold = p.get('max_hold_bars', 20)

        # Slope: front vs back month
        if 'front_month' in df.columns and 'back_month' in df.columns:
            slope = term_structure_slope(df['front_month'], df['back_month'])
        else:
            # Proxy: VIX vs its 3-month SMA-based level
            front = df.get('vix', df['close'])
            back = front.rolling(60).mean()
            slope = (back - front) / front

        slope_z = (slope - slope.rolling(slope_lookback).mean()) / \
                  slope.rolling(slope_lookback).std().replace(0, np.nan)

        # Directional carry signal
        steep_contango = slope_z > entry_z
        steep_backward = slope_z < -entry_z

        # Momentum gate: don't enter against strong recent direction
        vix_mom = df['close'].pct_change(5)

        long_entry = steep_backward & (vix_mom > 0)
        short_entry = steep_contango & (vix_mom < 0)

        long_exit = (slope_z > -exit_z) | (vix_mom < 0)
        short_exit = (slope_z < exit_z) | (vix_mom > 0)

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (slope_z.abs() / 2).clip(0, 1)
        return self._apply_regime_filter(df)
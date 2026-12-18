# strategies/weltrade_rv_gap.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType
from quant_strategies.indicators.synthetic_vol import (
    theoretical_bar_vol, bars_per_year_from_interval, realized_vol_bar
)


class Weltrade_RealizedImpliedGap(BaseStrategy):
    """
    Compares rolling realized vol vs the KNOWN parameter.
    When realized >> theoretical → volatility is elevated → fade moves.
    When realized << theoretical → volatility is suppressed → follow moves.
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        vol_param = p.get('vol_param', 75)
        interval = p.get('bar_interval', '1min')
        rv_window = p.get('rv_window', 100)
        z_entry = p.get('z_entry', 1.5)
        exit_z = p.get('exit_z', 0.2)

        returns = np.log(df['close']).diff()
        rv = realized_vol_bar(returns, rv_window)
        theo = theoretical_bar_vol(vol_param, bars_per_year_from_interval(interval))

        # Log-ratio: symmetric around 0
        vol_ratio = np.log(rv / theo)

        # Z-score of the ratio
        ratio_mean = vol_ratio.rolling(rv_window * 3).mean()
        ratio_std = vol_ratio.rolling(rv_window * 3).std()
        ratio_z = (vol_ratio - ratio_mean) / ratio_std.replace(0, np.nan)

        # Price momentum to align direction
        mom = df['close'].pct_change(rv_window // 4)

        # High realized → fade the momentum
        long_entry = (ratio_z > z_entry) & (mom < 0) & (ratio_z.shift(1) <= z_entry)
        short_entry = (ratio_z > z_entry) & (mom > 0) & (ratio_z.shift(1) <= z_entry)

        # Low realized → follow momentum
        long_entry |= (ratio_z < -z_entry) & (mom > 0) & (ratio_z.shift(1) >= -z_entry)
        short_entry |= (ratio_z < -z_entry) & (mom < 0) & (ratio_z.shift(1) >= -z_entry)

        long_exit = (ratio_z.abs() < exit_z) | (mom < 0)
        short_exit = (ratio_z.abs() < exit_z) | (mom > 0)

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (ratio_z.abs() / 2.5).clip(0, 1)

        df['realized_vol'] = rv
        df['vol_ratio_z'] = ratio_z
        return self._apply_regime_filter(df)
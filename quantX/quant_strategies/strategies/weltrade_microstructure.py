# strategies/weltrade_microstructure.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType


class Weltrade_Serial_Correlation_Cascade(BaseStrategy):
    """
    Detects deviations of serial autocorrelation from 0 (the GBM prediction).
    Positive ACF at lag k → momentum → follow
    Negative ACF at lag k → reversion → fade
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        window = p.get('acf_window', 200)
        lags = p.get('lags', [1, 2, 5, 10])
        z_entry = p.get('acf_z_entry', 2.0)
        exit_z = p.get('acf_exit_z', 0.3)

        returns = np.log(df['close']).diff()

        # Rolling autocorrelations at each lag
        acfs = pd.DataFrame(index=df.index)
        for lag in lags:
            acfs[f'acf_{lag}'] = returns.rolling(window).apply(
                lambda x: pd.Series(x).autocorr(lag), raw=False
            )

        # Combined score: weighted sum of ACFs
        # Under GBM, this should be ~ 0
        weights = np.array([1.0 / lag for lag in lags])
        weights = weights / weights.sum()
        acf_combo = (acfs.values * weights).sum(axis=1)
        acf_combo = pd.Series(acf_combo, index=df.index)

        # Standardize: deviation from historical mean acf
        acf_mean = acf_combo.rolling(window * 3).mean()
        acf_std = acf_combo.rolling(window * 3).std()
        acf_z = (acf_combo - acf_mean) / acf_std.replace(0, np.nan)

        # Recent price direction
        short_mom = returns.rolling(5).sum()

        # Positive ACF anomaly → trending → follow momentum
        follow_long = (acf_z > z_entry) & (short_mom > 0)
        follow_short = (acf_z > z_entry) & (short_mom < 0)

        # Negative ACF anomaly → reversion → fade momentum
        fade_long = (acf_z < -z_entry) & (short_mom < 0)
        fade_short = (acf_z < -z_entry) & (short_mom > 0)

        long_entry = (follow_long | fade_long) & ~(follow_long | fade_long).shift(1).fillna(False)
        short_entry = (follow_short | fade_short) & ~(follow_short | fade_short).shift(1).fillna(False)

        long_exit = (acf_z.abs() < exit_z) | (short_mom < 0)
        short_exit = (acf_z.abs() < exit_z) | (short_mom > 0)

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (acf_z.abs() / 4).clip(0, 1)

        for lag in lags:
            df[f'acf_{lag}'] = acfs[f'acf_{lag}']
        df['acf_combo_z'] = acf_z
        return self._apply_regime_filter(df)
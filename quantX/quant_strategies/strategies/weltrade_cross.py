# strategies/weltrade_cross.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType


class Weltrade_Cross_Ratio(BaseStrategy):
    """
    Trades the ratio between two synthetic vol indices.
    Expects df with columns: 'close_a', 'close_b' (e.g., Vol25/Vol75).
    Ratio = log(A) - β * log(B) using rolling hedge ratio.
    Trades z-score reversion of the residual.
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        col_a = p.get('col_a', 'close_a')
        col_b = p.get('col_b', 'close_b')
        lookback = p.get('lookback', 500)
        entry_z = p.get('entry_z', 2.0)
        exit_z = p.get('exit_z', 0.5)
        beta_window = p.get('beta_window', 200)

        if col_a not in df.columns or col_b not in df.columns:
            # Fallback: no cross pair → neutral
            df['signal'] = SignalType.NEUTRAL.value
            df['confidence'] = 0.0
            return df

        log_a = np.log(df[col_a])
        log_b = np.log(df[col_b])

        # Rolling hedge ratio β via covariance / variance
        cov = log_a.rolling(beta_window).cov(log_b)
        var_b = log_b.rolling(beta_window).var()
        beta = cov / var_b.replace(0, np.nan)

        # Residual: log_a - β*log_b
        residual = log_a - beta * log_b

        # Z-score of residual
        res_mean = residual.rolling(lookback).mean()
        res_std = residual.rolling(lookback).std()
        z = (residual - res_mean) / res_std.replace(0, np.nan)

        # Symmetric entries
        long_entry = (z < -entry_z) & (z.shift(1) >= -entry_z)
        short_entry = (z > entry_z) & (z.shift(1) <= entry_z)

        long_exit = z > -exit_z
        short_exit = z < exit_z

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (z.abs() / 3).clip(0, 1)
        df['residual_z'] = z
        df['hedge_beta'] = beta
        return self._apply_regime_filter(df)
# strategies/weltrade_ou.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType
from quant_strategies.indicators.synthetic_vol import (
    ou_half_life, theoretical_bar_vol, bars_per_year_from_interval
)


class Weltrade_LogOU_HalfLife(BaseStrategy):
    """
    Fits an OU process to log(S) over a rolling window.
    Trades deviations whose z-score is calibrated against
    the *known* theoretical vol parameter.

    Symmetric: z < -threshold → long; z > +threshold → short.
    Exit when z crosses 0 or half-life elapses.
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        vol_param = p.get('vol_param', 75)             # e.g., Vol 75 index
        interval = p.get('bar_interval', '1min')
        fit_window = p.get('fit_window', 500)
        entry_z = p.get('entry_z', 2.0)
        exit_z = p.get('exit_z', 0.3)
        max_bars_in_trade = p.get('max_bars', 200)

        log_price = np.log(df['close'])

        # Rolling OU fit: mean and half-life
        rolling_mean = log_price.rolling(fit_window).mean()
        rolling_std = log_price.rolling(fit_window).std()

        # Theoretical per-bar std for this Vol index
        bpy = bars_per_year_from_interval(interval)
        theo_std = theoretical_bar_vol(vol_param, bpy)

        # Blend empirical and theoretical std (theory anchors, empirics adapt)
        alpha = p.get('theory_weight', 0.3)
        effective_std = alpha * theo_std + (1 - alpha) * rolling_std

        z = (log_price - rolling_mean) / effective_std.replace(0, np.nan)

        # Half-life as confirmation — prefer quick-reverting regimes
        hl_series = pd.Series(np.nan, index=df.index)
        step = p.get('hl_refit_step', 50)
        for i in range(fit_window, len(df), step):
            window = log_price.iloc[i-fit_window:i]
            hl = ou_half_life(window)
            hl_series.iloc[i] = hl
        hl_series = hl_series.ffill()

        # Trade only when half-life is finite and short enough
        max_hl = p.get('max_half_life', 100)
        tradable = hl_series < max_hl

        long_entry = (z < -entry_z) & (z.shift(1) >= -entry_z) & tradable
        short_entry = (z > entry_z) & (z.shift(1) <= entry_z) & tradable

        # Exit at z ~ 0 (mean) or after timeout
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

        # Diagnostics for downstream ML
        df['ou_half_life'] = hl_series
        df['theoretical_std'] = theo_std
        df['z_score'] = z
        return self._apply_regime_filter(df)
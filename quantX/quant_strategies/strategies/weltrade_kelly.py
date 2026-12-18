# strategies/weltrade_kelly.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType
from quant_strategies.indicators.synthetic_vol import (
    theoretical_bar_vol, bars_per_year_from_interval
)


class Weltrade_GBM_Kelly(BaseStrategy):
    """
    Assumes log-price follows GBM. Estimates rolling μ, σ.
    Position size = clip(μ/σ², -k, +k) (Kelly fraction, capped).
    Signals are tri-state: LONG if size > threshold, SHORT if < -threshold.
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        vol_param = p.get('vol_param', 75)
        interval = p.get('bar_interval', '1min')
        window = p.get('fit_window', 500)
        kelly_cap = p.get('kelly_cap', 2.0)
        signal_threshold = p.get('signal_threshold', 0.25)
        min_r2 = p.get('min_r2', 0.0)

        log_price = np.log(df['close'])
        log_ret = log_price.diff()

        # Rolling drift and variance
        mu = log_ret.rolling(window).mean()
        var = log_ret.rolling(window).var()

        # Theoretical variance anchor
        bpy = bars_per_year_from_interval(interval)
        theo_var = theoretical_bar_vol(vol_param, bpy) ** 2

        # Blend: shrink mu to 0 (prior belief: no drift), use theory for var
        alpha = p.get('mu_shrink', 0.7)  # weight on zero
        mu_shrunk = (1 - alpha) * mu
        var_blend = 0.5 * var + 0.5 * theo_var

        # Kelly fraction
        kelly = mu_shrunk / var_blend.replace(0, np.nan)
        kelly = kelly.clip(-kelly_cap, kelly_cap)

        # Smooth to avoid whipsaw
        kelly_smooth = kelly.rolling(20).mean()

        long_entry = (kelly_smooth > signal_threshold) & \
                     (kelly_smooth.shift(1) <= signal_threshold)
        short_entry = (kelly_smooth < -signal_threshold) & \
                      (kelly_smooth.shift(1) >= -signal_threshold)

        long_exit = kelly_smooth < 0
        short_exit = kelly_smooth > 0

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (kelly_smooth.abs() / kelly_cap).clip(0, 1)

        # Store size for downstream — this is the key output
        df['kelly_fraction'] = kelly_smooth
        df['rolling_mu'] = mu_shrunk
        df['rolling_var'] = var_blend
        return self._apply_regime_filter(df)
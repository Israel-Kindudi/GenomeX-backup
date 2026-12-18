# strategies/weltrade_hurst.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType


class Weltrade_Hurst_Deviation(BaseStrategy):
    """
    GBM ⇒ H = 0.5. Deviations are:
      H < 0.5 → synthetic is mean-reverting → fade extremes
      H > 0.5 → synthetic is trending → follow breakouts
    """

    def __init__(self, config):
        super().__init__(config)

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        hurst_window = p.get('hurst_window', 200)
        hurst_step = p.get('hurst_step', 25)
        entry_z = p.get('entry_z', 1.5)
        h_threshold = p.get('hurst_threshold', 0.05)

        log_price = np.log(df['close'])

        # Rolling Hurst via R/S
        hurst_series = pd.Series(np.nan, index=df.index)
        for i in range(hurst_window, len(df), hurst_step):
            window = log_price.iloc[i-hurst_window:i]
            h = self._hurst_rs(window.values)
            hurst_series.iloc[i] = h
        hurst_series = hurst_series.ffill()

        # Deviation from expected 0.5
        h_dev = hurst_series - 0.5

        # Mean-reverting regime
        mr_regime = h_dev < -h_threshold
        # Trending regime
        trend_regime = h_dev > h_threshold

        # Z-score of log price for entries
        mean = log_price.rolling(hurst_window).mean()
        std = log_price.rolling(hurst_window).std()
        z = (log_price - mean) / std.replace(0, np.nan)

        # In MR regime: fade z extremes
        mr_long = mr_regime & (z < -entry_z) & (z.shift(1) >= -entry_z)
        mr_short = mr_regime & (z > entry_z) & (z.shift(1) <= entry_z)

        # In trend regime: ride breakouts
        trend_long = trend_regime & (z > entry_z) & (z.shift(1) <= entry_z)
        trend_short = trend_regime & (z < -entry_z) & (z.shift(1) >= -entry_z)

        long_entry = mr_long | trend_long
        short_entry = mr_short | trend_short

        # Exits: MR exits at z=0; trend exits at z reversal
        long_exit = (mr_regime & (z > 0)) | (trend_regime & (z < 0))
        short_exit = (mr_regime & (z < 0)) | (trend_regime & (z > 0))

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (h_dev.abs() / 0.15).clip(0, 1)

        df['hurst'] = hurst_series
        df['hurst_dev'] = h_dev
        return df

    def _hurst_rs(self, ts: np.ndarray) -> float:
        if len(ts) < 20:
            return np.nan
        try:
            lags = np.unique(np.round(np.logspace(0.3, np.log10(len(ts)//2), 12)).astype(int))
            tau = []
            for lag in lags:
                if lag < 2 or lag >= len(ts):
                    continue
                diff = ts[lag:] - ts[:-lag]
                sd = np.std(diff)
                if sd > 0:
                    tau.append(sd)
            if len(tau) < 3:
                return np.nan
            poly = np.polyfit(np.log(lags[:len(tau)]), np.log(tau), 1)
            return poly[0]
        except Exception:
            return np.nan
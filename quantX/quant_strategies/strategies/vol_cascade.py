# strategies/vol_cascade.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType


class Vol_of_Vol_Cascade(BaseStrategy):
    """
    VVIX as leading indicator of VIX regime shifts.
    Uses a lead-lag probability matrix P(VIX_up | VVIX_spike_k_bars_ago).
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        vvix_col = p.get('vvix_col', 'vvix')
        vix_col = p.get('vix_col', 'vix')
        max_lag = p.get('max_lag', 10)
        lookback = p.get('lookback', 500)
        trigger_z = p.get('trigger_z', 1.5)

        if vvix_col not in df.columns:
            # Fallback: construct vol-of-vol from VIX rolling std
            df['vvix'] = df['close'].pct_change().rolling(20).std() * 100
            vvix_col = 'vvix'

        vvix = df[vvix_col]
        vix = df[vix_col]

        vvix_z = (vvix - vvix.rolling(60).mean()) / vvix.rolling(60).std().replace(0, np.nan)
        vix_ret = vix.pct_change()

        # Build lead-lag probability matrix
        # P(VIX_up_at_t | VVIX_spike_at_t-lag)
        vvix_spike = (vvix_z > trigger_z).astype(int)

        # Rolling conditional probability by lag
        lag_probs = pd.DataFrame(index=df.index, columns=range(1, max_lag + 1), dtype=float)

        for lag in range(1, max_lag + 1):
            spike_prev = vvix_spike.shift(lag)
            vix_up = (vix_ret > 0).astype(int)
            # Rolling window conditional probability
            joint = (spike_prev & vix_up).rolling(lookback).mean()
            marginal = spike_prev.rolling(lookback).mean()
            lag_probs[lag] = joint / marginal.replace(0, np.nan)

        # Aggregate probability of VIX up across lags (weighted by recency)
        weights = np.exp(-np.arange(1, max_lag + 1) / (max_lag / 2))
        weights = weights / weights.sum()
        p_vix_up = (lag_probs * weights).sum(axis=1)
        p_vix_down = 1 - p_vix_up

        # Symmetric entry: strong divergence from 0.5
        edge = p_vix_up - 0.5
        strong_edge = (edge.abs() > 0.15) & (vvix_spike == 1)

        long_entry = strong_edge & (p_vix_up > 0.5)
        short_entry = strong_edge & (p_vix_up < 0.5)

        # Exit when edge collapses or VIX already moved
        long_exit = (p_vix_up < 0.55) | (vix_ret.shift(1) > 0.05)
        short_exit = (p_vix_up > 0.45) | (vix_ret.shift(1) < -0.05)

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (edge.abs() * 2).clip(0, 1)
        return self._apply_regime_filter(df)
# strategies/vol_vrp.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType
from quant_strategies.indicators.vol_matrix import realized_vol, discrete_state


class Variance_Risk_Premium_Matrix(BaseStrategy):
    """
    Trades the 2D (implied, realized) state matrix.
    Uses the historical conditional PnL matrix to route.

    Symmetric:
      - Long vol when realized > implied AND realized accelerating
      - Short vol when implied >> realized AND implied decelerating
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        rv_window = p.get('rv_window', 21)
        lookback = p.get('state_lookback', 252)
        n_bins = p.get('n_bins', 4)
        vrp_entry_z = p.get('vrp_entry_z', 1.0)
        vrp_exit_z = p.get('vrp_exit_z', 0.2)

        # Implied vol: use 'vix' column or fallback
        iv = df.get('vix', df['close']).copy()

        # Realized vol from underlying returns if available, else from iv returns
        if 'underlying_close' in df.columns:
            rv = realized_vol(df['underlying_close'].pct_change(), rv_window)
        else:
            rv = realized_vol(df['close'].pct_change(), rv_window)

        # Variance risk premium (log-space to handle scale)
        vrp = np.log(iv + 1) - np.log(rv + 1)

        # Rolling z-score of VRP
        vrp_mean = vrp.rolling(lookback).mean()
        vrp_std = vrp.rolling(lookback).std()
        vrp_z = (vrp - vrp_mean) / vrp_std.replace(0, np.nan)

        # Build historical PnL matrix over (iv_state, rv_state)
        iv_state = discrete_state(iv, n_bins)
        rv_state = discrete_state(rv, n_bins)

        # Forward returns of VIX (as proxy for vol PnL)
        fwd_ret = df['close'].pct_change(p.get('forward_horizon', 5)).shift(-p.get('forward_horizon', 5))

        # Conditional expectation matrix E[return | iv_state, rv_state]
        matrix = np.zeros((n_bins, n_bins))
        counts = np.zeros((n_bins, n_bins))
        for i in range(len(df)):
            if pd.isna(iv_state.iloc[i]) or pd.isna(rv_state.iloc[i]) or pd.isna(fwd_ret.iloc[i]):
                continue
            matrix[int(iv_state.iloc[i]), int(rv_state.iloc[i])] += fwd_ret.iloc[i]
            counts[int(iv_state.iloc[i]), int(rv_state.iloc[i])] += 1
        matrix = matrix / np.maximum(counts, 1)

        # Current conditional expected return
        expected_move = pd.Series(np.nan, index=df.index)
        for i in range(len(df)):
            if pd.isna(iv_state.iloc[i]) or pd.isna(rv_state.iloc[i]):
                continue
            expected_move.iloc[i] = matrix[int(iv_state.iloc[i]), int(rv_state.iloc[i])]

        # Normalize expected move across rolling window
        em_z = (expected_move - expected_move.rolling(lookback).mean()) / \
               expected_move.rolling(lookback).std().replace(0, np.nan)

        # Symmetric entries: VRP extreme + matrix confirms direction
        long_entry = (vrp_z < -vrp_entry_z) & (em_z > 0)
        short_entry = (vrp_z > vrp_entry_z) & (em_z < 0)

        long_exit = (vrp_z > -vrp_exit_z) | (em_z < 0)
        short_exit = (vrp_z < vrp_exit_z) | (em_z > 0)

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (vrp_z.abs() / 3).clip(0, 1)

        # Store matrices for introspection / ML feature extraction
        df.attrs['vrp_matrix'] = matrix
        df.attrs['vrp_counts'] = counts

        return self._apply_regime_filter(df)
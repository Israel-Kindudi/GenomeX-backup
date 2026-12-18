# strategies/weltrade_moments.py
import pandas as pd
import numpy as np
from scipy.stats import skew, kurtosis
from quant_strategies.core.base import BaseStrategy, SignalType
from quant_strategies.indicators.vol_matrix import discrete_state


class Weltrade_Moment_Matrix(BaseStrategy):
    """
    Builds conditional expectation matrix over (skew, kurtosis) states.
    Trades states with historically strong directional bias.
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        mom_window = p.get('moments_window', 100)
        n_bins = p.get('n_bins', 4)
        lookback = p.get('matrix_lookback', 1000)
        forward_horizon = p.get('forward_horizon', 20)
        edge_threshold = p.get('edge_threshold', 0.3)

        returns = np.log(df['close']).diff()

        # Rolling moments
        roll_skew = returns.rolling(mom_window).apply(
            lambda x: skew(x), raw=True
        )
        roll_kurt = returns.rolling(mom_window).apply(
            lambda x: kurtosis(x, fisher=False), raw=True
        )

        # Discretize
        skew_state = discrete_state(roll_skew.fillna(0), n_bins)
        kurt_state = discrete_state(roll_kurt.fillna(3), n_bins)

        # Forward return (in units of realized vol for comparability)
        fwd_ret = np.log(df['close']).diff(forward_horizon).shift(-forward_horizon)
        rv = returns.rolling(mom_window).std()
        fwd_ret_norm = fwd_ret / (rv * np.sqrt(forward_horizon)).replace(0, np.nan)

        # Build conditional expectation matrix
        matrix = np.zeros((n_bins, n_bins))
        counts = np.zeros((n_bins, n_bins))
        for i in range(lookback, len(df)):
            if pd.isna(skew_state.iloc[i]) or pd.isna(kurt_state.iloc[i]) or \
               pd.isna(fwd_ret_norm.iloc[i]):
                continue
            matrix[int(skew_state.iloc[i]), int(kurt_state.iloc[i])] += fwd_ret_norm.iloc[i]
            counts[int(skew_state.iloc[i]), int(kurt_state.iloc[i])] += 1

        # Shrink toward zero for low-count cells
        min_count = p.get('min_count', 20)
        matrix = matrix / np.maximum(counts, 1)
        matrix[counts < min_count] = 0  # ignore unreliable cells

        # Current expected return
        exp_ret = pd.Series(np.nan, index=df.index)
        for i in range(len(df)):
            if pd.isna(skew_state.iloc[i]) or pd.isna(kurt_state.iloc[i]):
                continue
            exp_ret.iloc[i] = matrix[int(skew_state.iloc[i]), int(kurt_state.iloc[i])]

        long_entry = exp_ret > edge_threshold
        short_entry = exp_ret < -edge_threshold

        long_exit = exp_ret <= 0
        short_exit = exp_ret >= 0

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        signal[long_entry & ~long_entry.shift(1).fillna(False)] = SignalType.LONG_ENTRY.value
        signal[long_exit & ~long_exit.shift(1).fillna(False)] = SignalType.LONG_EXIT.value
        signal[short_entry & ~short_entry.shift(1).fillna(False)] = SignalType.SHORT_ENTRY.value
        signal[short_exit & ~short_exit.shift(1).fillna(False)] = SignalType.SHORT_EXIT.value
        df['signal'] = signal
        df['confidence'] = (exp_ret.abs() / 1.0).clip(0, 1)

        df.attrs['moment_matrix'] = matrix
        df.attrs['moment_counts'] = counts
        return self._apply_regime_filter(df)
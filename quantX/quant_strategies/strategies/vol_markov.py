# strategies/vol_markov.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType
from quant_strategies.indicators.vol_matrix import (
    discrete_state, build_transition_matrix,
    stationary_distribution, regime_entropy
)


class Markov_Regime_Transition(BaseStrategy):
    """
    Learns a Markov transition matrix over discrete vol states.
    Uses forward-projected state distribution to score direction.

    Symmetric:
      - Long vol when P(next_state high) dominates
      - Short vol when P(next_state low) dominates
    Regime awareness is native — the state itself IS the regime.
    """

    def __init__(self, config):
        super().__init__(config)
        self.P_ = None
        self.pi_ = None
        self.states_ = None

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        n_states = p.get('n_states', 5)
        refit_window = p.get('refit_window', 500)
        horizon = p.get('horizon', 5)  # steps ahead to project
        edge_threshold = p.get('edge_threshold', 0.15)
        min_entropy = p.get('min_entropy', 0.5)

        # Choose the vol series: VIX, or realized vol proxy
        vol_series = df.get('vix', df['close'])

        # Rolling state discretization
        states = discrete_state(vol_series, n_states)

        # Rolling transition matrix + projection
        probs_next_high = pd.Series(np.nan, index=df.index)
        probs_next_low = pd.Series(np.nan, index=df.index)
        entropy_series = pd.Series(np.nan, index=df.index)

        states_arr = states.values
        for i in range(refit_window, len(states_arr)):
            window = states_arr[i-refit_window:i]
            P = build_transition_matrix(pd.Series(window), n_states)

            current = int(states_arr[i-1])
            # Project state distribution `horizon` steps forward
            proj = np.linalg.matrix_power(P, horizon)[current]

            # Probability mass on top vs bottom third
            low_cut = n_states // 3
            high_cut = n_states - low_cut
            probs_next_low.iloc[i] = proj[:low_cut+1].sum()
            probs_next_high.iloc[i] = proj[high_cut:].sum()
            entropy_series.iloc[i] = regime_entropy(proj)

        # High entropy → uncertain regime → stand aside
        confident = entropy_series < min_entropy

        # Symmetric edge-based entries
        long_entry = (
            (probs_next_high - probs_next_low > edge_threshold) &
            (probs_next_high.shift(1) - probs_next_low.shift(1) <= edge_threshold) &
            confident
        )
        short_entry = (
            (probs_next_low - probs_next_high > edge_threshold) &
            (probs_next_low.shift(1) - probs_next_high.shift(1) <= edge_threshold) &
            confident
        )

        # Exit when edge collapses to zero or reverses
        long_exit = (probs_next_high < probs_next_low) | (entropy_series > min_entropy)
        short_exit = (probs_next_low < probs_next_high) | (entropy_series > min_entropy)

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal

        # Confidence = normalized probability edge
        edge = (probs_next_high - probs_next_low).abs()
        df['confidence'] = (edge / edge.rolling(100).max()).clip(0, 1)

        # Regime = state label
        df['regime'] = states.astype(str)
        return df
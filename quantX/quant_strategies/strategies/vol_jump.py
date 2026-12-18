# strategies/vol_jump.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType
from quant_strategies.indicators.vol_matrix import kalman_filter_1d


class Jump_Diffusion_Vol_Regime(BaseStrategy):
    """
    Detects jump regimes via bipower variation.
    BPV (bipower variation) is robust to jumps; RV includes them.
    Jump ratio = (RV - BPV) / RV.
    High jump ratio → trending vol (ride it)
    Low jump ratio → diffusion (fade it)
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        window = p.get('window', 20)
        jump_threshold = p.get('jump_threshold', 0.3)
        z_entry = p.get('z_entry', 1.5)

        vix = df.get('vix', df['close'])
        log_ret = np.log(vix + 1).diff()

        # Realized variance
        rv = (log_ret ** 2).rolling(window).sum()

        # Bipower variation (robust to jumps)
        abs_ret = log_ret.abs()
        bpv = (np.pi / 2) * (abs_ret * abs_ret.shift(1)).rolling(window).sum()

        # Jump ratio: how much of RV comes from jumps
        jump_ratio = (rv - bpv) / rv.replace(0, np.nan)
        jump_ratio = jump_ratio.clip(0, 1)

        # Kalman-smoothed latent level
        log_vix_vals = np.log(vix + 1).values
        kalman_level = kalman_filter_1d(log_vix_vals, Q=1e-4, R=5e-3)
        kalman_series = pd.Series(kalman_level, index=df.index)
        deviation = np.log(vix + 1) - kalman_series

        # Z-score of deviation
        dev_z = (deviation - deviation.rolling(60).mean()) / \
                deviation.rolling(60).std().replace(0, np.nan)

        # Regime: high jump ratio = trending vol regime
        trending_regime = jump_ratio > jump_threshold

        # In trending regime: momentum
        # In diffusion regime: mean reversion
        long_entry = (
            (trending_regime & (dev_z > z_entry) & (dev_z.shift(1) <= z_entry)) |
            (~trending_regime & (dev_z < -z_entry) & (dev_z.shift(1) >= -z_entry))
        )
        short_entry = (
            (trending_regime & (dev_z < -z_entry) & (dev_z.shift(1) >= -z_entry)) |
            (~trending_regime & (dev_z > z_entry) & (dev_z.shift(1) <= z_entry))
        )

        long_exit = (dev_z < 0) if trending_regime.any() else (dev_z > 0)
        short_exit = (dev_z > 0) if trending_regime.any() else (dev_z < 0)

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (jump_ratio - jump_threshold).abs().clip(0, 1)

        # Store diagnostic
        df['jump_ratio'] = jump_ratio
        df['kalman_level'] = kalman_series

        return self._apply_regime_filter(df)
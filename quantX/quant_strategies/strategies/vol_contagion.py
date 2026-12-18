# strategies/vol_contagion.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType


class Volatility_Contagion_PCA(BaseStrategy):
    """
    PCA on cross-asset vol index correlation matrix.
    Trades reversion of the first principal component (global vol factor).

    Symmetric:
      - Long the most depressed vol index when PC1 is high
      - Short the most elevated vol index when PC1 is low
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        vol_cols = p.get('vol_columns', ['vix', 'vvix', 'move', 'gvz'])
        corr_window = p.get('corr_window', 60)
        pc1_entry_z = p.get('pc1_entry_z', 1.5)

        # Filter to available columns
        vol_cols = [c for c in vol_cols if c in df.columns]
        if len(vol_cols) < 2:
            # Fallback: single-asset z-score reversion
            z = (df['close'] - df['close'].rolling(50).mean()) / \
                df['close'].rolling(50).std().replace(0, np.nan)
            long_entry = z < -pc1_entry_z
            short_entry = z > pc1_entry_z
            long_exit = z > 0
            short_exit = z < 0

            signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
            # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)

        # Log-vol returns
        log_vols = np.log(df[vol_cols] + 1)
        vol_returns = log_vols.pct_change().dropna()

        # Rolling PCA
        pc1_series = pd.Series(np.nan, index=df.index)
        pc1_var_expl = pd.Series(np.nan, index=df.index)
        loadings_history = []

        for i in range(corr_window, len(df)):
            window = vol_returns.iloc[i-corr_window:i]
            if window.isna().any().any():
                continue
            # Correlation matrix
            corr = window.corr().values
            # Eigendecomposition
            eigvals, eigvecs = np.linalg.eigh(corr)
            # Sort descending
            idx = np.argsort(eigvals)[::-1]
            eigvals = eigvals[idx]
            eigvecs = eigvecs[:, idx]

            # PC1 score for current observation
            current_ret = vol_returns.iloc[i].values
            # Standardize by window std
            std = window.std().values
            std[std == 0] = 1
            z_ret = (current_ret - window.mean().values) / std

            pc1_series.iloc[i] = np.dot(z_ret, eigvecs[:, 0])
            pc1_var_expl.iloc[i] = eigvals[0] / eigvals.sum()
            loadings_history.append(eigvecs[:, 0])

        # Reversion: extreme PC1 → fade
        pc1_z = (pc1_series - pc1_series.rolling(corr_window*2).mean()) / \
                pc1_series.rolling(corr_window*2).std().replace(0, np.nan)

        # High PC1 = all vol indices spiking together (contagion)
        # Low PC1 = all vol indices collapsing (complacency)
        long_entry = (pc1_z < -pc1_entry_z) & (pc1_z.shift(1) >= -pc1_entry_z)
        short_entry = (pc1_z > pc1_entry_z) & (pc1_z.shift(1) <= pc1_entry_z)

        long_exit = pc1_z > 0
        short_exit = pc1_z < 0

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (pc1_z.abs() / 3).clip(0, 1)

        # Store PCA info
        df['pc1'] = pc1_series
        df['pc1_var_expl'] = pc1_var_expl

        return self._apply_regime_filter(df)
# strategies/statistical.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType
from quant_strategies.indicators.trend import sma, ema


class ZScore_Reversion(BaseStrategy):
    """
    Statistical mean reversion: z-score of price vs rolling mean.
    Symmetric: -Z entry (long) / +Z entry (short).
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        lookback = p.get('lookback', 50)
        z_entry = p.get('z_entry', 2.0)
        z_exit = p.get('z_exit', 0.5)

        mean = df['close'].rolling(lookback).mean()
        std = df['close'].rolling(lookback).std()
        z = (df['close'] - mean) / std.replace(0, np.nan)

        long_entry = (z < -z_entry) & (z.shift(1) >= -z_entry)
        short_entry = (z > z_entry) & (z.shift(1) <= z_entry)

        long_exit = z > -z_exit
        short_exit = z < z_exit

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (z.abs() / z_entry).clip(0, 3) / 3
        return self._apply_regime_filter(df)


class Pairs_Trading(BaseStrategy):
    """
    Cointegrated pair spread trading.
    Expects df with 'close' and 'close_pair' columns.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        lookback = p.get('lookback', 100)
        z_entry = p.get('z_entry', 2.0)
        z_exit = p.get('z_exit', 0.5)

        if 'close_pair' not in df.columns:
            # Fallback: use price vs its own MA
            spread = df['close'] - df['close'].rolling(lookback).mean()
        else:
            # Rolling hedge ratio via OLS
            hedge = df['close'].rolling(lookback).cov(df['close_pair']) / \
                    df['close_pair'].rolling(lookback).var()
            spread = df['close'] - hedge * df['close_pair']

        mean = spread.rolling(lookback).mean()
        std = spread.rolling(lookback).std()
        z = (spread - mean) / std.replace(0, np.nan)

        long_entry = (z < -z_entry) & (z.shift(1) >= -z_entry)
        short_entry = (z > z_entry) & (z.shift(1) <= z_entry)

        long_exit = z > -z_exit
        short_exit = z < z_exit

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class Hurst_Regime_Switch(BaseStrategy):
    """
    Hurst exponent gates strategy:
      H < 0.5 → mean reverting → trade Z-score reversion
      H > 0.5 → trending → trade breakout
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        hurst_window = p.get('hurst_window', 100)
        z_entry = p.get('z_entry', 1.5)

        # Rolling Hurst (simplified R/S)
        def rolling_hurst(series, window):
            result = np.full(len(series), np.nan)
            for i in range(window, len(series)):
                window_data = series.iloc[i-window:i].values
                result[i] = self._hurst_rs(window_data)
            return pd.Series(result, index=series.index)

        hurst = rolling_hurst(df['close'].pct_change().dropna(), hurst_window)
        hurst = hurst.reindex(df.index)

        mean = df['close'].rolling(50).mean()
        std = df['close'].rolling(50).std()
        z = (df['close'] - mean) / std.replace(0, np.nan)

        upper_channel = df['high'].rolling(20).max().shift(1)
        lower_channel = df['low'].rolling(20).min().shift(1)

        # Regime-routed entries
        mr_long = (hurst < 0.5) & (z < -z_entry)
        mr_short = (hurst < 0.5) & (z > z_entry)
        trend_long = (hurst >= 0.5) & (df['close'] > upper_channel)
        trend_short = (hurst >= 0.5) & (df['close'] < lower_channel)

        long_entry = mr_long | trend_long
        short_entry = mr_short | trend_short

        long_exit = (z > 0) & (hurst < 0.5) | \
                    ((df['close'] < df['close'].rolling(10).mean()) & (hurst >= 0.5))
        short_exit = (z < 0) & (hurst < 0.5) | \
                     ((df['close'] > df['close'].rolling(10).mean()) & (hurst >= 0.5))

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return df

    def _hurst_rs(self, ts):
        """Rescaled range Hurst estimate."""
        if len(ts) < 20:
            return np.nan
        try:
            lags = range(2, min(20, len(ts) // 2))
            tau = [np.std(ts[lag:] - ts[:-lag]) for lag in lags]
            tau = [t for t in tau if t > 0]
            if len(tau) < 2:
                return np.nan
            poly = np.polyfit(np.log(list(lags)[:len(tau)]), np.log(tau), 1)
            return poly[0]
        except Exception:
            return np.nan


class Kalman_Trend(BaseStrategy):
    """
    Kalman filter smoothed price for trend detection.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        process_var = p.get('process_var', 1e-5)
        measurement_var = p.get('measurement_var', 1e-3)

        close = df['close'].values
        n = len(close)
        kf_price = np.zeros(n)
        kf_velocity = np.zeros(n)

        # State: [price, velocity]
        x = np.array([close[0], 0.0])
        P = np.eye(2) * 1.0
        F = np.array([[1.0, 1.0], [0.0, 1.0]])
        Q = np.eye(2) * process_var
        H = np.array([[1.0, 0.0]])
        R = np.array([[measurement_var]])

        for i in range(n):
            # Predict
            x = F @ x
            P = F @ P @ F.T + Q
            # Update
            z = np.array([close[i]])
            y = z - H @ x
            S = H @ P @ H.T + R
            K = P @ H.T @ np.linalg.inv(S)
            x = x + K @ y
            P = (np.eye(2) - K @ H) @ P
            kf_price[i] = x[0]
            kf_velocity[i] = x[1]

        velocity = pd.Series(kf_velocity, index=df.index)
        kf_p = pd.Series(kf_price, index=df.index)

        long_entry = (velocity > 0) & (velocity.shift(1) <= 0) & (df['close'] > kf_p)
        short_entry = (velocity < 0) & (velocity.shift(1) >= 0) & (df['close'] < kf_p)

        long_exit = velocity < 0
        short_exit = velocity > 0

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (velocity.abs() / velocity.rolling(50).std()).clip(0, 3) / 3
        return self._apply_regime_filter(df)
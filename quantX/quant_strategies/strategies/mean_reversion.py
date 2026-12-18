# strategies/mean_reversion.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, StrategyConfig, SignalType
from ..indicators import momentum, volatility, trend


class RSIBollingerReversion(BaseStrategy):
    """
    Mean reversion using RSI extremes + Bollinger band touch.
    Symmetric thresholds for long/short entries.
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        rsi_period = p.get('rsi_period', 4)
        bb_period = p.get('bb_period', 40)
        bb_stdev = p.get('bb_stdev', 2.0)

        from quant_strategies.indicators.momentum import rsi
        from quant_strategies.indicators.volatility import bollinger_bands

        rsi_vals = rsi(df['close'], rsi_period)
        upper, middle, lower, _ = bollinger_bands(
            df['close'], bb_period, bb_stdev
        )

        # --- Symmetric entry triggers ---
        # LONG: price touches lower band AND RSI exits oversold (crosses above 30)
        long_entry = (
            (df['close'] <= lower) &
            (rsi_vals > self.config.long_entry_threshold) &
            (rsi_vals.shift(1) <= self.config.long_entry_threshold)
        ).fillna(False).astype(bool)

        # SHORT: price touches upper band AND RSI exits overbought (crosses below 70)
        short_entry = (
            (df['close'] >= upper) &
            (rsi_vals < self.config.short_entry_threshold) &
            (rsi_vals.shift(1) >= self.config.short_entry_threshold)
        ).fillna(False).astype(bool)

        # --- Symmetric exits ---
        # LONG exits: price returns to upper OR RSI becomes overbought
        long_exit = (
            (df['close'] >= upper) |
            (rsi_vals >= self.config.long_exit_threshold)
        ).fillna(False).astype(bool)

        # SHORT exits: price returns to lower OR RSI becomes oversold
        short_exit = (
            (df['close'] <= lower) |
            (rsi_vals <= self.config.short_exit_threshold)
        ).fillna(False).astype(bool)

        # --- Assign signals with proper precedence ---
        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index, dtype=int)

        # Exits first (lower priority — don't fire exit on same bar as entry)
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value

        # Entries second (higher priority — override exits)
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value

        df['signal'] = signal
        df['confidence'] = 1.0

        return self._apply_regime_filter(df)    
    def _build_signal_frame(self, df, long_e, long_x, short_e, short_x):
        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        signal[long_e] = SignalType.LONG_ENTRY.value
        signal[long_x] = SignalType.LONG_EXIT.value
        signal[short_e] = SignalType.SHORT_ENTRY.value
        signal[short_x] = SignalType.SHORT_EXIT.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return df


class CCIBollingerReversion(BaseStrategy):
    """CCI extreme + Bollinger touch mean reversion (range-bound)."""
    
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        cci_period = p.get('cci_period', 20)
        bb_period = p.get('bb_period', 50)
        bb_stdev = p.get('bb_stdev', 2.0)
        cci_extreme = p.get('cci_extreme', 200)
        
        cci_vals = momentum.cci(df['high'], df['low'], df['close'], cci_period)
        upper, middle, lower, _ = volatility.bollinger_bands(
            df['close'], bb_period, bb_stdev
        )
        
        # Band flatness check (regime-aware)
        band_width = (upper - lower) / middle
        flat_bands = band_width < band_width.rolling(20).mean()
        
        cci_cross_up = (cci_vals > -cci_extreme) & \
                       (cci_vals.shift(1) <= -cci_extreme)
        cci_cross_down = (cci_vals < cci_extreme) & \
                         (cci_vals.shift(1) >= cci_extreme)
        
        long_entry = flat_bands & (df['close'] <= lower) & cci_cross_up
        short_entry = flat_bands & (df['close'] >= upper) & cci_cross_down
        
        long_exit = df['close'] >= middle
        short_exit = df['close'] <= middle
        
        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)
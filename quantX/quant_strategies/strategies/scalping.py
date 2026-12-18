# strategies/scalping.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType
from ..indicators import momentum, volatility, trend


class VWMA_RSI_Scalp(BaseStrategy):
    """
    Scalping strategy using RSI + VWMA on RSI + SMA trend filter.
    Symmetric: RSI crossing VWMA (long) vs RSI crossing below VWMA (short).
    """
    
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        sma_period = p.get('sma_period', 200)
        rsi_period = p.get('rsi_period', 9)
        vwma_period = p.get('vwma_period', 20)
        entry_sma = p.get('entry_sma', 12)
        
        sma_trend = trend.sma(df['close'], sma_period)
        rsi_vals = momentum.rsi(df['close'], rsi_period)
        
        # VWMA applied on RSI using volume as weight
        rsi_vwma = trend.vwma(rsi_vals, df['volume'], vwma_period)
        entry_ma = trend.sma(df['close'], entry_sma)
        
        # Symmetric: RSI vs its VWMA
        long_cond = (
            (df['close'] > sma_trend) &
            (rsi_vals > rsi_vwma) &
            (rsi_vals.shift(1) <= rsi_vwma.shift(1)) &
            (df['close'] > entry_ma)
        )
        short_cond = (
            (df['close'] < sma_trend) &
            (rsi_vals < rsi_vwma) &
            (rsi_vals.shift(1) >= rsi_vwma.shift(1)) &
            (df['close'] < entry_ma)
        )
        
        long_exit = (df['close'] < entry_ma) | (rsi_vals < rsi_vwma)
        short_exit = (df['close'] > entry_ma) | (rsi_vals > rsi_vwma)
        
        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        signal[long_cond] = SignalType.LONG_ENTRY.value
        signal[long_exit] = SignalType.LONG_EXIT.value
        signal[short_cond] = SignalType.SHORT_ENTRY.value
        signal[short_exit] = SignalType.SHORT_EXIT.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class HullStochScalp(BaseStrategy):
    """HMA + Stochastic momentum scalping."""
    
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        hma_period = p.get('hma_period', 30)
        k_period = p.get('k_period', 14)
        k_smooth = p.get('k_smooth', 6)
        d_smooth = p.get('d_smooth', 3)
        stoch_mid = p.get('stoch_mid', 50)
        
        hma_line = trend.hma(df['close'], hma_period)
        k, d = momentum.stochastic(
            df['high'], df['low'], df['close'], k_period, k_smooth, d_smooth
        )
        
        # Symmetric: stochastic cross below/above 50
        k_cross_up = (k > d) & (k.shift(1) <= d.shift(1))
        k_cross_down = (k < d) & (k.shift(1) >= d.shift(1))
        
        long_entry = k_cross_up & (k < stoch_mid) & (df['close'] > hma_line)
        short_entry = k_cross_down & (k > stoch_mid) & (df['close'] < hma_line)
        
        long_exit = df['close'] < hma_line
        short_exit = df['close'] > hma_line
        
        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class SMCrossoverScalp(BaseStrategy):
    """Fast/Slow SMA crossover with RSI pullback entry (symmetric)."""
    
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        fast_sma = p.get('fast_sma', 15)
        slow_sma = p.get('slow_sma', 45)
        rsi_period = p.get('rsi_period', 5)
        
        fast = trend.sma(df['close'], fast_sma)
        slow = trend.sma(df['close'], slow_sma)
        rsi_vals = momentum.rsi(df['close'], rsi_period)
        
        uptrend = fast > slow
        downtrend = fast < slow
        
        rsi_cross_up = (rsi_vals > self.config.long_entry_threshold) & \
                       (rsi_vals.shift(1) <= self.config.long_entry_threshold)
        rsi_cross_down = (rsi_vals < self.config.short_entry_threshold) & \
                         (rsi_vals.shift(1) >= self.config.short_entry_threshold)
        
        long_entry = uptrend & rsi_cross_up
        short_entry = downtrend & rsi_cross_down
        
        # Exit: RSI opposite extreme OR trend flip
        long_exit = (rsi_vals > self.config.long_exit_threshold) | (fast < slow)
        short_exit = (rsi_vals < self.config.short_exit_threshold) | (fast > slow)
        
        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class RSIBB_Scalp(BaseStrategy):
    """RSI embedded in Bollinger Bands + HMA trend filter."""
    
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        hma_period = p.get('hma_period', 25)
        rsi_period = p.get('rsi_period', 14)
        bb_period = p.get('bb_period', 40)
        bb_stdev = p.get('bb_stdev', 1.0)
        
        hma_line = trend.hma(df['close'], hma_period)
        rsi_vals = momentum.rsi(df['close'], rsi_period)
        upper, middle, lower, _ = volatility.bollinger_bands(rsi_vals, bb_period, bb_stdev)
        
        # Symmetric: RSI crossing its BB bands
        long_entry = (rsi_vals > lower) & (rsi_vals.shift(1) <= lower.shift(1)) & \
                     (df['close'] > hma_line)
        short_entry = (rsi_vals < upper) & (rsi_vals.shift(1) >= upper.shift(1)) & \
                      (df['close'] < hma_line)
        
        long_exit = (rsi_vals < upper) & (rsi_vals.shift(1) >= upper.shift(1)) | \
                    (df['close'] < hma_line)
        short_exit = (rsi_vals > lower) & (rsi_vals.shift(1) <= lower.shift(1)) | \
                     (df['close'] > hma_line)
        
        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)
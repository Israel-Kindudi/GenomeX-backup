# strategies/trend.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType
from ..indicators import momentum, volatility, trend


class VWMA_Crossover_Trend(BaseStrategy):
    """
    Trend strategy: VWMA crossover + Stochastic OTT confirmation.
    Symmetric: 8 VWMA > 30 VWMA (long) vs 8 VWMA < 30 VWMA (short).
    """
    
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        fast_vwma = p.get('fast_vwma', 8)
        slow_vwma = p.get('slow_vwma', 30)
        k_period = p.get('k_period', 100)
        k_smooth = p.get('k_smooth', 10)
        
        fast = trend.vwma(df['close'], df['volume'], fast_vwma)
        slow = trend.vwma(df['close'], df['volume'], slow_vwma)
        k, d = momentum.stochastic(
            df['high'], df['low'], df['close'], k_period, k_smooth, 3
        )
        
        # Symmetric trend conditions
        uptrend = (fast > slow) & (fast.shift(1) <= slow.shift(1))
        downtrend = (fast < slow) & (fast.shift(1) >= slow.shift(1))
        
        # Stochastic OTT confirmation (midline)
        stoch_bullish = (k > d) & (k < 50)
        stoch_bearish = (k < d) & (k > 50)
        
        long_entry = uptrend & stoch_bullish & (df['close'] > slow)
        short_entry = downtrend & stoch_bearish & (df['close'] < slow)
        
        long_exit = (df['close'] < slow) | ((k < d) & (k > 50))
        short_exit = (df['close'] > slow) | ((k > d) & (k < 50))
        
        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


# Replace the PMax_NSM_Trend.generate_signals method with:

class PMax_NSM_Trend(BaseStrategy):
    """
    PMax trend + Normalized Smoothed MACD entry.
    
    FIXED: Uses scale-appropriate thresholds. NSM ranges -1 to 1, so
    entries happen on zero-crosses and mild extremes, not RSI-style
    30/70 thresholds.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        atr_length = p.get('atr_length', 8)
        atr_mult = p.get('atr_mult', 3.6)
        ma_type = p.get('ma_type', 'VAR')
        ma_length = p.get('ma_length', 10)
        # NSM threshold: default 0.5 (not 30). Config thresholds are
        # IGNORED for this strategy because they're RSI-scaled.
        nsm_threshold = p.get('nsm_threshold', 0.5)
        
        from quant_strategies.indicators.trend import pmax
        from quant_strategies.indicators.momentum import normalized_smoothed_macd
        
        pmax_line, direction = pmax(
            df['high'], df['low'], df['close'],
            atr_length, atr_mult, ma_type, ma_length,
        )
        nsm, nsm_signal = normalized_smoothed_macd(df['close'])
        
        # Trend regime: PMax direction
        pmax_bullish = direction == 1
        pmax_bearish = direction == -1
        
        # Entry: NSM crosses signal line in the direction of the trend,
        # and NSM is not already exhausted
        long_trigger = (
            pmax_bullish &
            (nsm > nsm_signal) &
            (nsm.shift(1) <= nsm_signal.shift(1)) &
            (nsm < nsm_threshold)          # not exhausted
        )
        short_trigger = (
            pmax_bearish &
            (nsm < nsm_signal) &
            (nsm.shift(1) >= nsm_signal.shift(1)) &
            (nsm > -nsm_threshold)
        )
        
        # Exit on trend flip or NSM reversal past zero
        long_exit = pmax_bearish | (nsm < 0)
        short_exit = pmax_bullish | (nsm > 0)
        
        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        signal[long_trigger] = SignalType.LONG_ENTRY.value
        signal[long_exit] = SignalType.LONG_EXIT.value
        signal[short_trigger] = SignalType.SHORT_ENTRY.value
        signal[short_exit] = SignalType.SHORT_EXIT.value
        df['signal'] = signal
        df['confidence'] = nsm.abs().clip(0, 1)
        
        return self._apply_regime_filter(df)
    
    def _validate_thresholds(self):
        """
        Don't validate against config thresholds for this strategy.
        It uses nsm_threshold from params, not config.long_entry_threshold.
        """
        pass
class Aroon_RSI_Trend(BaseStrategy):
    """Aroon crossover + RSI + SMA trend filter."""
    
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        aroon_period = p.get('aroon_period', 14)
        rsi_period = p.get('rsi_period', 14)
        sma_period = p.get('sma_period', 10)
        aroon_exit_level = p.get('aroon_exit_level', 80)
        
        aroon_up, aroon_down = trend.aroon(df['high'], df['low'], aroon_period)
        rsi_vals = momentum.rsi(df['close'], rsi_period)
        sma_line = trend.sma(df['close'], sma_period)
        
        # Symmetric: Aroon cross + RSI midline
        long_entry = (
            (aroon_up > aroon_down) & (aroon_up.shift(1) <= aroon_down.shift(1)) &
            (rsi_vals > 50) &
            (df['close'] > sma_line)
        )
        short_entry = (
            (aroon_down > aroon_up) & (aroon_down.shift(1) <= aroon_up.shift(1)) &
            (rsi_vals < 50) &
            (df['close'] < sma_line)
        )
        
        long_exit = (df['close'] < sma_line) | (aroon_up < aroon_exit_level)
        short_exit = (df['close'] > sma_line) | (aroon_down < aroon_exit_level)
        
        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class QQE_Bollinger_Trend(BaseStrategy):
    """QQE crossover + Bollinger breakout confirmation."""
    
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        bb_period = p.get('bb_period', 40)
        bb_stdev = p.get('bb_stdev', 1.0)
        rsi_period = p.get('rsi_period', 14)
        qqe_smooth = p.get('qqe_smooth', 5)
        
        fast, slow = momentum.qqe(df['close'], rsi_period, qqe_smooth)
        upper, middle, lower, _ = volatility.bollinger_bands(
            df['close'], bb_period, bb_stdev
        )
        
        # Symmetric: QQE cross + BB confirmation
        long_entry = (
            (fast > slow) & (fast.shift(1) <= slow.shift(1)) &
            (df['close'] > upper)
        )
        short_entry = (
            (fast < slow) & (fast.shift(1) >= slow.shift(1)) &
            (df['close'] < lower)
        )
        
        long_exit = df['close'] < upper
        short_exit = df['close'] > lower
        
        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class SMMA_Crossover_Trend(BaseStrategy):
    """SMMA 4/9 crossover with 15 SMA confirmation."""
    
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        fast_period = p.get('fast_smma', 4)
        slow_period = p.get('slow_smma', 9)
        confirm_period = p.get('confirm_sma', 15)
        
        fast = trend.smma(df['close'], fast_period)
        slow = trend.smma(df['close'], slow_period)
        confirm = trend.sma(df['close'], confirm_period)
        
        long_entry = (
            (fast > slow) & (fast.shift(1) <= slow.shift(1)) &
            (df['close'] > confirm)
        )
        short_entry = (
            (fast < slow) & (fast.shift(1) >= slow.shift(1)) &
            (df['close'] < confirm)
        )
        
        long_exit = (fast < slow) | (df['close'] < confirm)
        short_exit = (fast > slow) | (df['close'] > confirm)
        
        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class PMax_RSI_Trend(BaseStrategy):
    """PMax trend + RSI oversold/overbought pullback entry (symmetric)."""
    
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        rsi_period = p.get('rsi_period', 5)
        atr_length = p.get('atr_length', 8)
        atr_mult = p.get('atr_mult', 3.6)
        
        rsi_vals = momentum.rsi(df['close'], rsi_period)
        pmax_line, direction = trend.pmax(
            df['high'], df['low'], df['close'], atr_length, atr_mult
        )
        
        # Symmetric: RSI crossing back from extreme
        rsi_cross_up = (rsi_vals > self.config.long_entry_threshold) & \
                       (rsi_vals.shift(1) <= self.config.long_entry_threshold)
        rsi_cross_down = (rsi_vals < self.config.short_entry_threshold) & \
                         (rsi_vals.shift(1) >= self.config.short_entry_threshold)
        
        long_entry = (direction == 1) & rsi_cross_up & (df['close'] > pmax_line)
        short_entry = (direction == -1) & rsi_cross_down & (df['close'] < pmax_line)
        
        long_exit = (direction == -1) | (df['close'] < pmax_line)
        short_exit = (direction == 1) | (df['close'] > pmax_line)
        
        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)
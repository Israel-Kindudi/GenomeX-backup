# strategies/mean_reversion_ext.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType
from ..indicators import momentum, volatility, trend
from quant_strategies.indicators.trend import sma, ema, vwma, hma
from quant_strategies.indicators.volatility import bollinger_bands, atr, vwap_bands


class RSI_Divergence_Reversion(BaseStrategy):
    """
    Bullish/bearish RSI divergence + Bollinger extreme.
    Symmetric: price makes lower low + RSI higher low (bullish)
               price makes higher high + RSI lower high (bearish)
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        rsi_period = p.get('rsi_period', 14)
        lookback = p.get('divergence_lookback', 10)
        bb_period = p.get('bb_period', 20)
        bb_stdev = p.get('bb_stdev', 2.0)

        rsi_vals = momentum.rsi(df['close'], rsi_period)
        upper, middle, lower, _ = volatility.bollinger_bands(
            df['close'], bb_period, bb_stdev
        )

        # Rolling pivot detection
        price_low = df['low'].rolling(lookback).min()
        price_high = df['high'].rolling(lookback).max()
        rsi_low = rsi_vals.rolling(lookback).min()
        rsi_high = rsi_vals.rolling(lookback).max()

        # Bullish divergence: lower low in price, higher low in RSI
        bullish_div = (
            (df['low'] <= price_low) &
            (rsi_vals > rsi_low) &
            (rsi_vals < self.config.long_entry_threshold) &
            (df['close'] <= lower)
        )
        bearish_div = (
            (df['high'] >= price_high) &
            (rsi_vals < rsi_high) &
            (rsi_vals > self.config.short_entry_threshold) &
            (df['close'] >= upper)
        )

        long_exit = df['close'] >= middle
        short_exit = df['close'] <= middle

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        signal[bullish_div] = SignalType.LONG_ENTRY.value
        signal[long_exit] = SignalType.LONG_EXIT.value
        signal[bearish_div] = SignalType.SHORT_ENTRY.value
        signal[short_exit] = SignalType.SHORT_EXIT.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class Bollinger_Squeeze_Breakout(BaseStrategy):
    """
    Bollinger band squeeze → breakout.
    Volatility compression precedes expansion — trade the expansion.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        bb_period = p.get('bb_period', 20)
        bb_stdev = p.get('bb_stdev', 2.0)
        squeeze_pct = p.get('squeeze_percentile', 20)

        upper, middle, lower, bandwidth = volatility.bollinger_bands(
            df['close'], bb_period, bb_stdev
        )

        # Squeeze: bandwidth in bottom N% of recent range
        bw_rank = bandwidth.rolling(bb_period * 5).rank(pct=True)
        in_squeeze = bw_rank < (squeeze_pct / 100)

        # Breakout triggers
        long_break = in_squeeze.shift(1) & (df['close'] > upper)
        short_break = in_squeeze.shift(1) & (df['close'] < lower)

        # Exit at mid-band or opposite band
        long_exit = df['close'] < middle
        short_exit = df['close'] > middle

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        signal[long_break] = SignalType.LONG_ENTRY.value
        signal[long_exit] = SignalType.LONG_EXIT.value
        signal[short_break] = SignalType.SHORT_ENTRY.value
        signal[short_exit] = SignalType.SHORT_EXIT.value
        df['signal'] = signal
        df['confidence'] = bw_rank  # lower rank = higher confidence
        return self._apply_regime_filter(df)


class VWAP_Reversion(BaseStrategy):
    """
    VWAP band reversion for intraday range trading.
    Symmetric: touch lower band + oversold → long; upper + overbought → short
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        vwap_period = p.get('vwap_period', 20)
        vwap_mult = p.get('vwap_mult', 1.5)
        rsi_period = p.get('rsi_period', 7)
        trend_sma = p.get('trend_sma', 500)

        upper, vwap_line, lower = vwap_bands(
            df['high'], df['low'], df['close'], df['volume'],
            vwap_period, vwap_mult
        )
        rsi_vals = momentum.rsi(df['close'], rsi_period)
        trend_filter = sma(df['close'], trend_sma)

        rsi_up = (rsi_vals > self.config.long_entry_threshold) & \
                 (rsi_vals.shift(1) <= self.config.long_entry_threshold)
        rsi_down = (rsi_vals < self.config.short_entry_threshold) & \
                   (rsi_vals.shift(1) >= self.config.short_entry_threshold)

        long_entry = (df['close'] > trend_filter) & (df['low'] <= lower) & rsi_up
        short_entry = (df['close'] < trend_filter) & (df['high'] >= upper) & rsi_down

        long_exit = (df['high'] >= upper) | \
                    (rsi_vals > self.config.long_exit_threshold)
        short_exit = (df['low'] <= lower) | \
                     (rsi_vals < self.config.short_exit_threshold)

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class Keltner_Reversion(BaseStrategy):
    """
    Keltner channel extremes with momentum confirmation.
    Uses EMA + ATR instead of SMA + StdDev (better for trending assets).
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        ema_period = p.get('ema_period', 20)
        atr_period = p.get('atr_period', 20)
        atr_mult = p.get('atr_mult', 2.0)
        rsi_period = p.get('rsi_period', 14)

        mid = ema(df['close'], ema_period)
        atr_vals = atr(df['high'], df['low'], df['close'], atr_period)
        upper = mid + atr_mult * atr_vals
        lower = mid - atr_mult * atr_vals

        rsi_vals = momentum.rsi(df['close'], rsi_period)

        long_entry = (df['low'] <= lower) & \
                     (rsi_vals < self.config.long_entry_threshold)
        short_entry = (df['high'] >= upper) & \
                      (rsi_vals > self.config.short_entry_threshold)

        long_exit = df['close'] >= mid
        short_exit = df['close'] <= mid

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class Stochastic_Extreme_Reversion(BaseStrategy):
    """
    Stochastic extreme + divergence-free reversion in ranging markets.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        k_period = p.get('k_period', 14)
        k_smooth = p.get('k_smooth', 3)
        d_smooth = p.get('d_smooth', 3)
        ema_filter = p.get('ema_filter', 200)

        k, d = momentum.stochastic(
            df['high'], df['low'], df['close'], k_period, k_smooth, d_smooth
        )
        trend_line = ema(df['close'], ema_filter)

        # Symmetric stochastic extremes
        long_entry = (k < self.config.long_entry_threshold) & \
                     (k > d) & (k.shift(1) <= d.shift(1))
        short_entry = (k > self.config.short_entry_threshold) & \
                      (k < d) & (k.shift(1) >= d.shift(1))

        long_exit = (k > self.config.long_exit_threshold) | (df['close'] < trend_line)
        short_exit = (k < self.config.short_exit_threshold) | (df['close'] > trend_line)

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)
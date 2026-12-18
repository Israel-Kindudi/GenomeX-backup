# strategies/volume.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType
from ..indicators import volatility, momentum, trend
from quant_strategies.indicators.trend import ema, vwma
from quant_strategies.indicators.momentum import rsi


class Volume_Weighted_Momentum(BaseStrategy):
    """
    VWMA > SMA confirms real trend; price above VWMA = bullish.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        vwma_period = p.get('vwma_period', 20)
        sma_period = p.get('sma_period', 20)
        ema_filter = p.get('ema_filter', 100)

        vwma_line = vwma(df['close'], df['volume'], vwma_period)
        sma_line = df['close'].rolling(sma_period).mean()
        trend_line = ema(df['close'], ema_filter)

        # VWMA > SMA: rising real demand
        bullish_bias = vwma_line > sma_line
        bearish_bias = vwma_line < sma_line

        long_entry = bullish_bias & ~bullish_bias.shift(1).fillna(False) & \
                     (df['close'] > trend_line)
        short_entry = bearish_bias & ~bearish_bias.shift(1).fillna(False) & \
                      (df['close'] < trend_line)

        long_exit = vwma_line < sma_line
        short_exit = vwma_line > sma_line

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class OBV_Divergence(BaseStrategy):
    """
    On-Balance Volume divergence with price.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        lookback = p.get('divergence_lookback', 20)

        obv = (np.sign(df['close'].diff()) * df['volume']).fillna(0).cumsum()

        price_low = df['low'].rolling(lookback).min()
        price_high = df['high'].rolling(lookback).max()
        obv_low = obv.rolling(lookback).min()
        obv_high = obv.rolling(lookback).max()

        # Bullish div: price lower low + OBV higher low
        bullish_div = (df['low'] <= price_low) & (obv > obv_low)
        bearish_div = (df['high'] >= price_high) & (obv < obv_high)

        long_entry = bullish_div & (obv > obv.shift(1))
        short_entry = bearish_div & (obv < obv.shift(1))

        # Exit on OBV momentum reversal
        long_exit = obv < obv.rolling(5).mean()
        short_exit = obv > obv.rolling(5).mean()

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class Volume_Climax_Reversal(BaseStrategy):
    """
    Volume climax + reversal bar: capitulation or euphoria exhaustion.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        vol_lookback = p.get('vol_lookback', 50)
        vol_zscore = p.get('vol_zscore', 2.5)
        rsi_period = p.get('rsi_period', 14)

        vol_mean = df['volume'].rolling(vol_lookback).mean()
        vol_std = df['volume'].rolling(vol_lookback).std()
        vol_z = (df['volume'] - vol_mean) / vol_std.replace(0, np.nan)

        rsi_vals = rsi(df['close'], rsi_period)

        # Climax bars
        climax = vol_z > vol_zscore

        # Reversal: bar closes opposite to prior trend
        bullish_rev = climax & (df['close'] > df['open']) & \
                      (df['close'] < df['close'].shift(1)) & \
                      (rsi_vals < self.config.long_entry_threshold)
        bearish_rev = climax & (df['close'] < df['open']) & \
                      (df['close'] > df['close'].shift(1)) & \
                      (rsi_vals > self.config.short_entry_threshold)

        long_entry = bullish_rev.shift(1) & (df['close'] > df['high'].shift(1))
        short_entry = bearish_rev.shift(1) & (df['close'] < df['low'].shift(1))

        long_exit = rsi_vals > 60
        short_exit = rsi_vals < 40

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (vol_z.abs() / vol_zscore).clip(0, 3) / 3
        return self._apply_regime_filter(df)


class Volume_Profile_Break(BaseStrategy):
    """
    Breakout above high-volume price zone (proxy for value area).
    Uses rolling volume-weighted histogram to identify POC.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        lookback = p.get('lookback', 100)
        bins = p.get('bins', 20)

        def compute_poc(window):
            if len(window) < 10:
                return np.nan, np.nan, np.nan
            prices = window['close'].values
            volumes = window['volume'].values
            hist, edges = np.histogram(prices, bins=bins, weights=volumes)
            if hist.sum() == 0:
                return np.nan, np.nan, np.nan
            poc_idx = hist.argmax()
            poc = (edges[poc_idx] + edges[poc_idx + 1]) / 2
            vah_idx = len(hist) - 1 - np.argmax(hist[::-1])
            vah = edges[vah_idx + 1]
            # Value area low: cumulative 70% around POC (simplified)
            val = edges[max(0, poc_idx - 2)]
            return poc, vah, val

        # Rolling POC (slow but only for research)
        poc_vals, vah_vals, val_vals = [], [], []
        for i in range(len(df)):
            if i < lookback:
                poc_vals.append(np.nan)
                vah_vals.append(np.nan)
                val_vals.append(np.nan)
            else:
                poc, vah, val = compute_poc(df.iloc[i-lookback:i])
                poc_vals.append(poc)
                vah_vals.append(vah)
                val_vals.append(val)

        poc_s = pd.Series(poc_vals, index=df.index)
        vah_s = pd.Series(vah_vals, index=df.index)
        val_s = pd.Series(val_vals, index=df.index)

        long_entry = (df['close'] > vah_s) & (df['close'].shift(1) <= vah_s.shift(1))
        short_entry = (df['close'] < val_s) & (df['close'].shift(1) >= val_s.shift(1))

        long_exit = df['close'] < poc_s
        short_exit = df['close'] > poc_s

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)
# strategies/volatility.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType
from ..indicators import volatility, momentum, trend
from quant_strategies.indicators.volatility import atr, bollinger_bands
from quant_strategies.indicators.momentum import rsi
from quant_strategies.indicators.trend import ema, sma


class ATR_Channel_Breakout(BaseStrategy):
    """
    ATR channels around a moving average; breakout = trend initiation.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        ma_period = p.get('ma_period', 20)
        atr_period = p.get('atr_period', 14)
        atr_mult = p.get('atr_mult', 1.5)

        mid = ema(df['close'], ma_period)
        atr_vals = atr(df['high'], df['low'], df['close'], atr_period)
        upper = mid + atr_mult * atr_vals
        lower = mid - atr_mult * atr_vals

        long_entry = (df['close'] > upper) & (df['close'].shift(1) <= upper.shift(1))
        short_entry = (df['close'] < lower) & (df['close'].shift(1) >= lower.shift(1))

        long_exit = df['close'] < mid
        short_exit = df['close'] > mid

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class Volatility_Regime_Switch(BaseStrategy):
    """
    Route between mean-reversion and trend-following based on vol regime.
    Low vol → mean reversion; high vol → breakout/trend.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        atr_period = p.get('atr_period', 14)
        vol_lookback = p.get('vol_lookback', 100)
        vol_threshold = p.get('vol_threshold', 0.5)

        atr_vals = atr(df['high'], df['low'], df['close'], atr_period)
        atr_pct = atr_vals / df['close']
        vol_rank = atr_pct.rolling(vol_lookback).rank(pct=True)

        # Low-vol: mean reversion
        low_vol = vol_rank < vol_threshold
        # High-vol: trend
        high_vol = vol_rank >= vol_threshold

        rsi_vals = rsi(df['close'], 14)
        bb_upper, bb_mid, bb_lower, _ = bollinger_bands(df['close'], 20, 2.0)

        # MR entries
        mr_long = low_vol & (df['close'] <= bb_lower) & \
                  (rsi_vals < self.config.long_entry_threshold)
        mr_short = low_vol & (df['close'] >= bb_upper) & \
                   (rsi_vals > self.config.short_entry_threshold)

        # Trend entries
        trend_long = high_vol & (df['close'] > bb_upper) & (rsi_vals > 50)
        trend_short = high_vol & (df['close'] < bb_lower) & (rsi_vals < 50)

        long_entry = mr_long | trend_long
        short_entry = mr_short | trend_short

        # Exits
        long_exit = (df['close'] >= bb_mid) | \
                    ((rsi_vals > self.config.long_exit_threshold) & low_vol)
        short_exit = (df['close'] <= bb_mid) | \
                     ((rsi_vals < self.config.short_exit_threshold) & low_vol)

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        # Custom: don't apply regime filter (already regime-routed)
        return df


class Gap_Fill_Reversion(BaseStrategy):
    """
    Session gap fill: if price gaps, expect reversion to prior close.
    Works on assets with session breaks (equities, some crypto pairs).
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        min_gap_pct = p.get('min_gap_pct', 0.5)
        max_hold_bars = p.get('max_hold_bars', 30)

        # Detect gaps: current open vs previous close
        prev_close = df['close'].shift(1)
        gap_pct = (df['open'] - prev_close) / prev_close * 100

        gap_up = gap_pct > min_gap_pct
        gap_down = gap_pct < -min_gap_pct

        # Entry: fade the gap
        long_entry = gap_down
        short_entry = gap_up

        # Exit: price returns to prev close or max hold
        bars_since = pd.Series(0, index=df.index)
        # Simplified: exit when close crosses prev_close
        long_exit = df['close'] >= prev_close
        short_exit = df['close'] <= prev_close

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (gap_pct.abs() / min_gap_pct).clip(0, 3) / 3
        return self._apply_regime_filter(df)
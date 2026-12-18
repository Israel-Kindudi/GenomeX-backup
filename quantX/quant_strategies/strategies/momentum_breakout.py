# strategies/momentum_breakout.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType
from ..indicators import momentum, volatility, trend
from quant_strategies.indicators.trend import sma, ema, hma, vwma
from quant_strategies.indicators.volatility import atr
from quant_strategies.indicators.momentum import rsi, macd, stochastic, cci


class Donchian_Channel_Breakout(BaseStrategy):
    """
    Classic turtle-style breakout. Symmetric: N-bar high/low breaks.
    Optional volatility filter to avoid false breaks in chop.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        channel_period = p.get('channel_period', 20)
        exit_period = p.get('exit_period', 10)
        atr_period = p.get('atr_period', 14)
        atr_filter = p.get('atr_filter', 0.5)

        upper = df['high'].rolling(channel_period).max().shift(1)
        lower = df['low'].rolling(channel_period).min().shift(1)
        exit_upper = df['high'].rolling(exit_period).max().shift(1)
        exit_lower = df['low'].rolling(exit_period).min().shift(1)

        atr_vals = atr(df['high'], df['low'], df['close'], atr_period)
        atr_pct = atr_vals / df['close']
        vol_ok = atr_pct > atr_pct.rolling(50).mean() * atr_filter

        long_entry = (df['close'] > upper) & vol_ok
        short_entry = (df['close'] < lower) & vol_ok
        long_exit = df['close'] < exit_lower
        short_exit = df['close'] > exit_upper

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (atr_pct / atr_pct.rolling(50).mean()).clip(0, 3) / 3
        return self._apply_regime_filter(df)


class Opening_Range_Breakout(BaseStrategy):
    """
    Session opening range breakout (ORB).
    Define range over first N bars after session start, trade the break.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        range_bars = p.get('range_bars', 6)
        session_hour = p.get('session_hour', 0)
        max_bars_in_trade = p.get('max_bars', 30)

        # Session grouping
        session = df.index.normalize()
        bar_in_session = df.groupby(session).cumcount()

        # Opening range = first `range_bars` bars
        in_range = bar_in_session < range_bars
        range_high = df['high'].where(in_range).groupby(session).transform('max')
        range_low = df['low'].where(in_range).groupby(session).transform('min')

        after_range = (bar_in_session >= range_bars) & \
                      (bar_in_session < range_bars + max_bars_in_trade)

        long_entry = after_range & (df['close'] > range_high)
        short_entry = after_range & (df['close'] < range_low)

        # Exit at end of session
        session_end = bar_in_session == bar_in_session.groupby(session).transform('max')
        long_exit = session_end
        short_exit = session_end

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class Momentum_Rank_Rotation(BaseStrategy):
    """
    Relative momentum: rank multiple assets, go long top, short bottom.
    Works on portfolios of correlated assets (e.g., crypto majors).
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        rank_period = p.get('rank_period', 30)
        top_pct = p.get('top_pct', 0.3)

        if 'symbol' not in df.columns:
            # Single-asset fallback: use own momentum
            mom = df['close'].pct_change(rank_period)
            rank = mom.rolling(rank_period).rank(pct=True)
        else:
            mom = df.groupby('symbol')['close'].pct_change(rank_period)
            rank = mom.groupby(df.index).rank(pct=True)

        long_entry = rank > (1 - top_pct)
        short_entry = rank < top_pct

        # Rebalance periodically
        rebalance = (df.index.to_series().diff().dt.total_seconds() 
                     > rank_period * 60).values

        long_exit = rebalance & ~long_entry
        short_exit = rebalance & ~short_entry

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        signal[long_entry & rebalance] = SignalType.LONG_ENTRY.value
        signal[long_exit] = SignalType.LONG_EXIT.value
        signal[short_entry & rebalance] = SignalType.SHORT_ENTRY.value
        signal[short_exit] = SignalType.SHORT_EXIT.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class Three_Bar_Reversal(BaseStrategy):
    """
    Three-bar reversal pattern with volume confirmation.
    Classic price action entry at swing points.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        vol_mult = p.get('volume_mult', 1.3)

        avg_vol = df['volume'].rolling(20).mean()
        high_vol = df['volume'] > avg_vol * vol_mult

        # Bullish: down bar, then narrow bar, then up bar closing above first bar's close
        down1 = df['close'] < df['open']
        inside = (df['high'] < df['high'].shift(1)) & \
                 (df['low'] > df['low'].shift(1))
        up_close = df['close'] > df['open']
        confirm = df['close'] > df['close'].shift(2)

        bullish = down1.shift(2) & inside.shift(1) & up_close & confirm & high_vol
        bearish = (~down1.shift(2)) & inside.shift(1) & (~up_close) & \
                  (df['close'] < df['close'].shift(2)) & high_vol

        # Exit on opposite pattern or after N bars
        long_exit = df['close'] < df['low'].shift(2)
        short_exit = df['close'] > df['high'].shift(2)

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        signal[bullish] = SignalType.LONG_ENTRY.value
        signal[long_exit] = SignalType.LONG_EXIT.value
        signal[bearish] = SignalType.SHORT_ENTRY.value
        signal[short_exit] = SignalType.SHORT_EXIT.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class Volatility_Contraction_Breakout(BaseStrategy):
    """
    NR7-style: narrowest range in N bars → breakout.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        lookback = p.get('lookback', 7)
        confirm_bars = p.get('confirm_bars', 2)

        bar_range = df['high'] - df['low']
        narrow = bar_range == bar_range.rolling(lookback).min()

        # Breakout of the narrow bar
        narrow_high = df['high'].where(narrow).ffill(limit=confirm_bars)
        narrow_low = df['low'].where(narrow).ffill(limit=confirm_bars)

        long_entry = narrow.shift(1).rolling(confirm_bars).max().astype(bool) & \
                     (df['close'] > narrow_high)
        short_entry = narrow.shift(1).rolling(confirm_bars).max().astype(bool) & \
                      (df['close'] < narrow_low)

        # Exit at ATR multiples
        atr_val = atr(df['high'], df['low'], df['close'])
        long_exit = df['close'] < df['close'].shift(1) - atr_val
        short_exit = df['close'] > df['close'].shift(1) + atr_val

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)
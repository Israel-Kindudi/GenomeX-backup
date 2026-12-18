# strategies/trend_ext.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType
from ..indicators import momentum, volatility, trend
from quant_strategies.indicators.trend import sma, ema, smma, hma, vwma, aroon, pmax
from quant_strategies.indicators.momentum import rsi, macd, cci, stochastic
from quant_strategies.indicators.volatility import atr, bollinger_bands


class ADX_Trend(BaseStrategy):
    """
    ADX trend strength filter + DI crossover entries.
    Wilder's DI+ / DI- with ADX threshold.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        period = p.get('adx_period', 14)
        adx_threshold = p.get('adx_threshold', 25)

        high, low, close = df['high'], df['low'], df['close']

        # Directional movement
        up_move = high.diff()
        down_move = -low.diff()
        plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
        minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

        tr = pd.concat([
            high - low,
            (high - close.shift()).abs(),
            (low - close.shift()).abs()
        ], axis=1).max(axis=1)
        atr_vals = tr.ewm(alpha=1/period, adjust=False).mean()

        plus_di = 100 * pd.Series(plus_dm, index=df.index).ewm(
            alpha=1/period, adjust=False).mean() / atr_vals
        minus_di = 100 * pd.Series(minus_dm, index=df.index).ewm(
            alpha=1/period, adjust=False).mean() / atr_vals

        dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
        adx = dx.ewm(alpha=1/period, adjust=False).mean()

        strong_trend = adx > adx_threshold

        long_entry = strong_trend & (plus_di > minus_di) & \
                     (plus_di.shift(1) <= minus_di.shift(1))
        short_entry = strong_trend & (minus_di > plus_di) & \
                      (minus_di.shift(1) <= plus_di.shift(1))

        long_exit = (plus_di < minus_di) | (adx < adx_threshold * 0.7)
        short_exit = (minus_di < plus_di) | (adx < adx_threshold * 0.7)

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (adx / 50).clip(0, 1)
        return self._apply_regime_filter(df)


class EMA_Ribbon_Trend(BaseStrategy):
    """
    Multi-EMA ribbon: all EMAs stacked in order → trend; crossover → entry.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        periods = p.get('ema_periods', [8, 13, 21, 34, 55])

        emas = pd.DataFrame({
            f'ema_{period}': ema(df['close'], period) for period in periods
        })

        # Stacked bullish: shorter > longer for all pairs
        stacked_bull = pd.Series(True, index=df.index)
        stacked_bear = pd.Series(True, index=df.index)
        for i in range(len(periods) - 1):
            a = emas[f'ema_{periods[i]}']
            b = emas[f'ema_{periods[i+1]}']
            stacked_bull &= (a > b)
            stacked_bear &= (a < b)

        # Entry on first bar ribbon becomes stacked
        long_entry = stacked_bull & ~stacked_bull.shift(1).fillna(False)
        short_entry = stacked_bear & ~stacked_bear.shift(1).fillna(False)

        # Exit when shortest EMA crosses the middle
        mid = emas[f'ema_{periods[len(periods)//2]}']
        short_ema = emas[f'ema_{periods[0]}']
        long_exit = short_ema < mid
        short_exit = short_ema > mid

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class MACD_Histogram_Trend(BaseStrategy):
    """
    MACD histogram slope change + zero-line filter.
    Enters when histogram reverses direction from below/above zero.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        fast = p.get('fast', 12)
        slow = p.get('slow', 26)
        signal_period = p.get('signal_period', 9)
        trend_ema = p.get('trend_ema', 200)

        macd_line, sig_line, hist = macd(df['close'], fast, slow, signal_period)
        trend_line = ema(df['close'], trend_ema)

        hist_turn_up = (hist > hist.shift(1)) & (hist.shift(1) <= hist.shift(2))
        hist_turn_down = (hist < hist.shift(1)) & (hist.shift(1) >= hist.shift(2))

        long_entry = hist_turn_up & (macd_line > 0) & (df['close'] > trend_line)
        short_entry = hist_turn_down & (macd_line < 0) & (df['close'] < trend_line)

        long_exit = (macd_line < sig_line) & (macd_line > 0)
        short_exit = (macd_line > sig_line) & (macd_line < 0)

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class Parabolic_SAR_Trend(BaseStrategy):
    """
    Parabolic SAR flip + trend filter.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        af_start = p.get('af_start', 0.02)
        af_step = p.get('af_step', 0.02)
        af_max = p.get('af_max', 0.2)
        trend_ema = p.get('trend_ema', 100)

        psar = self._compute_psar(df, af_start, af_step, af_max)
        trend_line = ema(df['close'], trend_ema)

        # Flip signals
        long_flip = (psar < df['low']) & (psar.shift(1) >= df['low'].shift(1))
        short_flip = (psar > df['high']) & (psar.shift(1) <= df['high'].shift(1))

        long_entry = long_flip & (df['close'] > trend_line)
        short_entry = short_flip & (df['close'] < trend_line)

        long_exit = psar > df['high']
        short_exit = psar < df['low']

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)

    def _compute_psar(self, df, af_start, af_step, af_max):
        high, low = df['high'].values, df['low'].values
        n = len(df)
        psar = np.zeros(n)
        trend = np.ones(n)
        ep = np.zeros(n)
        af = np.zeros(n)

        psar[0] = low[0]
        ep[0] = high[0]
        af[0] = af_start
        trend[0] = 1

        for i in range(1, n):
            psar[i] = psar[i-1] + af[i-1] * (ep[i-1] - psar[i-1])

            if trend[i-1] == 1:
                if low[i] < psar[i]:
                    trend[i] = -1
                    psar[i] = ep[i-1]
                    ep[i] = low[i]
                    af[i] = af_start
                else:
                    trend[i] = 1
                    if high[i] > ep[i-1]:
                        ep[i] = high[i]
                        af[i] = min(af[i-1] + af_step, af_max)
                    else:
                        ep[i] = ep[i-1]
                        af[i] = af[i-1]
                    psar[i] = min(psar[i], low[i-1], low[i-2] if i >= 2 else low[i-1])
            else:
                if high[i] > psar[i]:
                    trend[i] = 1
                    psar[i] = ep[i-1]
                    ep[i] = high[i]
                    af[i] = af_start
                else:
                    trend[i] = -1
                    if low[i] < ep[i-1]:
                        ep[i] = low[i]
                        af[i] = min(af[i-1] + af_step, af_max)
                    else:
                        ep[i] = ep[i-1]
                        af[i] = af[i-1]
                    psar[i] = max(psar[i], high[i-1], high[i-2] if i >= 2 else high[i-1])

        return pd.Series(psar, index=df.index)


class Higher_Timeframe_Trend(BaseStrategy):
    """
    Multi-timeframe: daily trend + intraday entry.
    Uses resampling to build HTF trend without extra data.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        htf_rule = p.get('htf_rule', '1D')
        htf_ema = p.get('htf_ema', 50)
        ltf_rsi = p.get('ltf_rsi', 14)

        # HTF trend
        htf_close = df['close'].resample(htf_rule).last().dropna()
        htf_trend_series = ema(htf_close, htf_ema)
        htf_direction = (htf_close > htf_trend_series).astype(int)
        # Forward-fill HTF direction to LTF
        htf_direction = htf_direction.reindex(df.index, method='ffill')

        # LTF entry
        rsi_vals = rsi(df['close'], ltf_rsi)
        long_pullback = (rsi_vals < self.config.long_entry_threshold) & \
                        (rsi_vals.shift(1) <= self.config.long_entry_threshold)
        short_pullback = (rsi_vals > self.config.short_entry_threshold) & \
                         (rsi_vals.shift(1) >= self.config.short_entry_threshold)

        long_entry = (htf_direction == 1) & long_pullback
        short_entry = (htf_direction == 0) & short_pullback

        long_exit = rsi_vals > self.config.long_exit_threshold
        short_exit = rsi_vals < self.config.short_exit_threshold

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class Trend_Pullback_Continuation(BaseStrategy):
    """
    Trend + pullback to moving average + momentum resumption.
    Higher win-rate than pure breakouts.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        fast_ema = p.get('fast_ema', 20)
        slow_ema = p.get('slow_ema', 50)
        rsi_period = p.get('rsi_period', 14)

        fast = ema(df['close'], fast_ema)
        slow = ema(df['close'], slow_ema)
        rsi_vals = rsi(df['close'], rsi_period)

        uptrend = (fast > slow) & (df['close'] > slow)
        downtrend = (fast < slow) & (df['close'] < slow)

        # Pullback: price touched fast EMA, RSI dipped
        pulled_back_long = (df['low'] <= fast) & \
                           (rsi_vals < 50) & (rsi_vals > 30)
        pulled_back_short = (df['high'] >= fast) & \
                            (rsi_vals > 50) & (rsi_vals < 70)

        # Resumption: close back above fast EMA
        long_entry = uptrend & pulled_back_long.shift(1) & \
                     (df['close'] > fast) & (df['close'] > df['open'])
        short_entry = downtrend & pulled_back_short.shift(1) & \
                      (df['close'] < fast) & (df['close'] < df['open'])

        long_exit = (df['close'] < slow) | (rsi_vals > 75)
        short_exit = (df['close'] > slow) | (rsi_vals < 25)

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)
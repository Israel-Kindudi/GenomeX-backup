"""
Trend Strategy #2: PMax + NSM (Normalized Smoothed MACD)

Buy Conditions:
- PMax indicator is green (uptrend) and shows a buy signal
- Candles closing above bottom PMax line
- NSM (Normalized Smoothed MACD) is below -0.70 and MACD line crosses above signal line

Sell Conditions:
- PMax shows a sell signal
- OR candle closes below bottom PMax line

PATCH (2026-10-11): Added symmetric SELL / CLOSE_SHORT branches.
- Short entry mirrors long entry (PMax red + sell signal, close below top PMax, NSM > +0.70, MACD cross down).
- Short exit mirrors long exit (PMax buy signal OR close above top PMax).
- Long branch logic unchanged.
"""

import numpy as np
import pandas as pd
from strategies.base import BaseStrategy


class TrendStrategyPMax_NSM(BaseStrategy):
    def __init__(self,
                 atr_length=8,
                 atr_multiplier=3.6,
                 ma_type='VAR',
                 ma_length=10,
                 macd_fast=12,
                 macd_slow=26,
                 macd_signal=9,
                 atr_period=14,
                 stop_multiplier=1.5,
                 take_profit_multiplier=2.5):
        super().__init__(
            atr_length=atr_length,
            atr_multiplier=atr_multiplier,
            ma_type=ma_type,
            ma_length=ma_length,
            macd_fast=macd_fast,
            macd_slow=macd_slow,
            macd_signal=macd_signal,
            atr_period=atr_period,
            stop_multiplier=stop_multiplier,
            take_profit_multiplier=take_profit_multiplier
        )
        self._indicators = None
        self._full_df = None

    def _calculate_ma(self, close, length, ma_type='VAR'):
        """Calculate moving average based on type."""
        if ma_type == 'SMA':
            return pd.Series(close).rolling(length).mean().values
        elif ma_type == 'EMA':
            return pd.Series(close).ewm(span=length, adjust=False).mean().values
        elif ma_type == 'VAR':
            return pd.Series(close).ewm(span=length, adjust=False).mean().values
        else:
            return pd.Series(close).rolling(length).mean().values

    def _pmax(self, df, atr_length=8, atr_multiplier=3.6, ma_type='VAR', ma_length=10):
        """PMax indicator."""
        close = df['Close'].values
        high = df['High'].values
        low = df['Low'].values

        n = len(close)
        trend = np.zeros(n)
        sar = np.zeros(n)
        buy_signal = np.zeros(n, dtype=bool)
        sell_signal = np.zeros(n, dtype=bool)
        bottom_pmax = np.zeros(n)
        top_pmax = np.zeros(n)

        tr1 = high[1:] - low[1:]
        tr2 = np.abs(high[1:] - close[:-1])
        tr3 = np.abs(low[1:] - close[:-1])
        tr = np.maximum(tr1, np.maximum(tr2, tr3))
        atr = np.zeros(n)
        if n > atr_length:
            atr_series = pd.Series(tr).rolling(atr_length).mean()
            atr[atr_length:] = atr_series.values[atr_length - 1:]
        else:
            atr = np.full(n, np.mean(tr) if len(tr) > 0 else 0)

        ma = self._calculate_ma(close, ma_length, ma_type)

        step = 0.02
        max_step = 0.2
        sar = np.zeros(n)
        ep = np.zeros(n)
        trend = np.zeros(n)
        trend[0] = 1

        if n > 0:
            sar[0] = close[0] - atr_multiplier * atr[0]

        for i in range(1, n):
            if trend[i - 1] == 1:
                sar[i] = sar[i - 1] + step * (ep[i - 1] - sar[i - 1])
                if sar[i] > low[i]:
                    sar[i] = min(low[i], ep[i - 1])
                if low[i] <= sar[i]:
                    trend[i] = -1
                    sar[i] = ep[i - 1]
                    sell_signal[i] = True
                    ep[i] = low[i]
                else:
                    trend[i] = 1
                    if high[i] > ep[i - 1]:
                        ep[i] = high[i]
                        step = min(max_step, step + 0.02)
                    else:
                        ep[i] = ep[i - 1]
            else:
                sar[i] = sar[i - 1] - step * (sar[i - 1] - ep[i - 1])
                if sar[i] < high[i]:
                    sar[i] = max(high[i], ep[i - 1])
                if high[i] >= sar[i]:
                    trend[i] = 1
                    sar[i] = ep[i - 1]
                    buy_signal[i] = True
                    ep[i] = high[i]
                else:
                    trend[i] = -1
                    if low[i] < ep[i - 1]:
                        ep[i] = low[i]
                        step = min(max_step, step + 0.02)
                    else:
                        ep[i] = ep[i - 1]

            if ep[i] == 0:
                ep[i] = ep[i - 1]

        pmax = ma.copy()
        for i in range(n):
            if trend[i] == 1:
                bottom_pmax[i] = ma[i]
                top_pmax[i] = ma[i] + atr_multiplier * atr[i]
            else:
                top_pmax[i] = ma[i]
                bottom_pmax[i] = ma[i] - atr_multiplier * atr[i]

        is_green = trend == 1

        return {
            'pmax': pmax,
            'trend': trend,
            'is_green': is_green,
            'buy_signal': buy_signal,
            'sell_signal': sell_signal,
            'bottom_pmax': bottom_pmax,
            'top_pmax': top_pmax,
            'atr': atr,
            'sar': sar,
        }

    def _nsm(self, df, fast=12, slow=26, signal=9):
        """Normalized Smoothed MACD."""
        close = df['Close'].values

        ema_fast = pd.Series(close).ewm(span=fast, adjust=False).mean().values
        ema_slow = pd.Series(close).ewm(span=slow, adjust=False).mean().values
        macd_line = ema_fast - ema_slow
        signal_line = pd.Series(macd_line).ewm(span=signal, adjust=False).mean().values
        macd_hist = macd_line - signal_line

        mean = pd.Series(macd_line).rolling(slow).mean().values
        std = pd.Series(macd_line).rolling(slow).std().values
        nsm = np.zeros(len(close))
        for i in range(slow, len(close)):
            if std[i] > 0:
                nsm[i] = (macd_line[i] - mean[i]) / std[i]

        return {
            'macd_line': macd_line,
            'signal_line': signal_line,
            'macd_hist': macd_hist,
            'nsm': nsm,
        }

    def precompute_indicators(self, df):
        """Pre-compute PMax and NSM."""
        p = self.params
        atr_length = p['atr_length']
        atr_multiplier = p['atr_multiplier']
        ma_type = p['ma_type']
        ma_length = p['ma_length']
        macd_fast = p['macd_fast']
        macd_slow = p['macd_slow']
        macd_signal = p['macd_signal']
        atr_period = p['atr_period']

        close = df['Close'].values
        high = df['High'].values
        low = df['Low'].values
        n = len(df)

        # --- ATR ---
        tr1 = high[1:] - low[1:]
        tr2 = np.abs(high[1:] - close[:-1])
        tr3 = np.abs(low[1:] - close[:-1])
        tr = np.maximum(tr1, np.maximum(tr2, tr3))
        atr = np.zeros(n)
        if n > atr_period:
            atr_series = pd.Series(tr).rolling(atr_period).mean()
            atr[atr_period:] = atr_series.values[atr_period - 1:]
        else:
            atr = np.full(n, np.mean(tr) if len(tr) > 0 else 0)

        pmax_data = self._pmax(df, atr_length, atr_multiplier, ma_type, ma_length)
        nsm_data = self._nsm(df, macd_fast, macd_slow, macd_signal)

        return {
            'atr': atr,
            'pmax': pmax_data['pmax'],
            'trend': pmax_data['trend'],
            'is_green': pmax_data['is_green'],
            'buy_signal': pmax_data['buy_signal'],
            'sell_signal': pmax_data['sell_signal'],
            'bottom_pmax': pmax_data['bottom_pmax'],
            'top_pmax': pmax_data['top_pmax'],
            'macd_line': nsm_data['macd_line'],
            'signal_line': nsm_data['signal_line'],
            'macd_hist': nsm_data['macd_hist'],
            'nsm': nsm_data['nsm'],
            'close': close,
            'low': low,
            'high': high,
        }

    def generate_signal_with_indicators(self, df, indicators, idx):
        p = self.params
        stop_multiplier = p['stop_multiplier']
        tp_multiplier = p['take_profit_multiplier']

        warmup = max(p['atr_length'], p['ma_length'], p['macd_slow'], p['macd_fast']) + 20
        if idx < warmup:
            return {'action': 'HOLD', 'confidence': 0, 'reason': 'Warmup'}

        close = indicators['close']
        low = indicators['low']
        high = indicators['high']                # PATCH
        atr = indicators['atr']
        is_green = indicators['is_green']
        buy_signal = indicators['buy_signal']
        sell_signal = indicators['sell_signal']
        bottom_pmax = indicators['bottom_pmax']
        top_pmax = indicators['top_pmax']        # PATCH
        macd_line = indicators['macd_line']
        signal_line = indicators['signal_line']
        nsm = indicators['nsm']

        close_price = close[idx]
        low_entry = low[idx]
        high_entry = high[idx]                   # PATCH
        atr_val = atr[idx]
        nsm_val = nsm[idx]
        macd_val = macd_line[idx]
        signal_val = signal_line[idx]
        bottom_val = bottom_pmax[idx]
        top_val = top_pmax[idx]                  # PATCH

        if idx > 0:
            prev_macd = macd_line[idx - 1]
            prev_signal = signal_line[idx - 1]
            prev_nsm = nsm[idx - 1]
            prev_close = close[idx - 1]
            prev_bottom = bottom_pmax[idx - 1]
            prev_top = top_pmax[idx - 1]         # PATCH
        else:
            return {'action': 'HOLD', 'confidence': 0, 'reason': 'No previous data'}

        if np.isnan(nsm_val) or np.isnan(macd_val) or np.isnan(signal_val):
            return {'action': 'HOLD', 'confidence': 0, 'reason': 'NaN indicator'}

        # --- Long entry (unchanged) ---
        pmax_buy = is_green[idx] and buy_signal[idx]
        price_above_bottom = close_price > bottom_val
        nsm_condition = nsm_val < -0.70 and prev_nsm <= -0.70
        macd_cross_up = prev_macd <= prev_signal and macd_val > signal_val

        # --- PATCH: Short entry — mirror of long entry ---
        pmax_sell_entry = (not is_green[idx]) and sell_signal[idx]
        price_below_top = close_price < top_val
        nsm_condition_short = nsm_val > 0.70 and prev_nsm >= 0.70
        macd_cross_down = prev_macd >= prev_signal and macd_val < signal_val
        short_entry = pmax_sell_entry and price_below_top and nsm_condition_short and macd_cross_down

        # --- Long exit (unchanged) ---
        pmax_sell = sell_signal[idx]
        price_below_bottom = close_price < bottom_val and prev_close >= prev_bottom

        # --- PATCH: Short exit — mirror of long exit ---
        pmax_buy_exit = buy_signal[idx]
        price_above_top = close_price > top_val and prev_close <= prev_top
        short_exit = pmax_buy_exit or price_above_top

        if pmax_buy and price_above_bottom and nsm_condition and macd_cross_up:
            entry = close_price
            sl = low_entry - stop_multiplier * atr_val
            tp = close_price + tp_multiplier * atr_val
            return {
                'action': 'BUY',
                'entry': entry,
                'stop_loss': sl,
                'take_profit': tp,
                'confidence': 75,
                'reason': f'PMax green & NSM cross up (NSM: {nsm_val:.2f})'
            }

        if short_entry:                          # PATCH
            entry = close_price
            sl = high_entry + stop_multiplier * atr_val
            tp = close_price - tp_multiplier * atr_val
            return {
                'action': 'SELL',
                'entry': entry,
                'stop_loss': sl,
                'take_profit': tp,
                'confidence': 75,
                'reason': f'PMax red & NSM cross down (short) (NSM: {nsm_val:.2f})'
            }

        if pmax_sell or price_below_bottom:
            return {
                'action': 'CLOSE_LONG',
                'confidence': 60,
                'reason': f'PMax sell or close below bottom PMax'
            }

        if short_exit:                           # PATCH
            return {
                'action': 'CLOSE_SHORT',
                'confidence': 60,
                'reason': f'PMax buy or close above top PMax (short exit)'
            }

        return {'action': 'HOLD', 'confidence': 0, 'reason': 'No signal'}

    def generate_signal(self, df):
        if self._indicators is None or len(df) != len(self._full_df):
            self._full_df = df.copy()
            self._indicators = self.precompute_indicators(df)
        idx = len(df) - 1
        return self.generate_signal_with_indicators(df, self._indicators, idx)
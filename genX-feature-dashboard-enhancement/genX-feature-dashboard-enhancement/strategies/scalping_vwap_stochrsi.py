"""
Scalping Strategy #9: VWAP Bands + Stochastic RSI

Required Indicators:
- VWAP with band multiplier = 1.5
- 500 SMA
- Stochastic RSI (Stoch RSI)

Entry Conditions:
- Price is above 500 SMA
- Candles touching or below lower VWAP band
- Stoch RSI crosses above 30 from oversold (<30)
- Stop loss under low of entry candle

Exit Conditions:
- Stoch RSI crosses down below 70 from overbought (>70)
- OR price touches top VWAP band

PATCH (2026-10-11): Added symmetric SELL / CLOSE_SHORT branches.
- Short entry mirrors long entry (price < SMA500 AND touch upper VWAP band AND Stoch RSI cross <70).
- Short exit mirrors long exit (Stoch RSI cross >30 OR touch lower VWAP band).
- Long branch logic unchanged.
"""

import numpy as np
import pandas as pd
from strategies.base import BaseStrategy


class ScalpingStrategyVWAP_StochRSI(BaseStrategy):
    def __init__(self,
                 vwap_band_multiplier=1.5,
                 sma_period=500,
                 stoch_rsi_period=14,
                 stoch_rsi_k=3,
                 stoch_rsi_d=3,
                 atr_period=14,
                 stop_multiplier=1.5,
                 take_profit_multiplier=2.0):
        super().__init__(
            vwap_band_multiplier=vwap_band_multiplier,
            sma_period=sma_period,
            stoch_rsi_period=stoch_rsi_period,
            stoch_rsi_k=stoch_rsi_k,
            stoch_rsi_d=stoch_rsi_d,
            atr_period=atr_period,
            stop_multiplier=stop_multiplier,
            take_profit_multiplier=take_profit_multiplier
        )
        self._indicators = None
        self._full_df = None

    def precompute_indicators(self, df):
        """Pre-compute VWAP bands, SMA, and Stochastic RSI."""
        p = self.params
        vwap_mult = p['vwap_band_multiplier']
        sma_period = p['sma_period']
        stoch_rsi_period = p['stoch_rsi_period']
        stoch_rsi_k = p['stoch_rsi_k']
        stoch_rsi_d = p['stoch_rsi_d']
        atr_period = p['atr_period']

        close = df['Close'].values
        high = df['High'].values
        low = df['Low'].values
        volume = df['Volume'].values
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

        # --- 500 SMA ---
        sma_500 = pd.Series(close).rolling(sma_period).mean().values

        # --- VWAP ---
        typical_price = (high + low + close) / 3.0
        cum_vol = np.cumsum(volume)
        cum_tp_vol = np.cumsum(typical_price * volume)
        vwap = cum_tp_vol / (cum_vol + 1e-10)

        deviation = typical_price - vwap
        band_window = min(100, n)
        dev_std = pd.Series(deviation).rolling(band_window).std().values
        vwap_upper = vwap + vwap_mult * dev_std
        vwap_lower = vwap - vwap_mult * dev_std

        # --- Stochastic RSI ---
        delta = pd.Series(close).diff()
        gain = (delta.where(delta > 0, 0)).rolling(stoch_rsi_period).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(stoch_rsi_period).mean()
        rs = gain / loss
        rsi = 100 - (100 / (1 + rs))
        rsi_vals = rsi.values

        rsi_min = pd.Series(rsi_vals).rolling(stoch_rsi_period).min().values
        rsi_max = pd.Series(rsi_vals).rolling(stoch_rsi_period).max().values
        stoch_rsi_raw = 100 * (rsi_vals - rsi_min) / (rsi_max - rsi_min + 1e-10)

        stoch_rsi_k_arr = pd.Series(stoch_rsi_raw).rolling(stoch_rsi_k).mean().values
        stoch_rsi_d_arr = pd.Series(stoch_rsi_k_arr).rolling(stoch_rsi_d).mean().values

        return {
            'atr': atr,
            'sma_500': sma_500,
            'vwap': vwap,
            'vwap_upper': vwap_upper,
            'vwap_lower': vwap_lower,
            'stoch_rsi_k': stoch_rsi_k_arr,
            'stoch_rsi_d': stoch_rsi_d_arr,
            'close': close,
            'low': low,
            'high': high,
        }

    def generate_signal_with_indicators(self, df, indicators, idx):
        p = self.params
        stop_multiplier = p['stop_multiplier']
        tp_multiplier = p['take_profit_multiplier']

        if idx < max(p['sma_period'], p['stoch_rsi_period'], p['stoch_rsi_k'], p['stoch_rsi_d']) + 10:
            return {'action': 'HOLD', 'confidence': 0, 'reason': 'Warmup'}

        close = indicators['close']
        low = indicators['low']
        high = indicators['high']
        atr = indicators['atr']
        sma_500 = indicators['sma_500']
        vwap_lower = indicators['vwap_lower']
        vwap_upper = indicators['vwap_upper']
        stoch_rsi_k = indicators['stoch_rsi_k']
        stoch_rsi_d = indicators['stoch_rsi_d']

        close_price = close[idx]
        low_entry = low[idx]
        high_entry = high[idx]
        atr_val = atr[idx]
        sma_val = sma_500[idx]
        vwap_lower_val = vwap_lower[idx]
        vwap_upper_val = vwap_upper[idx]
        stoch_k_val = stoch_rsi_k[idx]
        stoch_d_val = stoch_rsi_d[idx]

        if idx > 0:
            prev_stoch_k = stoch_rsi_k[idx - 1]
            prev_stoch_d = stoch_rsi_d[idx - 1]
        else:
            return {'action': 'HOLD', 'confidence': 0, 'reason': 'No previous data'}

        if np.isnan(sma_val) or np.isnan(vwap_lower_val) or np.isnan(stoch_k_val):
            return {'action': 'HOLD', 'confidence': 0, 'reason': 'NaN indicator'}

        # --- Long entry ---
        price_above_sma = close_price > sma_val
        touch_lower_band = low_entry <= vwap_lower_val
        stoch_cross_above_30 = (prev_stoch_k <= 30 and stoch_k_val > 30)

        # --- PATCH: Short entry — mirror of long entry ---
        price_below_sma = close_price < sma_val
        touch_upper_band_entry = high_entry >= vwap_upper_val
        stoch_cross_below_70_entry = (prev_stoch_k >= 70 and stoch_k_val < 70)
        short_entry = price_below_sma and touch_upper_band_entry and stoch_cross_below_70_entry

        # --- Long exit (unchanged) ---
        stoch_sell = (prev_stoch_k >= 70 and stoch_k_val < 70) or (stoch_k_val < 70 and stoch_d_val < 70 and prev_stoch_k > 70)
        touch_upper_band = high_entry >= vwap_upper_val
        long_exit = stoch_sell or touch_upper_band

        # --- PATCH: Short exit — mirror of long exit ---
        stoch_buy_exit = (prev_stoch_k <= 30 and stoch_k_val > 30)
        touch_lower_band_exit = low_entry <= vwap_lower_val
        short_exit = stoch_buy_exit or touch_lower_band_exit

        if price_above_sma and touch_lower_band and stoch_cross_above_30:
            entry = close_price
            sl = low_entry - stop_multiplier * atr_val
            tp = close_price + tp_multiplier * atr_val
            return {
                'action': 'BUY',
                'entry': entry,
                'stop_loss': sl,
                'take_profit': tp,
                'confidence': 70,
                'reason': f'VWAP lower band touch, StochRSI cross >30'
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
                'confidence': 70,
                'reason': f'VWAP upper band touch, StochRSI cross <70 (short)'
            }

        if long_exit:
            return {
                'action': 'CLOSE_LONG',
                'confidence': 60,
                'reason': 'StochRSI cross below 70 or VWAP upper band touch'
            }

        if short_exit:                           # PATCH
            return {
                'action': 'CLOSE_SHORT',
                'confidence': 60,
                'reason': 'StochRSI cross above 30 or VWAP lower band touch (short exit)'
            }

        return {'action': 'HOLD', 'confidence': 0, 'reason': 'No signal'}

    def generate_signal(self, df):
        if self._indicators is None or len(df) != len(self._full_df):
            self._full_df = df.copy()
            self._indicators = self.precompute_indicators(df)
        idx = len(df) - 1
        return self.generate_signal_with_indicators(df, self._indicators, idx)
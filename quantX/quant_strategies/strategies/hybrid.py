# strategies/hybrid.py
import pandas as pd
import numpy as np
from quant_strategies.core.base import BaseStrategy, SignalType
from ..indicators import momentum, volatility, trend
from quant_strategies.indicators.trend import ema, sma, vwma, hma, aroon
from quant_strategies.indicators.momentum import rsi, macd, stochastic, cci, smi
from quant_strategies.indicators.volatility import bollinger_bands, atr


class Triple_Confirmation(BaseStrategy):
    """
    Three independent confirmations required:
      1. Trend (EMA stack)
      2. Momentum (RSI)
      3. Timing (Stochastic cross)
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        ema_fast = p.get('ema_fast', 20)
        ema_slow = p.get('ema_slow', 50)
        ema_trend = p.get('ema_trend', 200)
        rsi_period = p.get('rsi_period', 14)
        stoch_k = p.get('stoch_k', 14)

        e_fast = ema(df['close'], ema_fast)
        e_slow = ema(df['close'], ema_slow)
        e_trend = ema(df['close'], ema_trend)
        rsi_vals = rsi(df['close'], rsi_period)
        k, d = stochastic(df['high'], df['low'], df['close'], stoch_k)

        # Confirmation 1: trend
        uptrend = (e_fast > e_slow) & (e_slow > e_trend)
        downtrend = (e_fast < e_slow) & (e_slow < e_trend)

        # Confirmation 2: momentum
        bull_mom = (rsi_vals > 50) & (rsi_vals < 70)
        bear_mom = (rsi_vals < 50) & (rsi_vals > 30)

        # Confirmation 3: timing
        stoch_up = (k > d) & (k.shift(1) <= d.shift(1))
        stoch_down = (k < d) & (k.shift(1) >= d.shift(1))

        long_entry = uptrend & bull_mom & stoch_up
        short_entry = downtrend & bear_mom & stoch_down

        long_exit = (e_fast < e_slow) | (rsi_vals > 75) | \
                    ((k < d) & (k > 70))
        short_exit = (e_fast > e_slow) | (rsi_vals < 25) | \
                     ((k > d) & (k < 30))

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class Adaptive_Parameter_Strategy(BaseStrategy):
    """
    Volatility-adaptive thresholds:
    In low vol, use tighter thresholds; in high vol, wider.
    """
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        rsi_period = p.get('rsi_period', 14)
        bb_period = p.get('bb_period', 20)
        atr_period = p.get('atr_period', 14)
        base_long = p.get('base_long_threshold', 30)
        base_short = p.get('base_short_threshold', 70)

        atr_vals = atr(df['high'], df['low'], df['close'], atr_period)
        atr_pct = atr_vals / df['close']
        vol_rank = atr_pct.rolling(100).rank(pct=True)

        # Widen thresholds in high vol, tighten in low vol
        long_thresh = base_long + (vol_rank - 0.5) * 20
        short_thresh = base_short - (vol_rank - 0.5) * 20

        rsi_vals = rsi(df['close'], rsi_period)

        long_entry = (rsi_vals < long_thresh) & \
                     (rsi_vals.shift(1) >= long_thresh.shift(1))
        short_entry = (rsi_vals > short_thresh) & \
                      (rsi_vals.shift(1) <= short_thresh.shift(1))

        long_exit = rsi_vals > 60
        short_exit = rsi_vals < 40

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = 1.0
        return self._apply_regime_filter(df)


class Signal_Voting_Ensemble(BaseStrategy):
    """
    Runs multiple sub-strategies and requires N-of-M agreement.
    Wraps existing strategies as components.
    """
    def __init__(self, config, components: list = None, min_votes: int = 2):
        super().__init__(config)
        self.components = components or []
        self.min_votes = min_votes

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        if not self.components:
            return super().generate_signals(df)

        long_votes = pd.Series(0, index=df.index)
        short_votes = pd.Series(0, index=df.index)
        long_exits = pd.Series(0, index=df.index)
        short_exits = pd.Series(0, index=df.index)

        for strat in self.components:
            result = strat.generate_signals(df.copy())
            long_votes += (result['signal'] == SignalType.LONG_ENTRY.value).astype(int)
            short_votes += (result['signal'] == SignalType.SHORT_ENTRY.value).astype(int)
            long_exits += (result['signal'] == SignalType.LONG_EXIT.value).astype(int)
            short_exits += (result['signal'] == SignalType.SHORT_EXIT.value).astype(int)

        long_entry = long_votes >= self.min_votes
        short_entry = short_votes >= self.min_votes
        long_exit = long_exits >= self.min_votes
        short_exit = short_exits >= self.min_votes

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = (long_votes + short_votes) / (len(self.components) * 2)
        return self._apply_regime_filter(df)
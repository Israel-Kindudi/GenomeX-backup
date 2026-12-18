# quant_bt/adapters/rule_strategy.py
"""
Adapter: BaseStrategy → signal function for the event-driven backtester.

Wraps any rule-based strategy from quant_strategies and exposes it as
`signal_fn(df, i) -> Optional[Signal]`, which is what EventDrivenBacktester
expects.
"""
from typing import Optional
import pandas as pd

from quant_strategies.strategies import get_strategy
from quant_strategies.core.base import StrategyConfig, SignalType

from quant_bt.core.events import Signal


class RuleStrategyAdapter:
    """
    Caches signals per df to avoid re-running the strategy every bar.
    """
    
    def __init__(
        self,
        strategy_name: str,
        config: Optional[StrategyConfig] = None,
        stop_loss_pct: float = 1.0,
        take_profit_pct: float = 2.0,
        params: Optional[dict] = None,
    ):
        self.strategy_name = strategy_name
        self.sl_pct = stop_loss_pct
        self.tp_pct = take_profit_pct
        
        if config is None:
            config = StrategyConfig(
                name=strategy_name,
                params=params or {},
            )
        elif params:
            config.params.update(params)
        
        self.strategy = get_strategy(strategy_name, config)
        self._signals_cache: Optional[pd.DataFrame] = None
        self._df_signature: Optional[tuple] = None
    
    def _ensure_signals(self, df: pd.DataFrame) -> None:
        """Run strategy once per df, cache result."""
        sig = (
            len(df),
            str(df.index[0]) if len(df) else '',
            str(df.index[-1]) if len(df) else '',
        )
        if self._df_signature == sig and self._signals_cache is not None:
            return
        
        try:
            self._signals_cache = self.strategy.generate_signals(df.copy())
        except Exception:
            self._signals_cache = pd.DataFrame(
                {'signal': 0, 'confidence': 1.0},
                index=df.index,
            )
        self._df_signature = sig
    
    def __call__(self, df: pd.DataFrame, i: int) -> Optional[Signal]:
        """Return Signal for bar i, or None."""
        if i < 0 or i >= len(df):
            return None
        
        self._ensure_signals(df)
        
        ts = df.index[i]
        if ts not in self._signals_cache.index:
            return None
        
        row = self._signals_cache.loc[ts]
        sig = int(row.get('signal', 0))
        confidence = float(row.get('confidence', 1.0))
        
        if sig == SignalType.LONG_ENTRY.value:
            entry_ref = float(df['close'].iloc[i])
            return Signal(
                timestamp=ts,
                symbol='ASSET',
                direction=1,
                strength=confidence,
                stop_loss=entry_ref * (1 - self.sl_pct / 100),
                take_profit=entry_ref * (1 + self.tp_pct / 100),
                metadata={'strategy': self.strategy_name},
            )
        
        if sig == SignalType.SHORT_ENTRY.value:
            entry_ref = float(df['close'].iloc[i])
            return Signal(
                timestamp=ts,
                symbol='ASSET',
                direction=-1,
                strength=confidence,
                stop_loss=entry_ref * (1 + self.sl_pct / 100),
                take_profit=entry_ref * (1 - self.tp_pct / 100),
                metadata={'strategy': self.strategy_name},
            )
        
        if sig in (
            SignalType.LONG_EXIT.value,
            SignalType.SHORT_EXIT.value,
        ):
            return Signal(
                timestamp=ts,
                symbol='ASSET',
                direction=0,
                metadata={'strategy': self.strategy_name, 'exit': True},
            )
        
        return None
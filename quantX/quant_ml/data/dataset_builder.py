# quant_ml/data/dataset_builder.py
import pandas as pd
import numpy as np
from typing import List, Dict, Optional
from dataclasses import dataclass, field

from quant_strategies.core.base import SignalType
from quant_strategies.strategies import get_strategy
from quant_strategies.core.base import StrategyConfig
from .triple_barrier import TripleBarrierLabeler, BarrierConfig


@dataclass
class LabelingConfig:
    """
    Backward-compatible config. New fields override barrier behavior.
    If `barrier` is provided, it takes full precedence.
    """
    horizon_bars: int = 20
    stop_loss_pct: float = 1.0
    take_profit_pct: float = 2.0
    cost_bps: float = 10.0
    use_atr_stops: bool = False
    atr_multiplier: float = 1.5
    triple_barrier: bool = True
    # NEW: full barrier config (optional)
    barrier: Optional[BarrierConfig] = None
    
    def to_barrier_config(self) -> BarrierConfig:
        """Convert this config to a BarrierConfig."""
        if self.barrier is not None:
            return self.barrier
        
        return BarrierConfig(
            barrier_type='atr' if self.use_atr_stops else 'fixed_pct',
            fixed_sl_pct=self.stop_loss_pct,
            fixed_tp_pct=self.take_profit_pct,
            atr_mult_sl=self.atr_multiplier,
            atr_mult_tp=self.atr_multiplier * 2,
            horizon_bars=self.horizon_bars,
            apply_time_decay=True,
            emit_meta_label=True,
        )


class DatasetBuilder:
    """
    Builds the labeled dataset by replaying strategies.
    Now uses proper triple-barrier labeling (vol-scaled barriers,
    meta-label output, time-decay weights).
    """
    
    def __init__(self, labeling_config: Optional[LabelingConfig] = None):
        self.label_cfg = labeling_config or LabelingConfig()
        self.labeler = TripleBarrierLabeler(self.label_cfg.to_barrier_config())
    
    def build(
        self,
        df: pd.DataFrame,
        strategy_names: List[str],
        strategy_configs: Optional[Dict[str, StrategyConfig]] = None,
        use_strategy_stops: bool = True,
    ) -> pd.DataFrame:
        all_records = []
        
        # Precompute ATR/volatility once for all strategies
        volatility = self._compute_volatility(df)
        
        for strat_name in strategy_names:
            cfg = (strategy_configs or {}).get(strat_name)
            strategy = get_strategy(strat_name, cfg)
            
            try:
                signals_df = strategy.generate_signals(df.copy())
            except Exception as e:
                print(f"[DatasetBuilder] {strat_name} failed: {e}")
                continue
            
            entries = signals_df[signals_df['signal'].isin([
                SignalType.LONG_ENTRY.value, SignalType.SHORT_ENTRY.value
            ])]
            
            for idx in entries.index:
                i = df.index.get_loc(idx)
                if i + 1 >= len(df):
                    continue
                
                direction = (1 if signals_df.loc[idx, 'signal']
                             == SignalType.LONG_ENTRY.value else -1)
                entry_price = df['open'].iloc[i + 1]
                if pd.isna(entry_price) or entry_price <= 0:
                    continue
                
                # Extract strategy SL/TP if available
                strategy_sl = (
                    self._get_signal_col(signals_df, idx, 'stop_loss')
                    if use_strategy_stops
                    else None
                )
                strategy_tp = (
                    self._get_signal_col(signals_df, idx, 'take_profit')
                    if use_strategy_stops
                    else None
                )
                
                # Label with proper triple barrier
                outcome = self.labeler.label(
                    df, i, direction, entry_price,
                    strategy_sl=strategy_sl,
                    strategy_tp=strategy_tp,
                    volatility=volatility.iloc[i] if not pd.isna(volatility.iloc[i]) else None,
                )
                
                if outcome is None:
                    continue
                
                # Apply costs to R-multiple
                cost_bps_pct = self.label_cfg.cost_bps / 100
                sl_dist_pct = outcome['sl_distance_pct']
                if sl_dist_pct > 0:
                    net_r = outcome['r_multiple'] - cost_bps_pct / sl_dist_pct
                else:
                    net_r = outcome['r_multiple']
                
                record = {
                    'strategy': strat_name,
                    'timestamp': idx,
                    'direction': direction,
                    'entry_price': entry_price,
                    'regime': (signals_df.loc[idx, 'regime']
                               if 'regime' in signals_df.columns else 'unknown'),
                    'confidence_raw': (signals_df.loc[idx, 'confidence']
                                       if 'confidence' in signals_df.columns else 1.0),
                    # From triple barrier
                    'exit_price': outcome['exit_price'],
                    'exit_reason': outcome['exit_reason'],
                    'exit_bar': outcome['exit_bar'],
                    'bars_held': outcome['bars_held'],
                    'gross_pnl_pct': outcome['gross_pnl_pct'],
                    'r_multiple': net_r,
                    'sample_weight': outcome['sample_weight'],
                    'sl_distance_pct': sl_dist_pct,
                    'barrier_hit': outcome.get('barrier_hit', -1),
                    'barrier_name': outcome.get('barrier_name', 'vertical'),
                }
                all_records.append(record)
        
        dataset = pd.DataFrame(all_records)
        if len(dataset) > 0:
            dataset = dataset.sort_values('timestamp').reset_index(drop=True)
        return dataset
    
    def _compute_volatility(self, df: pd.DataFrame) -> pd.Series:
        """Precompute ATR for barrier scaling."""
        tr = pd.concat([
            df['high'] - df['low'],
            (df['high'] - df['close'].shift()).abs(),
            (df['low'] - df['close'].shift()).abs(),
        ], axis=1).max(axis=1)
        return tr.rolling(self.label_cfg.barrier.atr_period 
                          if self.label_cfg.barrier else 14).mean()
    
    def _get_signal_col(self, signals_df, idx, col):
        if col not in signals_df.columns:
            return None
        val = signals_df.loc[idx, col]
        return val if pd.notna(val) else None
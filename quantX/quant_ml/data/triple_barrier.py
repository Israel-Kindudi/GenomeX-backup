# quant_ml/data/triple_barrier.py
import pandas as pd
import numpy as np
from typing import Optional, Tuple
from dataclasses import dataclass
from enum import Enum


class Barrier(Enum):
    UPPER = "upper"
    LOWER = "lower"
    VERTICAL = "vertical"


@dataclass
class BarrierConfig:
    """Triple-barrier configuration."""
    # Barrier type: 'fixed_pct' | 'atr' | 'sigma'
    barrier_type: str = "atr"
    
    # Fixed pct mode
    fixed_sl_pct: float = 1.0
    fixed_tp_pct: float = 2.0
    
    # Volatility-scaled mode
    atr_period: int = 14
    atr_mult_sl: float = 1.5
    atr_mult_tp: float = 3.0
    
    # Sigma mode (σ·√h)
    sigma_window: int = 30
    sigma_mult_sl: float = 1.0
    sigma_mult_tp: float = 2.0
    
    # Vertical barrier
    horizon_bars: int = 20
    
    # Meta-label output
    emit_meta_label: bool = True   # adds `barrier_hit` column
    
    # Time-decay weighting (López de Prado)
    apply_time_decay: bool = True
    time_decay_halflife: float = 10.0  # in bars


class TripleBarrierLabeler:
    """
    Proper triple-barrier labeling with:
      - Volatility-scaled barriers (ATR or σ·√h)
      - Asymmetric SL/TP
      - Meta-label output (which barrier was hit)
      - Time-decay sample weights
      - Strategy SL/TP respect (if provided)
    """
    
    def __init__(self, config: BarrierConfig):
        self.cfg = config
    
    def label(
        self, df: pd.DataFrame, entry_idx: int, direction: int,
        entry_price: float,
        strategy_sl: Optional[float] = None,
        strategy_tp: Optional[float] = None,
        volatility: Optional[float] = None,
    ) -> Optional[dict]:
        """
        Label one trade.
        Returns dict with barrier_hit, exit_price, r_multiple, sample_weight.
        """
        cfg = self.cfg
        
        # Determine barriers — strategy overrides config
        if strategy_sl is not None and strategy_tp is not None:
            sl_price = strategy_sl
            tp_price = strategy_tp
        else:
            sl_price, tp_price = self._compute_barriers(
                df, entry_idx, direction, entry_price, volatility
            )
        
        # Risk distance (for R-multiple)
        risk_dist = abs(entry_price - sl_price)
        if risk_dist == 0:
            return None
        
        # Walk forward checking barriers
        horizon_end = min(entry_idx + cfg.horizon_bars, len(df) - 1)
        
        for j in range(entry_idx + 1, horizon_end + 1):
            high = df['high'].iloc[j]
            low = df['low'].iloc[j]
            
            # Check both barriers on same bar (ambiguous → conservative)
            if direction == 1:
                sl_hit = low <= sl_price
                tp_hit = high >= tp_price
            else:
                sl_hit = high >= sl_price
                tp_hit = low <= tp_price
            
            if sl_hit and tp_hit:
                # Conservative: assume SL hit first (worst case)
                exit_price = sl_price
                exit_reason = 'stop_loss'
                barrier_hit = Barrier.LOWER
                bars_held = j - entry_idx
                break
            elif sl_hit:
                exit_price = sl_price
                exit_reason = 'stop_loss'
                barrier_hit = Barrier.LOWER
                bars_held = j - entry_idx
                break
            elif tp_hit:
                exit_price = tp_price
                exit_reason = 'take_profit'
                barrier_hit = Barrier.UPPER
                bars_held = j - entry_idx
                break
        else:
            # Vertical barrier (timeout)
            exit_price = df['close'].iloc[horizon_end]
            exit_reason = 'horizon'
            barrier_hit = Barrier.VERTICAL
            bars_held = horizon_end - entry_idx
        
        # Compute R-multiple
        pnl = (exit_price - entry_price) * direction
        r_multiple = pnl / risk_dist
        
        # Sample weight: shorter-lived trades are more informative
        # (they hit a definitive barrier, not just drift)
        if cfg.apply_time_decay and bars_held > 0:
            # Exp decay: recent barrier hits weighted higher
            weight = np.exp(-bars_held / cfg.time_decay_halflife)
        else:
            weight = 1.0
        
        # Return-period barrier hit (helps meta-label)
        result = {
            'exit_price': exit_price,
            'exit_reason': exit_reason,
            'exit_bar': entry_idx + bars_held,
            'bars_held': bars_held,
            'gross_pnl_pct': pnl / entry_price * 100,
            'r_multiple': r_multiple,
            'sample_weight': weight,
            'sl_distance_pct': risk_dist / entry_price * 100,
        }
        
        if cfg.emit_meta_label:
            # Binary meta-label: which side did it hit?
            # upper=1, lower=0, vertical=-1 (soft)
            result['barrier_hit'] = (
                1 if barrier_hit == Barrier.UPPER
                else 0 if barrier_hit == Barrier.LOWER
                else -1
            )
            result['barrier_name'] = barrier_hit.value
        
        return result
    
    def _compute_barriers(
        self, df: pd.DataFrame, entry_idx: int, direction: int,
        entry_price: float, volatility: Optional[float] = None,
    ) -> Tuple[float, float]:
        """Compute SL/TP prices based on barrier_type."""
        cfg = self.cfg
        
        if cfg.barrier_type == "fixed_pct":
            sl_dist = entry_price * cfg.fixed_sl_pct / 100
            tp_dist = entry_price * cfg.fixed_tp_pct / 100
        
        elif cfg.barrier_type == "atr":
            if volatility is None:
                # Compute ATR on the fly
                tr = pd.concat([
                    df['high'] - df['low'],
                    (df['high'] - df['close'].shift()).abs(),
                    (df['low'] - df['close'].shift()).abs(),
                ], axis=1).max(axis=1)
                volatility = tr.rolling(cfg.atr_period).mean().iloc[entry_idx]
            
            if pd.isna(volatility) or volatility == 0:
                # Fallback to fixed
                sl_dist = entry_price * 0.01
                tp_dist = entry_price * 0.02
            else:
                sl_dist = volatility * cfg.atr_mult_sl
                tp_dist = volatility * cfg.atr_mult_tp
        
        elif cfg.barrier_type == "sigma":
            if volatility is None:
                volatility = df['close'].pct_change().rolling(
                    cfg.sigma_window
                ).std().iloc[entry_idx]
            
            if pd.isna(volatility) or volatility == 0:
                sl_dist = entry_price * 0.01
                tp_dist = entry_price * 0.02
            else:
                # σ·√h scaling
                h = cfg.horizon_bars
                sl_dist = entry_price * volatility * np.sqrt(h) * cfg.sigma_mult_sl
                tp_dist = entry_price * volatility * np.sqrt(h) * cfg.sigma_mult_tp
        
        else:
            raise ValueError(f"Unknown barrier_type: {cfg.barrier_type}")
        
        if direction == 1:
            return entry_price - sl_dist, entry_price + tp_dist
        else:
            return entry_price + sl_dist, entry_price - tp_dist


# ============ INTEGRATE INTO DatasetBuilder ============
class EnhancedDatasetBuilder:
    """
    DatasetBuilder with proper triple-barrier labeling.
    """
    def __init__(
        self,
        barrier_config: BarrierConfig,
        cost_bps: float = 10.0,
    ):
        self.labeler = TripleBarrierLabeler(barrier_config)
        self.cost_bps = cost_bps
        self.barrier_cfg = barrier_config
    
    def build(self, df: pd.DataFrame, strategy_names: list,
              strategy_configs: dict = None) -> pd.DataFrame:
        from quant_strategies.strategies import get_strategy
        from quant_strategies.core.base import SignalType
        
        all_records = []
        
        for strat_name in strategy_names:
            strategy = get_strategy(strat_name, (strategy_configs or {}).get(strat_name))
            try:
                signals_df = strategy.generate_signals(df.copy())
            except Exception:
                continue
            
            entries = signals_df[signals_df['signal'].isin([
                SignalType.LONG_ENTRY.value, SignalType.SHORT_ENTRY.value
            ])]
            
            for idx in entries.index:
                i = df.index.get_loc(idx)
                if i + 1 >= len(df):
                    continue
                
                direction = 1 if signals_df.loc[idx, 'signal'] == SignalType.LONG_ENTRY.value else -1
                entry_price = df['open'].iloc[i + 1]
                if pd.isna(entry_price) or entry_price <= 0:
                    continue
                
                # Strategy may provide its own SL/TP (from signal metadata)
                strategy_sl = None
                strategy_tp = None
                if 'stop_loss' in signals_df.columns:
                    strategy_sl = signals_df.loc[idx, 'stop_loss']
                if 'take_profit' in signals_df.columns:
                    strategy_tp = signals_df.loc[idx, 'take_profit']
                
                # Label with proper triple barrier
                outcome = self.labeler.label(
                    df, i, direction, entry_price,
                    strategy_sl=strategy_sl if pd.notna(strategy_sl) else None,
                    strategy_tp=strategy_tp if pd.notna(strategy_tp) else None,
                )
                
                if outcome is None:
                    continue
                
                # Apply costs
                cost_pct = self.cost_bps / 100
                net_r = (outcome['r_multiple'] - 
                         cost_pct / (outcome['sl_distance_pct'] or 1.0))
                
                record = {
                    'strategy': strat_name,
                    'timestamp': idx,
                    'direction': direction,
                    'entry_price': entry_price,
                    'net_r_multiple': net_r,
                    'label_win': int(net_r > 0),
                    **{k: v for k, v in outcome.items() if k != 'r_multiple'},
                    'r_multiple': net_r,
                }
                all_records.append(record)
        
        return pd.DataFrame(all_records).sort_values('timestamp').reset_index(drop=True)
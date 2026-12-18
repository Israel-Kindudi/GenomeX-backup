"""
strategy_loader.py — Runtime strategy discovery and auto-adaptation.

Loads all strategies from quant_strategies.STRATEGY_REGISTRY and
wraps them into GenX's generate_signal(df) interface.

No hardcoded lists — new strategies added to quantX are automatically
available in the live engine on next restart.
"""
import sys
from pathlib import Path
from typing import Dict, List, Tuple, Optional

import numpy as np
import pandas as pd

# Point to quantX library
QUANT_X_ROOT = Path(r"C:\Users\PC\GenomeX\quantX")
if str(QUANT_X_ROOT) not in sys.path:
    sys.path.insert(0, str(QUANT_X_ROOT))


# =============================================================================
# UNIFIED ADAPTER — one class handles all strategies
# =============================================================================

class QuantXStrategyAdapter:
    """
    Universal adapter: wraps any quantX BaseStrategy to GenX interface.
    
    Single class, instantiated per-strategy with the strategy name in params.
    """
    
    def __init__(self, strategy_name: str = None, **params):
        from quant_strategies.strategies import get_strategy
        from quant_strategies.core.base import StrategyConfig
        
        if not strategy_name:
            raise ValueError("strategy_name is required")
        
        self.strategy_name = strategy_name
        self.sl_pct = params.pop('stop_loss_pct', 1.0)
        self.tp_pct = params.pop('take_profit_pct', 2.0)
        
        cfg = StrategyConfig(
            name=strategy_name,
            regime_filter=False,   # live engine handles regime externally
            params=params,
        )
        self.strategy = get_strategy(strategy_name, cfg)
    
    def generate_signal(self, df: pd.DataFrame) -> dict:
        """Called by GenX engine per bar. Returns action dict or {}."""
        # Normalize columns
        df_lower = df.copy()
        df_lower.columns = [c.lower() for c in df_lower.columns]
        
        if 'volume' not in df_lower.columns:
            df_lower['volume'] = 1.0
        
        if len(df_lower) < 100:
            return {}
        
        try:
            sig_df = self.strategy.generate_signals(df_lower)
        except Exception:
            return {}
        
        if sig_df is None or 'signal' not in sig_df.columns:
            return {}
        
        signal_val = int(sig_df['signal'].iloc[-1])
        current_price = float(df_lower['close'].iloc[-1])
        
        if signal_val == 1:
            return {
                'action': 'BUY',
                'entry': current_price,
                'stop_loss': current_price * (1 - self.sl_pct / 100),
                'take_profit': current_price * (1 + self.tp_pct / 100),
            }
        elif signal_val == -1:
            return {
                'action': 'SELL',
                'entry': current_price,
                'stop_loss': current_price * (1 + self.sl_pct / 100),
                'take_profit': current_price * (1 - self.tp_pct / 100),
            }
        elif signal_val == 2:
            return {'action': 'CLOSE_LONG'}
        elif signal_val == -2:
            return {'action': 'CLOSE_SHORT'}
        
        return {}


# =============================================================================
# DYNAMIC REGISTRY BUILDER
# =============================================================================

def _make_adapter_class(strategy_name: str):
    """
    Factory: returns a class that, when instantiated with **params,
    creates a QuantXStrategyAdapter pre-bound to strategy_name.
    """
    class BoundAdapter(QuantXStrategyAdapter):
        def __init__(self, **params):
            super().__init__(strategy_name=strategy_name, **params)
    BoundAdapter.__name__ = f"{strategy_name}_Adapter"
    return BoundAdapter


def build_quantx_registry(
    prefix: str = "quantX",
    disabled: Optional[List[str]] = None,
) -> Tuple[Dict[str, type], Dict[str, dict]]:
    """
    Discover all strategies from quantX and build:
      - class_map:   {display_name: AdapterClass}
      - default_params: {display_name: {...}}
    
    Args:
      prefix: display name prefix (default "quantX")
      disabled: list of strategy names to skip
    
    Returns: (class_map, default_params)
    """
    disabled = set(disabled or [])
    
    try:
        from quant_strategies.strategies import STRATEGY_REGISTRY
    except Exception as e:
        print(f"⚠ Could not import quantX registry: {e}")
        return {}, {}
    
    class_map = {}
    default_params = {}
    
    for strategy_name in sorted(STRATEGY_REGISTRY.keys()):
        if strategy_name in disabled:
            continue
        
        display_name = f"{prefix}: {strategy_name}"
        class_map[display_name] = _make_adapter_class(strategy_name)
        default_params[display_name] = {
            'stop_loss_pct': 1.0,
            'take_profit_pct': 2.0,
        }
    
    print(f"✓ Discovered {len(class_map)} quantX strategies")
    return class_map, default_params


def auto_register(
    existing_class_map: dict,
    existing_default_params: dict,
    prefix: str = "quantX",
    disabled: Optional[List[str]] = None,
) -> int:
    """
    Register all quantX strategies into an existing class map.
    Returns count of newly registered strategies.
    """
    new_classes, new_params = build_quantx_registry(prefix, disabled)
    
    n_added = 0
    for name, cls in new_classes.items():
        if name not in existing_class_map:
            existing_class_map[name] = cls
            n_added += 1
    
    for name, params in new_params.items():
        if name not in existing_default_params:
            existing_default_params[name] = params
    
    print(f"✓ Registered {n_added} new quantX strategies "
          f"(total: {len(existing_class_map)})")
    return n_added


# =============================================================================
# LIST HELPER — for CLI / config files
# =============================================================================

def list_quantx_strategies() -> List[str]:
    """List all available quantX strategy display names."""
    class_map, _ = build_quantx_registry()
    return sorted(class_map.keys())
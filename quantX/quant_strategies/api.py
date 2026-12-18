# api.py
"""
High-level API for integrating strategies into any engine.
"""
import pandas as pd
from typing import Dict, Any, Optional, List
from dataclasses import asdict

from .core.base import StrategyConfig, SignalType, MarketRegime
from .strategies import get_strategy, STRATEGY_REGISTRY
from .engine.backtest import Backtester


class StrategyAPI:
    """
    Unified API for strategy execution.
    
    Usage:
        api = StrategyAPI()
        result = api.backtest(
            strategy_name="pmax_nsm_trend",
            data=df,
            config_overrides={"stop_loss_pct": 0.5, "risk_reward_ratio": 3.0}
        )
    """
    
    @staticmethod
    def list_strategies() -> List[str]:
        return list(STRATEGY_REGISTRY.keys())
    
    @staticmethod
    def default_config(strategy_name: str) -> Dict[str, Any]:
        """Get default config for a strategy."""
        config = StrategyConfig(name=strategy_name)
        return asdict(config)
    
    @staticmethod
    def generate_signals(
        strategy_name: str,
        data: pd.DataFrame,
        config: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None
    ) -> pd.DataFrame:
        """
        Generate signals without backtesting.
        Returns DataFrame with 'signal', 'regime', 'confidence' columns.
        """
        config = config or {}
        params = params or {}
        
        strategy_config = StrategyConfig(
            name=strategy_name,
            **{k: v for k, v in config.items() if k != 'params'},
            params=params
        )
        
        strategy = get_strategy(strategy_name, strategy_config)
        return strategy.generate_signals(data)
    
    @staticmethod
    def backtest(
        strategy_name: str,
        data: pd.DataFrame,
        config: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
        initial_capital: float = 10000.0,
        commission: float = 0.001,
        slippage: float = 0.0005
    ) -> Dict[str, Any]:
        """
        Full backtest with metrics.
        Returns dict with equity_curve, trades, metrics, signals.
        """
        config = config or {}
        params = params or {}
        
        strategy_config = StrategyConfig(
            name=strategy_name,
            **{k: v for k, v in config.items() if k != 'params'},
            params=params
        )
        
        strategy = get_strategy(strategy_name, strategy_config)
        backtester = Backtester(strategy, initial_capital, commission, slippage)
        result = backtester.run(data)
        
        return {
            'metrics': result.metrics,
            'equity_curve': result.equity_curve,
            'trades': result.trades,
            'signals': result.signals_df[['signal', 'regime', 'confidence']],
            'regime_stats': result.regime_stats
        }
    
    @staticmethod
    def optimize(
        strategy_name: str,
        data: pd.DataFrame,
        param_grid: Dict[str, List],
        metric: str = 'sharpe',
        initial_capital: float = 10000.0
    ) -> pd.DataFrame:
        """
        Grid search optimization.
        
        Example:
            results = StrategyAPI.optimize(
                "pmax_nsm_trend",
                df,
                param_grid={"nsm_threshold": [0.5, 0.6, 0.7, 0.8]}
            )
        """
        import itertools
        
        keys = list(param_grid.keys())
        combinations = list(itertools.product(*[param_grid[k] for k in keys]))
        
        results = []
        for combo in combinations:
            params = dict(zip(keys, combo))
            
            try:
                res = StrategyAPI.backtest(
                    strategy_name, data, params=params,
                    initial_capital=initial_capital
                )
                metrics = res['metrics']
                metrics.update({f"param_{k}": v for k, v in params.items()})
                results.append(metrics)
            except Exception as e:
                results.append({f"param_{k}": v for k, v in params.items(), 
                               'error': str(e)})
        
        df_results = pd.DataFrame(results)
        if metric in df_results.columns:
            df_results = df_results.sort_values(metric, ascending=False)
        
        return df_results
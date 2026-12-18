# engine/backtest.py
import pandas as pd
import numpy as np
from typing import Dict, List, Optional, Type
from dataclasses import dataclass, field
from quant_strategies.core.base import BaseStrategy, StrategyConfig, SignalType, MarketRegime
from ..core.risk import RiskManager, Position


@dataclass
class BacktestResult:
    equity_curve: pd.Series
    trades: pd.DataFrame
    metrics: Dict[str, float]
    signals_df: pd.DataFrame
    regime_stats: Dict[str, Dict]


class Backtester:
    """
    Vectorized + event-driven hybrid backtester.
    Supports regime-aware filtering and symmetric thresholds.
    """
    
    def __init__(
        self, 
        strategy: BaseStrategy,
        initial_capital: float = 10000.0,
        commission: float = 0.001,
        slippage: float = 0.0005
    ):
        self.strategy = strategy
        self.initial_capital = initial_capital
        self.commission = commission
        self.slippage = slippage
        self.risk_manager = RiskManager(strategy.config)
    
    def run(self, df: pd.DataFrame) -> BacktestResult:
        df = df.copy()
        
        # Ensure required columns
        required = ['open', 'high', 'low', 'close', 'volume']
        for col in required:
            if col not in df.columns:
                raise ValueError(f"Missing required column: {col}")
        
        # Generate signals
        df = self.strategy.generate_signals(df)
        
        # Run event-driven simulation
        trades = []
        equity = [self.initial_capital]
        position: Optional[Position] = None
        capital = self.initial_capital
        
        for i in range(1, len(df)):
            row = df.iloc[i]
            prev_row = df.iloc[i-1]
            timestamp = df.index[i]
            
            # Check stops on existing position
            if position is not None:
                exit_price, exit_reason = self._check_exit(
                    position, row, df.iloc[i-1], timestamp
                )
                if exit_price is not None:
                    pnl = self._calculate_pnl(position, exit_price)
                    capital += pnl - abs(exit_price * position.size * self.commission)
                    trades.append(self._record_trade(position, exit_price, timestamp, pnl, exit_reason))
                    position = None
            
            # Entry logic (only if flat)
            if position is None and row['signal'] in [
                SignalType.LONG_ENTRY.value, SignalType.SHORT_ENTRY.value
            ]:
                direction = 1 if row['signal'] == SignalType.LONG_ENTRY.value else -1
                
                if direction == -1 and not self.strategy.config.allow_shorts:
                    continue
                
                entry_price = row['close'] * (1 + self.slippage * direction)
                
                # Get ATR for stops if enabled
                atr_val = None
                if self.strategy.config.use_atr_stops:
                    from quant_strategies.indicators.volatility import atr
                    atr_series = atr(df['high'], df['low'], df['close'])
                    atr_val = atr_series.iloc[i]
                
                # Swing points for stop placement
                swing_low = df['low'].iloc[max(0, i-5):i+1].min()
                swing_high = df['high'].iloc[max(0, i-5):i+1].max()
                
                stop_loss, take_profit = self.risk_manager.calculate_stops(
                    entry_price, direction, atr_val, swing_low, swing_high
                )
                
                size = self.risk_manager.calculate_position_size(
                    capital, entry_price, stop_loss
                )
                
                if size <= 0:
                    continue
                
                position = Position(
                    entry_price=entry_price,
                    entry_time=timestamp,
                    size=size,
                    direction=direction,
                    stop_loss=stop_loss,
                    take_profit=take_profit
                )
            
            # Update equity
            if position is not None:
                unrealized = self._calculate_pnl(position, row['close'])
                equity.append(capital + unrealized)
            else:
                equity.append(capital)
        
        # Close any open position at end
        if position is not None:
            final_price = df['close'].iloc[-1]
            pnl = self._calculate_pnl(position, final_price)
            capital += pnl
            trades.append(self._record_trade(
                position, final_price, df.index[-1], pnl, "end_of_data"
            ))
            equity[-1] = capital
        
        # Build results
        equity_curve = pd.Series(equity[:len(df)], index=df.index, name='equity')
        trades_df = pd.DataFrame(trades) if trades else pd.DataFrame()
        
        result = BacktestResult(
            equity_curve=equity_curve,
            trades=trades_df,
            metrics=self._calculate_metrics(equity_curve, trades_df),
            signals_df=df,
            regime_stats=self._regime_analysis(df, trades_df)
        )
        
        return result
    
    def _check_exit(self, position: Position, row: pd.Series, 
                    prev_row: pd.Series, timestamp) -> tuple:
        """Check stop loss, take profit, and signal-based exits."""
        
        # Stop loss check
        if position.direction == 1:
            if row['low'] <= position.stop_loss:
                return position.stop_loss, "stop_loss"
            if row['high'] >= position.take_profit:
                return position.take_profit, "take_profit"
        else:
            if row['high'] >= position.stop_loss:
                return position.stop_loss, "stop_loss"
            if row['low'] <= position.take_profit:
                return position.take_profit, "take_profit"
        
        # Signal-based exit
        if position.direction == 1 and row['signal'] == SignalType.LONG_EXIT.value:
            return row['close'], "signal_exit"
        if position.direction == -1 and row['signal'] == SignalType.SHORT_EXIT.value:
            return row['close'], "signal_exit"
        
        return None, None
    
    def _calculate_pnl(self, position: Position, exit_price: float) -> float:
        if position.direction == 1:
            return (exit_price - position.entry_price) * position.size
        else:
            return (position.entry_price - exit_price) * position.size
    
    def _record_trade(self, position: Position, exit_price: float,
                      exit_time, pnl: float, reason: str) -> dict:
        return {
            'entry_time': position.entry_time,
            'exit_time': exit_time,
            'direction': 'long' if position.direction == 1 else 'short',
            'entry_price': position.entry_price,
            'exit_price': exit_price,
            'size': position.size,
            'pnl': pnl,
            'return_pct': pnl / (position.entry_price * position.size) * 100,
            'exit_reason': reason,
            'duration': (exit_time - position.entry_time).total_seconds() / 60
        }
    
    def _calculate_metrics(self, equity: pd.Series, trades: pd.DataFrame) -> Dict[str, float]:
        if len(trades) == 0:
            return {
                'total_return': 0.0, 'sharpe': 0.0, 'max_drawdown': 0.0,
                'win_rate': 0.0, 'profit_factor': 0.0, 'total_trades': 0,
                'avg_win': 0.0, 'avg_loss': 0.0
            }
        
        returns = equity.pct_change().dropna()
        total_return = (equity.iloc[-1] / self.initial_capital - 1) * 100
        
        # Sharpe (annualized, assuming 252 trading days)
        sharpe = 0.0
        if returns.std() > 0:
            periods_per_year = self._infer_periods_per_year(equity.index)
            sharpe = (returns.mean() / returns.std()) * np.sqrt(periods_per_year)
        
        # Max drawdown
        rolling_max = equity.cummax()
        drawdown = (equity - rolling_max) / rolling_max
        max_dd = drawdown.min() * 100
        
        # Trade metrics
        winners = trades[trades['pnl'] > 0]
        losers = trades[trades['pnl'] <= 0]
        win_rate = len(winners) / len(trades) * 100
        
        gross_profit = winners['pnl'].sum() if len(winners) > 0 else 0
        gross_loss = abs(losers['pnl'].sum()) if len(losers) > 0 else 0
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else float('inf')
        
        return {
            'total_return': round(total_return, 2),
            'sharpe': round(sharpe, 2),
            'max_drawdown': round(max_dd, 2),
            'win_rate': round(win_rate, 2),
            'profit_factor': round(profit_factor, 2),
            'total_trades': len(trades),
            'avg_win': round(winners['pnl'].mean(), 2) if len(winners) > 0 else 0,
            'avg_loss': round(losers['pnl'].mean(), 2) if len(losers) > 0 else 0,
            'avg_duration_min': round(trades['duration'].mean(), 2),
            'calmar': round(total_return / abs(max_dd), 2) if max_dd != 0 else 0
        }
    
    def _infer_periods_per_year(self, index: pd.DatetimeIndex) -> float:
        if len(index) < 2:
            return 252
        avg_delta = (index[-1] - index[0]).total_seconds() / (len(index) - 1)
        seconds_per_year = 365.25 * 24 * 3600
        return seconds_per_year / avg_delta
    
    def _regime_analysis(self, df: pd.DataFrame, trades: pd.DataFrame) -> Dict:
        """Analyze performance per market regime."""
        if 'regime' not in df.columns or len(trades) == 0:
            return {}
        
        stats = {}
        for regime in df['regime'].unique():
            regime_trades = trades.copy()
            # Match trades to regime at entry
            regime_trades['regime'] = regime_trades['entry_time'].apply(
                lambda t: df.loc[t, 'regime'] if t in df.index else None
            )
            regime_trades = regime_trades[regime_trades['regime'] == regime]
            
            if len(regime_trades) > 0:
                stats[regime] = {
                    'trades': len(regime_trades),
                    'pnl': round(regime_trades['pnl'].sum(), 2),
                    'win_rate': round(
                        len(regime_trades[regime_trades['pnl'] > 0]) / len(regime_trades) * 100, 2
                    )
                }
        
        return stats
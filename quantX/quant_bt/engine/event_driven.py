# quant_bt/engine/event_driven.py
import pandas as pd
import numpy as np
from dataclasses import dataclass, field
from typing import Optional, Callable, Dict, List

from quant_bt.core.events import Bar, Signal, Fill, OrderSide, OrderType
from quant_bt.core.position import Position, ClosedTrade
from quant_bt.execution.simulator import ExecutionSimulator, ExecutionConfig
from quant_bt.execution.costs import (
    CostModel, MT5SpreadCostModel, FixedCostModel,
)
from quant_bt.portfolio.manager import PortfolioManager, PortfolioConfig


@dataclass
class EventDrivenResult:
    equity_curve: pd.Series
    returns: pd.Series
    trades: pd.DataFrame
    signals: pd.DataFrame
    metrics: Dict
    regime_stats: Optional[Dict] = None
    position_history: Optional[pd.DataFrame] = None


class EventDrivenBacktester:
    """
    Bar-by-bar backtester, MT5-aware.
    
    Behavior:
      - Reads `spread_price` column if present → uses real spread in costs
      - Falls back to `spread * point_value` if only `spread` exists
      - Falls back to CostModel slippage if neither
      - Applies spread on entry (taker) and exit (taker/stop)
    """
    
    def __init__(
        self,
        portfolio_config: PortfolioConfig,
        cost_model: Optional[CostModel] = None,
        execution_config: Optional[ExecutionConfig] = None,
    ):
        self.portfolio_cfg = portfolio_config
        self.cost_model = cost_model or FixedCostModel()
        self.exec_cfg = execution_config or ExecutionConfig()
        self.executor = ExecutionSimulator(
            self.cost_model, self.exec_cfg,
        )
    
    def run(
        self,
        df: pd.DataFrame,
        signal_fn: Callable[[pd.DataFrame, int], Optional[Signal]],
        symbol: str = "ASSET",
        ml_decisions: Optional[pd.DataFrame] = None,
        regime_series: Optional[pd.Series] = None,
    ) -> EventDrivenResult:
        portfolio = PortfolioManager(self.portfolio_cfg)
        equity_records, position_records, signals_log = [], [], []
        
        # Precompute volatility & spread
        returns = df['close'].pct_change()
        volatility = returns.rolling(20).std()
        spread_series = self._prepare_spread(df)
        
        for i in range(len(df)):
            bar = Bar(
                timestamp=df.index[i],
                open=df['open'].iloc[i],
                high=df['high'].iloc[i],
                low=df['low'].iloc[i],
                close=df['close'].iloc[i],
                volume=df['volume'].iloc[i] if 'volume' in df else 1.0,
            )
            bar.spread = spread_series.iloc[i] if spread_series is not None else None
            
            # --- 1. Check stops on open positions ---
            for sym, pos in list(portfolio.positions.items()):
                pos.update_excursions(bar.high, bar.low)
                fill = self.executor.check_stops(pos, bar)
                if fill:
                    portfolio.close_position(
                        symbol=sym, exit_price=fill.price,
                        exit_time=bar.timestamp, reason=fill.reason,
                        commission=fill.commission,
                        bars_held=int((bar.timestamp - pos.entry_time).total_seconds() / 60),
                        regime_at_entry=pos.metadata.get('regime', 'unknown'),
                    )
                    signals_log.append({
                        'timestamp': bar.timestamp,
                        'event': 'exit', 'reason': fill.reason,
                        'price': fill.price,
                    })
            
            # --- 2. Generate signal for next bar ---
            if i < len(df) - 1:
                try:
                    raw_signal = signal_fn(df, i)
                except Exception:
                    raw_signal = None
                
                # ML gating
                if raw_signal is not None and ml_decisions is not None:
                    if bar.timestamp in ml_decisions.index:
                        ml_row = ml_decisions.loc[bar.timestamp]
                        if not ml_row.get('take_trade', True):
                            raw_signal = None
                        else:
                            raw_signal.size_hint *= ml_row.get('size_multiplier', 1.0)
                
                if raw_signal is not None:
                    self._process_signal(
                        raw_signal, bar, df, i, portfolio, signals_log,
                        regime_series, spread_series.iloc[i] if spread_series is not None else None,
                    )
            
            # --- 3. Mark-to-market ---
            snap = portfolio.mark_to_market({symbol: bar.close})
            equity_records.append({'timestamp': bar.timestamp, **snap})
            
            for sym, pos in portfolio.positions.items():
                position_records.append({
                    'timestamp': bar.timestamp,
                    'symbol': sym,
                    'direction': pos.direction,
                    'quantity': pos.quantity,
                    'entry_price': pos.entry_price,
                    'unrealized_pnl': pos.unrealized_pnl(bar.close),
                    'unrealized_r': pos.unrealized_r(bar.close),
                })
        
        # Close remaining at end
        for sym, pos in list(portfolio.positions.items()):
            last_price = df['close'].iloc[-1]
            portfolio.close_position(
                symbol=sym, exit_price=last_price,
                exit_time=df.index[-1], reason='end_of_data',
            )
        
        # Results
        equity_df = pd.DataFrame(equity_records).set_index('timestamp')
        equity_curve = equity_df['equity']
        returns_series = equity_curve.pct_change().fillna(0)
        trades_df = pd.DataFrame([t.__dict__ for t in portfolio.closed_trades])
        signals_df = pd.DataFrame(signals_log)
        
        # Metrics with symbol timeframe awareness
        from quant_bt.analysis.metrics import compute_metrics
        from quant_bt.analysis.regime import regime_breakdown
        
        tf = df.attrs.get('timeframe', 'M1')
        metrics = compute_metrics(
            equity_curve, returns_series, trades_df,
            timeframe=tf,
            trading_hours_per_day=df.attrs.get('trading_hours', 24),
        )
        
        regime_stats = None
        if regime_series is not None:
            regime_stats = regime_breakdown(trades_df, regime_series)
        
        return EventDrivenResult(
            equity_curve=equity_curve, returns=returns_series,
            trades=trades_df, signals=signals_df,
            metrics=metrics, regime_stats=regime_stats,
            position_history=pd.DataFrame(position_records),
        )
    
    @staticmethod
    def _prepare_spread(df: pd.DataFrame) -> Optional[pd.Series]:
        """Extract best-available spread series in price units."""
        if 'spread_price' in df.columns:
            return df['spread_price']
        if 'spread' in df.columns:
            point = df.attrs.get('point_value', 0.01)
            return df['spread'] * point
        return None
    
    def _process_signal(
        self, signal: Signal, bar: Bar, df: pd.DataFrame, i: int,
        portfolio: PortfolioManager, signals_log: List,
        regime_series: Optional[pd.Series],
        current_spread: Optional[float],
    ):
        symbol = signal.symbol
        direction = signal.direction
        
        # Close opposite
        if symbol in portfolio.positions:
            existing = portfolio.positions[symbol]
            if existing.direction != direction:
                # Realistic close: next open ± half-spread
                exit_price = df['open'].iloc[i+1]
                if current_spread:
                    exit_price -= current_spread / 2 * existing.direction
                portfolio.close_position(
                    symbol=symbol, exit_price=exit_price,
                    exit_time=df.index[i+1], reason='signal_reverse',
                )
            else:
                return
        
        if direction == 0 or not portfolio.can_open(symbol, direction):
            return
        
        # Entry: next open ± half spread
        entry_price = df['open'].iloc[i + 1]
        if pd.isna(entry_price):
            return
        
        if current_spread:
            entry_price += current_spread / 2 * direction
            spread_cost = current_spread / 2
        else:
            spread_cost = self.cost_model.compute_slippage(
                entry_price, 1.0, direction,
                volatility=df['close'].pct_change().iloc[max(0, i-20):i].std(),
            )
            entry_price += spread_cost * direction
        
        # Stop
        sl = signal.stop_loss or entry_price * (1 - 0.01 * direction)
        
        # Size
        equity = portfolio.total_equity({symbol: bar.close})
        qty = portfolio.calculate_position_size(entry_price, sl, equity)
        qty *= signal.size_hint
        if qty <= 0:
            return
        
        # Commission
        commission = self.cost_model.compute_commission(entry_price, qty)
        
        # Regime
        regime = 'unknown'
        if regime_series is not None and bar.timestamp in regime_series.index:
            regime = regime_series.loc[bar.timestamp]
        
        portfolio.open_position(
            symbol=symbol, direction=direction, quantity=qty,
            entry_price=entry_price, timestamp=df.index[i+1],
            stop_loss=sl, take_profit=signal.take_profit,
            strategy=signal.metadata.get('strategy', 'unknown'),
            commission=commission,
            metadata={'regime': regime, 'spread_at_entry': current_spread},
        )
        
        signals_log.append({
            'timestamp': bar.timestamp, 'event': 'entry',
            'direction': direction, 'entry_price': entry_price,
            'stop_loss': sl, 'take_profit': signal.take_profit,
            'quantity': qty, 'spread': current_spread,
        })
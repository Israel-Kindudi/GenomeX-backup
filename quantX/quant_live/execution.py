# quant_live/execution.py
"""
Paper execution simulator.

Fills orders at next-bar open ± half spread, applies commission.
Matches the event-driven backtester's logic so live and backtest
results are comparable.
"""
from dataclasses import dataclass
from typing import Optional
import pandas as pd
from .config import ExecutionConfig


@dataclass
class Position:
    """Open position."""
    symbol: str
    direction: int          # 1 long, -1 short
    quantity: float
    entry_price: float
    entry_time: pd.Timestamp
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    strategy: str = "unknown"
    peak_price: float = 0.0    # for trailing stop (future)
    trough_price: float = 0.0


@dataclass
class ClosedTrade:
    """Closed trade record."""
    symbol: str
    direction: int
    quantity: float
    entry_price: float
    exit_price: float
    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    pnl_gross: float
    pnl_net: float
    return_pct: float
    r_multiple: float
    bars_held: int
    exit_reason: str
    strategy: str
    regime_at_entry: str = "unknown"
    spread_at_entry: float = 0.0


class PaperExecutor:
    """
    Simulates order execution.
    Maintains positions, cash, closed trades.
    """
    
    def __init__(self, config: ExecutionConfig):
        self.config = config
        self.cash = config.initial_capital
        self.initial_capital = config.initial_capital
        self.positions: dict = {}   # symbol -> Position
        self.closed_trades: list = []
    
    def compute_position_size(
        self, entry_price: float, stop_loss: float, equity: float
    ) -> float:
        """Risk-based sizing."""
        risk_amount = equity * (self.config.risk_per_trade_pct / 100)
        risk_per_unit = abs(entry_price - stop_loss)
        if risk_per_unit == 0:
            return 0.0
        
        qty = risk_amount / risk_per_unit
        max_notional = equity * self.config.max_position_pct
        max_qty = max_notional / entry_price if entry_price > 0 else 0
        return min(qty, max_qty)
    
    def open_position(
        self, symbol: str, direction: int, entry_price: float,
        timestamp: pd.Timestamp, stop_loss: float, take_profit: float,
        strategy: str, spread: float = 0.0, regime: str = "unknown",
        equity: float = None,
    ) -> Optional[Position]:
        """Open a new position with realistic fill."""
        if symbol in self.positions:
            return None
        
        if equity is None:
            equity = self.current_equity({symbol: entry_price})
        
        qty = self.compute_position_size(entry_price, stop_loss, equity)
        if qty <= 0:
            return None
        
        # Apply half-spread on entry
        fill_price = entry_price + (spread / 2) * direction
        
        # Commission
        commission = fill_price * qty * self.config.commission_bps / 10000
        self.cash -= commission
        
        pos = Position(
            symbol=symbol,
            direction=direction,
            quantity=qty,
            entry_price=fill_price,
            entry_time=timestamp,
            stop_loss=stop_loss,
            take_profit=take_profit,
            strategy=strategy,
            peak_price=fill_price,
            trough_price=fill_price,
        )
        self.positions[symbol] = pos
        return pos
    
    def close_position(
        self, symbol: str, exit_price: float, timestamp: pd.Timestamp,
        reason: str, spread: float = 0.0,
    ) -> Optional[ClosedTrade]:
        """Close position with realistic fill."""
        if symbol not in self.positions:
            return None
        
        pos = self.positions.pop(symbol)
        
        # Apply half-spread on exit (opposite direction)
        fill_price = exit_price - (spread / 2) * pos.direction
        
        # PnL
        pnl_gross = (fill_price - pos.entry_price) * pos.quantity * pos.direction
        commission = fill_price * pos.quantity * self.config.commission_bps / 10000
        pnl_net = pnl_gross - commission
        self.cash += pnl_net
        
        # R-multiple
        risk = abs(pos.entry_price - (pos.stop_loss or pos.entry_price * 0.99))
        r_multiple = (
            (fill_price - pos.entry_price) * pos.direction / risk
            if risk > 0 else 0.0
        )
        
        bars_held = int((timestamp - pos.entry_time).total_seconds() / 60)
        return_pct = (
            (fill_price - pos.entry_price) / pos.entry_price * 100 * pos.direction
        )
        
        trade = ClosedTrade(
            symbol=symbol,
            direction=pos.direction,
            quantity=pos.quantity,
            entry_price=pos.entry_price,
            exit_price=fill_price,
            entry_time=pos.entry_time,
            exit_time=timestamp,
            pnl_gross=pnl_gross,
            pnl_net=pnl_net,
            return_pct=return_pct,
            r_multiple=r_multiple,
            bars_held=bars_held,
            exit_reason=reason,
            strategy=pos.strategy,
            regime_at_entry=getattr(pos, 'regime', 'unknown'),
            spread_at_entry=getattr(pos, 'spread', 0.0),
        )
        self.closed_trades.append(trade)
        return trade
    
    def check_stops(self, symbol: str, bar: dict) -> Optional[ClosedTrade]:
        """Check if bar's high/low hit SL or TP."""
        if symbol not in self.positions:
            return None
        
        pos = self.positions[symbol]
        spread = bar.get('spread', 0.0)
        
        # Stop loss
        if pos.stop_loss is not None:
            hit_sl = (
                (pos.direction == 1 and bar['low'] <= pos.stop_loss) or
                (pos.direction == -1 and bar['high'] >= pos.stop_loss)
            )
            if hit_sl:
                return self.close_position(
                    symbol, pos.stop_loss, bar['timestamp'],
                    'stop_loss', spread,
                )
        
        # Take profit
        if pos.take_profit is not None:
            hit_tp = (
                (pos.direction == 1 and bar['high'] >= pos.take_profit) or
                (pos.direction == -1 and bar['low'] <= pos.take_profit)
            )
            if hit_tp:
                return self.close_position(
                    symbol, pos.take_profit, bar['timestamp'],
                    'take_profit', spread,
                )
        
        return None
    
    def current_equity(self, prices: dict) -> float:
        """Cash + unrealized PnL."""
        unrealized = 0.0
        for symbol, pos in self.positions.items():
            price = prices.get(symbol, pos.entry_price)
            unrealized += (price - pos.entry_price) * pos.quantity * pos.direction
        return self.cash + unrealized
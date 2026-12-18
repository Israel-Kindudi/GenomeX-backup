# quant_bt/portfolio/manager.py
"""
Portfolio manager — tracks positions, cash, equity, and applies fills.

No circular imports: this module imports only from quant_bt.core (leaf
modules) plus stdlib. It does NOT import engine, execution, or adapters.
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional
import numpy as np
import pandas as pd

from quant_bt.core.position import Position, ClosedTrade


# =============================================================================
# CONFIG
# =============================================================================

@dataclass
class PortfolioConfig:
    """Configuration for portfolio-level risk and sizing."""
    initial_capital: float = 10000.0
    max_open_positions: int = 5
    max_gross_exposure_pct: float = 1.0
    max_net_exposure_pct: float = 1.0
    max_position_pct: float = 0.30
    risk_per_trade_pct: float = 1.0
    allow_shorts: bool = True
    allow_pyramiding: bool = False


# =============================================================================
# PORTFOLIO MANAGER
# =============================================================================

class PortfolioManager:
    """
    Tracks state across the backtest:
      - Open positions (per symbol)
      - Closed trades (append-only log)
      - Cash / equity
      - Position sizing (risk-based with caps)
    """
    
    def __init__(self, config: PortfolioConfig):
        self.cfg = config
        self.initial_capital = config.initial_capital
        self.cash = config.initial_capital
        self.positions: Dict[str, Position] = {}
        self.closed_trades: List[ClosedTrade] = []
        self.equity_history: List[dict] = []
    
    # ---------------------------------------------------------------------
    # Introspection
    # ---------------------------------------------------------------------
    
    @property
    def open_positions_count(self) -> int:
        return len(self.positions)
    
    def can_open(self, symbol: str, direction: int) -> bool:
        """Check if a new position is allowed."""
        if symbol in self.positions and not self.cfg.allow_pyramiding:
            return False
        if self.open_positions_count >= self.cfg.max_open_positions:
            return False
        if direction == -1 and not self.cfg.allow_shorts:
            return False
        return True
    
    # ---------------------------------------------------------------------
    # Sizing
    # ---------------------------------------------------------------------
    
    def calculate_position_size(
        self,
        entry_price: float,
        stop_loss: float,
        equity: Optional[float] = None,
    ) -> float:
        """
        Risk-based sizing: risk `risk_per_trade_pct` of equity per trade.
        Capped by max_position_pct of equity per position.
        """
        if equity is None:
            equity = self.total_equity({})
        
        risk_amount = equity * (self.cfg.risk_per_trade_pct / 100)
        risk_per_unit = abs(entry_price - stop_loss)
        if risk_per_unit == 0:
            return 0.0
        
        qty = risk_amount / risk_per_unit
        
        # Cap by max position notional
        max_notional = equity * self.cfg.max_position_pct
        max_qty = max_notional / entry_price if entry_price > 0 else 0
        return min(qty, max_qty)
    
    # ---------------------------------------------------------------------
    # Position lifecycle
    # ---------------------------------------------------------------------
    
    def open_position(
        self,
        symbol: str,
        direction: int,
        quantity: float,
        entry_price: float,
        timestamp: pd.Timestamp,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        strategy: str = "unknown",
        commission: float = 0.0,
        metadata: Optional[dict] = None,
    ) -> Position:
        """Create and register a new open position."""
        position = Position(
            symbol=symbol,
            direction=direction,
            quantity=quantity,
            entry_price=entry_price,
            entry_time=timestamp,
            stop_loss=stop_loss,
            take_profit=take_profit,
            strategy=strategy,
            metadata=metadata or {},
        )
        self.positions[symbol] = position
        self.cash -= commission
        return position
    
    def close_position(
        self,
        symbol: str,
        exit_price: float,
        exit_time: pd.Timestamp,
        reason: str,
        commission: float = 0.0,
        bars_held: int = 0,
        regime_at_entry: str = "unknown",
    ) -> Optional[ClosedTrade]:
        """
        Close position, update cash, append to closed_trades.
        Returns the ClosedTrade record (or None if no position exists).
        """
        if symbol not in self.positions:
            return None
        
        pos = self.positions.pop(symbol)
        
        # PnL
        pnl_gross = (exit_price - pos.entry_price) * pos.quantity * pos.direction
        pnl_net = pnl_gross - commission
        self.cash += pnl_net
        
        # R-multiple
        risk_per_unit = pos.risk_per_unit
        r_multiple = (
            (exit_price - pos.entry_price) * pos.direction / risk_per_unit
            if risk_per_unit > 0 else 0.0
        )
        
        return_pct = (
            (exit_price - pos.entry_price) / pos.entry_price * 100 * pos.direction
            if pos.entry_price > 0 else 0.0
        )
        
        trade = ClosedTrade(
            symbol=symbol,
            direction=pos.direction,
            quantity=pos.quantity,
            entry_price=pos.entry_price,
            exit_price=exit_price,
            entry_time=pos.entry_time,
            exit_time=exit_time,
            pnl_gross=pnl_gross,
            pnl_net=pnl_net,
            return_pct=return_pct,
            r_multiple=r_multiple,
            bars_held=bars_held,
            exit_reason=reason,
            strategy=pos.strategy,
            mae_r=pos.max_adverse,
            mfe_r=pos.max_favorable,
            regime_at_entry=regime_at_entry,
            metadata=pos.metadata,
        )
        self.closed_trades.append(trade)
        return trade
    
    # ---------------------------------------------------------------------
    # Mark-to-market
    # ---------------------------------------------------------------------
    
    def mark_to_market(self, prices: Dict[str, float]) -> dict:
        """
        Recompute equity given current prices.
        Returns snapshot dict.
        """
        unrealized = 0.0
        gross_exposure = 0.0
        net_exposure = 0.0
        
        for symbol, pos in self.positions.items():
            price = prices.get(symbol)
            if price is None:
                # If price missing, assume no change (conservative)
                price = pos.entry_price
            
            unrealized += pos.unrealized_pnl(price)
            notional = abs(price * pos.quantity)
            gross_exposure += notional
            net_exposure += notional * pos.direction
        
        equity = self.cash + unrealized
        return {
            'equity': equity,
            'cash': self.cash,
            'unrealized': unrealized,
            'gross_exposure': gross_exposure,
            'net_exposure': net_exposure,
            'n_positions': len(self.positions),
        }
    
    def total_equity(self, prices: Dict[str, float]) -> float:
        """Current equity = cash + unrealized."""
        return self.mark_to_market(prices)['equity']
    
    # ---------------------------------------------------------------------
    # Bar update hook
    # ---------------------------------------------------------------------
    
    def update_excursions(self, symbol: str, high: float, low: float) -> None:
        """
        Update MFE/MAE for an open position using the bar's high/low.
        Called every bar by the engine.
        """
        if symbol in self.positions:
            self.positions[symbol].update_excursions(high, low)
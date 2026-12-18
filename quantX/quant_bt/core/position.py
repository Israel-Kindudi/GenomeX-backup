# quant_bt/core/position.py
"""
Position and ClosedTrade dataclasses.

No project imports — only stdlib + pandas + numpy.
This module is a leaf: nothing in quant_bt.core.position imports
from other quant_bt modules, preventing circular imports.
"""
from dataclasses import dataclass, field
from typing import Optional
import pandas as pd


# =============================================================================
# POSITION — an open trade
# =============================================================================

@dataclass
class Position:
    """A single open position (one symbol, one direction)."""
    symbol: str
    direction: int                          # 1 = long, -1 = short
    quantity: float
    entry_price: float
    entry_time: pd.Timestamp
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    strategy: str = "unknown"
    metadata: dict = field(default_factory=dict)
    
    # Excursion tracking (filled in-place by the engine)
    max_favorable: float = field(default=0.0, init=False)   # MFE in R
    max_adverse: float = field(default=0.0, init=False)     # MAE in R
    
    # ---------------------------------------------------------------------
    # Derived quantities
    # ---------------------------------------------------------------------
    
    @property
    def risk_per_unit(self) -> float:
        """
        Distance from entry to stop, in price units.
        Fallback: 1% of entry if no stop defined.
        """
        if self.stop_loss is None:
            return self.entry_price * 0.01
        return abs(self.entry_price - self.stop_loss)
    
    def unrealized_pnl(self, current_price: float) -> float:
        """PnL in quote currency."""
        return (current_price - self.entry_price) * self.quantity * self.direction
    
    def unrealized_r(self, current_price: float) -> float:
        """Unrealized PnL in R-multiples (distance to stop = 1R)."""
        rpu = self.risk_per_unit
        if rpu == 0:
            return 0.0
        return (current_price - self.entry_price) * self.direction / rpu
    
    def update_excursions(self, high: float, low: float) -> None:
        """
        Update max favorable / adverse excursion.
        Called every bar with the bar's high/low.
        Both are in R-multiples.
        """
        rpu = self.risk_per_unit
        if rpu == 0:
            return
        
        if self.direction == 1:
            fav = (high - self.entry_price) / rpu
            adv = (low - self.entry_price) / rpu
        else:
            fav = (self.entry_price - low) / rpu
            adv = (self.entry_price - high) / rpu
        
        if fav > self.max_favorable:
            self.max_favorable = fav
        if adv < self.max_adverse:
            self.max_adverse = adv


# =============================================================================
# CLOSED TRADE — immutable record after exit
# =============================================================================

@dataclass
class ClosedTrade:
    """Record of a completed trade."""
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
    mae_r: float = 0.0                       # Max adverse excursion
    mfe_r: float = 0.0                       # Max favorable excursion
    regime_at_entry: str = "unknown"
    metadata: dict = field(default_factory=dict)
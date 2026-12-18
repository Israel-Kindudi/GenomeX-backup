# core/risk.py
import pandas as pd
import numpy as np
from dataclasses import dataclass
from typing import Optional
from .base import StrategyConfig


@dataclass
class Position:
    entry_price: float
    entry_time: pd.Timestamp
    size: float
    direction: int  # 1=long, -1=short
    stop_loss: float
    take_profit: float
    trailing_stop: Optional[float] = None


class RiskManager:
    """Handles stop losses, take profits, and position sizing."""
    
    def __init__(self, config: StrategyConfig):
        self.config = config
    
    def calculate_stops(
        self, 
        entry_price: float, 
        direction: int, 
        atr_value: float = None,
        swing_low: float = None,
        swing_high: float = None
    ) -> tuple:
        """Calculate symmetric stop loss and take profit levels."""
        
        if self.config.use_atr_stops and atr_value is not None:
            stop_distance = atr_value * self.config.atr_multiplier
        elif direction == 1 and swing_low is not None:
            stop_distance = entry_price - swing_low
        elif direction == -1 and swing_high is not None:
            stop_distance = swing_high - entry_price
        else:
            stop_distance = entry_price * (self.config.stop_loss_pct / 100)
        
        if direction == 1:
            stop_loss = entry_price - stop_distance
            take_profit = entry_price + stop_distance * self.config.risk_reward_ratio
        else:
            stop_loss = entry_price + stop_distance
            take_profit = entry_price - stop_distance * self.config.risk_reward_ratio
        
        return stop_loss, take_profit
    
    def calculate_position_size(
        self, 
        account_balance: float, 
        entry_price: float, 
        stop_loss: float
    ) -> float:
        """Risk-based position sizing."""
        risk_amount = account_balance * (self.config.position_size_pct / 100)
        risk_per_unit = abs(entry_price - stop_loss)
        
        if risk_per_unit == 0:
            return 0
        
        return risk_amount / risk_per_unit
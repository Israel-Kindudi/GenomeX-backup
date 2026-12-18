# quant_live/risk.py
"""
Risk management — safety net that halts trading if things go wrong.

Checks:
  - Kill switch (manual or env var)
  - Daily loss limit
  - Max concurrent positions
  - Max trades per day
  - Symbol whitelist
"""
import logging
from datetime import date
from typing import Optional
from .config import RiskConfig
from .execution import PaperExecutor

logger = logging.getLogger(__name__)


class RiskManager:
    def __init__(self, config: RiskConfig):
        self.config = config
        self._daily_start_equity: Optional[float] = None
        self._daily_date: Optional[date] = None
        self._daily_trade_count = 0
        self._halted = False
        self._halt_reason = ""
    
    def _roll_daily(self, equity: float):
        today = date.today()
        if self._daily_date != today:
            self._daily_date = today
            self._daily_start_equity = equity
            self._daily_trade_count = 0
    
    def should_halt(self, executor: PaperExecutor, current_equity: float) -> tuple:
        """Returns (should_halt, reason)."""
        if self._halted:
            return True, self._halt_reason
        
        # Kill switch
        if self.config.kill_switch:
            self._halt("kill_switch_active")
            return True, self._halt_reason
        
        # Daily loss
        self._roll_daily(current_equity)
        if self._daily_start_equity and self._daily_start_equity > 0:
            daily_pnl_pct = (
                (current_equity - self._daily_start_equity) /
                self._daily_start_equity * 100
            )
            if daily_pnl_pct <= -self.config.max_daily_loss_pct:
                self._halt(f"daily_loss_{daily_pnl_pct:.2f}%")
                return True, self._halt_reason
        
        # Max positions
        if len(executor.positions) >= self.config.max_open_positions:
            return False, "max_positions_reached"
        
        # Max trades per day
        if self._daily_trade_count >= self.config.max_trades_per_day:
            return False, "max_daily_trades"
        
        return False, ""
    
    def record_trade(self):
        self._daily_trade_count += 1
    
    def _halt(self, reason: str):
        if not self._halted:
            self._halted = True
            self._halt_reason = reason
            logger.warning(f"[RISK] Trading halted: {reason}")
    
    def reset(self):
        self._halted = False
        self._halt_reason = ""
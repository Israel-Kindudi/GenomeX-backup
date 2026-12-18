# quant_bt/execution/costs.py
"""
Cost models. Adapted for MT5 CSVs where spread is provided per-bar.
"""
import numpy as np
from dataclasses import dataclass
from typing import Optional


@dataclass
class CostModel:
    """Base cost interface."""
    def compute_commission(self, price, quantity, is_maker=False) -> float:
        return 0.0
    
    def compute_slippage(self, price, quantity, side,
                         volatility=None, spread=None) -> float:
        return 0.0


@dataclass
class MT5SpreadCostModel(CostModel):
    """
    Realistic cost model for MT5-exported data.
    
    Uses actual per-bar spread from the CSV — the true cost of crossing
    the spread on this broker.
    
    Commission is broker account type dependent:
      - Raw-spread / ECN: ~$3.5 per lot per side (≈ 0.35 bps of $100k)
      - Standard: 0 (all in spread)
    
    Slippage:
      - Zero on entry when using limit orders (maker)
      - Half-spread on market orders (taker)
      - Full spread + margin on stops (conservative)
    """
    commission_bps: float = 0.0                    # 0 for standard accounts
    stop_slippage_spread_mult: float = 1.5         # stop slips 1.5× spread
    taker_uses_half_spread: bool = True            # maker/taker split
    
    def compute_spread_cost(
        self, spread_price: float, is_taker: bool = True,
        is_stop: bool = False,
    ) -> float:
        """Return the price-units cost of crossing the spread."""
        if spread_price <= 0:
            return 0.0
        if is_stop:
            return spread_price * self.stop_slippage_spread_mult
        if is_taker and self.taker_uses_half_spread:
            return spread_price / 2
        return spread_price
    
    def compute_commission(self, price, quantity, is_maker=False) -> float:
        return price * quantity * self.commission_bps / 10000
    
    def compute_slippage(self, price, quantity, side,
                        volatility=None, spread=None) -> float:
        if spread is None:
            return 0.0
        return self.compute_spread_cost(spread, is_taker=True)


@dataclass
class FixedCostModel(CostModel):
    """Legacy: fixed commission + fixed slippage in bps (for non-MT5 data)."""
    commission_bps: float = 5.0
    slippage_bps: float = 2.0
    
    def compute_commission(self, price, quantity, is_maker=False) -> float:
        bps = self.commission_bps * (0.6 if is_maker else 1.0)
        return price * quantity * bps / 10000
    
    def compute_slippage(self, price, quantity, side,
                        volatility=None, spread=None) -> float:
        return price * self.slippage_bps / 10000


@dataclass
class VolatilityCostModel(CostModel):
    """Fallback when spread unavailable."""
    commission_bps: float = 5.0
    slippage_bps_base: float = 2.0
    slippage_vol_multiplier: float = 0.5
    volatility_reference: float = 0.02
    
    def compute_commission(self, price, quantity, is_maker=False) -> float:
        bps = self.commission_bps * (0.6 if is_maker else 1.0)
        return price * quantity * bps / 10000
    
    def compute_slippage(self, price, quantity, side,
                        volatility=None, spread=None) -> float:
        if volatility is None:
            vol_scale = 1.0
        else:
            vol_scale = 1.0 + self.slippage_vol_multiplier * (
                volatility / self.volatility_reference - 1.0
            )
            vol_scale = max(0.5, vol_scale)
        return price * self.slippage_bps_base * vol_scale / 10000
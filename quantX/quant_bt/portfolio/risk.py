# quant_bt/portfolio/risk.py
"""
Risk management utilities.

Portfolio-level risk lives in PortfolioManager.calculate_position_size().
This module is for standalone risk helpers (VaR, exposure checks, etc.)
that don't need portfolio state.
"""
from quant_bt.portfolio.manager import PortfolioConfig

__all__ = ["PortfolioConfig"]
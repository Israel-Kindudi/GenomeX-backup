"""
dashboard/utils/__init__.py
Public API for the dashboard utils package.
Re-exports loaders and styling so `from dashboard.utils import X` works.
"""

from dashboard.utils.data_loader import (
    load_dna_results,
    load_all_trades,
    load_optimization_results,
    load_insights,
    load_live_sessions,
    load_open_positions,
)

from dashboard.utils.styling import (
    apply_custom_css,
    color_pnl,
)

__all__ = [
    "load_dna_results",
    "load_all_trades",
    "load_optimization_results",
    "load_insights",
    "load_live_sessions",
    "load_open_positions",
    "apply_custom_css",
    "color_pnl",
]
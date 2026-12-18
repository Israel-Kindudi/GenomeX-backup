"""
dashboard/utils/__init__.py
Public API for the dashboard utils package.
"""

from dashboard.utils.data_loader import (
    load_dna_results,
    load_all_trades,
    load_optimization_results,
    load_insights,
    load_live_sessions,
    load_open_positions,
    load_incomplete_trades,
)

from dashboard.utils.backtest_loader import (
    list_backtest_runs,
    load_backtest_trades,
    load_backtest_dna,
    backtest_coverage,
)

from dashboard.utils.styling import (
    apply_custom_css,
    color_pnl,
)

__all__ = [
    # data_loader
    "load_dna_results",
    "load_all_trades",
    "load_optimization_results",
    "load_insights",
    "load_live_sessions",
    "load_open_positions",
    "load_incomplete_trades",
    # backtest_loader
    "list_backtest_runs",
    "load_backtest_trades",
    "load_backtest_dna",
    "backtest_coverage",
    # styling
    "apply_custom_css",
    "color_pnl",
]
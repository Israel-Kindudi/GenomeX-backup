# quant_bt/analysis/regime.py
"""Regime-conditional and strategy-conditional performance breakdowns."""
import numpy as np
import pandas as pd
from typing import Dict


def regime_breakdown(
    trades: pd.DataFrame,
    regime_series: pd.Series,
) -> Dict:
    """Per-regime stats. Matches trades to regimes via entry_time."""
    if len(trades) == 0 or 'entry_time' not in trades.columns:
        return {}

    trades = trades.copy()
    try:
        trades['regime'] = trades['entry_time'].map(regime_series).fillna('unknown')
    except Exception:
        trades['regime'] = 'unknown'

    stats = {}
    for regime, group in trades.groupby('regime'):
        winners = group[group['pnl_net'] > 0] if 'pnl_net' in group else pd.DataFrame()
        losers = group[group['pnl_net'] <= 0] if 'pnl_net' in group else pd.DataFrame()

        stats[str(regime)] = {
            'n_trades': int(len(group)),
            'win_rate_pct': float(
                len(winners) / len(group) * 100 if len(group) else 0
            ),
            'avg_r': float(
                group['r_multiple'].mean()
                if 'r_multiple' in group else 0
            ),
            'total_pnl': float(
                group['pnl_net'].sum()
                if 'pnl_net' in group else 0
            ),
            'avg_bars_held': float(
                group['bars_held'].mean()
                if 'bars_held' in group else 0
            ),
            'profit_factor': (
                float(winners['pnl_net'].sum() / abs(losers['pnl_net'].sum()))
                if len(losers) > 0 and losers['pnl_net'].sum() != 0
                else float('inf')
            ),
        }

    return stats


def strategy_breakdown(trades: pd.DataFrame) -> Dict:
    """Per-strategy stats."""
    if len(trades) == 0 or 'strategy' not in trades.columns:
        return {}

    stats = {}
    for strat, group in trades.groupby('strategy'):
        n = len(group)
        wins = (group['pnl_net'] > 0).sum() if 'pnl_net' in group else 0

        stats[str(strat)] = {
            'n_trades': int(n),
            'win_rate_pct': float(wins / n * 100) if n else 0.0,
            'avg_r': float(
                group['r_multiple'].mean()
                if 'r_multiple' in group else 0
            ),
            'total_pnl': float(
                group['pnl_net'].sum()
                if 'pnl_net' in group else 0
            ),
            'sharpe_proxy': (
                float(group['r_multiple'].mean() / group['r_multiple'].std())
                if 'r_multiple' in group and group['r_multiple'].std() > 0
                else 0.0
            ),
        }
    return stats
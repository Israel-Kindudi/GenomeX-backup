# quant_bt/analysis/metrics.py
"""Performance metrics with timeframe-aware annualization."""
import numpy as np
import pandas as pd
from typing import Dict


TIMEFRAME_MINUTES = {
    'M1': 1, 'M5': 5, 'M15': 15, 'M30': 30,
    'H1': 60, 'H4': 240, 'D1': 1440,
}


def periods_per_year(
    timeframe: str,
    trading_hours_per_day: float = 24.0,
    trading_days: float = 252,
) -> float:
    minutes = TIMEFRAME_MINUTES.get(timeframe, 5)
    return (trading_hours_per_day * 60 * trading_days) / minutes


def compute_metrics(
    equity: pd.Series,
    returns: pd.Series,
    trades: pd.DataFrame,
    timeframe: str = 'M5',
    trading_hours_per_day: float = 24.0,
    risk_free: float = 0.0,
) -> Dict:
    if len(equity) < 2:
        return {}

    ppy = periods_per_year(timeframe, trading_hours_per_day)
    metrics = {}

    # Returns
    total_return = (equity.iloc[-1] / equity.iloc[0] - 1) * 100
    metrics['total_return_pct'] = float(total_return)

    years = len(equity) / ppy
    if years > 0 and equity.iloc[0] > 0:
        cagr = ((equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1) * 100
        metrics['cagr_pct'] = float(cagr)
    else:
        metrics['cagr_pct'] = 0.0

    # Risk-adjusted
    if returns.std() > 0:
        metrics['sharpe'] = float(
            (returns.mean() - risk_free / ppy) / returns.std() * np.sqrt(ppy)
        )
    else:
        metrics['sharpe'] = 0.0

    downside = returns[returns < 0]
    if len(downside) > 0 and downside.std() > 0:
        metrics['sortino'] = float(
            returns.mean() / downside.std() * np.sqrt(ppy)
        )
    else:
        metrics['sortino'] = 0.0

    # Drawdown
    rolling_max = equity.cummax()
    dd = (equity - rolling_max) / rolling_max
    max_dd = float(dd.min() * 100)
    metrics['max_drawdown_pct'] = max_dd

    if max_dd != 0:
        metrics['calmar'] = float(metrics['cagr_pct'] / abs(max_dd))
    else:
        metrics['calmar'] = 0.0

    # Trade-level
    if len(trades) > 0 and 'pnl_net' in trades.columns:
        metrics['n_trades'] = int(len(trades))
        metrics['win_rate_pct'] = float((trades['pnl_net'] > 0).mean() * 100)

        winners = trades[trades['pnl_net'] > 0]
        losers = trades[trades['pnl_net'] <= 0]
        avg_win = float(winners['pnl_net'].mean()) if len(winners) else 0.0
        avg_loss = float(losers['pnl_net'].mean()) if len(losers) else 0.0
        metrics['avg_win'] = avg_win
        metrics['avg_loss'] = avg_loss
        metrics['payoff_ratio'] = (
            float(abs(avg_win / avg_loss)) if avg_loss != 0 else 0.0
        )

        gp = float(winners['pnl_net'].sum()) if len(winners) else 0.0
        gl = float(abs(losers['pnl_net'].sum())) if len(losers) else 0.0
        metrics['profit_factor'] = (
            float(gp / gl) if gl > 0 else float('inf')
        )

        if 'r_multiple' in trades.columns:
            metrics['avg_r'] = float(trades['r_multiple'].mean())
            metrics['median_r'] = float(trades['r_multiple'].median())
        if 'bars_held' in trades.columns:
            metrics['avg_bars_held'] = float(trades['bars_held'].mean())
        if 'mae_r' in trades.columns:
            metrics['avg_mae_r'] = float(trades['mae_r'].mean())
        if 'mfe_r' in trades.columns:
            metrics['avg_mfe_r'] = float(trades['mfe_r'].mean())
    else:
        metrics['n_trades'] = 0
        metrics['win_rate_pct'] = 0.0

    # Tail
    if len(returns.dropna()) > 0:
        var_95 = float(np.percentile(returns.dropna(), 5))
        metrics['var_95_pct'] = var_95 * 100
        tail = returns[returns <= var_95]
        metrics['cvar_95_pct'] = (
            float(tail.mean() * 100) if len(tail) else 0.0
        )

    return metrics


def deflated_sharpe_ratio(
    observed_sharpe: float,
    n_trials: int,
    n_observations: int,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
) -> float:
    """Bailey & López de Prado multiple-testing adjustment."""
    from scipy.stats import norm
    if n_observations < 2 or n_trials < 1:
        return 0.0

    euler = 0.5772156649
    e_max = (
        (1 - euler) * norm.ppf(1 - 1 / n_trials) +
        euler * norm.ppf(1 - 1 / (n_trials * np.e))
    )
    se = np.sqrt(
        (1 + 0.5 * observed_sharpe ** 2 -
         skewness * observed_sharpe +
         (kurtosis - 3) / 4 * observed_sharpe ** 2) /
        (n_observations - 1)
    )
    if se <= 0:
        return 0.0
    return float(norm.cdf((observed_sharpe - e_max) / se))
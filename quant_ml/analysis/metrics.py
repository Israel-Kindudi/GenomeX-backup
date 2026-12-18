"""
quant_ml/analysis/metrics.py — ML-specific metrics + multiple-testing corrections.
"""
import numpy as np
import pandas as pd
from scipy.stats import norm
from typing import Dict, List, Optional


def deflated_sharpe_ratio(
    observed_sharpe: float,
    n_trials: int,
    n_observations: int,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
    benchmark_sharpe: float = 0.0,
) -> float:
    """
    Bailey & López de Prado's Deflated Sharpe Ratio.

    Corrects the observed Sharpe for the number of strategies tried
    and the non-normality of returns. A DSR > 0.95 means the observed
    Sharpe is likely real (95% confidence it's not from data snooping).

    Args:
        observed_sharpe: in-sample Sharpe ratio
        n_trials: number of independent strategies / configs tried
        n_observations: number of return observations
        skewness: return distribution skewness (default 0)
        kurtosis: return distribution kurtosis (default 3 for normal)
        benchmark_sharpe: null hypothesis Sharpe (default 0)

    Returns:
        Probability the true Sharpe exceeds benchmark (0.0 to 1.0)
    """
    if n_observations < 2 or n_trials < 1:
        return 0.0

    # Expected maximum Sharpe under null (multiple testing)
    euler = 0.5772156649
    e_max = (
        (1 - euler) * norm.ppf(1 - 1 / n_trials) +
        euler * norm.ppf(1 - 1 / (n_trials * np.e))
    )

    # Variance of Sharpe estimator (Lo 2002 + non-normality)
    var_sharpe = (
        1
        + 0.5 * observed_sharpe ** 2
        - skewness * observed_sharpe
        + ((kurtosis - 3) / 4) * observed_sharpe ** 2
    ) / (n_observations - 1)

    se = np.sqrt(max(var_sharpe, 1e-10))

    # Deflated Sharpe
    z = (observed_sharpe - e_max) / se if se > 0 else 0.0
    return float(norm.cdf(z))


def compute_pipeline_metrics(
    realized_r: np.ndarray,
    taken_mask: np.ndarray,
    direction: np.ndarray,
    timestamps: pd.Series,
    timeframe: str = "M5",
) -> Dict[str, float]:
    """
    Given realized R-multiples and decisions, compute economic metrics.

    Args:
        realized_r: realized R-multiple per signal (already adjusted for direction)
        taken_mask: boolean array — was each signal taken?
        direction: +1 / -1 per signal
        timestamps: signal timestamps
        timeframe: used for annualization

    Returns:
        Dict of metrics
    """
    metrics = {
        "n_signals": len(realized_r),
        "n_taken": int(taken_mask.sum()),
        "take_rate": float(taken_mask.mean()) if len(taken_mask) > 0 else 0.0,
    }

    if taken_mask.sum() == 0:
        return {**metrics, "sharpe": 0.0, "total_r": 0.0, "win_rate": 0.0}

    signed_r = realized_r * direction  # direction-adjust returns
    r_taken = signed_r[taken_mask]

    metrics["mean_r"] = float(r_taken.mean())
    metrics["median_r"] = float(np.median(r_taken))
    metrics["win_rate"] = float((r_taken > 0).mean())
    metrics["total_r"] = float(r_taken.sum())
    metrics["best_r"] = float(r_taken.max())
    metrics["worst_r"] = float(r_taken.min())

    # Sharpe proxy (per-trade, annualized by signals per year)
    if len(r_taken) > 5 and r_taken.std() > 0:
        # Infer trades/year from timestamps
        try:
            freq_per_year = _infer_freq_per_year(timestamps, timeframe)
            signals_per_year = (len(r_taken) / max(len(realized_r), 1)) * freq_per_year
            sharpe = r_taken.mean() / r_taken.std() * np.sqrt(signals_per_year)
            metrics["sharpe"] = float(sharpe)
        except Exception:
            metrics["sharpe"] = 0.0
    else:
        metrics["sharpe"] = 0.0

    # Drawdown from cumulative R
    cum = np.cumsum(r_taken)
    peak = np.maximum.accumulate(cum)
    dd = cum - peak
    metrics["max_drawdown_r"] = float(dd.min()) if len(dd) > 0 else 0.0

    return metrics


def _infer_freq_per_year(timestamps: pd.Series, timeframe: str) -> float:
    """Estimate number of bars per year from timestamps."""
    if len(timestamps) < 2:
        return 252 * 288  # fallback

    delta = (timestamps.iloc[-1] - timestamps.iloc[0]).total_seconds()
    if delta <= 0:
        return 252 * 288

    bars_per_second = len(timestamps) / delta
    return bars_per_second * 365.25 * 24 * 3600
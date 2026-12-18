# indicators/synthetic_vol.py
import pandas as pd
import numpy as np
from scipy.stats import norm, jarque_bera, skew, kurtosis


# Theoretical properties of a Weltrade Vol N index
# Annualized vol = N%, so daily vol ≈ N% / sqrt(252) if measured daily
# But bars are typically per-second/minute. Use bar-level.

def theoretical_bar_vol(annualized_pct: float, bars_per_year: float) -> float:
    """Convert annualized vol to per-bar vol."""
    return (annualized_pct / 100.0) / np.sqrt(bars_per_year)


def bars_per_year_from_interval(interval: str) -> float:
    """Infer bars/year from a resample rule."""
    mapping = {
        '1s': 365*24*3600, '5s': 365*24*3600/5, '10s': 365*24*3600/10,
        '30s': 365*24*3600/30, '1min': 365*24*60, '5min': 365*24*12,
        '15min': 365*24*4, '1h': 365*24, '1D': 365,
    }
    return mapping.get(interval, 365*24*60)


def realized_vol_bar(returns: pd.Series, window: int) -> pd.Series:
    """Per-bar realized vol."""
    return returns.rolling(window).std()


def ou_half_life(series: pd.Series) -> float:
    """
    Estimate Ornstein-Uhlenbeck half-life via OLS:
        Δx_t = α + β * x_{t-1} + ε
        Half-life = -log(2) / log(1 + β)
    """
    x = series.dropna()
    x_lag = x.shift(1).dropna()
    x_diff = x.diff().dropna()
    common = x_lag.index.intersection(x_diff.index)
    if len(common) < 30:
        return np.nan
    xl = x_lag.loc[common].values
    xd = x_diff.loc[common].values
    A = np.vstack([np.ones_like(xl), xl]).T
    try:
        coef = np.linalg.lstsq(A, xd, rcond=None)[0]
    except np.linalg.LinAlgError:
        return np.nan
    beta = coef[1]
    if beta >= 0:
        return np.inf  # not mean reverting
    return -np.log(2) / np.log(1 + beta)


def fit_gbm_drift(returns: pd.Series) -> tuple:
    """Estimate GBM drift μ and σ per bar."""
    mu = returns.mean()
    sigma = returns.std()
    return mu, sigma


def rolling_quantile_bands(series: pd.Series, window: int, 
                            lower_q: float = 0.05, upper_q: float = 0.95):
    """Rolling empirical quantiles — no distribution assumption."""
    lower = series.rolling(window).quantile(lower_q)
    upper = series.rolling(window).quantile(upper_q)
    return lower, upper
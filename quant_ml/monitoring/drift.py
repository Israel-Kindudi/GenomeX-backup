"""drift.py — Feature drift detection via KS test."""
import pandas as pd
from scipy.stats import ks_2samp


def detect_feature_drift(
    X_train: pd.DataFrame,
    X_live: pd.DataFrame,
    ks_threshold: float = 0.1,
    p_threshold: float = 0.01,
) -> pd.DataFrame:
    results = []
    for col in X_train.columns:
        if col not in X_live.columns:
            continue
        train_vals = X_train[col].dropna()
        live_vals = X_live[col].dropna()
        if len(train_vals) < 30 or len(live_vals) < 30:
            continue
        stat, p = ks_2samp(train_vals, live_vals)
        results.append({
            "feature": col,
            "ks_stat": float(stat),
            "p_value": float(p),
            "drifted": (stat > ks_threshold) and (p < p_threshold),
        })
    return pd.DataFrame(results).sort_values("ks_stat", ascending=False)
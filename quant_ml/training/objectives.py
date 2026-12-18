"""objectives.py — Custom training objectives."""
import numpy as np


def economic_value_loss(y_true_r, y_pred_prob, threshold=0.5, cost_bps=10):
    take = y_pred_prob > threshold
    if take.sum() == 0:
        return 0.0
    return -(y_true_r[take].mean())


def find_optimal_threshold(y_true_r, y_pred_prob, cost_bps=10):
    import pandas as pd
    thresholds = np.linspace(0.1, 0.9, 50)
    results = []
    for t in thresholds:
        take = y_pred_prob > t
        if take.sum() < 10:
            continue
        pnl = (y_true_r[take] - cost_bps / 100).sum()
        results.append({
            "threshold": t,
            "total_pnl": pnl,
            "n_trades": int(take.sum()),
            "sharpe_proxy": pnl / (y_true_r[take].std() + 1e-8),
        })
    if not results:
        return pd.DataFrame()
    return pd.DataFrame(results).sort_values("total_pnl", ascending=False)
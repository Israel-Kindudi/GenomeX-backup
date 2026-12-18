# quant_ml/monitoring/drift.py
import numpy as np
import pandas as pd
from scipy.stats import ks_2samp


def detect_feature_drift(
    X_train: pd.DataFrame,
    X_live: pd.DataFrame,
    ks_threshold: float = 0.1,
    p_threshold: float = 0.01,
) -> pd.DataFrame:
    """
    Per-feature KS test between training and live distributions.
    Flags features that have shifted significantly.
    """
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
            'feature': col,
            'ks_stat': stat,
            'p_value': p,
            'drifted': (stat > ks_threshold) and (p < p_threshold),
        })
    
    return pd.DataFrame(results).sort_values('ks_stat', ascending=False)


# quant_ml/monitoring/performance.py
class PerformanceMonitor:
    """
    Track live performance vs expected training performance.
    Triggers retraining if metrics decay beyond threshold.
    """
    def __init__(self, expected_metrics: Dict[str, float], window: int = 100):
        self.expected = expected_metrics
        self.window = window
        self.live_records = []
    
    def log_trade(self, strategy: str, r_multiple: float, meta_prob: float):
        self.live_records.append({
            'strategy': strategy,
            'r': r_multiple,
            'meta_prob': meta_prob,
            'timestamp': pd.Timestamp.now(),
        })
    
    def get_health(self) -> Dict:
        if len(self.live_records) < self.window:
            return {'status': 'insufficient_data', 'n': len(self.live_records)}
        
        recent = pd.DataFrame(self.live_records[-self.window:])
        live_mean_r = recent['r'].mean()
        live_win_rate = (recent['r'] > 0).mean()
        
        expected_mean_r = self.expected.get('mean_r', 0.5)
        decay_ratio = live_mean_r / expected_mean_r if expected_mean_r != 0 else 0
        
        health = {
            'status': 'healthy' if decay_ratio > 0.7 else 'degraded',
            'live_mean_r': live_mean_r,
            'expected_mean_r': expected_mean_r,
            'decay_ratio': decay_ratio,
            'live_win_rate': live_win_rate,
            'n': len(recent),
            'should_retrain': decay_ratio < 0.5,
        }
        return health
"""performance.py — Live performance monitoring."""
import pandas as pd
from typing import Dict


class PerformanceMonitor:
    def __init__(self, expected_metrics: Dict[str, float], window: int = 100):
        self.expected = expected_metrics
        self.window = window
        self.live_records = []

    def log_trade(self, strategy: str, r_multiple: float, meta_prob: float):
        self.live_records.append({
            "strategy": strategy,
            "r": r_multiple,
            "meta_prob": meta_prob,
            "timestamp": pd.Timestamp.now(),
        })

    def get_health(self) -> Dict:
        if len(self.live_records) < self.window:
            return {"status": "insufficient_data", "n": len(self.live_records)}

        recent = pd.DataFrame(self.live_records[-self.window:])
        live_mean_r = float(recent["r"].mean())
        live_win_rate = float((recent["r"] > 0).mean())

        expected_mean_r = self.expected.get("mean_r", 0.5)
        decay_ratio = live_mean_r / expected_mean_r if expected_mean_r != 0 else 0

        return {
            "status": "healthy" if decay_ratio > 0.7 else "degraded",
            "live_mean_r": live_mean_r,
            "expected_mean_r": expected_mean_r,
            "decay_ratio": decay_ratio,
            "live_win_rate": live_win_rate,
            "n": len(recent),
            "should_retrain": decay_ratio < 0.5,
        }
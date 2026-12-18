# quant_ml/models/meta.py
import numpy as np
import pandas as pd
from sklearn.isotonic import IsotonicRegression
from .filter import SignalFilter
from .base import ModelMetrics


class MetaLabeler:
    """
    López de Prado style meta-labeling:
      - Primary model (rule strategy) decides SIDE
      - Meta model decides SIZE
    
    OBJECTIVE: P(primary is correct | features)
    LABEL:     1 if realized_r * primary_direction > 0
    LOSS:      BCE + isotonic calibration
    USE:       Size positions based on confidence in primary
    """
    
    def __init__(self, params: dict = None):
        self.filter = SignalFilter(params=params)
        self.calibrator = None
    
    def fit(self, X, primary_direction, realized_r, sample_weight=None,
            valid_data=None):
        # Label: did primary's bet win?
        signed_r = primary_direction * realized_r
        y = (signed_r > 0).astype(int)
        filter_labels = np.where(y > 0, 1.0, -1.0)
        valid_filter_labels = None
        if valid_data is not None:
            valid_filter_labels = np.where(
                np.asarray(valid_data[1]) > 0, 1.0, -1.0,
            )
        
        # Pass to underlying filter
        self.filter.fit(
            X, filter_labels, sample_weight=sample_weight,
            valid_X=valid_data[0] if valid_data else None,
            valid_y_pnl=valid_filter_labels,
        )
        
        # Calibrate on training residuals (or ideally validation set)
        if valid_data is not None:
            val_probs = self.filter.predict(valid_data[0])
            val_y = (valid_data[1] > 0).astype(int)
            self.calibrator = IsotonicRegression(out_of_bounds='clip')
            self.calibrator.fit(val_probs, val_y)
        
        return self
    
    def predict_prob(self, X) -> np.ndarray:
        """Calibrated P(primary correct)."""
        probs = self.filter.predict(X)
        if self.calibrator is not None:
            probs = self.calibrator.predict(probs)
        return probs
    
    def size(
        self, X, base_size: float = 1.0,
        min_prob: float = 0.55, max_size: float = 1.0
    ) -> np.ndarray:
        """
        Position size = f(calibrated probability).
        Below min_prob: no trade (0)
        Above min_prob: linear scaling to max_size
        """
        probs = self.predict_prob(X)
        sizes = np.where(
            probs > min_prob,
            (probs - min_prob) / (1 - min_prob) * max_size,
            0.0,
        )
        return sizes * base_size
    
    def score(self, X, primary_direction, realized_r) -> ModelMetrics:
        probs = self.predict_prob(X)
        signed_r = primary_direction * realized_r
        y = (signed_r > 0).astype(int)
        
        from sklearn.metrics import roc_auc_score, brier_score_loss
        metrics = {
            'auc': roc_auc_score(y, probs) if len(np.unique(y)) > 1 else 0.5,
            'brier': brier_score_loss(y, probs),
            'mean_prob': float(probs.mean()),
            'mean_signed_r': float(signed_r.mean()),
        }
        
        # Economic: mean R when meta says take (prob > 0.6)
        take = probs > 0.6
        if take.sum() > 0:
            metrics['mean_r_when_taken'] = float(signed_r[take].mean())
            metrics['n_taken'] = int(take.sum())
            metrics['win_rate_when_taken'] = float((signed_r[take] > 0).mean())
        
        return ModelMetrics('MetaLabeler', 'classification', metrics)
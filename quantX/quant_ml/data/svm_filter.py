# quant_ml/models/svm_filter.py
import numpy as np
import pandas as pd
from sklearn.svm import SVC
from sklearn.preprocessing import StandardScaler
from sklearn.calibration import CalibratedClassifierCV
from sklearn.metrics import roc_auc_score, brier_score_loss
from .base import BaseModel, ModelMetrics


class SVMSignalFilter(BaseModel):
    """
    SVM-based signal filter — parallels SignalFilter (LightGBM).
    
    Uses RBF kernel by default (captures nonlinear feature interactions).
    Requires feature standardization — SVM is scale-sensitive.
    Probability calibration via Platt scaling (sigmoid) is built-in.
    """
    
    def __init__(self, params: dict = None):
        default_params = {
            'kernel': 'rbf',
            'C': 1.0,
            'gamma': 'scale',
            'class_weight': 'balanced',
            'probability': True,        # enable Platt scaling
            'max_iter': -1,
            'random_state': 42,
        }
        super().__init__('SVMSignalFilter', {**default_params, **(params or {})})
        self.scaler = None
    
    def _make_labels(self, pnl_pct: np.ndarray, margin: float = 0.05) -> np.ndarray:
        y = (pnl_pct > 0).astype(int)
        ambiguous = np.abs(pnl_pct) < margin
        y[ambiguous] = -1
        return y
    
    def fit(self, X, y_pnl, sample_weight=None, valid_X=None, valid_y_pnl=None):
        # Standardize features (fit on training only — avoid leakage)
        if not self.fitted:
            self.feature_cols = X.columns.tolist()
            self.scaler = StandardScaler()
            X_scaled = self.scaler.fit_transform(X)
        else:
            X_scaled = self.scaler.transform(X[self.feature_cols])
        
        y = self._make_labels(np.asarray(y_pnl))
        mask = y >= 0
        X_clean = X_scaled[mask]
        y_clean = y[mask]
        w = sample_weight[mask] if sample_weight is not None else None
        
        # SVM with probability=True does internal CV for Platt calibration
        self.model = SVC(**self.params)
        self.model.fit(X_clean, y_clean, sample_weight=w)
        self.fitted = True
        return self
    
    def predict(self, X) -> np.ndarray:
        X = self._align_features(X)
        X_scaled = self.scaler.transform(X)
        # Returns calibrated probability of class 1
        return self.model.predict_proba(X_scaled)[:, 1]
    
    def score(self, X, y_pnl) -> ModelMetrics:
        probs = self.predict(X)
        y = self._make_labels(np.asarray(y_pnl))
        mask = y >= 0
        
        metrics = {}
        if mask.sum() > 0:
            metrics['auc'] = roc_auc_score(y[mask], probs[mask])
            metrics['brier'] = brier_score_loss(y[mask], probs[mask])
        
        taken = probs > 0.6
        if taken.sum() > 0:
            metrics['precision_at_0.6'] = (y_pnl[taken] > 0).mean()
            metrics['expected_pnl_taken'] = y_pnl[taken].mean()
            metrics['n_taken'] = int(taken.sum())
        else:
            metrics['precision_at_0.6'] = 0.0
            metrics['expected_pnl_taken'] = 0.0
            metrics['n_taken'] = 0
        
        # No tree-based feature importance; use permutation instead if needed
        return ModelMetrics(self.name, 'classification', metrics, None)
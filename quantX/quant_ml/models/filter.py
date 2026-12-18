# quant_ml/models/filter.py
import numpy as np
import pandas as pd
import lightgbm as lgb
from sklearn.metrics import roc_auc_score, brier_score_loss, precision_score
from .base import BaseModel, ModelMetrics


class SignalFilter(BaseModel):
    """
    OBJECTIVE: P(trade is profitable | features)
    LABEL:     1 if net_pnl_pct > 0 (with margin band to reduce noise)
    LOSS:      Binary cross-entropy
    USE:       Filter out low-edge signals before execution
    """
    
    def __init__(self, params: dict = None):
        default_params = {
            'objective': 'binary',
            'metric': 'auc',
            'learning_rate': 0.03,
            'num_leaves': 31,
            'min_data_in_leaf': 50,
            'feature_fraction': 0.75,
            'bagging_fraction': 0.75,
            'bagging_freq': 5,
            'lambda_l1': 0.1,
            'lambda_l2': 1.0,
            'verbose': -1,
            'n_jobs': -1,
        }
        super().__init__('SignalFilter', {**default_params, **(params or {})})
    
    def _make_labels(self, pnl_pct: np.ndarray, margin: float = 0.05) -> np.ndarray:
        """
        Label with margin band. Samples inside the band are masked (-1)
        because their outcomes are ambiguous (mostly noise).
        """
        y = (pnl_pct > 0).astype(int)
        ambiguous = np.abs(pnl_pct) < margin
        y[ambiguous] = -1  # masked
        return y
    
    def fit(self, X, y_pnl, sample_weight=None, valid_X=None, valid_y_pnl=None):
        X = self._align_features(X) if self.fitted else X
        self.feature_cols = X.columns.tolist()
        
        y = self._make_labels(np.asarray(y_pnl))
        valid_mask = y >= 0
        X_clean = X[valid_mask]
        y_clean = y[valid_mask]
        w_clean = sample_weight[valid_mask] if sample_weight is not None else None
        
        train_set = lgb.Dataset(X_clean, y_clean, weight=w_clean)
        valid_sets = [train_set]
        callbacks = [lgb.log_evaluation(0)]
        
        if valid_X is not None and valid_y_pnl is not None:
            yv = self._make_labels(np.asarray(valid_y_pnl))
            vmask = yv >= 0
            valid_set = lgb.Dataset(valid_X[vmask], yv[vmask])
            valid_sets.append(valid_set)
            callbacks.append(lgb.early_stopping(50))
        
        self.model = lgb.train(
            self.params, train_set, num_boost_round=1500,
            valid_sets=valid_sets, callbacks=callbacks,
        )
        self.fitted = True
        return self
    
    def predict(self, X) -> np.ndarray:
        X = self._align_features(X)
        return self.model.predict(X)
    
    def score(self, X, y_pnl) -> ModelMetrics:
        probs = self.predict(X)
        y = self._make_labels(np.asarray(y_pnl))
        mask = y >= 0
        
        metrics = {}
        if mask.sum() > 0:
            metrics['auc'] = roc_auc_score(y[mask], probs[mask])
            metrics['brier'] = brier_score_loss(y[mask], probs[mask])
        
        # Economic metric: precision@0.6 threshold
        taken = probs > 0.6
        if taken.sum() > 0:
            metrics['precision_at_0.6'] = (y_pnl[taken] > 0).mean()
            metrics['expected_pnl_taken'] = y_pnl[taken].mean()
            metrics['n_taken'] = int(taken.sum())
        else:
            metrics['precision_at_0.6'] = 0.0
            metrics['expected_pnl_taken'] = 0.0
            metrics['n_taken'] = 0
        
        fi = pd.Series(
            self.model.feature_importance(importance_type='gain'),
            index=self.feature_cols
        ).sort_values(ascending=False)
        
        return ModelMetrics(self.name, 'classification', metrics, fi)
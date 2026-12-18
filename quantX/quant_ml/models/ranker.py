# quant_ml/models/ranker.py
import numpy as np
import pandas as pd
import lightgbm as lgb
from scipy.stats import spearmanr
from .base import BaseModel, ModelMetrics


class SignalRanker(BaseModel):
    """
    OBJECTIVE: Order signals by expected quality WITHIN each period
    LABEL:     Realized R-multiple (continuous); grouped by day
    LOSS:      LambdaRank (pairwise ranking loss)
    USE:       When position budget < available signals
    """
    
    def __init__(self, params: dict = None):
        default_params = {
            'objective': 'lambdarank',
            'metric': 'ndcg',
            'ndcg_eval_at': [5, 10, 20],
            'learning_rate': 0.03,
            'num_leaves': 31,
            'min_data_in_leaf': 20,
            'feature_fraction': 0.75,
            'bagging_fraction': 0.75,
            'lambda_l2': 1.0,
            'verbose': -1,
            'label_gain': list(range(32)),  # for integer-ized R-multiple
        }
        super().__init__('SignalRanker', {**default_params, **(params or {})})
    
    def _make_groups(self, timestamps: pd.Series) -> np.ndarray:
        """Group by day — rank within each day."""
        days = pd.to_datetime(timestamps).dt.date.values
        groups = np.ones(len(days), dtype=int)
        for i in range(1, len(days)):
            if days[i] != days[i-1]:
                groups[i] = 1
            else:
                groups[i] = 0
        # Cumulative group sizes
        group_sizes = []
        current = 0
        for g in groups:
            if g == 1:
                if current > 0:
                    group_sizes.append(current)
                current = 1
            else:
                current += 1
        if current > 0:
            group_sizes.append(current)
        return np.array(group_sizes)
    
    def _make_relevance(self, r_multiple: np.ndarray) -> np.ndarray:
        """Rank relevance must be non-negative integer. Bucketize R."""
        # R in [-2, +4] → integer [0, 6]
        relevance = np.clip(np.round(r_multiple + 2), 0, 6).astype(int)
        return relevance
    
    def fit(self, X, y_r, timestamps, sample_weight=None, valid_data=None):
        X = self._align_features(X) if self.fitted else X
        self.feature_cols = X.columns.tolist()
        
        # Sort by timestamp (required for grouping)
        order = np.argsort(pd.to_datetime(timestamps).values)
        X_sorted = X.iloc[order]
        y_sorted = self._make_relevance(np.asarray(y_r)[order])
        ts_sorted = pd.Series(timestamps).iloc[order]
        
        groups = self._make_groups(ts_sorted)
        train_set = lgb.Dataset(X_sorted, y_sorted, group=groups)
        
        valid_sets = [train_set]
        callbacks = [lgb.log_evaluation(0)]
        
        if valid_data is not None:
            Xv, yv, tsv = valid_data
            orderv = np.argsort(pd.to_datetime(tsv).values)
            groups_v = self._make_groups(pd.Series(tsv).iloc[orderv])
            valid_set = lgb.Dataset(
                Xv.iloc[orderv],
                self._make_relevance(np.asarray(yv)[orderv]),
                group=groups_v,
            )
            valid_sets.append(valid_set)
            callbacks.append(lgb.early_stopping(50))
        
        self.model = lgb.train(
            self.params, train_set, num_boost_round=1000,
            valid_sets=valid_sets, callbacks=callbacks,
        )
        self.fitted = True
        return self
    
    def predict(self, X) -> np.ndarray:
        X = self._align_features(X)
        return self.model.predict(X)
    
    def score(self, X, y_r, timestamps) -> ModelMetrics:
        scores = self.predict(X)
        ic, _ = spearmanr(scores, y_r)
        
        # Top-decile performance
        top_k = max(1, int(len(scores) * 0.1))
        top_idx = np.argsort(scores)[-top_k:]
        metrics = {
            'spearman_ic': ic if not np.isnan(ic) else 0.0,
            'top_decile_mean_r': float(y_r[top_idx].mean()),
            'overall_mean_r': float(y_r.mean()),
            'edge_vs_baseline': float(y_r[top_idx].mean() - y_r.mean()),
        }
        
        fi = pd.Series(
            self.model.feature_importance(importance_type='gain'),
            index=self.feature_cols
        ).sort_values(ascending=False)
        
        return ModelMetrics(self.name, 'ranking', metrics, fi)
# quant_ml/models/regime.py
import numpy as np
import pandas as pd
import lightgbm as lgb
from sklearn.metrics import accuracy_score, f1_score
from .base import BaseModel, ModelMetrics


class RegimeClassifier(BaseModel):
    """
    OBJECTIVE: P(regime | market features)
    LABEL:     Regime discovered from forward strategy performance
    LOSS:      Multi-class cross-entropy
    USE:       Route signals — some strategies work in some regimes only
    
    Regime labels are constructed from forward performance of strategy families:
      - TREND_UP:    trend family forward R > 0.3
      - TREND_DOWN:  trend family forward R < -0.3
      - RANGE:       mean_reversion family forward R > 0.3
      - VOLATILE:    high realized vol regime
      - QUIET:       low realized vol regime
    """
    
    REGIMES = ['trend_up', 'trend_down', 'range', 'volatile', 'quiet']
    REGIME_TO_ID = {r: i for i, r in enumerate(REGIMES)}
    
    def __init__(self, params: dict = None):
        default_params = {
            'objective': 'multiclass',
            'num_class': len(self.REGIMES),
            'metric': 'multi_logloss',
            'learning_rate': 0.05,
            'num_leaves': 31,
            'min_data_in_leaf': 100,
            'feature_fraction': 0.75,
            'bagging_fraction': 0.75,
            'verbose': -1,
        }
        super().__init__('RegimeClassifier', {**default_params, **(params or {})})
    
    @staticmethod
    def build_regime_labels(
        df: pd.DataFrame,
        forward_horizon: int = 30,
        vol_percentile_threshold: float = 0.8,
    ) -> pd.Series:
        """
        Construct regime labels from forward-looking market structure.
        This is the ONLY place forward info is used — labels are the target.
        """
        c = df['close']
        ret_fwd = c.pct_change(forward_horizon).shift(-forward_horizon)
        vol = c.pct_change().rolling(20).std()
        vol_rank = vol.rolling(200).rank(pct=True)
        
        regime = pd.Series('quiet', index=df.index, dtype=object)
        
        # Trending up
        regime[(ret_fwd > 0.01)] = 'trend_up'
        # Trending down
        regime[(ret_fwd < -0.01)] = 'trend_down'
        # Range (small forward move)
        regime[(ret_fwd.abs() < 0.005)] = 'range'
        # Volatility overrides
        regime[vol_rank > vol_percentile_threshold] = 'volatile'
        regime[vol_rank < 0.2] = 'quiet'
        
        return regime
    
    def fit(self, X, y_regime_str, sample_weight=None, valid_data=None):
        X = self._align_features(X) if self.fitted else X
        self.feature_cols = X.columns.tolist()
        
        y = np.array([self.REGIME_TO_ID.get(r, 0) for r in y_regime_str])
        
        train_set = lgb.Dataset(X, y, weight=sample_weight)
        valid_sets = [train_set]
        callbacks = [lgb.log_evaluation(0)]
        
        if valid_data is not None:
            Xv, yv_str = valid_data
            yv = np.array([self.REGIME_TO_ID.get(r, 0) for r in yv_str])
            valid_set = lgb.Dataset(Xv, yv)
            valid_sets.append(valid_set)
            callbacks.append(lgb.early_stopping(50))
        
        self.model = lgb.train(
            self.params, train_set, num_boost_round=500,
            valid_sets=valid_sets, callbacks=callbacks,
        )
        self.fitted = True
        return self
    
    def predict(self, X) -> np.ndarray:
        """Returns class probabilities, shape (n, n_regimes)."""
        X = self._align_features(X)
        return self.model.predict(X)
    
    def predict_regime(self, X) -> np.ndarray:
        """Returns the argmax regime as string."""
        probs = self.predict(X)
        return np.array([self.REGIMES[i] for i in probs.argmax(axis=1)])
    
    def score(self, X, y_regime_str) -> ModelMetrics:
        preds = self.predict_regime(X)
        y = np.array(y_regime_str)
        
        acc = accuracy_score(y, preds)
        f1 = f1_score(y, preds, average='macro', zero_division=0)
        
        metrics = {'accuracy': acc, 'macro_f1': f1}
        
        fi = pd.Series(
            self.model.feature_importance(importance_type='gain'),
            index=self.feature_cols
        ).sort_values(ascending=False)
        
        return ModelMetrics(self.name, 'classification', metrics, fi)
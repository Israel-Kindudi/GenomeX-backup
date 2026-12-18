"""regressor.py — Huber loss R-multiple regressor."""
import numpy as np
import pandas as pd
import lightgbm as lgb
from scipy.stats import spearmanr
from sklearn.metrics import mean_absolute_error
from quant_ml.models.base import BaseModel, ModelMetrics


class RMultipleRegressor(BaseModel):
    def __init__(self, params: dict = None):
        default_params = {
            "objective": "huber",
            "alpha": 1.0,
            "metric": "mae",
            "learning_rate": 0.03,
            "num_leaves": 31,
            "min_data_in_leaf": 50,
            "feature_fraction": 0.75,
            "bagging_fraction": 0.75,
            "lambda_l2": 1.0,
            "verbose": -1,
        }
        super().__init__("RMultipleRegressor", {**default_params, **(params or {})})

    def fit(self, X, y_r, sample_weight=None, valid_X=None, valid_y=None):
        X = self._align_features(X) if self.fitted else X
        self.feature_cols = X.columns.tolist()
        y = np.clip(np.asarray(y_r), -3, 5)

        train_set = lgb.Dataset(X, y, weight=sample_weight)
        valid_sets = [train_set]
        callbacks = [lgb.log_evaluation(0)]

        if valid_X is not None and valid_y is not None:
            yv = np.clip(np.asarray(valid_y), -3, 5)
            valid_sets.append(lgb.Dataset(valid_X, yv))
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

    def score(self, X, y_r) -> ModelMetrics:
        preds = self.predict(X)
        y = np.clip(np.asarray(y_r), -3, 5)
        ic, _ = spearmanr(preds, y)
        mae = mean_absolute_error(y, preds)
        take = preds > 0.5
        metrics = {
            "spearman_ic": float(ic) if not np.isnan(ic) else 0.0,
            "mae": float(mae),
            "mean_pred": float(preds.mean()),
            "mean_actual": float(y.mean()),
            "hit_rate_positive": float((y[take] > 0).mean()) if take.sum() > 0 else 0.0,
            "mean_r_when_taken": float(y[take].mean()) if take.sum() > 0 else 0.0,
            "n_taken": int(take.sum()),
        }
        fi = pd.Series(
            self.model.feature_importance(importance_type="gain"),
            index=self.feature_cols,
        ).sort_values(ascending=False)
        return ModelMetrics(self.name, "regression", metrics, fi)
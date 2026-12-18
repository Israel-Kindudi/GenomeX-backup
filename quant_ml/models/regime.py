"""regime.py — LightGBM regime classifier."""
import numpy as np
import pandas as pd
import lightgbm as lgb
from sklearn.metrics import accuracy_score, f1_score
from quant_ml.models.base import BaseModel, ModelMetrics


class RegimeClassifier(BaseModel):
    REGIMES = ["trend_up", "trend_down", "range", "volatile", "quiet"]
    REGIME_TO_ID = {r: i for i, r in enumerate(REGIMES)}

    def __init__(self, params: dict = None):
        default_params = {
            "objective": "multiclass",
            "num_class": len(self.REGIMES),
            "metric": "multi_logloss",
            "learning_rate": 0.05,
            "num_leaves": 31,
            "min_data_in_leaf": 100,
            "feature_fraction": 0.75,
            "bagging_fraction": 0.75,
            "verbose": -1,
        }
        super().__init__("RegimeClassifier", {**default_params, **(params or {})})

    @staticmethod
    def build_regime_labels(df, forward_horizon=30, vol_percentile_threshold=0.8):
        c = df["close"]
        ret_fwd = c.pct_change(forward_horizon).shift(-forward_horizon)
        vol = c.pct_change().rolling(20).std()
        vol_rank = vol.rolling(200).rank(pct=True)

        regime = pd.Series("quiet", index=df.index, dtype=object)
        regime[ret_fwd > 0.01] = "trend_up"
        regime[ret_fwd < -0.01] = "trend_down"
        regime[ret_fwd.abs() < 0.005] = "range"
        regime[vol_rank > vol_percentile_threshold] = "volatile"
        regime[vol_rank < 0.2] = "quiet"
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
            valid_sets.append(lgb.Dataset(Xv, yv))
            callbacks.append(lgb.early_stopping(50))

        self.model = lgb.train(
            self.params, train_set, num_boost_round=500,
            valid_sets=valid_sets, callbacks=callbacks,
        )
        self.fitted = True
        return self

    def predict(self, X) -> np.ndarray:
        X = self._align_features(X)
        return self.model.predict(X)

    def predict_regime(self, X) -> np.ndarray:
        probs = self.predict(X)
        return np.array([self.REGIMES[i] for i in probs.argmax(axis=1)])

    def score(self, X, y_regime_str) -> ModelMetrics:
        preds = self.predict_regime(X)
        y = np.array(y_regime_str)
        metrics = {
            "accuracy": float(accuracy_score(y, preds)),
            "macro_f1": float(f1_score(y, preds, average="macro", zero_division=0)),
        }
        fi = pd.Series(
            self.model.feature_importance(importance_type="gain"),
            index=self.feature_cols,
        ).sort_values(ascending=False)
        return ModelMetrics(self.name, "classification", metrics, fi)
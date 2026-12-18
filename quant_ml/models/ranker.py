"""ranker.py — LambdaRank signal ranker."""
import numpy as np
import pandas as pd
import lightgbm as lgb
from scipy.stats import spearmanr
from quant_ml.models.base import BaseModel, ModelMetrics


class SignalRanker(BaseModel):
    def __init__(self, params: dict = None):
        default_params = {
            "objective": "lambdarank",
            "metric": "ndcg",
            "ndcg_eval_at": [5, 10, 20],
            "learning_rate": 0.03,
            "num_leaves": 31,
            "min_data_in_leaf": 20,
            "feature_fraction": 0.75,
            "bagging_fraction": 0.75,
            "lambda_l2": 1.0,
            "verbose": -1,
            "label_gain": list(range(32)),
        }
        super().__init__("SignalRanker", {**default_params, **(params or {})})

    def _groups(self, timestamps):
        days = pd.to_datetime(timestamps).dt.date.values
        group_sizes = []
        current = 0
        for i in range(len(days)):
            if i > 0 and days[i] != days[i - 1]:
                if current > 0:
                    group_sizes.append(current)
                current = 1
            else:
                current += 1
        if current > 0:
            group_sizes.append(current)
        return np.array(group_sizes)

    def _relevance(self, r):
        return np.clip(np.round(r + 2), 0, 6).astype(int)

    def fit(self, X, y_r, timestamps, sample_weight=None, valid_data=None):
        X = self._align_features(X) if self.fitted else X
        self.feature_cols = X.columns.tolist()

        order = np.argsort(pd.to_datetime(timestamps).values)
        X_sorted = X.iloc[order]
        y_sorted = self._relevance(np.asarray(y_r)[order])
        ts_sorted = pd.Series(timestamps).iloc[order]

        groups = self._groups(ts_sorted)
        train_set = lgb.Dataset(X_sorted, y_sorted, group=groups)
        valid_sets = [train_set]
        callbacks = [lgb.log_evaluation(0)]

        if valid_data is not None:
            Xv, yv, tsv = valid_data
            orderv = np.argsort(pd.to_datetime(tsv).values)
            groups_v = self._groups(pd.Series(tsv).iloc[orderv])
            valid_sets.append(lgb.Dataset(
                Xv.iloc[orderv],
                self._relevance(np.asarray(yv)[orderv]),
                group=groups_v,
            ))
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

    def score(self, X, y_r, timestamps=None) -> ModelMetrics:
        scores = self.predict(X)
        ic, _ = spearmanr(scores, y_r)
        top_k = max(1, int(len(scores) * 0.1))
        top_idx = np.argsort(scores)[-top_k:]
        metrics = {
            "spearman_ic": float(ic) if not np.isnan(ic) else 0.0,
            "top_decile_mean_r": float(y_r[top_idx].mean()),
            "overall_mean_r": float(y_r.mean()),
            "edge_vs_baseline": float(y_r[top_idx].mean() - y_r.mean()),
        }
        fi = pd.Series(
            self.model.feature_importance(importance_type="gain"),
            index=self.feature_cols,
        ).sort_values(ascending=False)
        return ModelMetrics(self.name, "ranking", metrics, fi)
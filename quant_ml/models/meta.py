"""meta.py — Meta-labeler with isotonic calibration."""
import numpy as np
from sklearn.isotonic import IsotonicRegression
from quant_ml.models.filter import SignalFilter
from quant_ml.models.base import ModelMetrics


class MetaLabeler:
    def __init__(self, params: dict = None):
        self.filter = SignalFilter(params=params)
        self.calibrator = None

    def fit(self, X, primary_direction, realized_r, sample_weight=None, valid_data=None):
        signed_r = primary_direction * realized_r
        y = (signed_r > 0).astype(int)

        self.filter.fit(
            X, y, sample_weight=sample_weight,
            valid_X=valid_data[0] if valid_data else None,
            valid_y_pnl=valid_data[1] if valid_data else None,
        )

        if valid_data is not None:
            val_probs = self.filter.predict(valid_data[0])
            val_y = (valid_data[1] > 0).astype(int)
            if len(np.unique(val_y)) > 1:
                self.calibrator = IsotonicRegression(out_of_bounds="clip")
                self.calibrator.fit(val_probs, val_y)

        return self

    def predict_prob(self, X) -> np.ndarray:
        probs = self.filter.predict(X)
        if self.calibrator is not None:
            probs = self.calibrator.predict(probs)
        return probs

    def size(self, X, base_size=1.0, min_prob=0.55, max_size=1.0) -> np.ndarray:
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
            "auc": float(roc_auc_score(y, probs)) if len(np.unique(y)) > 1 else 0.5,
            "brier": float(brier_score_loss(y, probs)),
            "mean_prob": float(probs.mean()),
            "mean_signed_r": float(signed_r.mean()),
        }
        take = probs > 0.6
        if take.sum() > 0:
            metrics["mean_r_when_taken"] = float(signed_r[take].mean())
            metrics["n_taken"] = int(take.sum())
            metrics["win_rate_when_taken"] = float((signed_r[take] > 0).mean())
        return ModelMetrics("MetaLabeler", "classification", metrics)
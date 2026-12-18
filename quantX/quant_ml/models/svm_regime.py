# quant_ml/models/svm_regime.py
import numpy as np
from sklearn.svm import SVC
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import accuracy_score
from .base import BaseModel, ModelMetrics


class SVMRegimeClassifier(BaseModel):
    REGIMES = ['trend_up', 'trend_down', 'range', 'volatile', 'quiet']
    REGIME_TO_ID = {r: i for i, r in enumerate(REGIMES)}

    def __init__(self, params: dict = None):
        default_params = {
            'kernel': 'rbf',
            'C': 1.0,
            'gamma': 'scale',
            'class_weight': 'balanced',
            'probability': True,
            'random_state': 42,
        }
        super().__init__('SVMRegimeClassifier', {**default_params, **(params or {})})
        self.scaler = None

    def fit(self, X, y_regime_str, sample_weight=None, valid_data=None):
        if not self.fitted:
            self.feature_cols = X.columns.tolist()
            self.scaler = StandardScaler()
            X_scaled = self.scaler.fit_transform(X)
        else:
            X_scaled = self.scaler.transform(X[self.feature_cols])

        y = np.array([self.REGIME_TO_ID.get(r, 0) for r in y_regime_str])
        self.model = SVC(**self.params)
        self.model.fit(X_scaled, y, sample_weight=sample_weight)
        self.fitted = True
        return self

    def predict(self, X):
        X = self._align_features(X)
        X_scaled = self.scaler.transform(X)
        return self.model.predict_proba(X_scaled)

    def predict_regime(self, X):
        probs = self.predict(X)
        class_ids = np.asarray(self.model.classes_, dtype=int)
        if probs.shape[1] != len(class_ids):
            raise ValueError("SVM regime probabilities do not match model classes")
        predicted_ids = class_ids[probs.argmax(axis=1)]
        if np.any((predicted_ids < 0) | (predicted_ids >= len(self.REGIMES))):
            raise ValueError("SVM regime model contains an unknown regime class")
        return np.asarray(self.REGIMES)[predicted_ids]

    def score(self, X, y_regime_str):
        preds = self.predict_regime(X)
        y = np.array(y_regime_str)
        return ModelMetrics(
            self.name, 'classification',
            {'accuracy': accuracy_score(y, preds)}, None,
        )
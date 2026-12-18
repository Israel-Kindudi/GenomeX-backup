"""base.py — Abstract model interface."""
import pandas as pd
import numpy as np
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Dict, Any, Optional


@dataclass
class ModelMetrics:
    name: str
    task: str  # 'classification', 'regression', 'ranking'
    metrics: Dict[str, float]
    feature_importance: Optional[pd.Series] = None


class BaseModel(ABC):
    def __init__(self, name: str, params: Dict[str, Any] = None):
        self.name = name
        self.params = params or {}
        self.model = None
        self.feature_cols = None
        self.fitted = False

    @abstractmethod
    def fit(self, X, y, **kwargs) -> "BaseModel":
        pass

    @abstractmethod
    def predict(self, X) -> np.ndarray:
        pass

    @abstractmethod
    def score(self, X, y) -> ModelMetrics:
        pass

    def _align_features(self, X: pd.DataFrame) -> pd.DataFrame:
        if self.feature_cols is None:
            return X
        return X.reindex(columns=self.feature_cols, fill_value=0)
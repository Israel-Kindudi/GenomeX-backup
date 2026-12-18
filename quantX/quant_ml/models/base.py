# quant_ml/models/base.py
from abc import ABC, abstractmethod
from typing import Dict, Any, Optional
import pandas as pd
import numpy as np
from dataclasses import dataclass


@dataclass
class ModelMetrics:
    name: str
    task: str  # 'classification', 'regression', 'ranking'
    metrics: Dict[str, float]
    feature_importance: Optional[pd.Series] = None


class BaseModel(ABC):
    """All models implement fit / predict / score."""
    
    def __init__(self, name: str, params: Dict[str, Any] = None):
        self.name = name
        self.params = params or {}
        self.model = None
        self.feature_cols = None
        self.fitted = False
    
    @abstractmethod
    def fit(self, X: pd.DataFrame, y: np.ndarray, **kwargs) -> 'BaseModel':
        pass
    
    @abstractmethod
    def predict(self, X: pd.DataFrame) -> np.ndarray:
        pass
    
    @abstractmethod
    def score(self, X: pd.DataFrame, y: np.ndarray) -> ModelMetrics:
        pass
    
    def _align_features(self, X: pd.DataFrame) -> pd.DataFrame:
        """Ensure feature columns match training."""
        if self.feature_cols is None:
            return X
        return X.reindex(columns=self.feature_cols, fill_value=0)
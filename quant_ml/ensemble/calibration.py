"""calibration.py — Probability calibration utilities."""
import numpy as np
from sklearn.isotonic import IsotonicRegression


class ProbabilityCalibrator:
    def __init__(self, method: str = "isotonic"):
        self.method = method
        self.calibrator = None

    def fit(self, probs, y):
        if self.method == "isotonic":
            self.calibrator = IsotonicRegression(out_of_bounds="clip")
            self.calibrator.fit(probs, y)
        return self

    def transform(self, probs):
        if self.calibrator is not None:
            return self.calibrator.predict(probs)
        return probs
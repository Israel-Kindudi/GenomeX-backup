"""Inference for barrier outcomes and opposing strategy signals."""

from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd
from sklearn.isotonic import IsotonicRegression
from sklearn.ensemble import RandomForestClassifier

from ..data.feature_pipeline import FeaturePipeline
from quant_strategies.core.base import StrategyConfig
from quant_strategies.core.regime import RegimeDetector
from quant_strategies.strategies import get_strategy


EVENT_CLASSES = ("adverse_barrier", "take_profit", "timeout")
REQUIRED_MARKET_COLUMNS = {"open", "high", "low", "close", "volume"}


def _clean_strategy_name(name: str) -> str:
    return name.replace("quantX: ", "").strip().lower()


def _category_key(value: Any) -> str:
    key = re.sub(r"[^a-zA-Z0-9]+", "_", str(value).strip().lower()).strip("_")
    return key or "unknown"


def _context_labels(frame: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    if "regime" in frame.columns:
        regimes = frame["regime"].astype("string").fillna("unknown").str.lower()
    else:
        regimes = RegimeDetector(lookback=50).detect(frame).astype("string").str.lower()
    if "session" in frame.columns:
        sessions = frame["session"].astype("string").fillna("unknown").str.lower()
    else:
        sessions = pd.Series("unknown", index=frame.index, dtype="string")
    return regimes.astype(str), sessions.astype(str)


def _make_feature_row(
    feature_pipeline: FeaturePipeline,
    timestamp: pd.Timestamp,
    strategy_name: str,
    direction: int,
    regime: str,
    session: str,
    strategy_categories: tuple[str, ...],
    regime_categories: tuple[str, ...],
    session_categories: tuple[str, ...],
) -> dict[str, float]:
    clean_name = _clean_strategy_name(strategy_name)
    features = feature_pipeline.extract(timestamp, clean_name, direction)
    for category in strategy_categories:
        features[f"strategy_{_category_key(category)}"] = float(category == clean_name)
    for category in regime_categories:
        features[f"regime_{_category_key(category)}"] = float(category == regime)
    for category in session_categories:
        features[f"session_{_category_key(category)}"] = float(category == session)
    return features


def _expand_class_probabilities(
    model: RandomForestClassifier,
    features: pd.DataFrame,
) -> np.ndarray:
    raw = model.predict_proba(features)
    expanded = np.zeros((len(features), len(EVENT_CLASSES)), dtype=float)
    for column, label in enumerate(model.classes_):
        if label in EVENT_CLASSES:
            expanded[:, EVENT_CLASSES.index(label)] = raw[:, column]
    return expanded


def _calibrate_multiclass(
    raw: np.ndarray,
    calibrators: dict[str, IsotonicRegression],
) -> np.ndarray:
    calibrated = raw.copy()
    for index, event_class in enumerate(EVENT_CLASSES):
        calibrator = calibrators.get(event_class)
        if calibrator is not None:
            calibrated[:, index] = calibrator.predict(raw[:, index])
    totals = calibrated.sum(axis=1)
    valid = totals > 0
    calibrated[valid] /= totals[valid, None]
    calibrated[~valid] = raw[~valid]
    return calibrated


class OutcomeProbabilityModel:
    """Random-forest event probabilities with optional holdout-safe calibration."""

    def __init__(
        self,
        event_model: RandomForestClassifier,
        opposing_model: RandomForestClassifier | None,
        feature_columns: list[str],
        strategy_categories: tuple[str, ...],
        regime_categories: tuple[str, ...],
        session_categories: tuple[str, ...],
        event_calibrators: dict[str, IsotonicRegression] | None = None,
        opposing_calibrator: IsotonicRegression | None = None,
        opposing_prior: float = 0.0,
        mean_r_by_event: dict[str, float] | None = None,
        barrier_config: dict[str, Any] | None = None,
        version: str = "unversioned",
    ):
        self.event_model = event_model
        self.opposing_model = opposing_model
        self.feature_columns = list(feature_columns)
        self.strategy_categories = tuple(strategy_categories)
        self.regime_categories = tuple(regime_categories)
        self.session_categories = tuple(session_categories)
        self.event_calibrators = event_calibrators or {}
        self.opposing_calibrator = opposing_calibrator
        self.opposing_prior = float(opposing_prior)
        self.mean_r_by_event = mean_r_by_event or {}
        self.barrier_config = dict(barrier_config or {})
        self.version = version

    def features_for_signal(
        self,
        frame: pd.DataFrame,
        strategy_name: str,
        direction: int,
        feature_pipeline: FeaturePipeline | None = None,
    ) -> tuple[pd.DataFrame, dict[str, str]]:
        if frame.empty:
            raise ValueError("OHLCV data must not be empty")
        missing = REQUIRED_MARKET_COLUMNS.difference(frame.columns)
        if missing:
            raise ValueError(
                f"OHLCV data is missing columns: {', '.join(sorted(missing))}"
            )
        if not isinstance(frame.index, pd.DatetimeIndex):
            raise ValueError("OHLCV data must have a DatetimeIndex")
        if not frame.index.is_monotonic_increasing or frame.index.has_duplicates:
            raise ValueError("OHLCV timestamps must be sorted and unique")
        if isinstance(direction, bool) or direction not in (-1, 1):
            raise ValueError("direction must be 1 or -1")
        if not isinstance(strategy_name, str) or not strategy_name.strip():
            raise ValueError("strategy_name must be a non-empty string")
        if _clean_strategy_name(strategy_name) not in self.strategy_categories:
            raise ValueError(f"strategy was not used to train this model: {strategy_name}")

        timestamp = frame.index[-1]
        regimes, sessions = _context_labels(frame)
        regime = str(regimes.iloc[-1])
        session = str(sessions.iloc[-1])
        if regime not in self.regime_categories:
            raise ValueError(f"regime was not used to train this model: {regime}")
        if session not in self.session_categories:
            raise ValueError(f"session was not used to train this model: {session}")
        fp = feature_pipeline or FeaturePipeline(frame)
        feature_row = _make_feature_row(
            fp,
            timestamp,
            strategy_name,
            direction,
            regime,
            session,
            self.strategy_categories,
            self.regime_categories,
            self.session_categories,
        )
        features = pd.DataFrame([feature_row]).reindex(
            columns=self.feature_columns, fill_value=0
        )
        return features.fillna(0), {"regime": regime, "session": session}

    def predict_features(self, features: pd.DataFrame) -> list[dict[str, Any]]:
        features = features.reindex(columns=self.feature_columns, fill_value=0).fillna(0)
        raw_events = _expand_class_probabilities(self.event_model, features)
        event_probabilities = _calibrate_multiclass(
            raw_events, self.event_calibrators
        )
        if self.opposing_model is None:
            opposing = np.full(len(features), self.opposing_prior, dtype=float)
        else:
            raw_opposing = self.opposing_model.predict_proba(features)
            positive_index = list(self.opposing_model.classes_).index(1)
            opposing = raw_opposing[:, positive_index]
            if self.opposing_calibrator is not None:
                opposing = self.opposing_calibrator.predict(opposing)

        predictions = []
        for index, probabilities in enumerate(event_probabilities):
            event_probs = dict(zip(EVENT_CLASSES, probabilities.tolist()))
            expected_r = sum(
                event_probs[event] * self.mean_r_by_event.get(event, 0.0)
                for event in EVENT_CLASSES
            )
            predictions.append(
                {
                    "p_take_profit_first": float(event_probs["take_profit"]),
                    "p_adverse_barrier_first": float(event_probs["adverse_barrier"]),
                    "p_timeout": float(event_probs["timeout"]),
                    "p_opposing_signal_before_exit": float(opposing[index]),
                    "expected_r_multiple": float(expected_r),
                    "barrier_config": self.barrier_config,
                    "model_version": self.version,
                }
            )
        return predictions


class OutcomeInferenceEngine:
    """Generate advisory event probabilities for the latest strategy signals."""

    def __init__(self, model: OutcomeProbabilityModel):
        self.model = model

    def evaluate_signal(
        self,
        frame: pd.DataFrame,
        strategy_name: str,
        direction: int,
    ) -> dict[str, Any]:
        features, context = self.model.features_for_signal(
            frame, strategy_name, direction
        )
        prediction = self.model.predict_features(features)[0]
        return {
            "strategy": _clean_strategy_name(strategy_name),
            "timestamp": frame.index[-1],
            "direction": direction,
            **context,
            **prediction,
        }

    def generate_probabilities(
        self,
        frame: pd.DataFrame,
        strategy_names: list[str],
    ) -> pd.DataFrame:
        if frame.empty:
            raise ValueError("OHLCV data must not be empty")
        missing = REQUIRED_MARKET_COLUMNS.difference(frame.columns)
        if missing:
            raise ValueError(
                f"OHLCV data is missing columns: {', '.join(sorted(missing))}"
            )
        if not isinstance(frame.index, pd.DatetimeIndex):
            raise ValueError("OHLCV data must have a DatetimeIndex")
        if not frame.index.is_monotonic_increasing or frame.index.has_duplicates:
            raise ValueError("OHLCV timestamps must be sorted and unique")

        timestamp = frame.index[-1]
        feature_pipeline = FeaturePipeline(frame)
        regimes, sessions = _context_labels(frame)
        candidates = []
        for strategy_name in strategy_names:
            clean_name = _clean_strategy_name(strategy_name)
            if clean_name not in self.model.strategy_categories:
                raise ValueError(
                    f"strategy was not used to train this model: {strategy_name}"
                )
            strategy = get_strategy(
                clean_name,
                StrategyConfig(name=clean_name, regime_filter=False),
            )
            signals = strategy.generate_signals(frame.copy())
            if signals is None or "signal" not in signals.columns:
                raise ValueError(f"{clean_name} did not return a signal column")
            signal = signals["signal"].reindex(frame.index).iloc[-1]
            if signal not in (-1, 1):
                continue
            direction = int(signal)
            regime = str(regimes.iloc[-1])
            session = str(sessions.iloc[-1])
            if regime not in self.model.regime_categories:
                raise ValueError(f"regime was not used to train this model: {regime}")
            if session not in self.model.session_categories:
                raise ValueError(f"session was not used to train this model: {session}")
            feature_row = _make_feature_row(
                feature_pipeline, timestamp, clean_name, direction, regime, session,
                self.model.strategy_categories, self.model.regime_categories,
                self.model.session_categories,
            )
            candidates.append(
                {
                    "strategy": clean_name,
                    "timestamp": timestamp,
                    "direction": direction,
                    "regime": regime,
                    "session": session,
                    "features": feature_row,
                }
            )
        if not candidates:
            return pd.DataFrame(
                columns=[
                    "strategy", "timestamp", "direction", "regime", "session",
                    "p_take_profit_first", "p_adverse_barrier_first", "p_timeout",
                    "p_opposing_signal_before_exit", "expected_r_multiple",
                    "model_version",
                ]
            )

        feature_frame = pd.DataFrame(
            [candidate.pop("features") for candidate in candidates]
        ).reindex(columns=self.model.feature_columns, fill_value=0).fillna(0)
        probabilities = self.model.predict_features(feature_frame)
        return pd.DataFrame(
            [{**candidate, **prediction} for candidate, prediction in zip(candidates, probabilities)]
        )

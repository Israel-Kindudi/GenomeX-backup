"""Train leakage-aware TP/adverse/timeout and opposing-signal probabilities."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.isotonic import IsotonicRegression
from sklearn.metrics import roc_auc_score

from ..data.dataset_builder import DatasetBuilder, LabelingConfig
from ..data.feature_pipeline import FeaturePipeline
from ..data.triple_barrier import BarrierConfig
from ..inference.outcomes import (
    EVENT_CLASSES,
    OutcomeProbabilityModel,
    _context_labels,
    _make_feature_row,
)
from quant_strategies.core.base import StrategyConfig
from quant_strategies.strategies import STRATEGY_REGISTRY, get_strategy


def _validate_training_frame(frame: pd.DataFrame) -> None:
    required = {"open", "high", "low", "close", "volume", "session"}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(
            f"training data is missing columns: {', '.join(sorted(missing))}"
        )
    if not isinstance(frame.index, pd.DatetimeIndex):
        raise ValueError("training data must have a DatetimeIndex")
    if frame.index.has_duplicates or not frame.index.is_monotonic_increasing:
        raise ValueError("training timestamps must be sorted and unique")
    if frame["session"].isna().any() or frame["session"].astype(str).str.strip().eq("").any():
        raise ValueError("session labels must be present for every bar")


def _fit_isotonic(
    probabilities: np.ndarray,
    targets: np.ndarray,
    min_class_count: int,
) -> IsotonicRegression | None:
    positive = int(targets.sum())
    negative = len(targets) - positive
    if positive < min_class_count or negative < min_class_count:
        return None
    calibrator = IsotonicRegression(out_of_bounds="clip")
    calibrator.fit(probabilities, targets)
    return calibrator


def _fit_event_calibrators(
    raw: np.ndarray,
    labels: np.ndarray,
    min_class_count: int,
) -> dict[str, IsotonicRegression]:
    calibrators = {}
    for index, event_class in enumerate(EVENT_CLASSES):
        target = (labels == event_class).astype(int)
        calibrator = _fit_isotonic(raw[:, index], target, min_class_count)
        if calibrator is not None:
            calibrators[event_class] = calibrator
    return calibrators


def _expand_probabilities(model, features: pd.DataFrame) -> np.ndarray:
    raw = model.predict_proba(features)
    expanded = np.zeros((len(features), len(EVENT_CLASSES)), dtype=float)
    for index, event_class in enumerate(model.classes_):
        if event_class in EVENT_CLASSES:
            expanded[:, EVENT_CLASSES.index(event_class)] = raw[:, index]
    return expanded


def _calibrate_events(
    raw: np.ndarray,
    calibrators: dict[str, IsotonicRegression],
) -> np.ndarray:
    result = raw.copy()
    for index, event_class in enumerate(EVENT_CLASSES):
        calibrator = calibrators.get(event_class)
        if calibrator is not None:
            result[:, index] = calibrator.predict(raw[:, index])
    total = result.sum(axis=1)
    valid = total > 0
    result[valid] /= total[valid, None]
    result[~valid] = raw[~valid]
    return result


def _build_event_dataset(
    frame: pd.DataFrame,
    strategy_names: list[str],
    labeling: LabelingConfig,
) -> pd.DataFrame:
    builder = DatasetBuilder(labeling)
    dataset = builder.build(
        frame, strategy_names, use_strategy_stops=False
    )
    if dataset.empty:
        raise ValueError("no labeled strategy signals were generated")

    regime_labels, session_labels = _context_labels(frame)
    dataset["regime"] = dataset["timestamp"].map(regime_labels)
    dataset["session"] = dataset["timestamp"].map(session_labels)
    signal_frames: dict[str, pd.Series] = {}
    for strategy_name in strategy_names:
        strategy = get_strategy(
            strategy_name,
            StrategyConfig(name=strategy_name, regime_filter=False),
        )
        generated = strategy.generate_signals(frame.copy())
        if generated is None or "signal" not in generated.columns:
            raise ValueError(f"{strategy_name} did not return a signal column")
        signal_frames[strategy_name] = pd.to_numeric(
            generated["signal"].reindex(frame.index), errors="raise"
        ).fillna(0)

    opposing_labels = []
    entry_positions = []
    for row in dataset.itertuples(index=False):
        position = frame.index.get_loc(row.timestamp)
        entry_positions.append(position)
        end_position = min(int(row.exit_bar), len(frame) - 1)
        signal_series = signal_frames[row.strategy].iloc[position + 1:end_position + 1]
        opposing_signal = -int(row.direction)
        opposing_labels.append(
            int(signal_series.eq(opposing_signal).any())
        )
    dataset["entry_position"] = entry_positions
    dataset["opposing_signal"] = opposing_labels
    dataset["event_class"] = dataset["barrier_hit"].map(
        {-1: "timeout", 0: "adverse_barrier", 1: "take_profit"}
    )
    dataset = dataset.dropna(subset=["event_class", "regime", "session"])
    return dataset.reset_index(drop=True)


def _event_features(
    frame: pd.DataFrame,
    events: pd.DataFrame,
    strategy_categories: tuple[str, ...],
    regime_categories: tuple[str, ...],
    session_categories: tuple[str, ...],
) -> pd.DataFrame:
    feature_pipeline = FeaturePipeline(frame)
    rows = [
        _make_feature_row(
            feature_pipeline,
            row.timestamp,
            row.strategy,
            int(row.direction),
            str(row.regime),
            str(row.session),
            strategy_categories,
            regime_categories,
            session_categories,
        )
        for row in events.itertuples(index=False)
    ]
    return pd.DataFrame(rows, index=events.index).fillna(0)


def train_outcome_model(
    frame: pd.DataFrame,
    strategy_names: list[str],
    output_dir: Path,
    *,
    version: str | None = None,
    labeling: LabelingConfig | None = None,
    min_train_events: int = 100,
    min_calibration_events: int = 30,
    min_test_events: int = 30,
    min_calibration_class_count: int = 10,
    n_estimators: int = 300,
    min_samples_leaf: int = 5,
    seed: int = 42,
) -> dict[str, Any]:
    _validate_training_frame(frame)
    if not strategy_names:
        raise ValueError("at least one strategy is required")
    strategy_names = [
        name.replace("quantX: ", "").strip().lower()
        for name in strategy_names
    ]
    unknown = sorted(set(strategy_names).difference(STRATEGY_REGISTRY))
    if unknown:
        raise ValueError(f"unknown QuantX strategies: {', '.join(unknown)}")
    if len(frame) < 500:
        raise ValueError("at least 500 market bars are required")

    frame = frame.copy()
    frame["session"] = frame["session"].astype(str).str.strip().str.lower()
    labeling = labeling or LabelingConfig(
        barrier=BarrierConfig(
            barrier_type="fixed_pct",
            horizon_bars=20,
            fixed_sl_pct=1.0,
            fixed_tp_pct=2.0,
            emit_meta_label=True,
        )
    )
    dataset = _build_event_dataset(frame, strategy_names, labeling)
    if dataset.empty:
        raise ValueError("no complete labeled events remain after validation")

    horizon = (
        labeling.barrier.horizon_bars
        if labeling.barrier is not None
        else labeling.horizon_bars
    )
    dataset = dataset[
        dataset["entry_position"] + horizon < len(frame)
    ].copy()
    if dataset.empty:
        raise ValueError("no events have a complete forward label horizon")

    train_boundary = int(len(frame) * 0.6)
    calibration_boundary = int(len(frame) * 0.8)
    in_train = (
        (dataset["entry_position"] < train_boundary)
        & (dataset["exit_bar"] < train_boundary)
    )
    in_calibration = (
        (dataset["entry_position"] >= train_boundary)
        & (dataset["entry_position"] < calibration_boundary)
        & (dataset["exit_bar"] < calibration_boundary)
    )
    in_test = (
        (dataset["entry_position"] >= calibration_boundary)
        & (dataset["exit_bar"] < len(frame))
    )
    train_events = dataset.loc[in_train].copy()
    calibration_events = dataset.loc[in_calibration].copy()
    test_events = dataset.loc[in_test].copy()
    if len(train_events) < min_train_events:
        raise ValueError(
            f"only {len(train_events)} purged train events; need {min_train_events}"
        )
    if len(calibration_events) < min_calibration_events:
        raise ValueError(
            f"only {len(calibration_events)} purged calibration events; "
            f"need {min_calibration_events}"
        )
    if len(test_events) < min_test_events:
        raise ValueError(
            f"only {len(test_events)} purged test events; need {min_test_events}"
        )
    if train_events["event_class"].nunique() < 2:
        raise ValueError("training data must contain at least two barrier outcomes")

    strategy_categories = tuple(sorted(set(strategy_names)))
    regime_categories = tuple(sorted(train_events["regime"].astype(str).unique()))
    session_categories = tuple(sorted(train_events["session"].astype(str).unique()))
    X_train = _event_features(
        frame, train_events, strategy_categories, regime_categories, session_categories
    )
    X_calibration = _event_features(
        frame, calibration_events, strategy_categories, regime_categories, session_categories
    )
    X_test = _event_features(
        frame, test_events, strategy_categories, regime_categories, session_categories
    )
    y_train = train_events["event_class"].to_numpy()
    y_calibration = calibration_events["event_class"].to_numpy()
    y_test = test_events["event_class"].to_numpy()
    sample_weight = pd.to_numeric(
        train_events["sample_weight"], errors="coerce"
    ).fillna(1.0).to_numpy()

    event_model = RandomForestClassifier(
        n_estimators=n_estimators,
        min_samples_leaf=min_samples_leaf,
        class_weight="balanced_subsample",
        random_state=seed,
        n_jobs=-1,
    )
    event_model.fit(X_train, y_train, sample_weight=sample_weight)
    raw_calibration = _expand_probabilities(event_model, X_calibration)
    event_calibrators = _fit_event_calibrators(
        raw_calibration, y_calibration, min_calibration_class_count
    )

    y_train_opposing = train_events["opposing_signal"].to_numpy(dtype=int)
    y_calibration_opposing = calibration_events["opposing_signal"].to_numpy(dtype=int)
    opposing_prior = float(y_train_opposing.mean())
    opposing_model = None
    opposing_calibrator = None
    if len(np.unique(y_train_opposing)) > 1:
        opposing_model = RandomForestClassifier(
            n_estimators=n_estimators,
            min_samples_leaf=min_samples_leaf,
            class_weight="balanced_subsample",
            random_state=seed + 1,
            n_jobs=-1,
        )
        opposing_model.fit(
            X_train, y_train_opposing, sample_weight=sample_weight
        )
        raw_opposing = opposing_model.predict_proba(X_calibration)
        positive_index = list(opposing_model.classes_).index(1)
        opposing_calibrator = _fit_isotonic(
            raw_opposing[:, positive_index],
            y_calibration_opposing,
            min_calibration_class_count,
        )

    event_means = {}
    for event_class in EVENT_CLASSES:
        event_returns = train_events.loc[
            train_events["event_class"] == event_class, "r_multiple"
        ]
        event_means[event_class] = (
            float(event_returns.mean()) if not event_returns.empty else 0.0
        )
    version = version or datetime.now().strftime("outcome_%Y%m%d_%H%M%S")
    model = OutcomeProbabilityModel(
        event_model=event_model,
        opposing_model=opposing_model,
        feature_columns=list(X_train.columns),
        strategy_categories=strategy_categories,
        regime_categories=regime_categories,
        session_categories=session_categories,
        event_calibrators=event_calibrators,
        opposing_calibrator=opposing_calibrator,
        opposing_prior=opposing_prior,
        mean_r_by_event=event_means,
        barrier_config=(
            labeling.barrier.__dict__
            if labeling.barrier is not None
            else labeling.to_barrier_config().__dict__
        ),
        version=version,
    )

    raw_test = _expand_probabilities(event_model, X_test)
    test_probabilities = _calibrate_events(raw_test, event_calibrators)
    target_matrix = np.column_stack(
        [(y_test == event_class).astype(float) for event_class in EVENT_CLASSES]
    )
    test_predictions = model.predict_features(X_test)
    test_opposing = test_events["opposing_signal"].to_numpy(dtype=int)
    predicted_opposing = np.asarray(
        [row["p_opposing_signal_before_exit"] for row in test_predictions]
    )
    event_auc = {}
    for index, event_class in enumerate(EVENT_CLASSES):
        target = target_matrix[:, index].astype(int)
        if len(np.unique(target)) > 1:
            event_auc[event_class] = float(
                roc_auc_score(target, test_probabilities[:, index])
            )
    report = {
        "version": version,
        "strategies": strategy_categories,
        "barrier_config": (
            labeling.barrier.__dict__ if labeling.barrier is not None else None
        ),
        "events": {
            "train": len(train_events),
            "calibration": len(calibration_events),
            "test": len(test_events),
            "test_outcomes": test_events["event_class"].value_counts().to_dict(),
        },
        "calibration": {
            "event_classes": sorted(event_calibrators),
            "opposing_signal": opposing_calibrator is not None,
        },
        "test_metrics": {
            "event_accuracy": float(
                np.mean(test_probabilities.argmax(axis=1) == target_matrix.argmax(axis=1))
            ),
            "event_multiclass_brier": float(
                np.mean(np.sum((test_probabilities - target_matrix) ** 2, axis=1))
            ),
            "event_auc_ovr": event_auc,
            "opposing_signal_brier": float(
                np.mean((predicted_opposing - test_opposing) ** 2)
            ),
            "opposing_signal_auc": (
                float(roc_auc_score(test_opposing, predicted_opposing))
                if len(np.unique(test_opposing)) > 1
                else None
            ),
        },
        "input": {
            "bars": len(frame),
            "start": frame.index[0].isoformat(),
            "end": frame.index[-1].isoformat(),
            "session_source": "provided session column",
            "regime_source": (
                "provided regime column"
                if "regime" in frame.columns
                else "causal RegimeDetector"
            ),
            "label_horizon_bars": horizon,
            "split": {
                "train_end_position": train_boundary,
                "calibration_end_position": calibration_boundary,
                "purged_by_event_exit_position": True,
            },
        },
    }

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    joblib.dump(model, output_dir / "outcome_model.pkl")
    (output_dir / "metadata.json").write_text(
        json.dumps(report, indent=2, default=str), encoding="utf-8"
    )
    return report


def _load_frame(path: Path) -> pd.DataFrame:
    if path.suffix.lower() in {".parquet", ".pq"}:
        frame = pd.read_parquet(path)
        if not isinstance(frame.index, pd.DatetimeIndex):
            time_column = next(
                (name for name in ("time", "timestamp", "datetime") if name in frame.columns),
                None,
            )
            if time_column is None:
                raise ValueError("Parquet input must have a DatetimeIndex or time column")
            frame[time_column] = pd.to_datetime(frame[time_column], errors="raise")
            frame = frame.set_index(time_column)
        return frame.sort_index()
    from quant_bt.data.mt5_loader import LoadConfig, MT5CSVLoader
    return MT5CSVLoader(LoadConfig()).load(path).sort_index()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--strategies", nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--version")
    parser.add_argument(
        "--barrier-type", choices=("fixed_pct", "atr"), default="fixed_pct"
    )
    parser.add_argument("--horizon-bars", type=int, default=20)
    parser.add_argument("--atr-period", type=int, default=14)
    parser.add_argument("--atr-mult-sl", type=float, default=1.5)
    parser.add_argument("--atr-mult-tp", type=float, default=3.0)
    parser.add_argument("--stop-loss-pct", type=float, default=1.0)
    parser.add_argument("--take-profit-pct", type=float, default=2.0)
    parser.add_argument("--cost-bps", type=float, default=10.0)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    frame = _load_frame(args.data)
    labeling = LabelingConfig(
        cost_bps=args.cost_bps,
        barrier=BarrierConfig(
            barrier_type=args.barrier_type,
            horizon_bars=args.horizon_bars,
            atr_period=args.atr_period,
            atr_mult_sl=args.atr_mult_sl,
            atr_mult_tp=args.atr_mult_tp,
            fixed_sl_pct=args.stop_loss_pct,
            fixed_tp_pct=args.take_profit_pct,
        ),
    )
    report = train_outcome_model(
        frame,
        args.strategies,
        args.output,
        version=args.version,
        labeling=labeling,
        seed=args.seed,
    )
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    main()

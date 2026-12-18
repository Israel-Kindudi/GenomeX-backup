from collections import deque
import json
from types import SimpleNamespace

import numpy as np
import pandas as pd

from quant_live.outcome_engine import OutcomeAdvisoryLiveEngine
from quant_ml.inference.outcomes import OutcomeProbabilityModel
from quant_bt.evolution_optimizer import ParameterMapResolver


class FixedEventModel:
    classes_ = np.asarray(["adverse_barrier", "take_profit"])

    def predict_proba(self, features):
        return np.tile([0.25, 0.75], (len(features), 1))


class FixedOpposingModel:
    classes_ = np.asarray([0, 1])

    def predict_proba(self, features):
        return np.tile([0.6, 0.4], (len(features), 1))


def test_probability_model_expands_missing_event_class():
    model = OutcomeProbabilityModel(
        event_model=FixedEventModel(),
        opposing_model=FixedOpposingModel(),
        feature_columns=["feature"],
        strategy_categories=("adx_trend",),
        regime_categories=("strong_trend_up",),
        session_categories=("london",),
        mean_r_by_event={
            "adverse_barrier": -1.0,
            "take_profit": 2.0,
            "timeout": 0.0,
        },
        version="test",
    )

    result = model.predict_features(pd.DataFrame({"feature": [1.0]}))[0]

    assert result["p_adverse_barrier_first"] == 0.25
    assert result["p_take_profit_first"] == 0.75
    assert result["p_timeout"] == 0.0
    assert result["p_opposing_signal_before_exit"] == 0.4
    assert result["expected_r_multiple"] == 1.25


def test_live_advisory_skips_unlabeled_session_and_attaches_result():
    engine = OutcomeAdvisoryLiveEngine.__new__(OutcomeAdvisoryLiveEngine)
    engine.config = SimpleNamespace(feed=SimpleNamespace(symbol="TEST"))
    engine._parameter_metadata = {}
    engine._barrier_warning = None

    class FakeInference:
        def evaluate_signal(self, frame, strategy, direction):
            return {"strategy": strategy, "direction": direction, "p_timeout": 0.2}

    engine.outcome_inference = FakeInference()
    timestamp = pd.Timestamp("2026-01-01")
    frame = pd.DataFrame(
        {"close": [100.0], "session": ["london"]},
        index=pd.DatetimeIndex([timestamp]),
    )

    result = engine._signal_advisory(frame, "adx_trend", 1, "strong_trend_up")
    unavailable = engine._signal_advisory(
        frame.drop(columns=["session"]), "adx_trend", 1, "strong_trend_up"
    )

    assert result["advisory_status"] == "available"
    assert result["p_timeout"] == 0.2
    assert unavailable == {
        "advisory_status": "unavailable",
        "advisory_reason": "missing_session_label",
    }


def test_live_frame_preserves_supplied_session_labels():
    engine = OutcomeAdvisoryLiveEngine.__new__(OutcomeAdvisoryLiveEngine)
    engine.bars = deque(
        [
            {
                "timestamp": timestamp,
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
                "volume": 1.0,
                "spread": 0.0,
                "session": "london",
            }
            for timestamp in pd.date_range("2026-01-01", periods=100, freq="5min")
        ],
        maxlen=500,
    )

    frame = engine._bars_to_df()

    assert frame["session"].iloc[-1] == "london"


def test_advisory_error_is_recorded_instead_of_raising(caplog):
    engine = OutcomeAdvisoryLiveEngine.__new__(OutcomeAdvisoryLiveEngine)
    engine.config = SimpleNamespace(feed=SimpleNamespace(symbol="TEST"))
    engine._parameter_metadata = {}
    engine._barrier_warning = None

    class FailingInference:
        def evaluate_signal(self, frame, strategy, direction):
            raise ValueError("unseen strategy context")

    engine.outcome_inference = FailingInference()
    frame = pd.DataFrame(
        {"session": ["london"]},
        index=pd.DatetimeIndex(["2026-01-01"]),
    )

    result = engine._signal_advisory(frame, "adx_trend", 1, "strong_trend_up")

    assert result["advisory_status"] == "error"
    assert result["advisory_error"] == "unseen strategy context"
    assert "continuing baseline execution" in caplog.text


def test_parameter_map_resolves_exact_and_hierarchical_fallbacks(tmp_path):
    entries = [
        {
            "strategy": "adx_trend", "symbol": "TEST", "timeframe": "M5",
            "regime": "strong_trend_up", "session": "london",
            "source_regime": "strong_trend_up", "source_session": "london",
            "params": {"threshold": 1},
        },
        {
            "strategy": "adx_trend", "symbol": "TEST", "timeframe": "M5",
            "regime": "strong_trend_up", "session": "*",
            "source_regime": "strong_trend_up", "source_session": "*",
            "params": {"threshold": 2},
        },
        {
            "strategy": "adx_trend", "symbol": "TEST", "timeframe": "M5",
            "regime": "*", "session": "new_york",
            "source_regime": "*", "source_session": "new_york",
            "params": {"threshold": 3},
        },
        {
            "strategy": "adx_trend", "symbol": "TEST", "timeframe": "M5",
            "regime": "*", "session": "*",
            "source_regime": "*", "source_session": "*",
            "params": {"threshold": 4},
        },
    ]
    path = tmp_path / "parameter_map.json"
    path.write_text(
        json.dumps({"metadata": {"schema_version": 1}, "entries": entries}),
        encoding="utf-8",
    )
    resolver = ParameterMapResolver(path)

    exact = resolver.resolve(
        "adx_trend", "TEST", "M5", "strong_trend_up", "london"
    )
    regime = resolver.resolve(
        "adx_trend", "TEST", "M5", "strong_trend_up", "tokyo"
    )
    session = resolver.resolve(
        "adx_trend", "TEST", "M5", "ranging", "new_york"
    )
    global_fallback = resolver.resolve(
        "adx_trend", "TEST", "M5", "ranging", "tokyo"
    )

    assert exact.params == {"threshold": 1}
    assert regime.params == {"threshold": 2}
    assert session.params == {"threshold": 3}
    assert global_fallback.params == {"threshold": 4}

"""Live paper engine with advisory-only outcome probabilities."""

import json
import logging
from pathlib import Path

import joblib
import pandas as pd

from quant_bt.evolution_optimizer import ParameterMapResolver
from quant_ml.inference.outcomes import (
    OutcomeInferenceEngine,
    OutcomeProbabilityModel,
)
from quant_strategies.core.base import StrategyConfig
from quant_strategies.strategies import get_strategy

from .config import LiveConfig
from .engine import LiveEngine

logger = logging.getLogger(__name__)


class OutcomeAdvisoryLiveEngine(LiveEngine):
    """Attach live outcome probabilities to signals without gating trades."""

    def __init__(
        self,
        config: LiveConfig,
        model_path: str | Path,
        parameter_map_path: str | Path | None = None,
    ):
        path = Path(model_path)
        if not path.is_file():
            raise FileNotFoundError(f"Outcome model file does not exist: {path}")
        model = joblib.load(path)
        if not isinstance(model, OutcomeProbabilityModel):
            raise TypeError(f"Not an outcome probability model: {path}")
        parameter_map = (
            ParameterMapResolver(Path(parameter_map_path))
            if parameter_map_path is not None
            else None
        )
        super().__init__(config)
        self.outcome_inference = OutcomeInferenceEngine(model)
        barriers = getattr(model, "barrier_config", {})
        self._barrier_warning = None
        if barriers.get("barrier_type") != "fixed_pct":
            self._barrier_warning = (
                "model outcome barriers do not match the live fixed-percent exits"
            )
        else:
            live_stop_pct = config.execution.risk_per_trade_pct
            model_stop_pct = float(barriers.get("fixed_sl_pct", float("nan")))
            model_take_pct = float(barriers.get("fixed_tp_pct", float("nan")))
            if (
                pd.isna(model_stop_pct)
                or pd.isna(model_take_pct)
                or abs(model_stop_pct - live_stop_pct) > 1e-8
                or abs(model_take_pct - 2 * live_stop_pct) > 1e-8
            ):
                self._barrier_warning = (
                    "model fixed-percent barriers do not match live stop/target settings"
                )
        if self._barrier_warning:
            logger.warning("%s", self._barrier_warning)
        self.parameter_map = parameter_map
        self._context_strategies = {}
        self._warned_contexts = set()
        self._parameter_metadata = {}

    def _include_session_context(self) -> bool:
        return True

    def _strategy_for_context(self, name: str, regime: str, session: str):
        if self.parameter_map is None:
            self._parameter_metadata[name] = {}
            return super()._strategy_for_context(name, regime, session)
        resolution = self.parameter_map.resolve(
            name,
            self.config.feed.symbol,
            self.config.feed.timeframe,
            regime,
            session,
        )
        if resolution is None:
            self._parameter_metadata[name] = {
                "parameter_map_status": "defaults",
                "parameter_map_regime": regime,
                "parameter_map_session": session,
            }
            context_key = (name, regime, session)
            if context_key not in self._warned_contexts:
                logger.warning(
                    "No optimized parameters for %s/%s/%s/%s; using configured defaults",
                    name,
                    self.config.feed.symbol,
                    regime,
                    session,
                )
                self._warned_contexts.add(context_key)
            return super()._strategy_for_context(name, regime, session)

        self._parameter_metadata[name] = {
            "parameter_map_status": "applied",
            "parameter_map_regime": resolution.matched_regime,
            "parameter_map_session": resolution.matched_session,
            "parameter_source_regime": resolution.source_regime,
            "parameter_source_session": resolution.source_session,
        }
        params_key = json.dumps(
            resolution.params, sort_keys=True, separators=(",", ":")
        )
        cache_key = (name, params_key)
        if cache_key not in self._context_strategies:
            timeframe = self.config.feed.timeframe
            strategy_timeframe = f"{timeframe[1:]}{timeframe[0].lower()}"
            self._context_strategies[cache_key] = get_strategy(
                name,
                StrategyConfig(
                    name=name,
                    timeframe=strategy_timeframe,
                    params=resolution.params,
                    regime_filter=False,
                ),
            )
        return self._context_strategies[cache_key]

    def _signal_advisory(
        self, df: pd.DataFrame, strategy: str, direction: int, regime: str,
    ) -> dict:
        parameter_metadata = self._parameter_metadata.get(strategy, {})
        barrier_metadata = (
            {"advisory_barrier_warning": self._barrier_warning}
            if self._barrier_warning
            else {}
        )
        if "session" not in df.columns or pd.isna(df["session"].iloc[-1]):
            return {
                **parameter_metadata,
                **barrier_metadata,
                "advisory_status": "unavailable",
                "advisory_reason": "missing_session_label",
            }
        session = str(df["session"].iloc[-1]).strip()
        if not session:
            return {
                **parameter_metadata,
                **barrier_metadata,
                "advisory_status": "unavailable",
                "advisory_reason": "missing_session_label",
            }

        inference_frame = df.copy()
        inference_frame["regime"] = regime
        try:
            result = self.outcome_inference.evaluate_signal(
                inference_frame, strategy, direction
            )
        except Exception as error:
            logger.exception(
                "Outcome advisory failed for %s (%s); continuing baseline execution",
                strategy,
                self.config.feed.symbol,
            )
            return {
                **parameter_metadata,
                **barrier_metadata,
                "advisory_status": "error",
                "advisory_error": str(error),
            }
        return {
            **parameter_metadata,
            **barrier_metadata,
            "advisory_status": "available",
            **result,
        }

"""engine.py — ML inference engine for live decisions."""
import numpy as np
import pandas as pd
from typing import List


class MLInferenceEngine:
    def __init__(self, trained_models: list, strategy_names: List[str], ensemble_config=None):
        self.trained_models = trained_models
        self.strategy_names = strategy_names
        self.ensemble_config = ensemble_config
        if trained_models:
            first = trained_models[0]
            self.combiner_type = first.get("combiner_type", "lgbm_only")
            self.has_svm = first.get("svm_filter") is not None
        else:
            self.combiner_type = "lgbm_only"
            self.has_svm = False

    def generate_decisions(self, df: pd.DataFrame) -> pd.DataFrame:
        from quant_ml.data.feature_pipeline import FeaturePipeline
        from quant_strategies.strategies import get_strategy
        from quant_strategies.core.base import StrategyConfig

        candidates = self._collect_candidates(df)
        if len(candidates) == 0:
            return pd.DataFrame()

        fp = FeaturePipeline(df)
        features = [
            fp.extract(row["timestamp"], row["strategy"], row["direction"])
            for _, row in candidates.iterrows()
        ]
        X = pd.DataFrame(features, index=candidates.index).fillna(0)

        all_decisions = []
        for fold in self.trained_models:
            combiner = fold["combiner"]
            decisions = combiner.predict(X, candidates["direction"].values)
            all_decisions.append(decisions)

        combined = self._average_decisions(all_decisions)
        result = candidates.copy()
        for col in combined.columns:
            result[col] = combined[col].values
        return result

    def _collect_candidates(self, df):
        from quant_strategies.strategies import get_strategy
        from quant_strategies.core.base import StrategyConfig, SignalType

        latest_ts = df.index[-1]
        candidates = []
        for strat_name in self.strategy_names:
            clean = strat_name.replace("quantX: ", "")
            try:
                strategy = get_strategy(clean, StrategyConfig(name=clean))
                signals = strategy.generate_signals(df.copy())
                if signals is None or latest_ts not in signals.index:
                    continue
                sig = signals.loc[latest_ts, "signal"]
                if sig not in (1, -1):
                    continue
                candidates.append({
                    "strategy": strat_name,
                    "timestamp": latest_ts,
                    "direction": 1 if sig == 1 else -1,
                    "close": df.loc[latest_ts, "close"],
                })
            except Exception:
                continue
        return pd.DataFrame(candidates)

    def _average_decisions(self, decisions_list):
        numeric_cols = [
            "ensemble_score", "p_win", "r_predicted", "meta_prob",
            "size_multiplier", "p_lgbm", "p_svm", "filter_agreement",
        ]
        result = pd.DataFrame(index=decisions_list[0].index)
        for col in numeric_cols:
            if col not in decisions_list[0].columns:
                continue
            vals = np.array([d[col].values for d in decisions_list if col in d.columns])
            result[col] = vals.mean(axis=0)

        take_votes = np.array([d["take_trade"].values for d in decisions_list])
        result["take_trade"] = take_votes.mean(axis=0) > 0.5
        result["final_direction"] = decisions_list[0]["final_direction"].values
        if "regime" in decisions_list[0].columns:
            result["regime"] = decisions_list[0]["regime"].values
        return result
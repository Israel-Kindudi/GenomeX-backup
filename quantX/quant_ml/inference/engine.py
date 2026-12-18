# quant_ml/inference/engine.py
import numpy as np
import pandas as pd
from typing import List, Dict, Optional

from quant_strategies.strategies import get_strategy
from quant_strategies.core.base import SignalType
from ..data.feature_pipeline import FeaturePipeline


class MLInferenceEngine:
    """
    Live inference. Works with either LGBM-only or heterogeneous
    fold models. Detects combiner type from the fold dict.
    """
    
    def __init__(
        self,
        trained_models: list,
        strategy_names: List[str],
        ensemble_config=None,
    ):
        self.trained_models = trained_models
        self.strategy_names = strategy_names
        self.ensemble_config = ensemble_config
        
        # Detect combiner type from first fold
        if trained_models:
            first = trained_models[0]
            self.combiner_type = first.get('combiner_type', 'lgbm_only')
            self.has_svm = 'svm_filter' in first and first['svm_filter'] is not None
        else:
            self.combiner_type = 'lgbm_only'
            self.has_svm = False
    
    def generate_decisions(self, df: pd.DataFrame) -> pd.DataFrame:
        """Run strategies + ML filter on current data."""
        candidates = self._collect_candidates(df)
        return self._score_candidates(df, candidates)

    def evaluate_signal(
        self, df: pd.DataFrame, strategy_name: str, direction: int,
    ) -> pd.DataFrame:
        """Score one externally generated signal against the trained folds."""
        if df.empty:
            raise ValueError("OHLCV data must not be empty")
        if isinstance(direction, bool) or direction not in (-1, 1):
            raise ValueError("direction must be 1 or -1")
        if not isinstance(strategy_name, str) or not strategy_name.strip():
            raise ValueError("strategy_name must be a non-empty string")
        required_columns = {"open", "high", "low", "close", "volume"}
        missing_columns = required_columns.difference(df.columns)
        if missing_columns:
            raise ValueError(
                f"OHLCV data is missing columns: {', '.join(sorted(missing_columns))}"
            )
        if not isinstance(df.index, pd.DatetimeIndex):
            raise ValueError("OHLCV data must have a DatetimeIndex")

        latest_ts = df.index[-1]
        candidate = pd.DataFrame([{
            "strategy": strategy_name,
            "timestamp": latest_ts,
            "direction": direction,
            "close": df.iloc[-1]["close"],
        }])
        return self._score_candidates(df, candidate)

    def _score_candidates(
        self, df: pd.DataFrame, candidates: pd.DataFrame,
    ) -> pd.DataFrame:
        if candidates.empty:
            return pd.DataFrame()
        if not self.trained_models:
            raise ValueError("no trained folds are loaded")
        
        fp = FeaturePipeline(df)
        feature_rows = []
        for _, row in candidates.iterrows():
            feats = fp.extract(row['timestamp'], row['strategy'], row['direction'])
            feature_rows.append(feats)
        X = pd.DataFrame(feature_rows, index=candidates.index).fillna(0)
        
        # Run ensemble across folds
        all_decisions = []
        for fold in self.trained_models:
            decisions = fold['combiner'].predict(
                X, candidates['direction'].values
            )
            all_decisions.append(decisions)
        
        combined = self._average_decisions(all_decisions)
        
        result = candidates.copy()
        for col in combined.columns:
            result[col] = combined[col].values
        return result
    
    def _collect_candidates(self, df: pd.DataFrame) -> pd.DataFrame:
        """Run all strategies, capture signals on the latest bar."""
        if df.empty:
            return pd.DataFrame()
        latest_ts = df.index[-1]
        candidates = []
        
        for strat_name in self.strategy_names:
            try:
                strategy = get_strategy(strat_name)
                signals = strategy.generate_signals(df.copy())
                
                if latest_ts not in signals.index:
                    continue
                
                sig = signals.loc[latest_ts, 'signal']
                if sig not in (SignalType.LONG_ENTRY.value, SignalType.SHORT_ENTRY.value):
                    continue
                
                candidates.append({
                    'strategy': strat_name,
                    'timestamp': latest_ts,
                    'direction': 1 if sig == SignalType.LONG_ENTRY.value else -1,
                    'close': df.loc[latest_ts, 'close'],
                })
            except Exception:
                continue
        
        return pd.DataFrame(candidates)
    
    def _average_decisions(self, decisions_list: list) -> pd.DataFrame:
        numeric_cols = [
            'ensemble_score', 'p_win', 'r_predicted', 'meta_prob',
            'size_multiplier',
            # Heterogeneous extras
            'p_lgbm', 'p_svm', 'filter_agreement', 'regime_confidence',
        ]
        result = pd.DataFrame(index=decisions_list[0].index)
        
        for col in numeric_cols:
            if col not in decisions_list[0].columns:
                continue
            vals = np.array([
                d[col].values for d in decisions_list if col in d.columns
            ])
            if len(vals) > 0:
                result[col] = vals.mean(axis=0)
        
        # Majority vote on take_trade
        take_votes = np.array([
            d['take_trade'].values for d in decisions_list
        ])
        result['take_trade'] = take_votes.mean(axis=0) > 0.5
        
        result['final_direction'] = decisions_list[0]['final_direction'].values
        
        # Metadata columns (from first fold — they're categorical)
        for meta_col in ['regime', 'combiner_type']:
            if meta_col in decisions_list[0].columns:
                result[meta_col] = decisions_list[0][meta_col].values
        
        return result
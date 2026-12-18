# quant_ml/ensemble/combiner.py
import numpy as np
import pandas as pd
from dataclasses import dataclass
from typing import Dict, Optional


@dataclass
class EnsembleConfig:
    # Model weights in final score
    weight_filter: float = 0.35
    weight_ranker: float = 0.20
    weight_regressor: float = 0.20
    weight_meta: float = 0.25
    
    # Thresholds for actions
    min_ensemble_score: float = 0.55
    max_size_multiplier: float = 2.0
    min_size_multiplier: float = 0.25
    
    # Regime gating: skip trading in certain regimes
    block_regimes: tuple = ('volatile',)
    
    # Only apply meta-label if prob above
    meta_min_prob: float = 0.55


class EnsembleCombiner:
    """
    Combines predictions from all 5 models into:
      - final_signal: direction to take (long/short/none)
      - size_multiplier: how much to bet
      - confidence: ensemble confidence
    """
    
    def __init__(
        self, config: EnsembleConfig,
        model_filter, model_ranker, model_regressor,
        model_regime, model_meta,
    ):
        self.cfg = config
        self.filter = model_filter
        self.ranker = model_ranker
        self.regressor = model_regressor
        self.regime = model_regime
        self.meta = model_meta
    
    def predict(
        self, X: pd.DataFrame, primary_direction: np.ndarray,
    ) -> pd.DataFrame:
        """
        Returns DataFrame with per-signal decision.
        """
        n = len(X)
        
        # Individual model outputs
        p_win = self.filter.predict(X)                     # P(trade wins)
        rank_score = self.ranker.predict(X)                # ranking score
        r_pred = self.regressor.predict(X)                 # E[R-multiple]
        regime_probs = self.regime.predict(X)              # (n, n_regimes)
        regime_labels = np.array([
            self.regime.REGIMES[i] for i in regime_probs.argmax(axis=1)
        ])
        meta_prob = self.meta.predict_prob(X)              # P(primary correct)
        
        # Normalize each to [0, 1]
        rank_norm = self._rank_normalize(rank_score)
        r_norm = self._sigmoid(r_pred)
        regime_confidence = regime_probs.max(axis=1)
        
        # Combine with weights
        ensemble_score = (
            self.cfg.weight_filter * p_win +
            self.cfg.weight_ranker * rank_norm +
            self.cfg.weight_regressor * r_norm +
            self.cfg.weight_meta * meta_prob
        )
        
        # Regime gating: block trading in certain regimes
        blocked = np.isin(regime_labels, list(self.cfg.block_regimes))
        ensemble_score[blocked] = 0
        
        # Meta gate: require meta confidence
        meta_gate = meta_prob >= self.cfg.meta_min_prob
        
        # Final decision
        take = (ensemble_score >= self.cfg.min_ensemble_score) & meta_gate & ~blocked
        
        # Position size multiplier (0 to max)
        size_mult = np.where(
            take,
            np.clip(
                (ensemble_score - self.cfg.min_ensemble_score) /
                (1 - self.cfg.min_ensemble_score),
                self.cfg.min_size_multiplier, self.cfg.max_size_multiplier,
            ),
            0.0,
        )
        
        return pd.DataFrame({
            'primary_direction': primary_direction,
            'take_trade': take,
            'final_direction': np.where(take, primary_direction, 0),
            'size_multiplier': size_mult,
            'ensemble_score': ensemble_score,
            'p_win': p_win,
            'r_predicted': r_pred,
            'meta_prob': meta_prob,
            'regime': regime_labels,
            'regime_confidence': regime_confidence,
        }, index=X.index)
    
    @staticmethod
    def _rank_normalize(x: np.ndarray) -> np.ndarray:
        """Rank → [0, 1]."""
        from scipy.stats import rankdata
        if len(x) == 0:
            return x
        ranks = rankdata(x)
        return (ranks - 1) / max(len(ranks) - 1, 1)
    
    @staticmethod
    def _sigmoid(x: np.ndarray) -> np.ndarray:
        return 1 / (1 + np.exp(-x))
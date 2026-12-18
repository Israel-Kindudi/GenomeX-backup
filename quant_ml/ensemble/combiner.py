"""combiner.py — LGBM-only ensemble combiner."""
import numpy as np
import pandas as pd
from dataclasses import dataclass


@dataclass
class EnsembleConfig:
    weight_filter: float = 0.35
    weight_ranker: float = 0.20
    weight_regressor: float = 0.20
    weight_meta: float = 0.25
    min_ensemble_score: float = 0.55
    max_size_multiplier: float = 2.0
    min_size_multiplier: float = 0.25
    block_regimes: tuple = ("volatile",)
    meta_min_prob: float = 0.55


class EnsembleCombiner:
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

    def predict(self, X: pd.DataFrame, primary_direction: np.ndarray) -> pd.DataFrame:
        p_win = self.filter.predict(X)
        rank_score = self.ranker.predict(X)
        r_pred = self.regressor.predict(X)
        regime_probs = self.regime.predict(X)
        regime_labels = np.array([
            self.regime.REGIMES[i] for i in regime_probs.argmax(axis=1)
        ])
        meta_prob = self.meta.predict_prob(X)

        rank_norm = self._rank_norm(rank_score)
        r_norm = 1 / (1 + np.exp(-r_pred))
        regime_conf = regime_probs.max(axis=1)

        ensemble_score = (
            self.cfg.weight_filter * p_win +
            self.cfg.weight_ranker * rank_norm +
            self.cfg.weight_regressor * r_norm +
            self.cfg.weight_meta * meta_prob
        )

        blocked = np.isin(regime_labels, list(self.cfg.block_regimes))
        ensemble_score[blocked] = 0

        meta_gate = meta_prob >= self.cfg.meta_min_prob
        take = (ensemble_score >= self.cfg.min_ensemble_score) & meta_gate & ~blocked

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
            "primary_direction": primary_direction,
            "take_trade": take,
            "final_direction": np.where(take, primary_direction, 0),
            "size_multiplier": size_mult,
            "ensemble_score": ensemble_score,
            "p_win": p_win,
            "r_predicted": r_pred,
            "meta_prob": meta_prob,
            "regime": regime_labels,
            "regime_confidence": regime_conf,
        }, index=X.index)

    @staticmethod
    def _rank_norm(x):
        from scipy.stats import rankdata
        if len(x) == 0:
            return x
        ranks = rankdata(x)
        return (ranks - 1) / max(len(ranks) - 1, 1)
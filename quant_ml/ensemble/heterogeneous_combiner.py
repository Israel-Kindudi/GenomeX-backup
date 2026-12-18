"""heterogeneous_combiner.py — LGBM + SVM combiner with agreement sizing."""
import numpy as np
import pandas as pd
from dataclasses import dataclass


@dataclass
class HeterogeneousEnsembleConfig:
    weight_lgbm_filter: float = 0.20
    weight_svm_filter: float = 0.10
    weight_ranker: float = 0.20
    weight_regressor: float = 0.20
    weight_meta: float = 0.15
    weight_regime_lgbm: float = 0.10
    weight_regime_svm: float = 0.05
    min_ensemble_score: float = 0.55
    meta_min_prob: float = 0.55
    block_regimes: tuple = ("volatile",)
    disagreement_penalty: float = 0.5


class HeterogeneousCombiner:
    def __init__(
        self, config: HeterogeneousEnsembleConfig,
        lgbm_filter, svm_filter, ranker, regressor,
        lgbm_regime, svm_regime, meta,
    ):
        self.cfg = config
        self.lgbm_filter = lgbm_filter
        self.svm_filter = svm_filter
        self.ranker = ranker
        self.regressor = regressor
        self.lgbm_regime = lgbm_regime
        self.svm_regime = svm_regime
        self.meta = meta

    def predict(self, X: pd.DataFrame, primary_direction: np.ndarray) -> pd.DataFrame:
        p_lgbm = self.lgbm_filter.predict(X)
        p_svm = self.svm_filter.predict(X) if self.svm_filter else p_lgbm
        rank_score = self.ranker.predict(X)
        r_pred = self.regressor.predict(X)
        meta_prob = self.meta.predict_prob(X)

        regime_probs_lgbm = self.lgbm_regime.predict(X)
        if self.svm_regime is not None:
            regime_probs_svm = self.svm_regime.predict(X)
        else:
            regime_probs_svm = regime_probs_lgbm

        tot_w = self.cfg.weight_regime_lgbm + self.cfg.weight_regime_svm
        regime_probs = (
            self.cfg.weight_regime_lgbm * regime_probs_lgbm +
            self.cfg.weight_regime_svm * regime_probs_svm
        ) / tot_w
        regime_labels = np.array([
            self.lgbm_regime.REGIMES[i] for i in regime_probs.argmax(axis=1)
        ])

        filter_disagreement = np.abs(p_lgbm - p_svm)
        regime_disagreement = np.abs(regime_probs_lgbm - regime_probs_svm).sum(axis=1) / 2
        agreement = (1 - filter_disagreement) * (1 - regime_disagreement)

        rank_norm = self._rank_norm(rank_score)
        r_norm = 1 / (1 + np.exp(-r_pred))

        ensemble_score = (
            self.cfg.weight_lgbm_filter * p_lgbm +
            self.cfg.weight_svm_filter * p_svm +
            self.cfg.weight_ranker * rank_norm +
            self.cfg.weight_regressor * r_norm +
            self.cfg.weight_meta * meta_prob
        )

        blocked = np.isin(regime_labels, list(self.cfg.block_regimes))
        ensemble_score[blocked] = 0

        meta_gate = meta_prob >= self.cfg.meta_min_prob
        take = (ensemble_score >= self.cfg.min_ensemble_score) & meta_gate & ~blocked

        base_size = np.where(
            take,
            np.clip(
                (ensemble_score - self.cfg.min_ensemble_score) /
                (1 - self.cfg.min_ensemble_score),
                0.25, 2.0,
            ),
            0.0,
        )
        size_mult = base_size * (1 - self.cfg.disagreement_penalty * filter_disagreement)

        return pd.DataFrame({
            "primary_direction": primary_direction,
            "take_trade": take,
            "final_direction": np.where(take, primary_direction, 0),
            "size_multiplier": size_mult,
            "ensemble_score": ensemble_score,
            "p_lgbm": p_lgbm,
            "p_svm": p_svm,
            "filter_agreement": agreement,
            "regime": regime_labels,
            "meta_prob": meta_prob,
            "r_predicted": r_pred,
        }, index=X.index)

    @staticmethod
    def _rank_norm(x):
        from scipy.stats import rankdata
        if len(x) == 0:
            return x
        ranks = rankdata(x)
        return (ranks - 1) / max(len(ranks) - 1, 1)
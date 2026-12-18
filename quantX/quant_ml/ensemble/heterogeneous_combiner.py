import numpy as np
import pandas as pd
from dataclasses import dataclass

from .combiner import EnsembleConfig


@dataclass
class HeterogeneousEnsembleConfig(EnsembleConfig):
    min_filter_agreement: float = 0.25


class HeterogeneousCombiner:
    """Combine LightGBM and SVM filter/regime predictions with shared models."""

    def __init__(
        self,
        config: HeterogeneousEnsembleConfig,
        lgbm_filter,
        svm_filter,
        ranker,
        regressor,
        lgbm_regime,
        svm_regime,
        meta,
    ):
        self.cfg = config
        self.lgbm_filter = lgbm_filter
        self.svm_filter = svm_filter
        self.ranker = ranker
        self.regressor = regressor
        self.lgbm_regime = lgbm_regime
        self.svm_regime = svm_regime
        self.meta = meta

    def predict(
        self, X: pd.DataFrame, primary_direction: np.ndarray,
    ) -> pd.DataFrame:
        p_lgbm = np.asarray(self.lgbm_filter.predict(X), dtype=float)
        p_svm = np.asarray(self.svm_filter.predict(X), dtype=float)
        p_win = (p_lgbm + p_svm) / 2
        filter_agreement = 1 - np.abs(p_lgbm - p_svm)

        rank_score = np.asarray(self.ranker.predict(X), dtype=float)
        r_pred = np.asarray(self.regressor.predict(X), dtype=float)
        meta_prob = np.asarray(self.meta.predict_prob(X), dtype=float)

        regime_lgbm = np.asarray(self.lgbm_regime.predict(X), dtype=float)
        regime_svm_raw = np.asarray(self.svm_regime.predict(X), dtype=float)
        svm_classes = np.asarray(self.svm_regime.model.classes_, dtype=int)
        if regime_svm_raw.shape[1] != len(svm_classes):
            raise ValueError("SVM regime probabilities do not match model classes")
        regime_svm = np.zeros_like(regime_lgbm)
        if np.any((svm_classes < 0) | (svm_classes >= regime_svm.shape[1])):
            raise ValueError("SVM regime model contains an unknown regime class")
        regime_svm[:, svm_classes] = regime_svm_raw
        regime_probs = (regime_lgbm + regime_svm) / 2
        regime_labels = np.asarray(self.lgbm_regime.REGIMES)[
            regime_probs.argmax(axis=1)
        ]
        regime_confidence = regime_probs.max(axis=1)

        ranks = pd.Series(rank_score).rank(method="average").to_numpy()
        rank_norm = (ranks - 1) / max(len(ranks) - 1, 1)
        r_norm = 1 / (1 + np.exp(-np.clip(r_pred, -60, 60)))

        ensemble_score = (
            self.cfg.weight_filter * p_win
            + self.cfg.weight_ranker * rank_norm
            + self.cfg.weight_regressor * r_norm
            + self.cfg.weight_meta * meta_prob
        )
        blocked = np.isin(regime_labels, list(self.cfg.block_regimes))
        ensemble_score[blocked] = 0
        take = (
            (ensemble_score >= self.cfg.min_ensemble_score)
            & (meta_prob >= self.cfg.meta_min_prob)
            & (filter_agreement >= self.cfg.min_filter_agreement)
            & ~blocked
        )
        size_multiplier = np.where(
            take,
            np.clip(
                (ensemble_score - self.cfg.min_ensemble_score)
                / (1 - self.cfg.min_ensemble_score),
                self.cfg.min_size_multiplier,
                self.cfg.max_size_multiplier,
            ),
            0.0,
        )

        return pd.DataFrame({
            "primary_direction": primary_direction,
            "take_trade": take,
            "final_direction": np.where(take, primary_direction, 0),
            "size_multiplier": size_multiplier,
            "ensemble_score": ensemble_score,
            "p_win": p_win,
            "p_lgbm": p_lgbm,
            "p_svm": p_svm,
            "filter_agreement": filter_agreement,
            "r_predicted": r_pred,
            "meta_prob": meta_prob,
            "regime": regime_labels,
            "regime_confidence": regime_confidence,
            "combiner_type": "heterogeneous",
        }, index=X.index)

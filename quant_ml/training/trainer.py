"""trainer.py — Walk-forward orchestrator."""
import numpy as np
import pandas as pd
import pickle
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Dict, List, Optional


@dataclass
class TrainingReport:
    fold: int
    train_size: int
    test_size: int
    filter_auc: float
    ranker_ic: float
    regressor_ic: float
    regime_acc: float
    meta_auc: float
    ensemble_edge: float
    svm_filter_auc: Optional[float] = None
    svm_regime_acc: Optional[float] = None
    agreement_mean: Optional[float] = None
    combiner_type: str = "lgbm_only"


class MLTrainer:
    def __init__(
        self,
        strategy_names: List[str],
        labeling_config=None,
        ensemble_config=None,
        n_splits: int = 5,
        model_params: Optional[Dict] = None,
        use_svm: bool = True,
        barrier_config=None,
    ):
        from quant_ml.data.dataset_builder import LabelingConfig
        self.strategy_names = strategy_names
        self.labeling = labeling_config or LabelingConfig()
        if barrier_config is not None:
            self.labeling.barrier = barrier_config
        self.ensemble_cfg = ensemble_config
        self.n_splits = n_splits
        self.model_params = model_params or {}
        self.use_svm = use_svm
        self.fold_models: List[Dict] = []
        self.reports: List[TrainingReport] = []
        self.combiner_type = "heterogeneous" if use_svm else "lgbm_only"

    def train(self, df: pd.DataFrame) -> List[TrainingReport]:
        from quant_ml.data.dataset_builder import DatasetBuilder
        from quant_ml.data.feature_pipeline import FeaturePipeline
        from quant_ml.data.splits import PurgedWalkForwardSplitter
        from quant_ml.models.regime import RegimeClassifier

        print("[MLTrainer] Building dataset...")
        builder = DatasetBuilder(self.labeling)
        dataset = builder.build(df, self.strategy_names)

        if len(dataset) < 200:
            raise ValueError(f"Too few signals: {len(dataset)}")

        print(f"[MLTrainer] Dataset: {len(dataset)} signals")

        print("[MLTrainer] Extracting features...")
        fp = FeaturePipeline(df)
        X_all = pd.DataFrame([
            fp.extract(row["timestamp"], row["strategy"], row["direction"])
            for _, row in dataset.iterrows()
        ], index=dataset.index).fillna(0)

        regime_labels = RegimeClassifier.build_regime_labels(df)
        dataset["regime_forward"] = dataset["timestamp"].map(regime_labels)

        splitter = PurgedWalkForwardSplitter(
            n_splits=self.n_splits,
            embargo_bars=self.labeling.horizon_bars * 2,
            horizon_bars=self.labeling.horizon_bars,
        )

        for fold, (train_idx, test_idx) in enumerate(splitter.split(dataset)):
            print(f"\n[Fold {fold + 1}/{self.n_splits}]")
            report = self._train_fold(dataset, X_all, train_idx, test_idx, splitter)
            self.reports.append(report)

        return self.reports

    def _train_fold(self, dataset, X_all, train_idx, test_idx, splitter):
        from quant_ml.models.filter import SignalFilter
        from quant_ml.models.ranker import SignalRanker
        from quant_ml.models.regressor import RMultipleRegressor
        from quant_ml.models.regime import RegimeClassifier
        from quant_ml.models.meta import MetaLabeler
        from quant_ml.ensemble.combiner import EnsembleCombiner, EnsembleConfig

        ds_train = dataset.iloc[train_idx]
        ds_test = dataset.iloc[test_idx]
        X_train = X_all.iloc[train_idx].fillna(0)
        X_test = X_all.iloc[test_idx].fillna(0)

        y_train_r = ds_train["r_multiple"].values
        y_test_r = ds_test["r_multiple"].values
        y_train_win = ds_train["net_pnl_pct"].values
        y_test_win = ds_test["net_pnl_pct"].values

        barrier_w = ds_train["sample_weight"].values if "sample_weight" in ds_train else np.ones(len(ds_train))
        uniqueness = splitter.get_sample_weights(dataset, train_idx)
        w_train = barrier_w * uniqueness

        # LightGBM filter
        m_filter = SignalFilter(self.model_params.get("filter"))
        m_filter.fit(X_train, y_train_win, sample_weight=w_train,
                     valid_X=X_test, valid_y_pnl=y_test_win)
        score_filter = m_filter.score(X_test, y_test_win)

        # SVM filter
        m_svm_filter = None
        svm_auc = None
        if self.use_svm:
            try:
                from quant_ml.models.svm_filter import SVMSignalFilter
                m_svm_filter = SVMSignalFilter()
                m_svm_filter.fit(X_train, y_train_win, sample_weight=w_train,
                                 valid_X=X_test, valid_y_pnl=y_test_win)
                svm_auc = m_svm_filter.score(X_test, y_test_win).metrics.get("auc", 0)
            except Exception as e:
                print(f"  ⚠ SVM filter failed: {e}")

        # Ranker
        m_ranker = SignalRanker(self.model_params.get("ranker"))
        m_ranker.fit(X_train, y_train_r, ds_train["timestamp"].values,
                     sample_weight=w_train,
                     valid_data=(X_test, y_test_r, ds_test["timestamp"].values))
        score_ranker = m_ranker.score(X_test, y_test_r)

        # Regressor
        m_reg = RMultipleRegressor(self.model_params.get("regressor"))
        m_reg.fit(X_train, y_train_r, sample_weight=w_train,
                  valid_X=X_test, valid_y=y_test_r)
        score_reg = m_reg.score(X_test, y_test_r)

        # Regime
        m_regime = RegimeClassifier(self.model_params.get("regime"))
        m_regime.fit(X_train, ds_train["regime_forward"].values,
                     sample_weight=w_train,
                     valid_data=(X_test, ds_test["regime_forward"].values))
        score_regime = m_regime.score(X_test, ds_test["regime_forward"].values)

        m_svm_regime = None
        svm_regime_acc = None
        if self.use_svm:
            try:
                from quant_ml.models.svm_regime import SVMRegimeClassifier
                m_svm_regime = SVMRegimeClassifier()
                m_svm_regime.fit(X_train, ds_train["regime_forward"].values,
                                 sample_weight=w_train)
                svm_regime_acc = m_svm_regime.score(X_test, ds_test["regime_forward"].values).metrics.get("accuracy", 0)
            except Exception as e:
                print(f"  ⚠ SVM regime failed: {e}")

        # Meta
        m_meta = MetaLabeler(self.model_params.get("meta"))
        signed_r_test = ds_test["direction"].values * y_test_r
        m_meta.fit(X_train, ds_train["direction"].values, y_train_r,
                   sample_weight=w_train,
                   valid_data=(X_test, signed_r_test))
        score_meta = m_meta.score(X_test, ds_test["direction"].values, y_test_r)

        # Combiner
        if self.use_svm and m_svm_filter is not None and m_svm_regime is not None:
            try:
                from quant_ml.ensemble.heterogeneous_combiner import (
                    HeterogeneousCombiner, HeterogeneousEnsembleConfig,
                )
                cfg = HeterogeneousEnsembleConfig()
                combiner = HeterogeneousCombiner(
                    cfg, m_filter, m_svm_filter, m_ranker, m_reg,
                    m_regime, m_svm_regime, m_meta,
                )
                combiner_type = "heterogeneous"
            except Exception as e:
                print(f"  ⚠ Heterogeneous combiner failed: {e}")
                cfg = EnsembleConfig()
                combiner = EnsembleCombiner(cfg, m_filter, m_ranker, m_reg, m_regime, m_meta)
                combiner_type = "lgbm_only"
        else:
            cfg = EnsembleConfig()
            combiner = EnsembleCombiner(cfg, m_filter, m_ranker, m_reg, m_regime, m_meta)
            combiner_type = "lgbm_only"

        decisions = combiner.predict(X_test, ds_test["direction"].values)
        taken = decisions["take_trade"].values
        realized_signed_r = ds_test["direction"].values * y_test_r

        if taken.sum() > 0:
            mean_r = float(realized_signed_r[taken].mean())
            win_rate = float((realized_signed_r[taken] > 0).mean())
            edge = mean_r - float(realized_signed_r.mean())
        else:
            mean_r = win_rate = edge = 0.0

        agreement = (
            float(decisions["filter_agreement"].mean())
            if "filter_agreement" in decisions.columns else 1.0
        )

        print(f"  Taken: {taken.sum()}/{len(taken)} | "
              f"Mean R: {mean_r:+.3f} | Win: {win_rate:.1%} | Edge: {edge:+.3f}")

        self.fold_models.append({
            "filter": m_filter,
            "svm_filter": m_svm_filter,
            "ranker": m_ranker,
            "regressor": m_reg,
            "regime": m_regime,
            "svm_regime": m_svm_regime,
            "meta": m_meta,
            "combiner": combiner,
            "combiner_type": combiner_type,
        })

        return TrainingReport(
            fold=len(self.reports),
            train_size=len(train_idx),
            test_size=len(test_idx),
            filter_auc=score_filter.metrics.get("auc", 0),
            ranker_ic=score_ranker.metrics.get("spearman_ic", 0),
            regressor_ic=score_reg.metrics.get("spearman_ic", 0),
            regime_acc=score_regime.metrics.get("accuracy", 0),
            meta_auc=score_meta.metrics.get("auc", 0),
            ensemble_edge=edge,
            svm_filter_auc=svm_auc,
            svm_regime_acc=svm_regime_acc,
            agreement_mean=agreement,
            combiner_type=combiner_type,
        )

    def save(self, path: str):
        p = Path(path)
        p.mkdir(parents=True, exist_ok=True)
        with open(p / "fold_models.pkl", "wb") as f:
            pickle.dump(self.fold_models, f, protocol=pickle.HIGHEST_PROTOCOL)
        with open(p / "reports.pkl", "wb") as f:
            pickle.dump([asdict(r) for r in self.reports], f)
        import json
        with open(p / "metadata.json", "w") as f:
            json.dump({
                "combiner_type": self.combiner_type,
                "use_svm": self.use_svm,
                "n_splits": self.n_splits,
                "strategies": self.strategy_names,
            }, f, indent=2)
        print(f"[MLTrainer] Saved to {p}")

    @classmethod
    def load(cls, path: str):
        p = Path(path)
        with open(p / "fold_models.pkl", "rb") as f:
            fold_models = pickle.load(f)
        instance = cls.__new__(cls)
        instance.fold_models = fold_models
        instance.combiner_type = "lgbm_only"
        if fold_models:
            instance.combiner_type = fold_models[0].get("combiner_type", "lgbm_only")
        instance.use_svm = instance.combiner_type == "heterogeneous"
        return instance
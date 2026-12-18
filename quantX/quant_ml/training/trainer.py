# quant_ml/training/trainer.py
import numpy as np
import pandas as pd
import pickle
from pathlib import Path
from dataclasses import dataclass, asdict, field
from typing import Dict, List, Optional

from ..data.dataset_builder import DatasetBuilder, LabelingConfig
from ..data.feature_pipeline import FeaturePipeline
from ..data.splits import PurgedWalkForwardSplitter
from ..models.filter import SignalFilter
from ..models.ranker import SignalRanker
from ..models.regressor import RMultipleRegressor
from ..models.regime import RegimeClassifier
from ..models.meta import MetaLabeler
from ..ensemble.combiner import EnsembleCombiner, EnsembleConfig

# NEW imports
from ..data.triple_barrier import BarrierConfig
from ..models.svm_filter import SVMSignalFilter
from ..models.svm_regime import SVMRegimeClassifier
from ..ensemble.heterogeneous_combiner import (
    HeterogeneousCombiner, HeterogeneousEnsembleConfig,
)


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
    # NEW diagnostics
    svm_filter_auc: Optional[float] = None
    svm_regime_acc: Optional[float] = None
    agreement_mean: Optional[float] = None
    combiner_type: str = "lgbm_only"


class MLTrainer:
    """
    Walk-forward training.
    
    Config options:
      - use_svm (bool): train SVM variants alongside LightGBM.
      - barrier_config (BarrierConfig): controls triple-barrier labeling.
      - ensemble_mode: 'lgbm_only' | 'heterogeneous'
    """
    
    def __init__(
        self,
        strategy_names: List[str],
        labeling_config: LabelingConfig = None,
        ensemble_config = None,
        n_splits: int = 5,
        model_params: Optional[Dict] = None,
        use_svm: bool = True,
        barrier_config: Optional[BarrierConfig] = None,
    ):
        self.strategy_names = strategy_names
        
        # Compose labeling config
        if labeling_config is None:
            labeling_config = LabelingConfig()
        if barrier_config is not None:
            labeling_config.barrier = barrier_config
        self.labeling = labeling_config
        
        # Ensemble config dispatch
        if ensemble_config is None:
            if use_svm:
                ensemble_config = HeterogeneousEnsembleConfig()
            else:
                ensemble_config = EnsembleConfig()
        self.ensemble_cfg = ensemble_config
        
        self.n_splits = n_splits
        self.use_svm = use_svm
        self.model_params = model_params or {}
        self.fold_models: List[Dict] = []
        self.reports: List[TrainingReport] = []
        self.combiner_type = "heterogeneous" if use_svm else "lgbm_only"
    
    def train(self, df: pd.DataFrame) -> List[TrainingReport]:
        # 1. Build dataset with proper triple barrier
        print("[MLTrainer] Building meta-dataset (triple-barrier)...")
        builder = DatasetBuilder(self.labeling)
        dataset = builder.build(df, self.strategy_names)
        
        if len(dataset) < 500:
            raise ValueError(f"Too few signals: {len(dataset)}")
        
        print(f"[MLTrainer] Dataset: {len(dataset)} signals, "
              f"barrier distribution: "
              f"{dataset['barrier_name'].value_counts().to_dict()}")
        
        # 2. Features
        print("[MLTrainer] Computing features...")
        fp = FeaturePipeline(df)
        X_all = pd.DataFrame([
            fp.extract(row['timestamp'], row['strategy'], row['direction'])
            for _, row in dataset.iterrows()
        ], index=dataset.index)
        
        # 3. Regime labels for Model D
        regime_labels = RegimeClassifier.build_regime_labels(df)
        dataset['regime_forward'] = dataset['timestamp'].map(regime_labels)
        
        # 4. Walk-forward
        splitter = PurgedWalkForwardSplitter(
            n_splits=self.n_splits,
            embargo_bars=self.labeling.horizon_bars * 2,
            horizon_bars=self.labeling.horizon_bars,
        )
        
        for fold, (train_idx, test_idx) in enumerate(splitter.split(dataset)):
            print(f"\n[MLTrainer] === Fold {fold + 1}/{self.n_splits} "
                  f"({self.combiner_type}) ===")
            report = self._train_fold(
                dataset, X_all, train_idx, test_idx, splitter
            )
            self.reports.append(report)
        
        return self.reports
    
    def _train_fold(self, dataset, X_all, train_idx, test_idx, splitter):
        ds_train = dataset.iloc[train_idx]
        ds_test = dataset.iloc[test_idx]
        X_train = X_all.iloc[train_idx].fillna(0)
        X_test = X_all.iloc[test_idx].fillna(0)
        
        y_train_r = ds_train['r_multiple'].values
        y_test_r = ds_test['r_multiple'].values
        y_train_win = ds_train['net_pnl_pct'].values if 'net_pnl_pct' in ds_train else y_train_r
        y_test_win = ds_test['net_pnl_pct'].values if 'net_pnl_pct' in ds_test else y_test_r
        
        # Sample weights: triple-barrier time-decay × uniqueness
        barrier_weights = ds_train['sample_weight'].values
        uniqueness = splitter.get_sample_weights(dataset, train_idx)
        w_train = barrier_weights * uniqueness
        
        # === Model A: LightGBM Filter ===
        print("  Training SignalFilter (LGBM)...")
        m_lgbm_filter = SignalFilter(self.model_params.get('filter'))
        m_lgbm_filter.fit(X_train, y_train_win, sample_weight=w_train,
                          valid_X=X_test, valid_y_pnl=y_test_win)
        score_lgbm = m_lgbm_filter.score(X_test, y_test_win)
        
        # === Model A': SVM Filter ===
        m_svm_filter = None
        score_svm = None
        if self.use_svm:
            print("  Training SignalFilter (SVM)...")
            m_svm_filter = SVMSignalFilter(self.model_params.get('svm_filter'))
            m_svm_filter.fit(X_train, y_train_win, sample_weight=w_train,
                             valid_X=X_test, valid_y_pnl=y_test_win)
            score_svm = m_svm_filter.score(X_test, y_test_win)
        
        # === Model B: Ranker ===
        print("  Training SignalRanker...")
        m_ranker = SignalRanker(self.model_params.get('ranker'))
        m_ranker.fit(X_train, y_train_r, ds_train['timestamp'].values,
                     sample_weight=w_train,
                     valid_data=(X_test, y_test_r, ds_test['timestamp'].values))
        score_ranker = m_ranker.score(X_test, y_test_r, ds_test['timestamp'].values)
        
        # === Model C: Regressor ===
        print("  Training RMultipleRegressor...")
        m_reg = RMultipleRegressor(self.model_params.get('regressor'))
        m_reg.fit(X_train, y_train_r, sample_weight=w_train,
                  valid_X=X_test, valid_y=y_test_r)
        score_reg = m_reg.score(X_test, y_test_r)
        
        # === Model D: Regime (LGBM) ===
        print("  Training RegimeClassifier (LGBM)...")
        m_lgbm_regime = RegimeClassifier(self.model_params.get('regime'))
        m_lgbm_regime.fit(X_train, ds_train['regime_forward'].values,
                          sample_weight=w_train,
                          valid_data=(X_test, ds_test['regime_forward'].values))
        score_regime = m_lgbm_regime.score(X_test, ds_test['regime_forward'].values)
        
        # === Model D': Regime (SVM) ===
        m_svm_regime = None
        score_svm_regime = None
        if self.use_svm:
            print("  Training RegimeClassifier (SVM)...")
            m_svm_regime = SVMRegimeClassifier(self.model_params.get('svm_regime'))
            m_svm_regime.fit(X_train, ds_train['regime_forward'].values,
                             sample_weight=w_train)
            score_svm_regime = m_svm_regime.score(X_test, ds_test['regime_forward'].values)
        
        # === Model E: Meta-Labeler ===
        print("  Training MetaLabeler...")
        m_meta = MetaLabeler(self.model_params.get('meta'))
        signed_r_test = ds_test['direction'].values * y_test_r
        m_meta.fit(X_train, ds_train['direction'].values, y_train_r,
                   sample_weight=w_train,
                   valid_data=(X_test, signed_r_test))
        score_meta = m_meta.score(X_test, ds_test['direction'].values, y_test_r)
        
        # === Combiner ===
        print(f"  Building {self.combiner_type} combiner...")
        if self.use_svm:
            combiner = HeterogeneousCombiner(
                self.ensemble_cfg,
                m_lgbm_filter, m_svm_filter,
                m_ranker, m_reg, m_lgbm_regime, m_svm_regime, m_meta,
            )
        else:
            combiner = EnsembleCombiner(
                self.ensemble_cfg,
                m_lgbm_filter, m_ranker, m_reg, m_lgbm_regime, m_meta,
            )
        
        # === Evaluate ===
        decisions = combiner.predict(X_test, ds_test['direction'].values)
        taken = decisions['take_trade'].values
        realized_signed_r = ds_test['direction'].values * y_test_r
        
        if taken.sum() > 0:
            mean_r = realized_signed_r[taken].mean()
            win_rate = (realized_signed_r[taken] > 0).mean()
            edge = mean_r - realized_signed_r.mean()
        else:
            mean_r = win_rate = edge = 0.0
        
        agreement = (decisions['filter_agreement'].mean()
                     if 'filter_agreement' in decisions.columns else 1.0)
        
        print(f"    Taken: {taken.sum()}/{len(taken)} | "
              f"Mean R: {mean_r:.3f} | Win: {win_rate:.2%} | "
              f"Edge: {edge:+.3f} | Agreement: {agreement:.2%}")
        
        # Store fold
        fold_data = {
            'filter': m_lgbm_filter,
            'svm_filter': m_svm_filter,
            'ranker': m_ranker,
            'regressor': m_reg,
            'regime': m_lgbm_regime,
            'svm_regime': m_svm_regime,
            'meta': m_meta,
            'combiner': combiner,
            'combiner_type': self.combiner_type,
        }
        self.fold_models.append(fold_data)
        
        return TrainingReport(
            fold=len(self.reports),
            train_size=len(train_idx),
            test_size=len(test_idx),
            filter_auc=score_lgbm.metrics.get('auc', 0),
            ranker_ic=score_ranker.metrics.get('spearman_ic', 0),
            regressor_ic=score_reg.metrics.get('spearman_ic', 0),
            regime_acc=score_regime.metrics.get('accuracy', 0),
            meta_auc=score_meta.metrics.get('auc', 0),
            ensemble_edge=edge,
            svm_filter_auc=score_svm.metrics.get('auc', 0) if score_svm else None,
            svm_regime_acc=(score_svm_regime.metrics.get('accuracy', 0)
                            if score_svm_regime else None),
            agreement_mean=agreement,
            combiner_type=self.combiner_type,
        )
    
    def save(self, path: str):
        path = Path(path)
        path.mkdir(parents=True, exist_ok=True)
        
        with open(path / 'fold_models.pkl', 'wb') as f:
            pickle.dump(self.fold_models, f)
        with open(path / 'reports.pkl', 'wb') as f:
            pickle.dump([asdict(r) for r in self.reports], f)
        with open(path / 'metadata.json', 'w') as f:
            import json
            json.dump({
                'combiner_type': self.combiner_type,
                'use_svm': self.use_svm,
                'n_splits': self.n_splits,
                'barrier_config': asdict(self.labeling.barrier)
                    if self.labeling.barrier else None,
                'strategies': self.strategy_names,
            }, f, indent=2)
        
        print(f"[MLTrainer] Saved to {path}")
    
    @classmethod
    def load(cls, path: str):
        """Load models + metadata. Handles old format gracefully."""
        path = Path(path)
        with open(path / 'fold_models.pkl', 'rb') as f:
            fold_models = pickle.load(f)
        
        metadata = {}
        meta_path = path / 'metadata.json'
        if meta_path.exists():
            import json
            with open(meta_path) as f:
                metadata = json.load(f)
        
        instance = cls.__new__(cls)
        instance.fold_models = fold_models
        instance.combiner_type = metadata.get('combiner_type',
            fold_models[0].get('combiner_type', 'lgbm_only') if fold_models else 'lgbm_only')
        instance.use_svm = metadata.get('use_svm', instance.combiner_type == 'heterogeneous')
        return instance
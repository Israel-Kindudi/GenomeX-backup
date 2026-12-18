# quant_ml/training/trainer_hetero.py
from ..models.svm_filter import SVMSignalFilter
from ..models.svm_regime import SVMRegimeClassifier
from ..ensemble.heterogeneous_combiner import (
    HeterogeneousCombiner, HeterogeneousEnsembleConfig
)


class HeterogeneousTrainer:
    """
    Trains BOTH LightGBM and SVM variants for filter + regime models.
    Combiner uses agreement/disagreement as a signal.
    """
    
    def __init__(
        self, strategy_names, barrier_config, ensemble_config,
        n_splits=5, use_svm=True,
    ):
        self.strategy_names = strategy_names
        self.barrier = barrier_config
        self.ensemble_cfg = ensemble_config
        self.n_splits = n_splits
        self.use_svm = use_svm
        self.fold_models = []
    
    def train(self, df: pd.DataFrame):
        from ..data.triple_barrier import EnhancedDatasetBuilder
        
        # Build dataset with PROPER triple barrier
        builder = EnhancedDatasetBuilder(self.barrier)
        dataset = builder.build(df, self.strategy_names)
        
        # Features
        from ..data.feature_pipeline import FeaturePipeline
        fp = FeaturePipeline(df)
        X_all = pd.DataFrame([
            fp.extract(row['timestamp'], row['strategy'], row['direction'])
            for _, row in dataset.iterrows()
        ], index=dataset.index)
        
        # Regime labels
        from ..models.regime import RegimeClassifier
        regime_labels = RegimeClassifier.build_regime_labels(df)
        dataset['regime_forward'] = dataset['timestamp'].map(regime_labels)
        
        # Walk-forward
        from ..data.splits import PurgedWalkForwardSplitter
        splitter = PurgedWalkForwardSplitter(
            n_splits=self.n_splits,
            embargo_bars=self.barrier.horizon_bars * 2,
            horizon_bars=self.barrier.horizon_bars,
        )
        
        for fold, (train_idx, test_idx) in enumerate(splitter.split(dataset)):
            self._train_fold(dataset, X_all, train_idx, test_idx, splitter)
        
        return self.fold_models
    
    def _train_fold(self, dataset, X_all, train_idx, test_idx, splitter):
        from ..models.filter import SignalFilter
        from ..models.ranker import SignalRanker
        from ..models.regressor import RMultipleRegressor
        from ..models.regime import RegimeClassifier
        from ..models.meta import MetaLabeler
        
        ds_train = dataset.iloc[train_idx]
        ds_test = dataset.iloc[test_idx]
        X_train = X_all.iloc[train_idx].fillna(0)
        X_test = X_all.iloc[test_idx].fillna(0)
        
        y_train_r = ds_train['r_multiple'].values
        y_test_r = ds_test['r_multiple'].values
        y_train_win = ds_train['r_multiple'].values  # use R, not pnl_pct
        y_test_win = ds_test['r_multiple'].values
        
        # Sample weights — now includes time-decay from triple barrier
        w_train = ds_train['sample_weight'].values
        # Combine with uniqueness weight
        uniqueness = splitter.get_sample_weights(dataset, train_idx)
        w_train = w_train * uniqueness
        
        # === LightGBM filter ===
        lgbm_filter = SignalFilter()
        lgbm_filter.fit(X_train, y_train_win, sample_weight=w_train,
                        valid_X=X_test, valid_y_pnl=y_test_win)
        
        # === SVM filter (optional) ===
        svm_filter = None
        if self.use_svm:
            svm_filter = SVMSignalFilter()
            svm_filter.fit(X_train, y_train_win, sample_weight=w_train,
                           valid_X=X_test, valid_y_pnl=y_test_win)
        
        # === Ranker ===
        ranker = SignalRanker()
        ranker.fit(X_train, y_train_r, ds_train['timestamp'].values,
                   sample_weight=w_train,
                   valid_data=(X_test, y_test_r, ds_test['timestamp'].values))
        
        # === Regressor ===
        regressor = RMultipleRegressor()
        regressor.fit(X_train, y_train_r, sample_weight=w_train,
                      valid_X=X_test, valid_y=y_test_r)
        
        # === Regime: LGBM + SVM ===
        lgbm_regime = RegimeClassifier()
        lgbm_regime.fit(X_train, ds_train['regime_forward'].values,
                        sample_weight=w_train,
                        valid_data=(X_test, ds_test['regime_forward'].values))
        
        svm_regime = None
        if self.use_svm:
            svm_regime = SVMRegimeClassifier()
            svm_regime.fit(X_train, ds_train['regime_forward'].values,
                           sample_weight=w_train)
        
        # === Meta-labeler ===
        meta = MetaLabeler()
        signed_r_test = ds_test['direction'].values * y_test_r
        meta.fit(X_train, ds_train['direction'].values, y_train_r,
                 sample_weight=w_train,
                 valid_data=(X_test, signed_r_test))
        
        # === Combiner ===
        if self.use_svm:
            combiner = HeterogeneousCombiner(
                self.ensemble_cfg, lgbm_filter, svm_filter, ranker, regressor,
                lgbm_regime, svm_regime, meta,
            )
        else:
            from ..ensemble.combiner import EnsembleCombiner
            combiner = EnsembleCombiner(
                self.ensemble_cfg, lgbm_filter, ranker, regressor,
                lgbm_regime, meta,
            )
        
        # Evaluate
        decisions = combiner.predict(X_test, ds_test['direction'].values)
        taken = decisions['take_trade'].values
        realized_signed_r = ds_test['direction'].values * y_test_r
        
        if taken.sum() > 0:
            mean_r = realized_signed_r[taken].mean()
            win_rate = (realized_signed_r[taken] > 0).mean()
            edge = mean_r - realized_signed_r.mean()
            # SVM/LGBM agreement diagnostic
            agreement = decisions['filter_agreement'].mean() if 'filter_agreement' in decisions else 1.0
        else:
            mean_r = win_rate = edge = agreement = 0.0
        
        print(f"[Fold] Taken {taken.sum()}/{len(taken)} | "
              f"Mean R {mean_r:.3f} | "
              f"Win {win_rate:.2%} | "
              f"Edge {edge:+.3f} | "
              f"Agreement {agreement:.2%}")
        
        self.fold_models.append({
            'lgbm_filter': lgbm_filter,
            'svm_filter': svm_filter,
            'ranker': ranker,
            'regressor': regressor,
            'lgbm_regime': lgbm_regime,
            'svm_regime': svm_regime,
            'meta': meta,
            'combiner': combiner,
        })
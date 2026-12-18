# tests/test_integration.py
import pandas as pd
import numpy as np
from quant_ml.data.dataset_builder import DatasetBuilder, LabelingConfig
from quant_ml.data.triple_barrier import BarrierConfig
from quant_ml.training.trainer import MLTrainer


def test_triple_barrier_labels():
    """Barrier labels are internally consistent."""
    builder = DatasetBuilder(LabelingConfig(
        barrier=BarrierConfig(barrier_type='atr', horizon_bars=20),
    ))
    dataset = builder.build(df, ['pmax_nsm_trend'])
    
    # Every signal has a barrier hit recorded
    assert 'barrier_hit' in dataset.columns
    assert dataset['barrier_hit'].isin([-1, 0, 1]).all()
    
    # R-multiple sign matches barrier direction
    long_upper = dataset[(dataset['direction'] == 1) & (dataset['barrier_hit'] == 1)]
    assert (long_upper['r_multiple'] > 0).all(), "Upper barrier should give positive R for longs"
    
    # Vertical barrier gives small |R|
    vertical = dataset[dataset['barrier_hit'] == -1]
    if len(vertical) > 0:
        assert vertical['r_multiple'].abs().median() < 1.0, \
            "Vertical barrier should be near zero"
    
    # Sample weights reflect time-decay
    assert 'sample_weight' in dataset.columns
    assert (dataset['sample_weight'] > 0).all()
    assert (dataset['sample_weight'] <= 1.0).all()


def test_hetero_trainer_produces_valid_models():
    trainer = MLTrainer(
        strategy_names=['pmax_nsm_trend', 'adx_trend', 'donchian_breakout'],
        labeling_config=LabelingConfig(
            barrier=BarrierConfig(barrier_type='atr'),
        ),
        n_splits=2,
        use_svm=True,
    )
    reports = trainer.train(df)
    
    # SVM variants trained
    assert all(r.svm_filter_auc is not None for r in reports)
    assert all(r.agreement_mean is not None for r in reports)
    assert all(r.combiner_type == 'heterogeneous' for r in reports)
    
    # SVM AUC is reasonable
    svm_aucs = [r.svm_filter_auc for r in reports]
    assert all(0.5 <= a <= 1.0 for a in svm_aucs), \
        f"SVM AUC out of range: {svm_aucs}"
    
    # Agreement is in [0, 1]
    agreements = [r.agreement_mean for r in reports]
    assert all(0.0 <= a <= 1.0 for a in agreements)


def test_lgbm_only_still_works():
    """Backward compat: old code path with use_svm=False."""
    trainer = MLTrainer(
        strategy_names=['pmax_nsm_trend'],
        labeling_config=LabelingConfig(),
        n_splits=2,
        use_svm=False,
    )
    reports = trainer.train(df)
    
    assert all(r.svm_filter_auc is None for r in reports)
    assert all(r.combiner_type == 'lgbm_only' for r in reports)


def test_save_load_roundtrip(tmp_path):
    trainer = MLTrainer(
        strategy_names=['pmax_nsm_trend'],
        labeling_config=LabelingConfig(),
        n_splits=2,
        use_svm=True,
    )
    trainer.train(df)
    trainer.save(tmp_path / 'v1')
    
    loaded = MLTrainer.load(tmp_path / 'v1')
    assert loaded.combiner_type == 'heterogeneous'
    assert loaded.use_svm is True
    assert len(loaded.fold_models) == len(trainer.fold_models)
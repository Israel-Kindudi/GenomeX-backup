# compare_models.py
"""
Compare pure LightGBM vs hetero ensemble over time.
"""
import pandas as pd
import numpy as np
from quant_ml.data.triple_barrier import BarrierConfig
from quant_ml.training.trainer import MLTrainer
from quant_ml.training.trainer_hetero import HeterogeneousTrainer

STRATEGIES = ['pmax_nsm_trend', 'adx_trend', 'donchian_breakout',
              'vwap_reversion', 'weltrade_hurst_deviation']

barrier_cfg = BarrierConfig(
    barrier_type='atr',      # volatility-scaled
    atr_mult_sl=1.5,
    atr_mult_tp=3.0,
    horizon_bars=20,
    apply_time_decay=True,
    emit_meta_label=True,
)

# 1. LightGBM only
print("=== LightGBM-only ensemble ===")
lgbm_trainer = MLTrainer(
    strategy_names=STRATEGIES,
    labeling_config=barrier_cfg,   # if we update MLTrainer to accept this
    ensemble_config=EnsembleConfig(),
    n_splits=5,
)
lgbm_reports = lgbm_trainer.train(df)

# 2. Heterogeneous ensemble (LGBM + SVM)
print("\n=== Heterogeneous ensemble (LGBM + SVM) ===")
hetero_trainer = HeterogeneousTrainer(
    strategy_names=STRATEGIES,
    barrier_config=barrier_cfg,
    ensemble_config=HeterogeneousEnsembleConfig(),
    n_splits=5,
    use_svm=True,
)
hetero_reports = hetero_trainer.train(df)

# 3. Compare
print("\n=== Comparison ===")
print(f"{'Metric':<25} {'LightGBM':>12} {'LGBM+SVM':>12} {'Uplift':>10}")
print("-" * 62)

# Extract metrics from reports
for metric in ['ensemble_edge', 'filter_auc', 'meta_auc']:
    lgbm_avg = np.mean([getattr(r, metric, 0) for r in lgbm_reports])
    hetero_avg = np.mean([r.get(metric, 0) for r in hetero_reports])
    uplift = hetero_avg - lgbm_avg
    print(f"{metric:<25} {lgbm_avg:>12.3f} {hetero_avg:>12.3f} {uplift:>+10.3f}")
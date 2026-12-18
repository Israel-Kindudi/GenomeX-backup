# run_ml_pipeline.py
from quant_ml.data.dataset_builder import LabelingConfig
from quant_ml.ensemble.combiner import EnsembleConfig
from quant_ml.training.trainer import MLTrainer
from quant_ml.inference.engine import MLInferenceEngine


# ---------- 1. Configure ----------
STRATEGIES = [
    # Mean reversion
    'rsi_bollinger_reversion', 'zscore_reversion', 'keltner_reversion',
    # Trend
    'adx_trend', 'ema_ribbon_trend', 'parabolic_sar_trend',
    'trend_pullback_continuation', 'pmax_nsm_trend',
    # Breakout
    'donchian_breakout', 'volatility_contraction_breakout',
    # Volume
    'volume_climax_reversal', 'obw_divergence',
    # VIX-specific
    'markov_regime_transition', 'variance_risk_premium_matrix',
    'bayesian_vol_regime',
    # Weltrade-specific
    'weltrade_logou_halflife', 'weltrade_hurst_deviation',
    'weltrade_gbm_kelly',
]

labeling = LabelingConfig(
    horizon_bars=20,
    stop_loss_pct=1.0,
    take_profit_pct=2.0,
    cost_bps=10.0,
    triple_barrier=True,
)

ensemble_cfg = EnsembleConfig(
    weight_filter=0.35,
    weight_ranker=0.20,
    weight_regressor=0.20,
    weight_meta=0.25,
    min_ensemble_score=0.55,
    block_regimes=('volatile',),
    meta_min_prob=0.55,
)


# ---------- 2. Load data ----------
df = load_your_data()  # pd.DataFrame with OHLCV + optional vix/vvix


# ---------- 3. Train walk-forward ----------
trainer = MLTrainer(
    strategy_names=STRATEGIES,
    labeling_config=labeling,
    ensemble_config=ensemble_cfg,
    n_splits=5,
)

reports = trainer.train(df)

print("\n=== Training Report ===")
for r in reports:
    print(f"Fold {r.fold}: "
          f"filter_auc={r.filter_auc:.3f} | "
          f"meta_auc={r.meta_auc:.3f} | "
          f"ensemble_edge={r.ensemble_edge:+.3f}")

trainer.save('./models/v1')


# ---------- 4. Live inference ----------
models = trainer.fold_models
engine = MLInferenceEngine(
    trained_models=models,
    strategy_names=STRATEGIES,
    ensemble_config=ensemble_cfg,
)

# On each new bar:
decisions = engine.generate_decisions(df)
# decisions: DataFrame with strategy, direction, take_trade, size_multiplier, ...

# Only actionable ones:
live_trades = decisions[decisions['take_trade']]
for _, t in live_trades.iterrows():
    print(f"TRADE: {t['strategy']} | dir={t['direction']:+d} | "
          f"size={t['size_multiplier']:.2f}x | "
          f"p_win={t['p_win']:.2f} | meta={t['meta_prob']:.2f}")
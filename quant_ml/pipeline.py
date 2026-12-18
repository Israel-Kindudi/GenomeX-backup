"""
quant_ml/pipeline.py — End-to-end ML training pipeline.

Orchestrates:
  - Data loading
  - Strategy replay (via quant_bt)
  - Triple-barrier labeling (via quant_ml.data.triple_barrier)
  - Feature engineering (via quant_ml.data.feature_pipeline)
  - Purged walk-forward CV (via quant_ml.data.splits)
  - Model training (5 specialized models)
  - Hyperparameter search (via quant_ml.training.optimizer)
  - Economic evaluation
  - Model persistence

Usage:
    from quant_ml.pipeline import Pipeline, PipelineConfig
    
    cfg = PipelineConfig(
        data_path="path/to/ohlc.csv",
        strategies=["quantX: adx_trend", "quantX: donchian_breakout"],
    )
    pipeline = Pipeline(cfg)
    report = pipeline.run()
    print(report.summary())
"""
import json
import logging
import pickle
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Any

import numpy as np
import pandas as pd

# Local imports
from quant_ml.data.dataset_builder import DatasetBuilder, LabelingConfig
from quant_ml.data.triple_barrier import BarrierConfig
from quant_ml.data.feature_pipeline import FeaturePipeline
from quant_ml.data.splits import PurgedWalkForwardSplitter
from quant_ml.models.filter import SignalFilter
from quant_ml.models.svm_filter import SVMSignalFilter
from quant_ml.models.ranker import SignalRanker
from quant_ml.models.regressor import RMultipleRegressor
from quant_ml.models.regime import RegimeClassifier
from quant_ml.models.svm_regime import SVMRegimeClassifier
from quant_ml.models.meta import MetaLabeler
from quant_ml.ensemble.combiner import EnsembleCombiner, EnsembleConfig
from quant_ml.ensemble.heterogeneous_combiner import (
    HeterogeneousCombiner, HeterogeneousEnsembleConfig,
)
from quant_ml.analysis.metrics import (
    compute_pipeline_metrics, deflated_sharpe_ratio,
)

log = logging.getLogger(__name__)


# =============================================================================
# CONFIG
# =============================================================================

@dataclass
class PipelineConfig:
    """All knobs for the training pipeline."""

    # === Data ===
    data_path: str = ""
    strategies: List[str] = field(default_factory=list)
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    timeframe: str = "M5"

    # === Labeling ===
    barrier_type: str = "atr"          # "fixed_pct" | "atr" | "sigma"
    horizon_bars: int = 20
    atr_mult_sl: float = 1.5
    atr_mult_tp: float = 3.0
    fixed_sl_pct: float = 1.0
    fixed_tp_pct: float = 2.0
    cost_bps: float = 10.0
    apply_time_decay: bool = True
    time_decay_halflife: float = 10.0

    # === Cross-validation ===
    n_splits: int = 5
    embargo_bars: int = 40
    test_size_pct: float = 0.15

    # === Models ===
    use_svm: bool = True
    ensemble_mode: str = "heterogeneous"  # "lgbm_only" | "heterogeneous"
    min_trades_required: int = 30

    # === Hyperparameter optimization ===
    enable_hpo: bool = True
    hpo_n_trials: int = 30
    hpo_timeout_seconds: int = 300

    # === Decision thresholds ===
    min_ensemble_score: float = 0.55
    meta_min_prob: float = 0.55
    block_regimes: tuple = ("volatile",)

    # === Persistence ===
    output_dir: str = "data/models"
    version: Optional[str] = None      # defaults to timestamp

    # === Logging ===
    verbose: bool = True


# =============================================================================
# REPORT
# =============================================================================

@dataclass
class FoldReport:
    fold: int
    train_size: int
    test_size: int
    n_signals_train: int
    n_signals_test: int

    # Individual model metrics
    filter_auc: float
    filter_precision_at_06: float
    svm_filter_auc: float
    ranker_ic: float
    regressor_ic: float
    regressor_mae: float
    regime_acc: float
    svm_regime_acc: float
    meta_auc: float

    # Ensemble / economic
    n_trades_taken: int
    mean_r_taken: float
    win_rate_taken: float
    total_return_pct: float
    sharpe: float
    max_drawdown_pct: float

    # Comparison
    baseline_mean_r: float
    edge: float                       # mean_r_taken - baseline_mean_r

    # HPO
    best_hpo_score: Optional[float] = None
    hpo_trials_completed: int = 0

    elapsed_seconds: float = 0.0


@dataclass
class PipelineReport:
    version: str
    timestamp: str
    config: dict
    dataset_summary: dict
    folds: List[FoldReport] = field(default_factory=list)

    # Aggregate metrics (mean across folds)
    mean_edge: float = 0.0
    mean_sharpe: float = 0.0
    mean_win_rate: float = 0.0
    total_trades: int = 0

    # Deflated Sharpe (multiple-testing correction)
    deflated_sharpe: float = 0.0
    is_significant: bool = False

    def summary(self) -> str:
        lines = [
            "=" * 76,
            f"  TRAINING REPORT — {self.version}",
            "=" * 76,
            f"  Timestamp:       {self.timestamp}",
            f"  Strategies:      {len(self.config.get('strategies', []))}",
            f"  Dataset signals: {self.dataset_summary.get('n_signals', 0)}",
            f"  Folds:           {len(self.folds)}",
            "",
            f"  {'Fold':<6} {'Train':<8} {'Test':<8} {'Taken':<7} {'MeanR':<8} "
            f"{'WinRate':<9} {'Edge':<8} {'Sharpe':<8}",
            f"  {'-' * 70}",
        ]
        for f in self.folds:
            lines.append(
                f"  {f.fold:<6} {f.train_size:<8} {f.test_size:<8} "
                f"{f.n_trades_taken:<7} {f.mean_r_taken:>+7.3f} "
                f"{f.win_rate_taken*100:>7.1f}% {f.edge:>+7.3f} "
                f"{f.sharpe:>+7.2f}"
            )
        lines += [
            f"  {'-' * 70}",
            f"  Mean edge:       {self.mean_edge:+.4f}",
            f"  Mean Sharpe:     {self.mean_sharpe:+.3f}",
            f"  Mean win rate:   {self.mean_win_rate*100:.1f}%",
            f"  Total trades:    {self.total_trades}",
            f"  Deflated Sharpe: {self.deflated_sharpe:.3f}",
            f"  Significant:     {'YES' if self.is_significant else 'NO'}",
            "=" * 76,
        ]
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "timestamp": self.timestamp,
            "config": self.config,
            "dataset_summary": self.dataset_summary,
            "folds": [asdict(f) for f in self.folds],
            "aggregate": {
                "mean_edge": self.mean_edge,
                "mean_sharpe": self.mean_sharpe,
                "mean_win_rate": self.mean_win_rate,
                "total_trades": self.total_trades,
                "deflated_sharpe": self.deflated_sharpe,
                "is_significant": self.is_significant,
            },
        }


# =============================================================================
# PIPELINE
# =============================================================================

class Pipeline:
    """
    End-to-end ML training pipeline.
    
    Call `run()` to train. Call `summary()` for the human-readable report.
    """

    def __init__(self, config: PipelineConfig):
        self.config = config
        self.version = config.version or datetime.utcnow().strftime("v%Y%m%d_%H%M%S")
        self.fold_models: List[Dict[str, Any]] = []
        self.report: Optional[PipelineReport] = None

        if config.verbose:
            logging.basicConfig(
                level=logging.INFO,
                format="%(asctime)s [%(levelname)s] %(message)s",
            )

    def run(self) -> PipelineReport:
        """Execute the full pipeline. Returns a PipelineReport."""
        t_start = time.time()

        # ---------------------------------------------------------------------
        # 1. Load data
        # ---------------------------------------------------------------------
        log.info(f"[Pipeline {self.version}] Loading data: {self.config.data_path}")
        df = self._load_data()
        log.info(f"  Loaded {len(df)} bars: {df.index[0]} → {df.index[-1]}")

        # ---------------------------------------------------------------------
        # 2-3. Build labeled dataset (replay strategies + triple barrier)
        # ---------------------------------------------------------------------
        log.info(f"[Pipeline {self.version}] Building dataset from "
                 f"{len(self.config.strategies)} strategies")
        dataset = self._build_dataset(df)
        if len(dataset) < 200:
            raise ValueError(
                f"Only {len(dataset)} labeled signals — need at least 200. "
                f"Check strategies produce signals on this data."
            )
        log.info(f"  Dataset: {len(dataset)} signals")

        # Regime labels for regime classifier
        regime_labels = RegimeClassifier.build_regime_labels(df)
        dataset["regime_forward"] = dataset["timestamp"].map(regime_labels)

        # ---------------------------------------------------------------------
        # 4. Extract features (once per signal)
        # ---------------------------------------------------------------------
        log.info(f"[Pipeline {self.version}] Extracting features...")
        X_all = self._build_features(df, dataset)
        log.info(f"  Features: {X_all.shape[1]} per signal")

        # ---------------------------------------------------------------------
        # 5-9. Walk-forward training
        # ---------------------------------------------------------------------
        log.info(f"[Pipeline {self.version}] Walk-forward training "
                 f"({self.config.n_splits} folds)...")

        splitter = PurgedWalkForwardSplitter(
            n_splits=self.config.n_splits,
            embargo_bars=self.config.embargo_bars,
            horizon_bars=self.config.horizon_bars,
            test_size_pct=self.config.test_size_pct,
        )

        all_decisions = []   # for aggregate metrics

        for fold_idx, (train_pos, test_pos) in enumerate(splitter.split(dataset)):
            log.info(f"\n[Fold {fold_idx + 1}/{self.config.n_splits}] "
                     f"train={len(train_pos)} test={len(test_pos)}")

            fold_report = self._train_fold(
                df, dataset, X_all, train_pos, test_pos, splitter, fold_idx
            )
            self.report = self.report or PipelineReport(
                version=self.version,
                timestamp=datetime.utcnow().isoformat(),
                config=asdict(self.config),
                dataset_summary={
                    "n_signals": len(dataset),
                    "n_features": X_all.shape[1],
                    "date_range": [str(df.index[0]), str(df.index[-1])],
                },
            )
            self.report.folds.append(fold_report)

        # ---------------------------------------------------------------------
        # 10. Aggregate + deflated Sharpe
        # ---------------------------------------------------------------------
        self._aggregate_metrics()
        elapsed = time.time() - t_start
        log.info(f"\n[Pipeline {self.version}] Complete in {elapsed:.1f}s")

        # ---------------------------------------------------------------------
        # 11. Persist
        # ---------------------------------------------------------------------
        self._save()

        return self.report

    # -------------------------------------------------------------------------
    # DATA LOADING
    # -------------------------------------------------------------------------
    def _load_data(self) -> pd.DataFrame:
        data_path = Path(self.config.data_path)
        if data_path.suffix.lower() in {".parquet", ".pq"}:
            df = pd.read_parquet(data_path)
        else:
            from quant_bt.data.mt5_loader import MT5CSVLoader, LoadConfig
            loader = MT5CSVLoader(LoadConfig())
            df = loader.load(data_path)

        if self.config.start_date:
            df = df[df.index >= pd.Timestamp(self.config.start_date)]
        if self.config.end_date:
            df = df[df.index <= pd.Timestamp(self.config.end_date)]

        if len(df) < 5000:
            raise ValueError(f"Only {len(df)} bars after filtering — need 5000+")

        df.attrs["symbol"] = df.attrs.get("symbol", "UNKNOWN")
        df.attrs["timeframe"] = self.config.timeframe
        return df

    # -------------------------------------------------------------------------
    # DATASET BUILDING
    # -------------------------------------------------------------------------
    def _build_dataset(self, df: pd.DataFrame) -> pd.DataFrame:
        barrier_cfg = BarrierConfig(
            barrier_type=self.config.barrier_type,
            horizon_bars=self.config.horizon_bars,
            atr_mult_sl=self.config.atr_mult_sl,
            atr_mult_tp=self.config.atr_mult_tp,
            fixed_sl_pct=self.config.fixed_sl_pct,
            fixed_tp_pct=self.config.fixed_tp_pct,
            apply_time_decay=self.config.apply_time_decay,
            time_decay_halflife=self.config.time_decay_halflife,
            emit_meta_label=True,
        )
        labeling_cfg = LabelingConfig(
            barrier=barrier_cfg,
            cost_bps=self.config.cost_bps,
        )
        builder = DatasetBuilder(labeling_cfg)
        return builder.build(df, self.config.strategies)

    # -------------------------------------------------------------------------
    # FEATURE EXTRACTION
    # -------------------------------------------------------------------------
    def _build_features(self, df: pd.DataFrame, dataset: pd.DataFrame) -> pd.DataFrame:
        fp = FeaturePipeline(df)
        rows = []
        for _, row in dataset.iterrows():
            try:
                feats = fp.extract(
                    row["timestamp"], row["strategy"], row["direction"]
                )
                rows.append(feats)
            except Exception as e:
                log.warning(f"Feature extraction failed for {row['timestamp']}: {e}")
                rows.append({})
        return pd.DataFrame(rows, index=dataset.index).fillna(0)

    # -------------------------------------------------------------------------
    # FOLD TRAINING
    # -------------------------------------------------------------------------
    def _train_fold(
        self,
        df: pd.DataFrame,
        dataset: pd.DataFrame,
        X_all: pd.DataFrame,
        train_pos: np.ndarray,
        test_pos: np.ndarray,
        splitter: PurgedWalkForwardSplitter,
        fold_idx: int,
    ) -> FoldReport:
        t0 = time.time()

        ds_train = dataset.iloc[train_pos]
        ds_test = dataset.iloc[test_pos]
        X_train = X_all.iloc[train_pos]
        X_test = X_all.iloc[test_pos]

        y_train_r = ds_train["r_multiple"].values
        y_test_r = ds_test["r_multiple"].values
        y_train_win = ds_train["net_pnl_pct"].values if "net_pnl_pct" in ds_train else y_train_r
        y_test_win = ds_test["net_pnl_pct"].values if "net_pnl_pct" in ds_test else y_test_r

        # Sample weights: triple-barrier time decay × uniqueness
        barrier_w = ds_train["sample_weight"].values if "sample_weight" in ds_train else np.ones(len(ds_train))
        uniqueness = splitter.get_sample_weights(dataset, train_pos)
        w_train = barrier_w * uniqueness

        # ---------------------------------------------------------------------
        # Optional: HPO for filter model
        # ---------------------------------------------------------------------
        best_filter_params = None
        hpo_score = None
        hpo_trials = 0
        if self.config.enable_hpo:
            best_filter_params, hpo_score, hpo_trials = self._run_hpo(
                X_train, y_train_win, w_train, X_test, y_test_win
            )
            log.info(f"  HPO: {hpo_trials} trials, best score={hpo_score:.3f}")

        # ---------------------------------------------------------------------
        # Model A: Signal Filter (LGBM)
        # ---------------------------------------------------------------------
        m_filter = SignalFilter(params=best_filter_params)
        m_filter.fit(X_train, y_train_win, sample_weight=w_train,
                     valid_X=X_test, valid_y_pnl=y_test_win)
        score_filter = m_filter.score(X_test, y_test_win)

        # ---------------------------------------------------------------------
        # Model A': SVM Filter
        # ---------------------------------------------------------------------
        m_svm_filter = None
        svm_filter_auc = 0.0
        if self.config.use_svm:
            m_svm_filter = SVMSignalFilter()
            m_svm_filter.fit(X_train, y_train_win, sample_weight=w_train,
                             valid_X=X_test, valid_y_pnl=y_test_win)
            score_svm = m_svm_filter.score(X_test, y_test_win)
            svm_filter_auc = score_svm.metrics.get("auc", 0.0)

        # ---------------------------------------------------------------------
        # Model B: Ranker
        # ---------------------------------------------------------------------
        m_ranker = SignalRanker()
        m_ranker.fit(
            X_train, y_train_r, ds_train["timestamp"].values,
            sample_weight=w_train,
            valid_data=(X_test, y_test_r, ds_test["timestamp"].values),
        )
        score_ranker = m_ranker.score(X_test, y_test_r, ds_test["timestamp"].values)

        # ---------------------------------------------------------------------
        # Model C: Regressor
        # ---------------------------------------------------------------------
        m_reg = RMultipleRegressor()
        m_reg.fit(X_train, y_train_r, sample_weight=w_train,
                  valid_X=X_test, valid_y=y_test_r)
        score_reg = m_reg.score(X_test, y_test_r)

        # ---------------------------------------------------------------------
        # Model D: Regime (LGBM + SVM)
        # ---------------------------------------------------------------------
        m_regime = RegimeClassifier()
        m_regime.fit(X_train, ds_train["regime_forward"].values,
                     sample_weight=w_train,
                     valid_data=(X_test, ds_test["regime_forward"].values))
        score_regime = m_regime.score(X_test, ds_test["regime_forward"].values)

        m_svm_regime = None
        svm_regime_acc = 0.0
        if self.config.use_svm:
            m_svm_regime = SVMRegimeClassifier()
            m_svm_regime.fit(X_train, ds_train["regime_forward"].values,
                             sample_weight=w_train)
            score_svm_regime = m_svm_regime.score(X_test, ds_test["regime_forward"].values)
            svm_regime_acc = score_svm_regime.metrics.get("accuracy", 0.0)

        # ---------------------------------------------------------------------
        # Model E: Meta Labeler
        # ---------------------------------------------------------------------
        m_meta = MetaLabeler()
        signed_r_test = ds_test["direction"].values * y_test_r
        m_meta.fit(X_train, ds_train["direction"].values, y_train_r,
                   sample_weight=w_train,
                   valid_data=(X_test, signed_r_test))
        score_meta = m_meta.score(X_test, ds_test["direction"].values, y_test_r)

        # ---------------------------------------------------------------------
        # Ensemble combiner
        # ---------------------------------------------------------------------
        if self.config.use_svm and self.config.ensemble_mode == "heterogeneous":
            ensemble_cfg = HeterogeneousEnsembleConfig(
                min_ensemble_score=self.config.min_ensemble_score,
                meta_min_prob=self.config.meta_min_prob,
                block_regimes=self.config.block_regimes,
            )
            combiner = HeterogeneousCombiner(
                ensemble_cfg,
                m_filter, m_svm_filter, m_ranker, m_reg,
                m_regime, m_svm_regime, m_meta,
            )
        else:
            ensemble_cfg = EnsembleConfig(
                min_ensemble_score=self.config.min_ensemble_score,
                meta_min_prob=self.config.meta_min_prob,
                block_regimes=self.config.block_regimes,
            )
            combiner = EnsembleCombiner(
                ensemble_cfg,
                m_filter, m_ranker, m_reg, m_regime, m_meta,
            )

        decisions = combiner.predict(X_test, ds_test["direction"].values)

        # ---------------------------------------------------------------------
        # Economic metrics on test set
        # ---------------------------------------------------------------------
        taken = decisions["take_trade"].values
        realized_signed_r = ds_test["direction"].values * y_test_r
        baseline_mean_r = float(realized_signed_r.mean())

        if taken.sum() > 0:
            r_taken = realized_signed_r[taken]
            mean_r_taken = float(r_taken.mean())
            win_rate = float((r_taken > 0).mean())
            edge = mean_r_taken - baseline_mean_r
            total_return_pct = float(r_taken.sum() * 1.0)  # 1% risk per trade
            sharpe = float(r_taken.mean() / (r_taken.std() + 1e-8)) if len(r_taken) > 5 else 0.0
        else:
            mean_r_taken = win_rate = edge = total_return_pct = sharpe = 0.0

        # Max DD from cumulative R
        if taken.sum() > 0:
            cum_r = np.cumsum(realized_signed_r[taken])
            peak = np.maximum.accumulate(cum_r)
            dd = (cum_r - peak) / (np.abs(peak) + 1e-8)
            max_dd = float(dd.min() * 100) if len(dd) > 0 else 0.0
        else:
            max_dd = 0.0

        # ---------------------------------------------------------------------
        # Store fold models
        # ---------------------------------------------------------------------
        self.fold_models.append({
            "filter": m_filter,
            "svm_filter": m_svm_filter,
            "ranker": m_ranker,
            "regressor": m_reg,
            "regime": m_regime,
            "svm_regime": m_svm_regime,
            "meta": m_meta,
            "combiner": combiner,
            "combiner_type": (
                "heterogeneous" if (self.config.use_svm and
                                    self.config.ensemble_mode == "heterogeneous")
                else "lgbm_only"
            ),
        })

        # ---------------------------------------------------------------------
        # Report
        # ---------------------------------------------------------------------
        return FoldReport(
            fold=fold_idx,
            train_size=len(train_pos),
            test_size=len(test_pos),
            n_signals_train=len(ds_train),
            n_signals_test=len(ds_test),
            filter_auc=score_filter.metrics.get("auc", 0.0),
            filter_precision_at_06=score_filter.metrics.get("precision_at_0.6", 0.0),
            svm_filter_auc=svm_filter_auc,
            ranker_ic=score_ranker.metrics.get("spearman_ic", 0.0),
            regressor_ic=score_reg.metrics.get("spearman_ic", 0.0),
            regressor_mae=score_reg.metrics.get("mae", 0.0),
            regime_acc=score_regime.metrics.get("accuracy", 0.0),
            svm_regime_acc=svm_regime_acc,
            meta_auc=score_meta.metrics.get("auc", 0.0),
            n_trades_taken=int(taken.sum()),
            mean_r_taken=mean_r_taken,
            win_rate_taken=win_rate,
            total_return_pct=total_return_pct,
            sharpe=sharpe,
            max_drawdown_pct=max_dd,
            baseline_mean_r=baseline_mean_r,
            edge=edge,
            best_hpo_score=hpo_score,
            hpo_trials_completed=hpo_trials,
            elapsed_seconds=time.time() - t0,
        )

    # -------------------------------------------------------------------------
    # HYPERPARAMETER OPTIMIZATION
    # -------------------------------------------------------------------------
    def _run_hpo(
        self,
        X_train: pd.DataFrame,
        y_train: np.ndarray,
        w_train: np.ndarray,
        X_test: pd.DataFrame,
        y_test: np.ndarray,
    ) -> tuple:
        """Run Optuna HPO on the filter model. Returns (best_params, best_score, n_trials)."""
        try:
            import optuna
            optuna.logging.set_verbosity(optuna.logging.WARNING)
        except ImportError:
            log.warning("Optuna not installed — skipping HPO. "
                        "Install: pip install optuna")
            return None, None, 0

        def objective(trial):
            params = {
                "learning_rate": trial.suggest_float("learning_rate", 0.01, 0.1, log=True),
                "num_leaves": trial.suggest_int("num_leaves", 15, 63),
                "min_data_in_leaf": trial.suggest_int("min_data_in_leaf", 20, 100),
                "feature_fraction": trial.suggest_float("feature_fraction", 0.6, 0.95),
                "bagging_fraction": trial.suggest_float("bagging_fraction", 0.6, 0.95),
                "lambda_l1": trial.suggest_float("lambda_l1", 0.0, 1.0),
                "lambda_l2": trial.suggest_float("lambda_l2", 0.0, 5.0),
            }
            try:
                m = SignalFilter(params=params)
                m.fit(X_train, y_train, sample_weight=w_train,
                      valid_X=X_test, valid_y_pnl=y_test)
                score = m.score(X_test, y_test)
                # Objective: AUC as primary, but penalize if precision is low
                auc = score.metrics.get("auc", 0.5)
                precision = score.metrics.get("precision_at_0.6", 0.0)
                # Blend: AUC × (1 + precision bonus)
                return auc * (1.0 + 0.3 * precision)
            except Exception as e:
                log.debug(f"HPO trial failed: {e}")
                return 0.0

        study = optuna.create_study(direction="maximize")
        try:
            study.optimize(
                objective,
                n_trials=self.config.hpo_n_trials,
                timeout=self.config.hpo_timeout_seconds,
                show_progress_bar=False,
            )
        except KeyboardInterrupt:
            pass

        return study.best_params, study.best_value, len(study.trials)

    # -------------------------------------------------------------------------
    # AGGREGATION
    # -------------------------------------------------------------------------
    def _aggregate_metrics(self):
        if not self.report or not self.report.folds:
            return

        folds = self.report.folds
        self.report.mean_edge = float(np.mean([f.edge for f in folds]))
        self.report.mean_sharpe = float(np.mean([f.sharpe for f in folds]))
        self.report.mean_win_rate = float(np.mean([f.win_rate_taken for f in folds]))
        self.report.total_trades = int(sum(f.n_trades_taken for f in folds))

        # Deflated Sharpe Ratio (multiple-testing correction)
        # Uses n_trials = number of strategies × folds as the "trial count"
        n_trials = max(
            len(self.config.strategies) * len(folds),
            1,
        )
        n_obs = max(self.report.total_trades, 10)

        self.report.deflated_sharpe = deflated_sharpe_ratio(
            observed_sharpe=self.report.mean_sharpe,
            n_trials=n_trials,
            n_observations=n_obs,
            skewness=0.0,     # not computed here
            kurtosis=3.0,
        )
        self.report.is_significant = self.report.deflated_sharpe > 0.95

    # -------------------------------------------------------------------------
    # PERSISTENCE
    # -------------------------------------------------------------------------
    def _save(self):
        out_dir = Path(self.config.output_dir) / self.version
        out_dir.mkdir(parents=True, exist_ok=True)

        # Models
        with open(out_dir / "fold_models.pkl", "wb") as f:
            pickle.dump(self.fold_models, f, protocol=pickle.HIGHEST_PROTOCOL)

        # Report (JSON for portability)
        with open(out_dir / "report.json", "w") as f:
            json.dump(self.report.to_dict(), f, indent=2, default=str)

        # Metadata
        with open(out_dir / "metadata.json", "w") as f:
            json.dump({
                "version": self.version,
                "created_at": datetime.utcnow().isoformat(),
                "config": asdict(self.config),
                "combiner_type": self.fold_models[0]["combiner_type"] if self.fold_models else "unknown",
                "n_folds": len(self.fold_models),
            }, f, indent=2, default=str)

        log.info(f"[Pipeline {self.version}] Saved to {out_dir}")

    def save_summary(self, path: str):
        """Save the human-readable summary to a text file."""
        if self.report:
            with open(path, "w") as f:
                f.write(self.report.summary())
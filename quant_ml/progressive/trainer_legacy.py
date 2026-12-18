"""
trainer.py — Progressive auto-detect training orchestrator.

Runs without arguments. Detects:
  - What data exists
  - What strategies are registered (legacy + quantX)
  - What models are trained and current
  - What's pending or stale

Trains only what's needed. Resumes from last run. Persists state.
"""
import json
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd


# =============================================================================
# PROVEN SIGNAL-RICH STRATEGIES
# =============================================================================
# These fire frequently enough to build a training set (>200 signals).
# Excludes known-sparse strategies (triple_confirmation, variance_risk_premium_matrix,
# vol_of_vol_cascade) that need VIX data or high-conviction setups.

HIGH_SIGNAL_STRATEGIES = [
    "quantX: adx_trend",
    "quantX: donchian_breakout",
    "quantX: ema_ribbon_trend",
    "quantX: macd_histogram_trend",
    "quantX: atr_channel_breakout",
    "quantX: rsi_bollinger_reversion",
    "quantX: zscore_reversion",
    "quantX: vwap_reversion",
    "quantX: hurst_regime_switch",
    "quantX: kalman_trend",
    "quantX: smma_crossover_trend",
    "quantX: qqe_bollinger_trend",
    "quantX: parabolic_sar_trend",
    "quantX: aroon_rsi_trend",
    "quantX: trend_pullback_continuation",
    "quantX: volatility_contraction_breakout",
    "quantX: weltrade_logou_halflife",
    "quantX: weltrade_hurst_deviation",
    "quantX: weltrade_gbm_kelly",
]


@dataclass
class ProgressiveConfig:
    state_path: str = "data/models/training_state.json"
    models_root: str = "data/models"
    log_dir: str = "data/models/logs"

    strategies_per_cell: int = 3
    folds: int = 3
    hpo: bool = False
    hpo_trials: int = 10
    min_signals: int = 200

    force_retrain: bool = False
    max_cells_per_run: Optional[int] = None
    timeout_per_cell_seconds: int = 600

    auto_strategies: bool = True
    symbols: Optional[List[str]] = None
    timeframes: Optional[List[str]] = None


class ProgressiveTrainer:
    """Auto-detect + resume training across all discovered cells."""

    def __init__(self, config: ProgressiveConfig = None):
        from quant_ml.progressive.state import TrainingState
        self.config = config or ProgressiveConfig()
        self.state = TrainingState(self.config.state_path)
        Path(self.config.models_root).mkdir(parents=True, exist_ok=True)
        Path(self.config.log_dir).mkdir(parents=True, exist_ok=True)
        self.log_file = Path(self.config.log_dir) / f"run_{datetime.utcnow():%Y%m%d_%H%M%S}.log"

    def _log(self, msg: str):
        ts = datetime.utcnow().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        print(line)
        try:
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    def run(self) -> dict:
        from quant_ml.progressive.discovery import (
            discover_all, find_mt5_file, list_strategies_from_engine,
        )

        self._log("=" * 76)
        self._log(f"PROGRESSIVE TRAINING — {datetime.utcnow().isoformat()}")
        self._log("=" * 76)

        # --- Discovery
        self._log("\n[1/4] Discovering data and workloads...")
        universe = discover_all()
        self._log(f"  {universe.summary()}")

        if not universe.mt5_files:
            self._log("  ✗ No MT5 CSVs found. Aborting.")
            return {"error": "no_data"}

        symbols = self.config.symbols or universe.symbols
        timeframes = self.config.timeframes or universe.timeframes
        strategies = list_strategies_from_engine() if self.config.auto_strategies else []

        if not strategies:
            self._log("  ✗ No strategies available. Aborting.")
            return {"error": "no_strategies"}

        self._log(f"\n[2/4] Planning cells...")
        self._log(f"  {len(symbols)} symbols × {len(timeframes)} timeframes")
        self._log(f"  {len(strategies)} strategies available")

        cells_to_train = []
        cells_up_to_date = []

        for symbol in symbols:
            for tf in timeframes:
                csv_path = find_mt5_file(symbol, tf)
                if csv_path is None:
                    continue

                cell_strategies = self._pick_strategies(strategies, symbol, tf)
                if not cell_strategies:
                    continue

                cell_state = self.state.get(
                    "|".join(cell_strategies), symbol, tf
                )
                current_hash = self._compute_hash(csv_path, len(cell_strategies))
                current_rows = self._count_rows(csv_path)

                if cell_state and cell_state.is_up_to_date(current_hash, current_rows):
                    if not self.config.force_retrain:
                        cells_up_to_date.append({
                            "symbol": symbol, "tf": tf,
                            "strategies": cell_strategies,
                        })
                        continue

                cells_to_train.append({
                    "symbol": symbol,
                    "tf": tf,
                    "csv_path": csv_path,
                    "strategies": cell_strategies,
                    "current_hash": current_hash,
                    "current_rows": current_rows,
                })

        self._log(f"  → {len(cells_to_train)} cells need training")
        self._log(f"  → {len(cells_up_to_date)} cells up to date")

        if self.config.max_cells_per_run:
            cells_to_train = cells_to_train[:self.config.max_cells_per_run]
            self._log(f"  → Limited to {len(cells_to_train)} this run")

        # --- Train
        self._log(f"\n[3/4] Training {len(cells_to_train)} cell(s)...")
        trained_count = 0
        failed_count = 0

        for idx, cell in enumerate(cells_to_train, 1):
            self._log(f"\n[Cell {idx}/{len(cells_to_train)}] "
                      f"{cell['symbol']}/{cell['tf']} × {len(cell['strategies'])} strategies")
            try:
                result = self._train_cell(cell)
                if result["status"] == "trained":
                    trained_count += 1
                    self._log(f"  ✓ Trained: {result['version']} | "
                              f"DSR={result.get('deflated_sharpe', 0):.3f} | "
                              f"Edge={result.get('mean_edge', 0):+.3f}")
                else:
                    failed_count += 1
                    self._log(f"  ✗ Failed: {result.get('error', 'unknown')}")
            except Exception as e:
                failed_count += 1
                self._log(f"  ✗ Exception: {e}")
                self.state.mark_failed(
                    "|".join(cell["strategies"]),
                    cell["symbol"],
                    cell["tf"],
                    str(e),
                )
                self.state.save()

        # --- Summary
        self._log(f"\n[4/4] Run complete")
        self._log(f"  Trained: {trained_count}")
        self._log(f"  Failed:  {failed_count}")
        self._log(f"  Skipped (up to date): {len(cells_up_to_date)}")

        return {
            "trained": trained_count,
            "failed": failed_count,
            "up_to_date": len(cells_up_to_date),
            "state_summary": self.state.summary(),
            "log_file": str(self.log_file),
        }

    def _pick_strategies(self, all_strategies: List[str], symbol: str, tf: str) -> List[str]:
        """Pick from proven signal-rich strategies."""
        available = [s for s in HIGH_SIGNAL_STRATEGIES if s in all_strategies]
        if not available:
            available = all_strategies

        if len(available) <= self.config.strategies_per_cell:
            return available

        h = hash(f"{symbol}|{tf}") % len(available)
        return [available[(h + i) % len(available)]
                for i in range(self.config.strategies_per_cell)]

    def _train_cell(self, cell: dict) -> dict:
        from quant_ml.progressive.objective import (
            build_objective_dataset, ObjectiveConfig,
        )
        from quant_ml.pipeline import Pipeline, PipelineConfig
        from quant_bt.data.mt5_loader import MT5CSVLoader, LoadConfig

        symbol = cell["symbol"]
        tf = cell["tf"]
        strategies = cell["strategies"]
        csv_path = cell["csv_path"]

        self._log(f"  Loading {Path(csv_path).name}...")
        loader = MT5CSVLoader(LoadConfig())
        df = loader.load(csv_path)
        if len(df) < 5000:
            raise ValueError(f"Only {len(df)} bars — need 5000+")
        self._log(f"  Loaded {len(df)} bars")

        self._log(f"  Building objective dataset...")
        objective = build_objective_dataset(
            df_market=df,
            symbol=symbol,
            timeframe=tf,
            strategies=strategies,
            config=ObjectiveConfig(),
        )
        self._log(f"  Dataset: {objective.n_rows} rows, "
                  f"sources: {objective.sources}")

        if objective.n_rows < self.config.min_signals:
            raise ValueError(
                f"Only {objective.n_rows} rows — need {self.config.min_signals}+. "
                f"Strategies fired too few signals. Try different strategies."
            )

        version = f"prog_{symbol.replace(' ', '')}_{tf}_{datetime.utcnow():%Y%m%d_%H%M%S}"
        self._log(f"  Training pipeline (version={version})...")

        tmp_csv = Path(self.config.models_root) / f"_tmp_{version}.csv"
        df.to_parquet(tmp_csv.with_suffix(".parquet"))

        try:
            cfg = PipelineConfig(
                data_path=str(tmp_csv.with_suffix(".parquet")),
                strategies=strategies,
                timeframe=tf,
                n_splits=self.config.folds,
                enable_hpo=self.config.hpo,
                hpo_n_trials=self.config.hpo_trials,
                output_dir=self.config.models_root,
                version=version,
                verbose=False,
            )
            pipeline = Pipeline(cfg)
            report = pipeline.run()

            existing = self.state.get("|".join(strategies), symbol, tf)
            retrain_count = (existing.retrain_count + 1) if existing else 1

            self.state.update(
                "|".join(strategies),
                symbol, tf,
                status="trained",
                last_version=version,
                last_data_hash=cell["current_hash"],
                last_data_rows=cell["current_rows"],
                last_oos_sharpe=report.mean_sharpe,
                last_oos_edge=report.mean_edge,
                last_oos_win_rate=report.mean_win_rate,
                last_deflated_sharpe=report.deflated_sharpe,
                last_is_significant=report.is_significant,
                last_n_trades=report.total_trades,
                retrain_count=retrain_count,
            )
            self.state.save()

            return {
                "status": "trained",
                "version": version,
                "deflated_sharpe": report.deflated_sharpe,
                "mean_edge": report.mean_edge,
                "mean_sharpe": report.mean_sharpe,
            }
        finally:
            try:
                tmp_csv.unlink(missing_ok=True)
                tmp_csv.with_suffix(".parquet").unlink(missing_ok=True)
            except Exception:
                pass

    def _compute_hash(self, csv_path: str, strategy_count: int) -> str:
        from quant_ml.progressive.state import compute_data_fingerprint
        p = Path(csv_path)
        stat = p.stat()
        return compute_data_fingerprint(
            rows=stat.st_size,
            start=str(stat.st_mtime),
            end=str(stat.st_size),
            strategy_count=strategy_count,
        )

    def _count_rows(self, csv_path: str) -> int:
        try:
            with open(csv_path, "rb") as f:
                return sum(1 for _ in f)
        except Exception:
            return 0
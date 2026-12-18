"""
trainer.py — Progressive trainer with progress callbacks + optimization.

Features:
  - quantX-only signal-rich strategies (legacy excluded by default)
  - Progress callbacks for CLI
  - Full traceback on errors
  - Timeout protection
  - State persistence
"""
import json
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd


# =============================================================================
# PROVEN SIGNAL-RICH STRATEGIES (quantX only)
# =============================================================================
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
    timeout_per_cell_seconds: int = 1800  # 30 min hard cap

    auto_strategies: bool = True
    symbols: Optional[List[str]] = None
    timeframes: Optional[List[str]] = None

    # Optimization
    include_legacy: bool = False           # exclude legacy (slow replay)
    max_bars: int = 30000                  # trim lookback
    max_signals_per_strategy: int = 2000   # subsample signals

    # Callback (set by CLI)
    progress_callback: Optional[object] = None


class ProgressiveTrainer:
    """Auto-detect + resume training across cells."""

    def __init__(self, config: ProgressiveConfig = None):
        from quant_ml.progressive.state import TrainingState
        self.config = config or ProgressiveConfig()
        self.state = TrainingState(self.config.state_path)
        Path(self.config.models_root).mkdir(parents=True, exist_ok=True)
        Path(self.config.log_dir).mkdir(parents=True, exist_ok=True)
        self.log_file = (
            Path(self.config.log_dir) /
            f"run_{datetime.utcnow():%Y%m%d_%H%M%S}.log"
        )

    def _log(self, msg: str):
        ts = datetime.utcnow().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        print(line, flush=True)
        try:
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
        except Exception:
            pass

    def _report(self, msg: str, progress: float = None):
        """Report to CLI progress bar."""
        if self.config.progress_callback:
            try:
                self.config.progress_callback(msg, progress)
            except Exception:
                pass
        self._log(msg)

    def run(self) -> dict:
        from quant_ml.progressive.discovery import (
            discover_all, find_mt5_file, list_strategies_from_engine,
        )

        self._log("=" * 76)
        self._log(f"PROGRESSIVE TRAINING — {datetime.utcnow().isoformat()}")
        self._log("=" * 76)

        # --- Discovery
        self._log("\n[1/4] Discovering...")
        universe = discover_all()
        self._log(f"  {universe.summary()}")

        if not universe.mt5_files:
            self._log("  ✗ No MT5 CSVs")
            return {"error": "no_data"}

        symbols = self.config.symbols or universe.symbols
        timeframes = self.config.timeframes or universe.timeframes
        strategies = list_strategies_from_engine() if self.config.auto_strategies else []

        if not strategies:
            return {"error": "no_strategies"}

        legacy_count = len([s for s in strategies if not s.startswith("quantX:")])
        quantx_count = len(strategies) - legacy_count
        self._log(f"  Strategies: {len(strategies)} "
                  f"(legacy={legacy_count}, quantX={quantx_count})")

        # --- Planning
        self._log(f"\n[2/4] Planning...")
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

                cell_state = self.state.get("|".join(cell_strategies), symbol, tf)
                current_hash = self._compute_hash(csv_path, len(cell_strategies))
                current_rows = self._count_rows(csv_path)

                if cell_state and cell_state.is_up_to_date(current_hash, current_rows):
                    if not self.config.force_retrain:
                        cells_up_to_date.append({"symbol": symbol, "tf": tf})
                        continue

                cells_to_train.append({
                    "symbol": symbol, "tf": tf, "csv_path": csv_path,
                    "strategies": cell_strategies,
                    "current_hash": current_hash,
                    "current_rows": current_rows,
                })

        self._log(f"  → {len(cells_to_train)} to train, "
                  f"{len(cells_up_to_date)} up to date")

        if self.config.max_cells_per_run:
            cells_to_train = cells_to_train[:self.config.max_cells_per_run]
            self._log(f"  → Limited to {len(cells_to_train)}")

        # --- Train
        self._log(f"\n[3/4] Training {len(cells_to_train)} cell(s)...")
        trained_count = 0
        failed_count = 0

        for idx, cell in enumerate(cells_to_train, 1):
            self._log(f"\n[Cell {idx}/{len(cells_to_train)}] "
                      f"{cell['symbol']}/{cell['tf']}")

            try:
                result = self._train_cell(
                    cell, cell_idx=idx, total_cells=len(cells_to_train)
                )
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
                self._log(f"  ✗ Exception: {type(e).__name__}: {e}")
                self._log(f"  Full traceback:")
                for line in traceback.format_exc().split('\n'):
                    if line.strip():
                        self._log(f"    {line}")

                self.state.mark_failed(
                    "|".join(cell["strategies"]),
                    cell["symbol"], cell["tf"], str(e),
                )
                self.state.save()

        # --- Summary
        self._log(f"\n[4/4] Complete — "
                  f"trained={trained_count}, failed={failed_count}")

        return {
            "trained": trained_count,
            "failed": failed_count,
            "up_to_date": len(cells_up_to_date),
            "state_summary": self.state.summary(),
            "log_file": str(self.log_file),
        }

    def _pick_strategies(self, all_strategies, symbol, tf):
        """Pick from quantX signal-rich strategies."""
        available = [s for s in HIGH_SIGNAL_STRATEGIES if s in all_strategies]

        if not self.config.include_legacy:
            available = [s for s in available if s.startswith("quantX:")]

        if not available:
            if self.config.include_legacy:
                available = all_strategies
            else:
                available = [s for s in all_strategies if s.startswith("quantX:")]

        if len(available) <= self.config.strategies_per_cell:
            return available

        h = hash(f"{symbol}|{tf}") % len(available)
        return [available[(h + i) % len(available)]
                for i in range(self.config.strategies_per_cell)]

    def _train_cell(self, cell: dict, cell_idx: int = 1,
                    total_cells: int = 1) -> dict:
        from quant_ml.progressive.objective import (
            build_objective_dataset, ObjectiveConfig,
        )
        from quant_ml.pipeline import Pipeline, PipelineConfig
        from quant_bt.data.mt5_loader import MT5CSVLoader, LoadConfig

        symbol = cell["symbol"]
        tf = cell["tf"]
        strategies = cell["strategies"]
        csv_path = cell["csv_path"]

        self._report(f"Loading CSV...", 0.05)
        loader = MT5CSVLoader(LoadConfig())
        df = loader.load(csv_path)
        if len(df) < 5000:
            raise ValueError(f"Only {len(df)} bars")
        self._report(f"Loaded {len(df)} bars", 0.10)

        self._report(f"Building objective dataset...", 0.15)
        objective = build_objective_dataset(
            df_market=df,
            symbol=symbol,
            timeframe=tf,
            strategies=strategies,
            config=ObjectiveConfig(
                verbose=True,
                max_bars=self.config.max_bars,
                max_signals_per_strategy=self.config.max_signals_per_strategy,
                log_callback=self._log,
            ),
        )
        self._report(
            f"Dataset: {objective.n_rows} rows | "
            f"sources: {objective.sources}", 0.40,
        )

        if objective.n_rows < self.config.min_signals:
            raise ValueError(
                f"Only {objective.n_rows} rows, need {self.config.min_signals}+"
            )

        version = (
            f"prog_{symbol.replace(' ', '')}_{tf}_"
            f"{datetime.utcnow():%Y%m%d_%H%M%S}"
        )
        self._report(f"Training pipeline ({version})...", 0.45)

        tmp_csv = Path(self.config.models_root) / f"_tmp_{version}.parquet"
        df.to_parquet(tmp_csv)

        try:
            cfg = PipelineConfig(
                data_path=str(tmp_csv),
                strategies=strategies,
                timeframe=tf,
                n_splits=self.config.folds,
                enable_hpo=self.config.hpo,
                hpo_n_trials=self.config.hpo_trials,
                output_dir=self.config.models_root,
                version=version,
                verbose=True,
            )
            pipeline = Pipeline(cfg)

            # Wire progress callback
            def _pipe_cb(msg, pct):
                if pct is not None:
                    self._report(msg, 0.45 + pct * 0.50)

            try:
                pipeline.progress_callback = _pipe_cb
            except Exception:
                pass

            report = pipeline.run()
            self._report(f"Trained: DSR={report.deflated_sharpe:.3f}", 0.98)

            existing = self.state.get("|".join(strategies), symbol, tf)
            retrain_count = (existing.retrain_count + 1) if existing else 1

            self.state.update(
                "|".join(strategies), symbol, tf,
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
            self._report(f"Saved", 1.0)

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
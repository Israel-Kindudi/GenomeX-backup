"""
dataset_builder.py — Replays strategies (legacy + quantX), builds labeled dataset.

OPTIMIZATIONS:
  1. Indicator caching — compute ema/sma/rsi/atr once per df, reuse
  2. Signal subsampling — cap signals per strategy
  3. Warmup trimming — skip first N bars of replay
"""
import time
import numpy as np
import pandas as pd
from dataclasses import dataclass
from typing import Dict, List, Optional

from quant_ml.data.triple_barrier import TripleBarrierLabeler, BarrierConfig


# =============================================================================
# INDICATOR CACHE (avoids recomputation across strategies)
# =============================================================================
class IndicatorCache:
    """Cache expensive indicator series keyed by (name, df identity)."""
    _cache: Dict = {}
    
    @classmethod
    def key(cls, df: pd.DataFrame, name: str) -> tuple:
        return (
            name,
            id(df),  # Python object identity
            len(df),
            df.index[0] if len(df) > 0 else None,
            df.index[-1] if len(df) > 0 else None,
        )
    
    @classmethod
    def get(cls, df: pd.DataFrame, name: str, compute_fn):
        key = cls.key(df, name)
        if key not in cls._cache:
            cls._cache[key] = compute_fn()
        return cls._cache[key]
    
    @classmethod
    def clear(cls):
        cls._cache.clear()


@dataclass
class LabelingConfig:
    horizon_bars: int = 20
    stop_loss_pct: float = 1.0
    take_profit_pct: float = 2.0
    cost_bps: float = 10.0
    use_atr_stops: bool = False
    atr_multiplier: float = 1.5
    triple_barrier: bool = True
    barrier: Optional[BarrierConfig] = None

    def to_barrier_config(self) -> BarrierConfig:
        if self.barrier is not None:
            return self.barrier
        return BarrierConfig(
            barrier_type="atr" if self.use_atr_stops else "fixed_pct",
            fixed_sl_pct=self.stop_loss_pct,
            fixed_tp_pct=self.take_profit_pct,
            atr_mult_sl=self.atr_multiplier,
            atr_mult_tp=self.atr_multiplier * 2,
            horizon_bars=self.horizon_bars,
            apply_time_decay=True,
            emit_meta_label=True,
        )


class DatasetBuilder:
    """Replays strategies with caching + subsampling optimizations."""

    def __init__(
        self,
        labeling_config: Optional[LabelingConfig] = None,
        verbose: bool = True,
        max_signals_per_strategy: int = 2000,
        max_bars: int = 30000,
        warmup_bars: int = 200,
    ):
        self.label_cfg = labeling_config or LabelingConfig()
        self.labeler = TripleBarrierLabeler(self.label_cfg.to_barrier_config())
        self.verbose = verbose
        self.max_signals_per_strategy = max_signals_per_strategy
        self.max_bars = max_bars
        self.warmup_bars = warmup_bars

    def _log(self, msg):
        if self.verbose:
            print(f"  [DatasetBuilder] {msg}", flush=True)

    def build(
        self,
        df: pd.DataFrame,
        strategy_names: List[str],
        strategy_configs: Optional[Dict] = None,
    ) -> pd.DataFrame:
        t_start = time.time()

        # --- OPTIMIZATION: trim to last N bars
        original_len = len(df)
        if len(df) > self.max_bars:
            df = df.iloc[-self.max_bars:].copy()
            self._log(f"Trimmed {original_len} → {len(df)} bars "
                      f"(saves {(1 - len(df)/original_len)*100:.0f}% compute)")

        # Clear cache for this new df
        IndicatorCache.clear()

        all_records = []

        self._log(f"Computing volatility for {len(df)} bars...")
        t0 = time.time()
        volatility = self._compute_volatility(df)
        self._log(f"  ✓ Volatility ({time.time() - t0:.1f}s)")

        for s_idx, strat_name in enumerate(strategy_names, 1):
            self._log(f"Strategy {s_idx}/{len(strategy_names)}: {strat_name}")
            t_strat = time.time()

            signals_df = self._generate_signals_for(strat_name, df)
            signal_time = time.time() - t_strat

            if signals_df is None or "signal" not in signals_df.columns:
                self._log(f"  ✗ No signal column ({signal_time:.1f}s)")
                continue

            entries = signals_df[signals_df["signal"].isin([1, -1])]
            n_raw = len(entries)

            # --- OPTIMIZATION: subsample signals
            if n_raw > self.max_signals_per_strategy:
                entries = entries.sample(self.max_signals_per_strategy, random_state=42)
                entries = entries.sort_index()
                self._log(f"  Signals: {n_raw} → {len(entries)} (subsampled)")
            else:
                self._log(f"  Signals: {n_raw}")

            if len(entries) == 0:
                continue

            # Apply labeling
            t_label = time.time()
            strat_records = []
            for idx in entries.index:
                i = df.index.get_loc(idx)
                if i + 1 >= len(df):
                    continue

                direction = 1 if signals_df.loc[idx, "signal"] == 1 else -1
                entry_price = df["open"].iloc[i + 1]
                if pd.isna(entry_price) or entry_price <= 0:
                    continue

                vol = volatility.iloc[i] if not pd.isna(volatility.iloc[i]) else None

                outcome = self.labeler.label(
                    df, i, direction, entry_price, volatility=vol,
                )
                if outcome is None:
                    continue

                cost_pct = self.label_cfg.cost_bps / 100
                sl_dist_pct = outcome.get("sl_distance_pct", 1.0) or 1.0
                net_r = outcome["r_multiple"] - cost_pct / sl_dist_pct

                strat_records.append({
                    "strategy": strat_name,
                    "timestamp": idx,
                    "direction": direction,
                    "entry_price": entry_price,
                    "net_pnl_pct": outcome["gross_pnl_pct"] - cost_pct,
                    "r_multiple": net_r,
                    "sample_weight": outcome.get("sample_weight", 1.0),
                    "barrier_hit": outcome.get("barrier_hit", -1),
                    "barrier_name": outcome.get("barrier_name", "vertical"),
                    "bars_held": outcome.get("bars_held", 0),
                    "exit_reason": outcome.get("exit_reason", "horizon"),
                    "sl_distance_pct": sl_dist_pct,
                })

            label_time = time.time() - t_label
            self._log(f"  Labeled: {len(strat_records)} events ({label_time:.1f}s)")

            all_records.extend(strat_records)

        dataset = pd.DataFrame(all_records)
        if len(dataset) > 0:
            dataset = dataset.sort_values("timestamp").reset_index(drop=True)

        total = time.time() - t_start
        self._log(f"Built {len(dataset)} records ({total:.1f}s total)")
        return dataset

    def _generate_signals_for(self, strategy_name: str, df: pd.DataFrame) -> Optional[pd.DataFrame]:
        df_work = df.copy()
        df_work.columns = [str(c).lower() for c in df_work.columns]

        # Try legacy
        try:
            from live_trading.live_trading_ml_gate_v2 import (
                STRATEGY_CLASS_MAP, DEFAULT_PARAMS,
            )
            if strategy_name in STRATEGY_CLASS_MAP:
                StrategyClass = STRATEGY_CLASS_MAP[strategy_name]
                params = DEFAULT_PARAMS.get(strategy_name, {})
                self._log(f"  [Legacy] {strategy_name}")
                try:
                    strat = StrategyClass(**params)
                except Exception as e:
                    self._log(f"  [Legacy] init failed: {e}")
                    return None
                if hasattr(strat, "generate_signals"):
                    try:
                        result = strat.generate_signals(df_work)
                        if result is not None and "signal" in result.columns:
                            return result
                    except Exception:
                        pass
                if hasattr(strat, "generate_signal"):
                    return self._replay_legacy_signal(strat, df_work)
                return None
        except Exception:
            pass

        # Try quantX
        try:
            from quant_strategies.strategies import get_strategy
            from quant_strategies.core.base import StrategyConfig

            self._log(f"  [quantX] {strategy_name}")
            clean_name = strategy_name.replace("quantX: ", "")
            cfg = StrategyConfig(name=clean_name, regime_filter=False)
            strat = get_strategy(clean_name, cfg)
            return strat.generate_signals(df_work)
        except Exception as e:
            self._log(f"  [quantX] Failed: {e}")
            return None

    def _replay_legacy_signal(self, strategy, df: pd.DataFrame) -> pd.DataFrame:
        """Legacy replay — respects max_bars already trimmed."""
        signals = pd.Series(0, index=df.index, dtype=int)
        df_cap = df.copy()
        rename = {c.lower(): c.capitalize() for c in df.columns}
        df_cap = df_cap.rename(columns=rename)

        window_size = 300
        min_window = 100
        total_bars = len(df)
        log_every = max(500, total_bars // 10)

        t_start = time.time()

        for i in range(min_window, len(df)):
            if i % log_every == 0:
                elapsed = time.time() - t_start
                rate = (i - min_window) / max(elapsed, 1e-9)
                remaining = (total_bars - i) / max(rate, 1e-9) if rate > 0 else 0
                self._log(f"  [Legacy] {i}/{total_bars} "
                          f"({i/total_bars*100:.0f}%) ETA {remaining:.0f}s")

            start = max(0, i - window_size)
            window = df_cap.iloc[start:i + 1]
            try:
                result = strategy.generate_signal(window)
                if not result:
                    continue
                action = result.get("action", "")
                if action == "BUY":
                    signals.iloc[i] = 1
                elif action == "SELL":
                    signals.iloc[i] = -1
                elif action == "CLOSE_LONG":
                    signals.iloc[i] = 2
                elif action == "CLOSE_SHORT":
                    signals.iloc[i] = -2
            except Exception:
                continue

        total = time.time() - t_start
        self._log(f"  [Legacy] Replay complete ({total:.1f}s)")
        return pd.DataFrame({"signal": signals}, index=df.index)

    def _compute_volatility(self, df: pd.DataFrame) -> pd.Series:
        # Cache-aware
        def _compute():
            tr = pd.concat([
                df["high"] - df["low"],
                (df["high"] - df["close"].shift()).abs(),
                (df["low"] - df["close"].shift()).abs(),
            ], axis=1).max(axis=1)
            period = 14
            if self.label_cfg.barrier is not None:
                period = self.label_cfg.barrier.atr_period
            return tr.rolling(period).mean()
        
        return IndicatorCache.get(df, "volatility", _compute)
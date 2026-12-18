"""
objective.py — Training objective with caching + subsampling + trimming.

OPTIMIZATIONS:
  1. IndicatorCache — reuse computed indicators across strategies
  2. Signal subsampling — cap signals per strategy (default 2000)
  3. Bar trimming — reduce lookback window (default 30000 bars)
  4. Live trade subsampling — cap live trades (default 5000)
  5. Fast symbol/timeframe filtering before heavy work

Every step logs with timing so you see bottlenecks immediately.
"""
import hashlib
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

import numpy as np
import pandas as pd


# =============================================================================
# INDICATOR CACHE — shared across all strategies
# =============================================================================
class IndicatorCache:
    """Cache expensive indicator series keyed by (name, df identity)."""
    _cache: Dict = {}

    @classmethod
    def key(cls, df: pd.DataFrame, name: str) -> tuple:
        return (
            name,
            id(df),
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


# =============================================================================
# CONFIG
# =============================================================================
@dataclass
class ObjectiveConfig:
    include_backtest_signals: bool = True
    include_live_trades: bool = True
    include_backtest_verdicts: bool = True
    live_trade_weight: float = 2.0
    min_live_trades: int = 5
    min_backtest_verdicts: int = 20
    lookback_days: int = 365
    verbose: bool = True

    # --- OPTIMIZATION PARAMS ---
    max_bars: int = 30000                 # trim to last N bars
    max_signals_per_strategy: int = 2000  # cap signals per strategy
    max_live_trades: int = 5000           # cap live trades processed
    max_legacy_replay_bars: int = 10000   # cap legacy replay window
    log_callback: Optional[Callable[[str], None]] = None


@dataclass
class ObjectiveDataset:
    df: pd.DataFrame
    data_fingerprint: str
    sources: Dict[str, int] = field(default_factory=dict)

    @property
    def n_rows(self) -> int:
        return len(self.df)


# =============================================================================
# BUILDER
# =============================================================================
def build_objective_dataset(
    df_market: pd.DataFrame,
    symbol: str,
    timeframe: str,
    strategies: List[str],
    config: ObjectiveConfig = None,
) -> ObjectiveDataset:
    """
    Build the hybrid dataset from 3 sources with caching + subsampling.

    Logs every step with:
      - Elapsed time per step
      - Running total
      - Item counts (signals, trades, verdicts)
    """
    from quant_ml.progressive.discovery import (
        load_live_trades, load_backtest_signals,
    )
    from quant_ml.data.dataset_builder import DatasetBuilder, LabelingConfig
    from quant_ml.data.feature_pipeline import FeaturePipeline
    from quant_ml.data.triple_barrier import BarrierConfig

    config = config or ObjectiveConfig()
    verbose = config.verbose

    t_global = time.time()
    all_dfs = []
    sources = {}

    def _log(msg, elapsed_start=None):
        if not verbose:
            return
        total_elapsed = time.time() - t_global
        if elapsed_start is not None:
            step_elapsed = time.time() - elapsed_start
            line = (f"  [Objective] {msg} "
                    f"(step {step_elapsed:.1f}s, total {total_elapsed:.1f}s)")
        else:
            line = f"  [Objective] {msg}"

        if config.log_callback is not None:
            config.log_callback(line)
        else:
            print(line, flush=True)

    _log(f"═══ Building objective dataset for {symbol}/{timeframe} ═══")
    _log(f"  Strategies: {strategies}")
    _log(f"  Market data: {len(df_market)} bars")

    # -------------------------------------------------------------------------
    # 0. Trim lookback (biggest speed win for indicators)
    # -------------------------------------------------------------------------
    original_bars = len(df_market)
    if len(df_market) > config.max_bars:
        df_market = df_market.iloc[-config.max_bars:].copy()
        _log(f"  Trimmed: {original_bars} → {len(df_market)} bars "
             f"(saves {(1 - len(df_market)/original_bars)*100:.0f}% compute)")

    # Clear indicator cache for fresh df
    IndicatorCache.clear()

    # -------------------------------------------------------------------------
    # 1. Historical signal replay (per strategy, timed)
    # -------------------------------------------------------------------------
    if config.include_backtest_signals:
        _log(f"")
        _log(f"[1/3] Historical signal replay ({len(strategies)} strategies)")
        t_source = time.time()

        labeling = LabelingConfig(
            barrier=BarrierConfig(barrier_type="atr", horizon_bars=20),
        )
        builder = DatasetBuilder(
            labeling,
            verbose=verbose,
            max_signals_per_strategy=config.max_signals_per_strategy,
            max_bars=config.max_bars,
            warmup_bars=200,
        )

        hist_records = []

        for s_idx, strat_name in enumerate(strategies, 1):
            _log(f"  [{s_idx}/{len(strategies)}] Replaying {strat_name}...")
            t_strat = time.time()

            try:
                signals_df = builder._generate_signals_for(strat_name, df_market)
                if signals_df is None or "signal" not in signals_df.columns:
                    _log(f"    ✗ No signals from {strat_name}")
                    continue

                entries = signals_df[signals_df["signal"].isin([1, -1])]
                n_raw = len(entries)
                signal_time = time.time() - t_strat
                _log(f"    → {n_raw} raw signals in {signal_time:.1f}s")

                if n_raw == 0:
                    continue

                # Subsampling
                if n_raw > config.max_signals_per_strategy:
                    entries = entries.sample(
                        config.max_signals_per_strategy, random_state=42
                    ).sort_index()
                    _log(f"    → Subsampled to {len(entries)} signals")

                # Label each entry
                t_label = time.time()
                volatility = builder._compute_volatility(df_market)
                strat_records = []

                for idx in entries.index:
                    i = df_market.index.get_loc(idx)
                    if i + 1 >= len(df_market):
                        continue

                    direction = 1 if signals_df.loc[idx, "signal"] == 1 else -1
                    entry_price = df_market["open"].iloc[i + 1]
                    if pd.isna(entry_price) or entry_price <= 0:
                        continue

                    vol = volatility.iloc[i] if not pd.isna(volatility.iloc[i]) else None

                    outcome = builder.labeler.label(
                        df_market, i, direction, entry_price, volatility=vol,
                    )
                    if outcome is None:
                        continue

                    cost_pct = builder.label_cfg.cost_bps / 100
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
                        "source": "historical",
                    })

                label_time = time.time() - t_label
                _log(f"    → {len(strat_records)} labeled ({label_time:.1f}s)")
                hist_records.extend(strat_records)

            except Exception as e:
                _log(f"    ✗ {strat_name} failed: {type(e).__name__}: {e}")
                continue

        if hist_records:
            hist_df = pd.DataFrame(hist_records)
            all_dfs.append(hist_df)
            sources["historical"] = len(hist_df)
            _log(f"  ✓ Historical: {len(hist_df)} signals "
                 f"({time.time() - t_source:.1f}s)")
        else:
            _log(f"  ✗ No historical signals")

    # -------------------------------------------------------------------------
    # 2. Live trades
    # -------------------------------------------------------------------------
    if config.include_live_trades:
        _log(f"")
        _log(f"[2/3] Live trade processing")
        t_source = time.time()

        try:
            live_df = load_live_trades()
            _log(f"  Loaded {len(live_df)} live trades")
        except Exception as e:
            _log(f"  ✗ Load failed: {e}")
            live_df = pd.DataFrame()

        # OPTIMIZATION: pre-filter to this symbol/timeframe before feature extraction
        if len(live_df) > 0:
            try:
                # Fast filter
                if "symbol" in live_df.columns:
                    live_df["_sym_str"] = live_df["symbol"].astype(str)
                    live_df = live_df[
                        live_df["_sym_str"].str.contains(symbol, na=False, regex=False)
                    ]
                if "timeframe" in live_df.columns and timeframe:
                    live_df["_tf_str"] = live_df["timeframe"].astype(str)
                    live_df = live_df[live_df["_tf_str"] == timeframe]

                _log(f"  Filtered to {len(live_df)} matching "
                     f"{symbol}/{timeframe}")

                # Cap
                if len(live_df) > config.max_live_trades:
                    live_df = live_df.head(config.max_live_trades)
                    _log(f"  Capped to {config.max_live_trades} trades")
            except Exception as e:
                _log(f"  ⚠ Filter failed: {e}")

        if len(live_df) >= config.min_live_trades:
            try:
                fp = FeaturePipeline(df_market)
                _log(f"  Feature pipeline ready")

                records = []
                n_matched = 0
                n_extract_fail = 0
                n_time_missing = 0

                t_loop = time.time()
                log_every = max(100, len(live_df) // 10)

                for row_idx, trade in live_df.iterrows():
                    if (row_idx + 1) % log_every == 0:
                        _log(f"    ... {row_idx+1}/{len(live_df)} "
                             f"({n_matched} matched)")

                    try:
                        entry_time = pd.to_datetime(
                            trade.get("entry_time"), errors="coerce"
                        )
                        if pd.isna(entry_time) or entry_time not in df_market.index:
                            n_time_missing += 1
                            continue

                        strategy = str(trade.get("strategy", "unknown"))
                        direction = 1 if trade.get("action") == "BUY" else -1

                        try:
                            r_multiple = float(trade.get("pnl", 0) or 0)
                        except (TypeError, ValueError):
                            r_multiple = 0.0
                        if "r_multiple" in trade and pd.notna(trade["r_multiple"]):
                            try:
                                r_multiple = float(trade["r_multiple"])
                            except (TypeError, ValueError):
                                pass

                        feats = fp.extract(entry_time, strategy, direction)
                        feats.update({
                            "strategy": strategy,
                            "timestamp": entry_time,
                            "direction": direction,
                            "entry_price": float(trade.get("entry_price", 0) or 0),
                            "net_pnl_pct": r_multiple * 100,
                            "r_multiple": r_multiple,
                            "sample_weight": float(config.live_trade_weight),
                            "source": "live_trade",
                            "barrier_name": "vertical",
                            "barrier_hit": -1,
                        })
                        records.append(feats)
                        n_matched += 1

                    except Exception:
                        n_extract_fail += 1

                loop_time = time.time() - t_loop
                _log(f"  ✓ Matched {n_matched} live trades ({loop_time:.1f}s)")
                _log(f"    Skipped: time_missing={n_time_missing}, "
                     f"extract_fail={n_extract_fail}")

                if records:
                    all_dfs.append(pd.DataFrame(records))
                    sources["live_trade"] = len(records)

            except Exception as e:
                _log(f"  ✗ Live trade processing failed: {e}")
        else:
            _log(f"  Skipped — only {len(live_df)} trades (min {config.min_live_trades})")

    # -------------------------------------------------------------------------
    # 3. Backtest verdicts
    # -------------------------------------------------------------------------
    if config.include_backtest_verdicts:
        _log(f"")
        _log(f"[3/3] Backtest verdict processing")
        t_source = time.time()

        try:
            bt_df = load_backtest_signals()
            _log(f"  Loaded {len(bt_df)} backtest verdicts")
        except Exception as e:
            _log(f"  ✗ Load failed: {e}")
            bt_df = pd.DataFrame()

        if len(bt_df) >= config.min_backtest_verdicts:
            try:
                records = []
                for _, bt in bt_df.iterrows():
                    bt_symbol = str(bt.get("symbol", ""))
                    bt_strategy = str(bt.get("strategy", ""))
                    if bt_symbol and symbol not in bt_symbol:
                        continue
                    if bt_strategy and not any(
                        s in bt_strategy or bt_strategy in s for s in strategies
                    ):
                        continue

                    try:
                        oos_sharpe = float(bt.get("oos_sharpe", 0) or 0)
                        oos_return = float(bt.get("oos_return_pct", 0) or 0)
                    except (TypeError, ValueError):
                        continue

                    if oos_sharpe == 0:
                        continue

                    synthetic_r = oos_sharpe * 0.3
                    records.append({
                        "strategy": bt_strategy,
                        "timestamp": pd.Timestamp.now(),
                        "direction": 1 if oos_return > 0 else -1,
                        "r_multiple": synthetic_r,
                        "net_pnl_pct": oos_return,
                        "sample_weight": 0.5,
                        "source": "backtest_verdict",
                        "barrier_name": "vertical",
                        "barrier_hit": -1,
                    })

                total_time = time.time() - t_source
                _log(f"  ✓ {len(records)} verdicts matched ({total_time:.1f}s)")
                if records:
                    all_dfs.append(pd.DataFrame(records))
                    sources["backtest_verdict"] = len(records)
            except Exception as e:
                _log(f"  ✗ Backtest verdict processing failed: {e}")
        else:
            _log(f"  Skipped — only {len(bt_df)} verdicts (min {config.min_backtest_verdicts})")

    # -------------------------------------------------------------------------
    # Combine
    # -------------------------------------------------------------------------
    _log(f"")
    _log(f"[Combine] Merging {len(all_dfs)} source(s)...")
    t_combine = time.time()

    if not all_dfs:
        _log(f"  ✗ No data from any source")
        raise ValueError(
            f"No training data could be built for {symbol}/{timeframe}. "
            f"Check that strategies produce signals and data files exist."
        )

    combined = pd.concat(all_dfs, ignore_index=True, sort=False)
    _log(f"  Combined: {len(combined)} rows, {len(combined.columns)} columns")

    combined = combined.fillna(0)
    _log(f"  Filled NaNs")

    combined = combined.sort_values("timestamp").reset_index(drop=True)
    _log(f"  Sorted by timestamp")

    # Fingerprint — FIXED with str()
    _log(f"[Fingerprint] Computing hash...")
    fp_components = [
        str(len(combined)),
        str(combined["timestamp"].min()),
        str(combined["timestamp"].max()),
        str(sorted(sources.items())),
    ]
    fingerprint = hashlib.sha256(
        "|".join(fp_components).encode()
    ).hexdigest()[:16]
    _log(f"  → {fingerprint}")

    combine_time = time.time() - t_combine
    total_time = time.time() - t_global
    _log(f"")
    _log(f"═══ Complete: {len(combined)} rows "
         f"(combine {combine_time:.1f}s, total {total_time:.1f}s) ═══")
    _log(f"    Sources: {sources}")

    return ObjectiveDataset(
        df=combined,
        data_fingerprint=fingerprint,
        sources=sources,
    )
"""
triple_barrier.py — Triple-barrier labeling with time-decay weights.

Implements López de Prado's triple-barrier method:
  - Upper barrier: take-profit
  - Lower barrier: stop-loss
  - Vertical barrier: time horizon

Supports volatility-scaled barriers (ATR or σ·√h) and emits
meta-labels (which barrier was hit) for downstream meta-modeling.
"""
import numpy as np
import pandas as pd
from dataclasses import dataclass
from enum import Enum
from typing import Optional, Tuple


class Barrier(Enum):
    UPPER = "upper"
    LOWER = "lower"
    VERTICAL = "vertical"


@dataclass
class BarrierConfig:
    """Configuration for triple-barrier labeling."""
    barrier_type: str = "atr"       # "fixed_pct" | "atr" | "sigma"
    fixed_sl_pct: float = 1.0
    fixed_tp_pct: float = 2.0
    atr_period: int = 14
    atr_mult_sl: float = 1.5
    atr_mult_tp: float = 3.0
    sigma_window: int = 30
    sigma_mult_sl: float = 1.0
    sigma_mult_tp: float = 2.0
    horizon_bars: int = 20
    emit_meta_label: bool = True
    apply_time_decay: bool = True
    time_decay_halflife: float = 10.0


class TripleBarrierLabeler:
    """Labels trades using triple-barrier method."""

    def __init__(self, config: BarrierConfig):
        self.cfg = config

    def label(
        self,
        df: pd.DataFrame,
        entry_idx: int,
        direction: int,
        entry_price: float,
        strategy_sl: Optional[float] = None,
        strategy_tp: Optional[float] = None,
        volatility: Optional[float] = None,
    ) -> Optional[dict]:
        """Label one trade. Returns dict with barrier_hit, exit_price, r_multiple."""
        cfg = self.cfg

        if strategy_sl is not None and strategy_tp is not None:
            sl_price = strategy_sl
            tp_price = strategy_tp
        else:
            sl_price, tp_price = self._compute_barriers(
                df, entry_idx, direction, entry_price, volatility
            )

        risk_dist = abs(entry_price - sl_price)
        if risk_dist == 0:
            return None

        horizon_end = min(entry_idx + cfg.horizon_bars, len(df) - 1)
        exit_price = None
        exit_reason = None
        barrier_hit = None
        bars_held = 0

        for j in range(entry_idx + 1, horizon_end + 1):
            high = df["high"].iloc[j]
            low = df["low"].iloc[j]

            if direction == 1:
                sl_hit = low <= sl_price
                tp_hit = high >= tp_price
            else:
                sl_hit = high >= sl_price
                tp_hit = low <= tp_price

            if sl_hit and tp_hit:
                exit_price = sl_price
                exit_reason = "stop_loss"
                barrier_hit = Barrier.LOWER
                bars_held = j - entry_idx
                break
            elif sl_hit:
                exit_price = sl_price
                exit_reason = "stop_loss"
                barrier_hit = Barrier.LOWER
                bars_held = j - entry_idx
                break
            elif tp_hit:
                exit_price = tp_price
                exit_reason = "take_profit"
                barrier_hit = Barrier.UPPER
                bars_held = j - entry_idx
                break

        if exit_price is None:
            exit_price = df["close"].iloc[horizon_end]
            exit_reason = "horizon"
            barrier_hit = Barrier.VERTICAL
            bars_held = horizon_end - entry_idx

        pnl = (exit_price - entry_price) * direction
        r_multiple = pnl / risk_dist

        if cfg.apply_time_decay and bars_held > 0:
            weight = float(np.exp(-bars_held / cfg.time_decay_halflife))
        else:
            weight = 1.0

        result = {
            "exit_price": exit_price,
            "exit_reason": exit_reason,
            "exit_bar": entry_idx + bars_held,
            "bars_held": bars_held,
            "gross_pnl_pct": pnl / entry_price * 100,
            "r_multiple": r_multiple,
            "sample_weight": weight,
            "sl_distance_pct": risk_dist / entry_price * 100,
        }

        if cfg.emit_meta_label:
            result["barrier_hit"] = (
                1 if barrier_hit == Barrier.UPPER
                else 0 if barrier_hit == Barrier.LOWER
                else -1
            )
            result["barrier_name"] = barrier_hit.value

        return result

    def _compute_barriers(
        self, df, entry_idx, direction, entry_price, volatility
    ) -> Tuple[float, float]:
        cfg = self.cfg

        if cfg.barrier_type == "fixed_pct":
            sl_dist = entry_price * cfg.fixed_sl_pct / 100
            tp_dist = entry_price * cfg.fixed_tp_pct / 100
        elif cfg.barrier_type == "atr":
            if volatility is None:
                tr = pd.concat([
                    df["high"] - df["low"],
                    (df["high"] - df["close"].shift()).abs(),
                    (df["low"] - df["close"].shift()).abs(),
                ], axis=1).max(axis=1)
                volatility = tr.rolling(cfg.atr_period).mean().iloc[entry_idx]
            if pd.isna(volatility) or volatility == 0:
                sl_dist = entry_price * 0.01
                tp_dist = entry_price * 0.02
            else:
                sl_dist = volatility * cfg.atr_mult_sl
                tp_dist = volatility * cfg.atr_mult_tp
        elif cfg.barrier_type == "sigma":
            if volatility is None:
                volatility = df["close"].pct_change().rolling(
                    cfg.sigma_window
                ).std().iloc[entry_idx]
            if pd.isna(volatility) or volatility == 0:
                sl_dist = entry_price * 0.01
                tp_dist = entry_price * 0.02
            else:
                h = cfg.horizon_bars
                sl_dist = entry_price * volatility * np.sqrt(h) * cfg.sigma_mult_sl
                tp_dist = entry_price * volatility * np.sqrt(h) * cfg.sigma_mult_tp
        else:
            raise ValueError(f"Unknown barrier_type: {cfg.barrier_type}")

        if direction == 1:
            return entry_price - sl_dist, entry_price + tp_dist
        else:
            return entry_price + sl_dist, entry_price - tp_dist
"""
Triple-barrier labeling and purged K-fold for Phase 4.

Design decisions (see docs/HANDOFF_V3.md §5):

- Barrier geometry is PER FOLD. The caller passes tp_atr_mult and sl_atr_mult
  per signal, not as a single constant. Across the three target cells, rr
  ranges 1.39 to 3.92 depending on fold; a fixed rr would mislabel signals
  whose strategy used a different multiplier.

- max_hold_bars is REQUIRED, no default. It is the parameter most likely to
  silently invalidate the labels (if too short, most labels are 'time' and the
  model learns drift). Use propose_max_hold_bars() to get a starting value,
  then sweep {30, 60, 120} and check the label distribution before fitting.

- No lookahead. Barrier checks use bars > i only. Features (computed by the
  caller) use bars <= i only.

- Purged K-fold with embargo is provided for cross-validation. The embargo
  must cover the maximum label horizon, because labels overlap in time.
"""

from __future__ import annotations

from typing import Iterator, Optional, Tuple

import numpy as np
import pandas as pd


def triple_barrier_labels(
    df: pd.DataFrame,
    signals: pd.DataFrame,
    tp_atr_mult,
    sl_atr_mult,
    max_hold_bars: int,
    atr_col: str = "atr",
    high_col: str = "High",
    low_col: str = "Low",
    close_col: str = "Close",
) -> pd.DataFrame:
    """
    Label each signal by which barrier it hits first.

    Parameters
    ----------
    df : DataFrame
        OHLC with an ATR column. Must be the SAME df used to generate signals,
        so that df.index aligns with signal['signal_idx'].
    signals : DataFrame
        One row per primary signal. Required columns:
            signal_idx : int   index into df where the signal fired
            entry      : float entry price from the signal
            action     : str   'BUY' or 'SELL'
    tp_atr_mult, sl_atr_mult : float or array-like
        ATR multiples for the TP and SL barriers. Scalars apply to all signals;
        arrays must be the same length as signals and are aligned by position.
    max_hold_bars : int
        Time barrier. If neither TP nor SL is hit within this many bars after
        the signal, the label is 'time' and pnl is the close at that bar.

    Returns
    -------
    DataFrame with one row per input signal:
        signal_idx, entry, tp, sl, exit_idx, exit_kind ('tp'|'sl'|'time'),
        bars_held, pnl, label (1 if exit_kind == 'tp' else 0)
    """
    if max_hold_bars is None or max_hold_bars < 1:
        raise ValueError("max_hold_bars must be a positive int (no default; pass explicitly)")
    if atr_col not in df.columns:
        raise ValueError(f"df is missing ATR column '{atr_col}'")
    if high_col not in df.columns or low_col not in df.columns or close_col not in df.columns:
        raise ValueError("df must have High, Low, Close columns")

    n_sig = len(signals)
    tp_mult = _as_array(tp_atr_mult, n_sig, "tp_atr_mult")
    sl_mult = _as_array(sl_atr_mult, n_sig, "sl_atr_mult")

    highs = df[high_col].to_numpy()
    lows = df[low_col].to_numpy()
    closes = df[close_col].to_numpy()
    atrs = df[atr_col].to_numpy()
    n = len(df)

    rows = []
    for k in range(n_sig):
        sig = signals.iloc[k]
        i = int(sig["signal_idx"])
        entry = float(sig["entry"])
        action = str(sig["action"]).upper()

        if action not in ("BUY", "SELL"):
            raise ValueError(f"signal {k}: action must be BUY or SELL, got {action!r}")
        if i < 0 or i >= n:
            raise ValueError(f"signal {k}: signal_idx {i} out of range [0, {n})")
        if i + 1 >= n:
            rows.append(_degenerate_row(i, entry, np.nan, np.nan, "time", 0, 0.0))
            continue

        a = atrs[i]
        if not np.isfinite(a) or a <= 0:
            rows.append(_degenerate_row(i, entry, np.nan, np.nan, "time", 0, 0.0))
            continue

        if action == "BUY":
            tp = entry + tp_mult[k] * a
            sl = entry - sl_mult[k] * a
        else:
            tp = entry - tp_mult[k] * a
            sl = entry + sl_mult[k] * a

        exit_idx, exit_kind = _first_hit(highs, lows, i, tp, sl, max_hold_bars, action)

        if exit_kind == "tp":
            exit_price = tp
        elif exit_kind == "sl":
            exit_price = sl
        else:
            exit_price = closes[exit_idx]

        if action == "BUY":
            pnl = exit_price - entry
        else:
            pnl = entry - exit_price

        rows.append({
            "signal_idx": i,
            "entry": entry,
            "tp": float(tp),
            "sl": float(sl),
            "exit_idx": int(exit_idx),
            "exit_kind": exit_kind,
            "bars_held": int(exit_idx - i),
            "pnl": float(pnl),
            "label": 1 if exit_kind == "tp" else 0,
        })

    return pd.DataFrame(rows)


def _first_hit(highs, lows, i, tp, sl, max_hold, action):
    """
    Walk forward from i+1 to i+max_hold. Return (exit_idx, kind).

    Intrabar ambiguity: if a bar's range contains both tp and sl, assume the
    STOP was hit first. This biases labels pessimistic, which is the safe
    direction for a filter. Reads only bars with index > i.
    """
    end = min(i + max_hold, len(highs) - 1)
    if action == "BUY":
        for j in range(i + 1, end + 1):
            hit_sl = lows[j] <= sl
            hit_tp = highs[j] >= tp
            if hit_sl and hit_tp:
                return j, "sl"
            if hit_sl:
                return j, "sl"
            if hit_tp:
                return j, "tp"
    else:
        for j in range(i + 1, end + 1):
            hit_sl = highs[j] >= sl
            hit_tp = lows[j] <= tp
            if hit_sl and hit_tp:
                return j, "sl"
            if hit_sl:
                return j, "sl"
            if hit_tp:
                return j, "tp"
    return end, "time"


def _as_array(x, n, name):
    if np.isscalar(x):
        return np.full(n, float(x))
    arr = np.asarray(x, dtype=float)
    if arr.shape != (n,):
        raise ValueError(f"{name} must be scalar or length {n}, got shape {arr.shape}")
    return arr


def _degenerate_row(i, entry, tp, sl, kind, bars_held, pnl):
    return {
        "signal_idx": i,
        "entry": entry,
        "tp": tp,
        "sl": sl,
        "exit_idx": i,
        "exit_kind": kind,
        "bars_held": bars_held,
        "pnl": pnl,
        "label": 1 if kind == "tp" else 0,
    }


def meta_labels(primary_signals: pd.DataFrame, primary_outcomes: pd.DataFrame) -> pd.Series:
    """
    Standard meta-labeling: 1 if the primary signal was profitable, else 0.
    In Phase 4 v1 this is identical to 'label' from triple_barrier_labels.
    Kept separate because the abstraction may diverge later.
    """
    if len(primary_signals) != len(primary_outcomes):
        raise ValueError(
            f"length mismatch: {len(primary_signals)} signals vs "
            f"{len(primary_outcomes)} outcomes"
        )
    if "pnl" not in primary_outcomes.columns:
        raise ValueError("primary_outcomes must have a 'pnl' column")
    return (primary_outcomes["pnl"] > 0).astype(int).rename("meta_label")


def purged_kfold_indices(
    n_samples: int,
    n_splits: int,
    embargo_pct: float,
    label_horizon: Optional[int] = None,
) -> Iterator[Tuple[np.ndarray, np.ndarray]]:
    """
    Purged K-fold with embargo for time-series data with overlapping labels.

    label_horizon : int, optional
        If provided, training samples whose label window overlaps the test
        block are purged. For triple-barrier labels, pass max_hold_bars here.
    """
    if n_samples < n_splits:
        raise ValueError(f"n_samples ({n_samples}) < n_splits ({n_splits})")
    if not (0.0 <= embargo_pct < 1.0):
        raise ValueError(f"embargo_pct must be in [0, 1), got {embargo_pct}")

    fold_sizes = np.full(n_splits, n_samples // n_splits, dtype=int)
    fold_sizes[: n_samples % n_splits] += 1

    embargo = int(np.ceil(embargo_pct * n_samples))
    if label_horizon is None:
        label_horizon = 0

    all_idx = np.arange(n_samples)
    start = 0
    for k in range(n_splits):
        size = fold_sizes[k]
        test_start, test_end = start, start + size
        test_idx = all_idx[test_start:test_end]

        purge_lo = test_start - label_horizon
        purge_hi = test_end + label_horizon
        embargo_hi = test_end + max(label_horizon, embargo)

        keep = ~((all_idx >= purge_lo) & (all_idx < purge_hi))
        if embargo_hi > purge_hi:
            keep &= ~((all_idx >= purge_hi) & (all_idx < embargo_hi))
        train_idx = all_idx[keep]

        yield train_idx, test_idx
        start = test_end


def propose_max_hold_bars(
    n_trades: int,
    n_bars: int,
    tp_exit_fraction: float,
    multiplier: float = 3.0,
) -> int:
    """
    Rough estimate of a time barrier. PROPOSAL only; check the label
    distribution after running triple_barrier_labels and raise if 'time'
    fraction exceeds 0.5.
    """
    if n_trades <= 0 or n_bars <= 0:
        raise ValueError("n_trades and n_bars must be positive")
    mean_hold = n_bars / n_trades
    scale = 1.0 + (1.0 - tp_exit_fraction)
    proposed = mean_hold * multiplier * scale
    return max(10, int(round(proposed / 10.0) * 10))
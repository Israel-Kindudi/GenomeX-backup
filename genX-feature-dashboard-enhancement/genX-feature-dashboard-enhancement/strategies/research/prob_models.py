"""
Meta-model fitting, calibration, and EV gating for Phase 4.

Design decisions:

- Feature parity: features at signal bar i are read from the strategy's own
  precompute_indicators(df) output, not recomputed. See build_features().

- No lookahead: every feature uses bars <= i only. The label horizon is
  handled by the caller when constructing the training set (purged K-fold
  with embargo).

- Calibration is required. Raw gradient-boosting probabilities are not
  calibrated, and expected_value() assumes a probability that means what it
  says. calibrate() wraps the fitted model.

- The EV gate returns a filtered signals DataFrame. Signals below threshold
  have action set to HOLD but otherwise retain their row, so the caller can
  see what was rejected.
"""

from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import GradientBoostingClassifier, HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression


# ---------------------------------------------------------------------------
# Feature extraction
# ---------------------------------------------------------------------------

FEATURE_NAMES = [
    "side",             # 1 BUY, 0 SELL
    "rr_ratio",         # |entry - tp| / |entry - sl|
    "sl_dist_atr",      # |entry - sl| / atr[i]
    "atr",              # raw volatility
    "vol_pct",          # vol regime percentile (strategy's own)
    "channel_width",    # upper[i] - lower[i], 0 if not present
    "midline_dist",     # close[i] - mid[i], 0 if not present
    "hour",             # 0-23 from bar timestamp, -1 if no timestamp
    "day_of_week",      # 0-6, -1 if no timestamp
]


def build_features(df: pd.DataFrame, ind: dict, i: int, sig: dict) -> dict:
    """
    Build one feature vector at signal bar i.

    df : the DataFrame the strategy was run on (must have a Time index for
         hour/day features; otherwise those default to -1).
    ind : the dict returned by the strategy's precompute_indicators.
    i : signal bar index.
    sig : the signal dict from generate_signal_with_indicators.

    LOOKAHEAD: every value below uses index <= i.
    """
    f = {name: 0.0 for name in FEATURE_NAMES}

    entry = float(sig["entry"])
    sl = float(sig.get("sl") if "sl" in sig else sig["stop_loss"])
    tp = float(sig.get("tp") if "tp" in sig else sig["take_profit"])

    sl_dist = abs(entry - sl)
    tp_dist = abs(entry - tp)
    f["side"] = 1.0 if sig["action"] == "BUY" else 0.0
    f["rr_ratio"] = tp_dist / sl_dist if sl_dist > 0 else 0.0

    atr = _get(ind, "atr", i)
    f["atr"] = atr if np.isfinite(atr) else 0.0
    f["sl_dist_atr"] = sl_dist / atr if atr and atr > 0 else 0.0

    vp = _get(ind, "vol_pct", i)
    f["vol_pct"] = vp if np.isfinite(vp) else 0.0

    upper = _get(ind, "upper", i)
    lower = _get(ind, "lower", i)
    if np.isfinite(upper) and np.isfinite(lower):
        f["channel_width"] = float(upper - lower)

    mid = _get(ind, "mid", i)
    close = _get(ind, "close", i)
    if np.isfinite(mid) and np.isfinite(close):
        f["midline_dist"] = float(close - mid)

    ts = _timestamp(df, i)
    if ts is not None:
        f["hour"] = float(ts.hour)
        f["day_of_week"] = float(ts.dayofweek)

    return f


def _get(ind: dict, key: str, i: int) -> float:
    arr = ind.get(key)
    if arr is None:
        return float("nan")
    try:
        v = arr[i]
    except (IndexError, TypeError):
        return float("nan")
    try:
        return float(v)
    except (TypeError, ValueError):
        return float("nan")


def _timestamp(df: pd.DataFrame, i: int):
    """Return a pandas Timestamp for row i if the index is datetime-like."""
    try:
        idx = df.index[i]
    except (IndexError, KeyError):
        return None
    if isinstance(idx, pd.Timestamp):
        return idx
    return None


def features_frame(df: pd.DataFrame, ind: dict, signals: pd.DataFrame) -> pd.DataFrame:
    """Build the feature matrix for a signals DataFrame. Returns a DataFrame
    with FEATURE_NAMES columns, aligned by position with signals."""
    rows = []
    for _, sig in signals.iterrows():
        i = int(sig["signal_idx"])
        rows.append(build_features(df, ind, i, sig.to_dict()))
    return pd.DataFrame(rows, columns=FEATURE_NAMES)


# ---------------------------------------------------------------------------
# Model fitting and calibration
# ---------------------------------------------------------------------------

def fit_meta_model(
    X: pd.DataFrame,
    y,
    model_type: str = "gbm",
    **kwargs,
):
    """
    Fit a classifier. Handles class imbalance.

    model_type:
      'gbm'  — GradientBoostingClassifier (default)
      'hgbm' — HistGradientBoostingClassifier (faster on large data)
      'log'  — LogisticRegression baseline
    """
    y = np.asarray(y).astype(int)
    if len(np.unique(y)) < 2:
        raise ValueError(
            f"y has only one class ({np.unique(y)}); cannot fit a classifier"
        )

    if model_type == "log":
        clf = LogisticRegression(
            class_weight="balanced", max_iter=1000, **kwargs
        )
    elif model_type == "hgbm":
        clf = HistGradientBoostingClassifier(
            class_weight="balanced", **kwargs
        )
    elif model_type == "gbm":
        clf = GradientBoostingClassifier(**kwargs)
    else:
        raise ValueError(f"unknown model_type: {model_type!r}")

    clf.fit(X, y)
    return clf


def calibrate(model, X_cal: pd.DataFrame, y_cal, method: str = "isotonic"):
    """
    Wrap a fitted model in a probability calibrator.

    method: 'isotonic' or 'sigmoid'. Isotonic needs enough samples per class
    to be stable; if the calibration set is small or imbalanced, use
    'sigmoid'.
    """
    y_cal = np.asarray(y_cal).astype(int)
    if len(np.unique(y_cal)) < 2:
        raise ValueError(
            f"calibration set has only one class ({np.unique(y_cal)}); "
            "cannot calibrate"
        )
    cal = CalibratedClassifierCV(
        estimator=model, method=method, cv="prefit"
    )
    cal.fit(X_cal, y_cal)
    return cal


# ---------------------------------------------------------------------------
# EV and Kelly
# ---------------------------------------------------------------------------

def expected_value(p: float, rr_ratio: float, cost: float = 0.0) -> float:
    """
    EV per unit risked. p is the calibrated win probability, rr_ratio is
    tp_distance / sl_distance, cost is spread + slippage expressed as a
    fraction of the risked amount (0.0 for the simulator).
    """
    return p * rr_ratio - (1.0 - p) * 1.0 - cost


def kelly_fraction(p: float, rr_ratio: float, cap: float = 0.25) -> float:
    """f* = (p * (b + 1) - 1) / b, clipped to [0, cap]."""
    if rr_ratio <= 0:
        return 0.0
    f = (p * (rr_ratio + 1.0) - 1.0) / rr_ratio
    return float(max(0.0, min(cap, f)))


# ---------------------------------------------------------------------------
# EV gate
# ---------------------------------------------------------------------------

def apply_ev_gate(
    signals: pd.DataFrame,
    X: pd.DataFrame,
    calibrated_model,
    min_ev: float = 0.0,
    min_prob: float = 0.5,
    cost: float = 0.0,
) -> pd.DataFrame:
    """
    Add p, ev, and keep columns to signals. Signals with p < min_prob or
    ev < min_ev get keep=False. Does NOT modify action; the caller decides
    whether to convert rejected signals to HOLD.

    Returns a copy of signals with the three columns added.
    """
    if len(signals) != len(X):
        raise ValueError(f"signals ({len(signals)}) and X ({len(X)}) differ in length")

    p = calibrated_model.predict_proba(X)[:, 1]
    rr = X["rr_ratio"].to_numpy()

    out = signals.copy().reset_index(drop=True)
    out["p"] = p
    out["ev"] = [expected_value(p[k], rr[k], cost) for k in range(len(p))]
    out["keep"] = (out["p"] >= min_prob) & (out["ev"] >= min_ev)
    return out
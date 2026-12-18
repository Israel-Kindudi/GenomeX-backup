"""
predictor.py — Fourrier LabX inference wrapper.

Loads XGBoost models from models/*.pkl and computes the 54-feature
bar dataset on demand from pre-built parquets.

Public API:
    p = FourrierPredictor()
    preds = p.predict("BreakX 600", timestamp_utc)

Returns:
    {
        "regime_up_next_5": 0.87,
        "regime_change_next_5": 0.12,
        "_source": "BreakX_600",
        "_bars_used": 300,
    }
or {} if no model for the symbol.
"""

import os
import pickle
import glob
from datetime import datetime
from functools import lru_cache

import numpy as np
import pandas as pd

# ============================================================================
# CONFIG
# ============================================================================
LABX_ROOT = os.path.dirname(os.path.abspath(__file__))
MODELS_DIR = os.path.join(LABX_ROOT, "models")
BAR_DATASETS_DIR = os.path.join(LABX_ROOT, "bar_datasets")

# Minimum bars of history required for feature computation (240-bar rolling window + buffer)
MIN_BARS = 300

# Feature order — MUST match training (verified from pickle's `features` field)
FEATURE_ORDER = [
    "tick_count", "spread_mean", "spread_std", "mid_std",
    "body", "range", "upper_wick", "lower_wick", "body_abs", "body_sign",
    "return_close", "log_return", "return_abs",
    "rmean_5", "rstd_5", "rmax_5", "rmin_5", "rz_5",
    "rmean_20", "rstd_20", "rmax_20", "rmin_20", "rz_20",
    "rmean_60", "rstd_60", "rmax_60", "rmin_60", "rz_60",
    "rmean_240", "rstd_240", "rmax_240", "rmin_240", "rz_240",
    "dist_from_high_20", "dist_from_low_20",
    "dist_from_high_60", "dist_from_low_60",
    "dist_from_high_240", "dist_from_low_240",
    "bars_since_high_20", "bars_since_low_20",
    "rsi_14", "rsi_2", "macd", "macd_signal", "macd_hist",
    "atr_14", "bb_width_20", "rvol_20", "vol_of_vol",
    "hour", "day_of_week", "minute", "is_weekend",
]


# ============================================================================
# FEATURE COMPUTATION (matches build_bar_dataset.py EXACTLY)
# ============================================================================
def _compute_features_from_ohlc(df: pd.DataFrame) -> pd.DataFrame:
    """
    Compute the 54 features from raw OHLC bars.

    Input df must have columns: [time, open, high, low, close].
    Optionally tick_count, spread_mean, spread_std, mid_std if available.

    Returns a df with all 54 features. No look-ahead.
    """
    df = df.copy()

    # --- Bar-level extras (fill if missing) ---
    if "tick_count" not in df.columns:
        df["tick_count"] = 0
    if "spread_mean" not in df.columns:
        df["spread_mean"] = 0.0
    if "spread_std" not in df.columns:
        df["spread_std"] = 0.0
    if "mid_std" not in df.columns:
        df["mid_std"] = 0.0

    # --- OHLC basics ---
    df["body"]       = df["close"] - df["open"]
    df["range"]      = df["high"] - df["low"]
    df["upper_wick"] = df["high"] - df[["close", "open"]].max(axis=1)
    df["lower_wick"] = df[["close", "open"]].min(axis=1) - df["low"]
    df["body_abs"]   = df["body"].abs()
    df["body_sign"]  = np.sign(df["body"])

    # --- Returns ---
    df["return_close"] = df["close"].pct_change().fillna(0)
    df["log_return"]   = np.log(df["close"] / df["close"].shift(1)).fillna(0)
    df["return_abs"]   = df["return_close"].abs()

    # --- Rolling stats for windows [5, 20, 60, 240] ---
    for w in [5, 20, 60, 240]:
        df[f"rmean_{w}"] = df["close"].rolling(w).mean()
        df[f"rstd_{w}"]  = df["close"].rolling(w).std()
        df[f"rmax_{w}"]  = df["close"].rolling(w).max()
        df[f"rmin_{w}"]  = df["close"].rolling(w).min()
        mean_w = df["close"].rolling(w).mean()
        std_w  = df["close"].rolling(w).std().replace(0, np.nan)
        df[f"rz_{w}"] = (df["close"] - mean_w) / std_w

    # --- Structure ---
    for w in [20, 60, 240]:
        df[f"dist_from_high_{w}"] = df["close"] - df["high"].rolling(w).max()
        df[f"dist_from_low_{w}"]  = df["close"] - df["low"].rolling(w).min()

    # bars_since_high_20 and bars_since_low_20 (loop, must match build_bar_dataset)
    rolling_high_20 = df["high"].rolling(20).max()
    is_new_high = (df["high"] == rolling_high_20).astype(int)
    bars_since_high = []
    counter = 0
    for v in is_new_high:
        if v: counter = 0
        else: counter += 1
        bars_since_high.append(counter)
    df["bars_since_high_20"] = bars_since_high

    rolling_low_20 = df["low"].rolling(20).min()
    is_new_low = (df["low"] == rolling_low_20).astype(int)
    bars_since_low = []
    counter = 0
    for v in is_new_low:
        if v: counter = 0
        else: counter += 1
        bars_since_low.append(counter)
    df["bars_since_low_20"] = bars_since_low

    # --- Momentum ---
    delta = df["close"].diff()
    gain_14 = delta.clip(lower=0).rolling(14).mean()
    loss_14 = (-delta.clip(upper=0)).rolling(14).mean().replace(0, np.nan)
    df["rsi_14"] = 100 - 100 / (1 + gain_14 / loss_14)
    df["rsi_14"] = df["rsi_14"].fillna(50)

    gain_2 = delta.clip(lower=0).rolling(2).mean()
    loss_2 = (-delta.clip(upper=0)).rolling(2).mean().replace(0, np.nan)
    df["rsi_2"] = 100 - 100 / (1 + gain_2 / loss_2)
    df["rsi_2"] = df["rsi_2"].fillna(50)

    ema12 = df["close"].ewm(span=12, adjust=False).mean()
    ema26 = df["close"].ewm(span=26, adjust=False).mean()
    df["macd"] = ema12 - ema26
    df["macd_signal"] = df["macd"].ewm(span=9, adjust=False).mean()
    df["macd_hist"] = df["macd"] - df["macd_signal"]

    # --- Volatility ---
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - df["close"].shift(1)).abs(),
        (df["low"] - df["close"].shift(1)).abs(),
    ], axis=1).max(axis=1)
    df["atr_14"] = tr.rolling(14).mean()

    bb_mean = df["close"].rolling(20).mean()
    bb_std = df["close"].rolling(20).std()
    df["bb_width_20"] = (4 * bb_std) / bb_mean.replace(0, np.nan)
    df["bb_width_20"] = df["bb_width_20"].fillna(0)

    df["rvol_20"] = df["return_close"].rolling(20).std()
    df["vol_of_vol"] = df["rvol_20"].rolling(20).std()

    # --- Time ---
    # time must be datetime column (UTC)
    df["hour"] = df["time"].dt.hour
    df["day_of_week"] = df["time"].dt.dayofweek
    df["minute"] = df["time"].dt.minute
    df["is_weekend"] = df["day_of_week"].isin([5, 6]).astype(int)

    return df


# ============================================================================
# BAR DATASET LOADER
# ============================================================================
def _symbol_from_filename(fname: str) -> str:
    """
    Parse symbol from a bar dataset filename.
      Ticks_BreakX_600_2026.01.01_to_2026.03.02.parquet -> 'BreakX 600'
      Ticks_FX_Vol_20_2026.01.11_to_2026.02.02.parquet -> 'FX Vol 20'
      Ticks_SFX_Vol_20_... -> 'SFX Vol 20'
      Ticks_GainX_999_... -> 'GainX 999'
    """
    base = fname.replace(".parquet", "")
    if not base.startswith("Ticks_"):
        return ""
    body = base[6:]
    # Strip the trailing date range: ..._YYYY.MM.DD_to_YYYY.MM.DD
    import re
    m = re.match(r"^(.+?)_\d{4}\.\d{2}\.\d{2}_to_\d{4}\.\d{2}\.\d{2}$", body)
    if not m:
        return ""
    raw = m.group(1)
    # raw looks like: BreakX_600, FX_Vol_20, SFX_Vol_20, GainX_999
    parts = raw.split("_")
    # Reassemble intelligently: family is everything up to the final number
    # Try to detect family prefix
    if parts[0] == "FX" and len(parts) >= 3 and parts[1] == "Vol":
        return f"FX Vol {parts[2]}"
    if parts[0] == "SFX" and len(parts) >= 3 and parts[1] == "Vol":
        return f"SFX Vol {parts[2]}"
    if parts[0] == "MAX" and len(parts) >= 3:
        return f"MAX {parts[1]} {parts[2]}"
    if len(parts) >= 2:
        return f"{parts[0]} {parts[1]}"
    return parts[0]


@lru_cache(maxsize=32)
def _load_symbol_bar_datasets(symbol: str) -> pd.DataFrame:
    """
    Load and concatenate all bar datasets for a symbol.
    Cached — second call is instant.

    Returns df with columns: [time, open, high, low, close,
                               tick_count, spread_mean, spread_std, mid_std]
    sorted by time.
    """
    pattern = os.path.join(BAR_DATASETS_DIR, f"Ticks_*.parquet")
    candidates = glob.glob(pattern)

    matching = []
    for f in candidates:
        sym = _symbol_from_filename(os.path.basename(f))
        if sym == symbol:
            matching.append(f)

    if not matching:
        return pd.DataFrame()

    frames = []
    for f in sorted(matching):
        try:
            df = pd.read_parquet(f)
            if not df.empty:
                frames.append(df)
        except Exception:
            continue

    if not frames:
        return pd.DataFrame()

    combined = pd.concat(frames, ignore_index=True)
    combined = combined.drop_duplicates(subset=["time"]).sort_values("time").reset_index(drop=True)
    return combined


# ============================================================================
# MODEL LOADER
# ============================================================================
@lru_cache(maxsize=8)
def _load_model(symbol_safe: str, target: str):
    """
    Load a model pickle. Returns (model, task_type) or None.
    """
    path = os.path.join(MODELS_DIR, f"{symbol_safe}__{target}.pkl")
    if not os.path.exists(path):
        return None
    try:
        with open(path, "rb") as f:
            bundle = pickle.load(f)
        return bundle["model"], bundle.get("task_type", "classification"), bundle.get("features", FEATURE_ORDER)
    except Exception:
        return None


def _safe_symbol(symbol: str) -> str:
    return symbol.replace(" ", "_").replace("/", "_")


def _available_symbols() -> set:
    """
    Symbols that have at least one model file.
    """
    out = set()
    for f in glob.glob(os.path.join(MODELS_DIR, "*.pkl")):
        name = os.path.basename(f).replace(".pkl", "")
        if "__" not in name:
            continue
        safe = name.split("__", 1)[0]
        out.add(safe)
    return out


# ============================================================================
# PUBLIC API
# ============================================================================
class FourrierPredictor:
    """
    Inference wrapper for LabX XGBoost models.

    Usage:
        p = FourrierPredictor()
        preds = p.predict("BreakX 600", pd.Timestamp("2026-02-01 12:30", tz="UTC"))
    """

    def __init__(self, cache_bars: bool = True):
        self.cache_bars = cache_bars
        self._available = _available_symbols()

    def available_symbols(self):
        return sorted(s for s in self._available)

    def predict(self, symbol: str, timestamp_utc) -> dict:
        """
        Predict at (or just before) the given UTC timestamp.

        Returns a dict of {target: probability} plus metadata.
        Returns {} if no model or no data.
        """
        safe = _safe_symbol(symbol)
        if safe not in self._available:
            return {}

        # Load bar dataset for this symbol
        bars = _load_symbol_bar_datasets(symbol)
        if bars.empty:
            return {}

        # Ensure time column exists and is datetime
        if "time" not in bars.columns:
            return {}

        # Slice to bars up to (and including) the requested timestamp
        ts = pd.Timestamp(timestamp_utc)
        if ts.tzinfo is not None:
            ts = ts.tz_convert("UTC").tz_localize(None)  # naive UTC for comparison
        # Make bars['time'] naive for comparison
        bars_time = pd.to_datetime(bars["time"], errors="coerce", utc=False)
        if hasattr(bars_time.dt, "tz") and bars_time.dt.tz is not None:
            bars_time = bars_time.dt.tz_localize(None)
        mask = bars_time <= ts
        window = bars.loc[mask].tail(MIN_BARS + 50).copy()

        if len(window) < MIN_BARS:
            return {}

        window["time"] = bars_time.loc[window.index].values

        # Compute features (recompute to be safe — the parquet already has them,
        # but recomputing guarantees correctness even if the parquet is stale)
        feats_df = _compute_features_from_ohlc(window)
        # Drop rows with NaN in critical features
        feats_df = feats_df.dropna(subset=["close", "rstd_20"])
        if len(feats_df) < 1:
            return {}

        # Take the last row (the "current bar")
        last = feats_df.iloc[-1]

        # Build the feature vector in the correct order
        try:
            X = np.array([[float(last.get(f, 0) or 0) for f in FEATURE_ORDER]])
        except Exception:
            return {}

        # Replace NaN with 0
        X = np.nan_to_num(X, nan=0.0)

        # Run each model for this symbol
        out = {"_source": safe, "_bars_used": len(feats_df)}

        for target in ["regime_up_next_5", "regime_change_next_5",
                       "is_drop_next_5", "bars_until_next_drop"]:
            loaded = _load_model(safe, target)
            if loaded is None:
                continue
            model, task_type, _ = loaded
            try:
                if task_type == "classification":
                    p = model.predict_proba(X)[0, 1]
                    out[target] = float(p)
                else:
                    v = model.predict(X)[0]
                    out[target] = float(v)
            except Exception:
                continue

        return out


# ============================================================================
# SELF-TEST
# ============================================================================
if __name__ == "__main__":
    p = FourrierPredictor()
    print(f"Available models for: {p.available_symbols()}")
    print()
    for sym in p.available_symbols():
        # Predict at a mid-range timestamp for the BreakX 600 dataset
        if sym.startswith("BreakX_600"):
            ts = "2026-01-15 12:00:00"
        elif sym.startswith("BreakX_1200"):
            ts = "2026-01-15 12:00:00"
        elif sym.startswith("GainX_999"):
            ts = "2026-01-01 12:00:00"
        else:
            ts = "2026-01-15 12:00:00"
        preds = p.predict(sym.replace("_", " "), ts)
        print(f"{sym.replace('_',' ')} @ {ts}: {preds}")
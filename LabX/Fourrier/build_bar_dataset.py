"""
build_bar_dataset.py
Build M1 bar datasets with features and generator labels from tick files.

Input:  Ticks_*.csv files (MT5 tick export format)
Output: parquet files, one per index, with columns:
        [time, ohlc, features (55+), labels]

Runtime: ~5-10 minutes for 16 files
"""

import os
import sys
import json
import time
import warnings
from pathlib import Path
from datetime import datetime

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

# ==================================================================
# CONFIG
# ==================================================================
DATA_DIR   = r"C:\Users\PC\GenomeX\LabX\Fourrier\data"
OUTPUT_DIR = r"C:\Users\PC\GenomeX\LabX\Fourrier\bar_datasets"
BROKER_SPECS = r"C:\Users\PC\GenomeX\LabX\Fourrier\broker_specs_cache.json"

MAX_TICKS_PER_FILE = 5_000_000   # cap at ~5M ticks per file for RAM safety
MIN_BARS           = 100         # minimum M1 bars to keep a file

os.makedirs(OUTPUT_DIR, exist_ok=True)


# ==================================================================
# ANSI colors (safe on Windows)
# ==================================================================
class C:
    RESET = "\033[0m"
    BOLD  = "\033[1m"
    DIM   = "\033[2m"
    RED   = "\033[91m"
    GREEN = "\033[92m"
    YELLOW= "\033[93m"
    CYAN  = "\033[96m"
    MAGENTA="\033[95m"


# ==================================================================
# LOADER
# ==================================================================
def load_ticks(path, max_rows=None):
    """
    MT5 tick export: Time_MSC,Bid,Ask,Last,Volume,Flags
    Returns DataFrame with columns [time, bid, ask, mid].
    """
    df = pd.read_csv(
        path, header=0,
        usecols=["Time_MSC", "Bid", "Ask"],
        dtype={"Bid": "float64", "Ask": "float64"},
        nrows=max_rows,
    )
    df = df.rename(columns={"Time_MSC": "time"})
    df["time"] = pd.to_datetime(df["time"], format="%Y.%m.%d %H:%M:%S.%f",
                                 errors="coerce")
    mask = df["time"].isna()
    if mask.any():
        df.loc[mask, "time"] = pd.to_datetime(
            df.loc[mask, "time"], format="%Y.%m.%d %H:%M:%S", errors="coerce"
        )
    df = df.dropna(subset=["time", "Bid"]).reset_index(drop=True)
    df["mid"] = (df["Bid"] + df["Ask"]) / 2.0
    df["spread"] = (df["Ask"] - df["Bid"])
    return df[["time", "Bid", "Ask", "mid", "spread"]]


def parse_filename(fname):
    """
    Parse MT5 tick filename like:
      Ticks_PainX 600_2026.01.01_to_2026.01.02.csv
      Ticks_FX Vol 20_2026.01.11_to_2026.02.02.csv
    """
    base = fname.replace(".csv", "")
    if not base.startswith("Ticks_"):
        return None
    body = base[6:]
    if "_" not in body:
        return None
    idx = body.rfind("_")
    name = body[:idx]
    parts = name.split(" ")

    family = None
    param = None
    if len(parts) >= 3 and parts[0] in ("FX", "SFX") and parts[1] == "Vol":
        family = f"{parts[0]} Vol"
        param = parts[2]
    elif len(parts) >= 2:
        family = parts[0]
        param = parts[1]
    else:
        family = parts[0]

    try:
        param = int(param)
    except (ValueError, TypeError):
        pass

    return {
        "raw": name,
        "family": family,
        "param": param,
        "is_max": name.startswith("MAX "),
    }


def find_tick_files(root):
    return sorted(Path(root).rglob("Ticks_*.csv"))


def load_broker_specs():
    """Load broker specs if available."""
    p = Path(BROKER_SPECS)
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            return {}
    return {}


def get_broker_spec(meta, broker_specs):
    """Look up broker spec for this index."""
    key = f"{meta['family']} {meta['param']}"
    return broker_specs.get(key, {})


# ==================================================================
# M1 AGGREGATION
# ==================================================================
def aggregate_to_m1(df_ticks):
    """
    Aggregate ticks to 1-minute OHLC bars.
    Adds per-bar statistics: spread_mean, tick_count.
    """
    df = df_ticks.set_index("time").sort_index()

    # M1 OHLC on mid price
    bars = df["mid"].resample("1min").ohlc()
    bars = bars.dropna()

    if len(bars) == 0:
        return None

    # Per-bar stats
    grouped = df.resample("1min")
    bars["tick_count"]   = grouped["mid"].count()
    bars["spread_mean"]  = grouped["spread"].mean()
    bars["spread_std"]   = grouped["spread"].std()
    bars["mid_mean"]     = grouped["mid"].mean()
    bars["mid_std"]      = grouped["mid"].std()

    # Fill NaN spread_std with 0
    bars["spread_std"] = bars["spread_std"].fillna(0.0)
    bars["mid_std"]    = bars["mid_std"].fillna(0.0)

    bars = bars.reset_index()
    return bars


# ==================================================================
# FEATURES
# ==================================================================
def compute_features(bars):
    """
    Compute ~55 features per M1 bar.
    """
    df = bars.copy()

    # --- OHLC basics (8) ---
    df["body"]        = df["close"] - df["open"]
    df["range"]       = df["high"] - df["low"]
    df["upper_wick"]  = df["high"] - df[["close", "open"]].max(axis=1)
    df["lower_wick"]  = df[["close", "open"]].min(axis=1) - df["low"]
    df["body_abs"]    = df["body"].abs()
    df["body_sign"]   = np.sign(df["body"])

    # --- Returns (3) ---
    df["return_close"] = df["close"].pct_change().fillna(0)
    df["log_return"]   = np.log(df["close"] / df["close"].shift(1)).fillna(0)
    df["return_abs"]   = df["return_close"].abs()

    # --- Rolling stats (5 windows × 5 metrics = 25) ---
    windows = [5, 20, 60, 240]
    for w in windows:
        df[f"rmean_{w}"]  = df["close"].rolling(w).mean()
        df[f"rstd_{w}"]   = df["close"].rolling(w).std()
        df[f"rmax_{w}"]   = df["close"].rolling(w).max()
        df[f"rmin_{w}"]   = df["close"].rolling(w).min()
        # z-score
        mean_w = df["close"].rolling(w).mean()
        std_w  = df["close"].rolling(w).std().replace(0, np.nan)
        df[f"rz_{w}"]     = (df["close"] - mean_w) / std_w
    df["rz_5"] = df["rz_5"].fillna(0)
    df["rz_20"] = df["rz_20"].fillna(0)
    df["rz_60"] = df["rz_60"].fillna(0)
    df["rz_240"] = df["rz_240"].fillna(0)

    # --- Structure (8) ---
    for w in [20, 60, 240]:
        rolling_high = df["high"].rolling(w).max()
        rolling_low  = df["low"].rolling(w).min()
        df[f"dist_from_high_{w}"] = df["close"] - rolling_high
        df[f"dist_from_low_{w}"]  = df["close"] - rolling_low

    # bars since last higher-high / lower-low (approx)
    for w in [20]:
        rolling_high = df["high"].rolling(w).max()
        is_new_high  = (df["high"] == rolling_high).astype(int)
        bars_since_high = []
        counter = 0
        for v in is_new_high:
            if v:
                counter = 0
            else:
                counter += 1
            bars_since_high.append(counter)
        df[f"bars_since_high_{w}"] = bars_since_high

        rolling_low = df["low"].rolling(w).min()
        is_new_low  = (df["low"] == rolling_low).astype(int)
        bars_since_low = []
        counter = 0
        for v in is_new_low:
            if v:
                counter = 0
            else:
                counter += 1
            bars_since_low.append(counter)
        df[f"bars_since_low_{w}"] = bars_since_low

    # --- Momentum (5) ---
    # RSI(14)
    delta = df["close"].diff()
    gain  = delta.clip(lower=0).rolling(14).mean()
    loss  = (-delta.clip(upper=0)).rolling(14).mean().replace(0, np.nan)
    rs    = gain / loss
    df["rsi_14"] = 100 - 100 / (1 + rs)
    df["rsi_14"] = df["rsi_14"].fillna(50)

    # RSI(2)
    gain2 = delta.clip(lower=0).rolling(2).mean()
    loss2 = (-delta.clip(upper=0)).rolling(2).mean().replace(0, np.nan)
    rs2   = gain2 / loss2
    df["rsi_2"] = 100 - 100 / (1 + rs2)
    df["rsi_2"] = df["rsi_2"].fillna(50)

    # MACD
    ema12 = df["close"].ewm(span=12, adjust=False).mean()
    ema26 = df["close"].ewm(span=26, adjust=False).mean()
    df["macd"]        = ema12 - ema26
    df["macd_signal"] = df["macd"].ewm(span=9, adjust=False).mean()
    df["macd_hist"]   = df["macd"] - df["macd_signal"]

    # --- Volatility (4) ---
    # ATR(14)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - df["close"].shift(1)).abs(),
        (df["low"] - df["close"].shift(1)).abs()
    ], axis=1).max(axis=1)
    df["atr_14"] = tr.rolling(14).mean()

    # Bollinger Band width (20, 2σ)
    bb_mean = df["close"].rolling(20).mean()
    bb_std  = df["close"].rolling(20).std()
    df["bb_width_20"] = (4 * bb_std) / bb_mean.replace(0, np.nan)
    df["bb_width_20"] = df["bb_width_20"].fillna(0)

    # Realized vol (20)
    df["rvol_20"] = df["return_close"].rolling(20).std()

    # Vol of vol (std of std)
    df["vol_of_vol"] = df["rvol_20"].rolling(20).std()

    # --- Time (4) ---
    df["hour"]          = df["time"].dt.hour
    df["day_of_week"]   = df["time"].dt.dayofweek
    df["minute"]        = df["time"].dt.minute
    df["is_weekend"]    = df["day_of_week"].isin([5, 6]).astype(int)

    # --- Bar-level from tick data (3) ---
    df["tick_count"]   = df["tick_count"].fillna(0)
    df["spread_mean"]  = df["spread_mean"].fillna(0)
    df["mid_std"]      = df["mid_std"].fillna(0)

    # Drop any rows with NaN in critical features
    df = df.dropna(subset=["close", "rstd_20"]).reset_index(drop=True)

    # Fill remaining NaNs with 0 (safe defaults)
    for col in df.select_dtypes(include=[np.number]).columns:
        df[col] = df[col].fillna(0)

    return df


# ==================================================================
# GENERATOR LABELS
# ==================================================================
def label_painx_gainx(df, family):
    """
    PainX: drift up, drop every ~N ticks
    GainX: drift down, jump every ~N ticks

    Detect drop bars: bar where body is large AND opposite of typical drift.
    """
    df = df.copy()
    typical_body = df["body"].median()

    # Typical bar body = +3.0 for PainX, -3.0 for GainX
    # Drop bar = large negative body (PainX) or large positive body (GainX)
    if family.upper() == "PAINX":
        threshold = -abs(typical_body) * 1.5
        df["is_drop_bar"] = (df["body"] < threshold).astype(int)
    elif family.upper() == "GAINX":
        threshold = abs(typical_body) * 1.5
        df["is_drop_bar"] = (df["body"] > threshold).astype(int)
    else:
        df["is_drop_bar"] = 0

    # For PainX: bars_since_last_drop
    bars_since = []
    counter = 999
    for is_drop in df["is_drop_bar"]:
        if is_drop:
            counter = 0
        else:
            counter += 1
        bars_since.append(counter)
    df["bars_since_last_drop"] = bars_since

    # bars_until_next_drop (look-forward)
    bars_until = []
    future_counter = None
    rev = df["is_drop_bar"].values[::-1].tolist()
    for i, is_drop in enumerate(rev):
        if is_drop:
            future_counter = 0
        elif future_counter is not None:
            future_counter += 1
        bars_until.append(future_counter if future_counter is not None else 9999)
    df["bars_until_next_drop"] = bars_until[::-1]

    # Drop magnitude
    df["drop_magnitude"] = 0.0
    df.loc[df["is_drop_bar"] == 1, "drop_magnitude"] = df.loc[
        df["is_drop_bar"] == 1, "body"
    ].abs()

    return df


def label_breakx_switchx_trendx(df, family):
    """
    BreakX/SwitchX/TrendX: alternating regimes.
    Detect regime by rolling drift direction.
    """
    df = df.copy()

    # Rolling drift (20-bar body sum)
    df["drift_20"] = df["body"].rolling(20).sum()
    df["drift_60"] = df["body"].rolling(60).sum()

    # Regime: up if drift_20 > 0, down if < 0
    df["regime"] = np.where(df["drift_20"] > 0, 1, -1)
    df["regime_up"] = (df["regime"] == 1).astype(int)

    # Regime change detection
    regime_change = (df["regime"].diff() != 0).astype(int)
    regime_change.iloc[0] = 0
    df["regime_change"] = regime_change

    # Bars in regime
    bars_in_regime = []
    counter = 0
    prev_regime = None
    for reg in df["regime"]:
        if reg != prev_regime:
            counter = 0
            prev_regime = reg
        else:
            counter += 1
        bars_in_regime.append(counter)
    df["bars_in_regime"] = bars_in_regime

    return df


def label_sfx_vol(df):
    """
    SFX Vol: news events from volatility bursts.
    """
    df = df.copy()

    # Rolling vol
    df["rvol_60"] = df["return_close"].rolling(60).std()

    # News = vol > 2x its median
    vol_median = df["rvol_60"].rolling(240).median()
    is_news = (df["rvol_60"] > 2 * vol_median).astype(int)
    is_news = is_news.fillna(0).astype(int)
    df["is_news_bar"] = is_news

    # bars since last news
    bars_since = []
    counter = 999
    for is_n in is_news:
        if is_n:
            counter = 0
        else:
            counter += 1
        bars_since.append(counter)
    df["bars_since_news"] = bars_since

    return df


def add_labels(df, meta):
    """Add generator-specific labels."""
    family = (meta.get("family") or "").upper()

    if family in ("PAINX", "GAINX"):
        df = label_painx_gainx(df, family)
    elif family in ("BREAKX", "SWITCHX", "TRENDX"):
        df = label_breakx_switchx_trendx(df, family)
    elif family in ("SFX VOL",):
        df = label_sfx_vol(df)
    # FLIPX and FX VOL: no labels

    return df


# ==================================================================
# PER-FILE PIPELINE
# ==================================================================
def process_file(path_str, broker_specs):
    path = Path(path_str)
    fname = path.name
    meta = parse_filename(fname)

    if meta is None:
        return {"file": fname, "status": "error", "error": "bad filename"}

    # Load ticks
    try:
        ticks = load_ticks(path, max_rows=MAX_TICKS_PER_FILE)
    except Exception as e:
        return {"file": fname, "status": "error", "error": str(e)}

    if len(ticks) < 1000:
        return {"file": fname, "status": "skipped",
                "reason": f"only {len(ticks)} ticks"}

    # Aggregate to M1
    bars = aggregate_to_m1(ticks)
    if bars is None or len(bars) < MIN_BARS:
        return {"file": fname, "status": "skipped",
                "reason": f"only {0 if bars is None else len(bars)} M1 bars"}

    # Compute features
    features_df = compute_features(bars)

    # Add labels
    labeled_df = add_labels(features_df, meta)

    # Attach broker spec columns
    spec = get_broker_spec(meta, broker_specs)
    if spec:
        labeled_df["broker_spread_pts"] = spec.get("spread_current", np.nan)
        labeled_df["broker_tick_size"] = spec.get("tick_size", np.nan)
        labeled_df["broker_min_stop_ticks"] = spec.get("min_stop_distance_ticks", np.nan)

    # Save to parquet
    safe_name = fname.replace(".csv", "").replace(" ", "_")
    out_path = Path(OUTPUT_DIR) / f"{safe_name}.parquet"
    labeled_df.to_parquet(out_path, compression="snappy")

    return {
        "file": fname,
        "status": "ok",
        "output": str(out_path),
        "n_bars": len(labeled_df),
        "date_start": str(labeled_df["time"].iloc[0]),
        "date_end": str(labeled_df["time"].iloc[-1]),
        "n_features": len([c for c in labeled_df.columns
                           if c not in ("time", "open", "high", "low", "close")]),
        "family": meta["family"],
        "param": meta["param"],
        "has_labels": "is_drop_bar" in labeled_df.columns
                       or "regime" in labeled_df.columns
                       or "is_news_bar" in labeled_df.columns,
    }


# ==================================================================
# MAIN
# ==================================================================
def main():
    print(f"{C.CYAN}{'='*90}{C.RESET}")
    print(f"{C.BOLD}{C.CYAN}  BUILD M1 BAR DATASETS{C.RESET}")
    print(f"{C.CYAN}{'='*90}{C.RESET}\n")

    files = find_tick_files(DATA_DIR)
    print(f"  Found {C.BOLD}{len(files)}{C.RESET} tick files under {DATA_DIR}")

    broker_specs = load_broker_specs()
    print(f"  Loaded {C.BOLD}{len(broker_specs)}{C.RESET} broker specs\n")

    if not files:
        print(f"{C.RED}No tick files. Check DATA_DIR.{C.RESET}")
        return

    t0 = time.time()
    results = []

    for i, f in enumerate(files, 1):
        name = f.name
        print(f"  [{i:>2}/{len(files)}] {name:<55}", end="", flush=True)

        try:
            res = process_file(str(f), broker_specs)
        except Exception as e:
            res = {"file": name, "status": "error", "error": str(e)}

        results.append(res)

        status = res.get("status", "?")
        if status == "ok":
            print(f" {C.GREEN}✔{C.RESET} "
                  f"{res['n_bars']:>6} bars, "
                  f"{res['n_features']:>3} features")
        elif status == "skipped":
            print(f" {C.YELLOW}~{C.RESET} {res.get('reason')}")
        else:
            print(f" {C.RED}✘{C.RESET} {res.get('error')}")

    elapsed = time.time() - t0

    # Summary
    print(f"\n{C.CYAN}{'='*90}{C.RESET}")
    print(f"{C.BOLD}  SUMMARY{C.RESET}")
    print(f"{C.CYAN}{'='*90}{C.RESET}\n")

    ok = [r for r in results if r.get("status") == "ok"]
    err = [r for r in results if r.get("status") == "error"]
    skip = [r for r in results if r.get("status") == "skipped"]

    print(f"  {C.GREEN}✔ Processed:{C.RESET}   {len(ok)}")
    print(f"  {C.YELLOW}~ Skipped:{C.RESET}     {len(skip)}")
    print(f"  {C.RED}✘ Errors:{C.RESET}      {len(err)}")
    print(f"  Total time:  {elapsed:.1f}s")

    total_bars = sum(r.get("n_bars", 0) for r in ok)
    print(f"  Total bars:  {total_bars:,}")

    # Write manifest
    manifest = {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "data_dir": DATA_DIR,
        "output_dir": OUTPUT_DIR,
        "files": results,
        "summary": {
            "processed": len(ok),
            "skipped": len(skip),
            "errors": len(err),
            "total_bars": total_bars,
            "elapsed_seconds": round(elapsed, 1),
        }
    }
    manifest_path = Path(OUTPUT_DIR) / "_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, default=str))
    print(f"\n  Manifest: {manifest_path}")

    # Print label coverage
    print(f"\n{C.CYAN}{'='*90}{C.RESET}")
    print(f"{C.BOLD}  LABEL COVERAGE{C.RESET}")
    print(f"{C.CYAN}{'='*90}{C.RESET}\n")
    print(f"  {'file':<55} {'bars':>8} {'drops':>8} {'changes':>8}")
    print(f"  {'-'*55} {'-'*8} {'-'*8} {'-'*8}")

    for r in ok:
        out_path = r.get("output")
        if not out_path:
            continue
        try:
            df = pd.read_parquet(out_path)
            drops = int(df["is_drop_bar"].sum()) if "is_drop_bar" in df.columns else 0
            changes = int(df["regime_change"].sum()) if "regime_change" in df.columns else 0
            print(f"  {r['file'][:53]:<55} "
                  f"{r['n_bars']:>8} {drops:>8} {changes:>8}")
        except Exception:
            pass

    print(f"\n{C.GREEN}Done. Datasets written to {OUTPUT_DIR}{C.RESET}")


if __name__ == "__main__":
    main()
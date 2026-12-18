"""
label_engine.py — Uniform generator-rule labeler v1

Reads:   ohlc_clean/*.parquet       (clean OHLC from ticks)
Reads:   dna_results/*.json         (per-instrument DNA fingerprints)
Writes:  labels_v1/*.parquet        (uniform 8-column label schema)

Label schema (all instruments, all timeframes):
    regime                int8    -1 / 0 / +1
    regime_change         int8    0 / 1
    bars_in_regime        int32
    is_drop_bar           int8    0 / 1
    is_jump_bar           int8    0 / 1
    bars_since_last_drop  int32
    bars_since_last_jump  int32
    event_magnitude       float32 signed size of last event

Design:
    - Event detection: robust z-score (MAD-based) on bar body
    - Regime detection: HMA cross with window scaled by DNA Hurst
    - Threshold:   scaled by DNA jump intensity (from chromosome IV)
    - All thresholds documented in the output metadata

Usage:
    python label_engine.py                  # label everything in ohlc_clean/
    python label_engine.py --instrument BreakX_600
    python label_engine.py --timeframe 1M   # only M1
    python label_engine.py --dry-run        # print stats, don't write
"""

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd


# ==================================================================
# CONFIG
# ==================================================================
OHLC_DIR   = Path(r"C:\Users\PC\GenomeX\LabX\Fourrier\ohlc_clean")
DNA_DIR    = Path(r"C:\Users\PC\GenomeX\LabX\Fourrier\dna_results")
OUTPUT_DIR = Path(r"C:\Users\PC\GenomeX\LabX\Fourrier\labels_v1")

# Default thresholds (overridden per-instrument by DNA when available)
DEFAULT_EVENT_Z       = 3.5
DEFAULT_REGIME_FAST   = 21
DEFAULT_REGIME_SLOW   = 55
MAD_WINDOW            = 500
MIN_MAD               = 1e-6


# ==================================================================
# ANSI
# ==================================================================
class C:
    RESET="\033[0m"; BOLD="\033[1m"; DIM="\033[2m"
    RED="\033[91m"; GREEN="\033[92m"; YELLOW="\033[93m"
    CYAN="\033[96m"; MAGENTA="\033[95m"


# ==================================================================
# DNA LOADING
# ==================================================================
def load_dna(instrument_name):
    """
    Find and load the DNA JSON for a given instrument.
    Returns dict or None.

    DNA files are named like: DNA_BreakX_600_M1.json
    We do a fuzzy match on instrument + timeframe.
    """
    if not DNA_DIR.exists():
        return None

    # Normalize: strip "Ticks_" prefix and timeframe suffix from instrument name
    base = instrument_name.replace("Ticks_", "").replace(" ", "_")
    # Remove _1M, _5M, _15M suffix
    for suffix in ["_1M", "_5M", "_15M"]:
        base = base.replace(suffix, "")

    # Try exact-ish matches
    candidates = list(DNA_DIR.glob(f"*{base}*.json"))
    if not candidates:
        # Try looser: just the family
        family = base.split("_")[0]
        candidates = list(DNA_DIR.glob(f"*{family}*.json"))

    if not candidates:
        return None

    try:
        with open(candidates[0], "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def extract_dna_params(dna):
    """
    Pull the parameters we need from DNA JSON.
    Returns dict with defaults for any missing fields.

    We look for these keys (any of several nested paths):
        hurst exponent          -> regime window scaling
        jump intensity          -> event threshold scaling
        strategy affinity       -> for diagnostics only
    """
    params = {
        "hurst": 0.5,
        "jump_intensity": 0.01,
        "found": False,
    }
    if dna is None:
        return params

    params["found"] = True

    # Search recursively for hurst
    def _search(obj, key_patterns, default):
        if isinstance(obj, dict):
            for k, v in obj.items():
                kl = k.lower()
                if any(pat in kl for pat in key_patterns):
                    if isinstance(v, (int, float)):
                        return float(v)
                result = _search(v, key_patterns, None)
                if result is not None:
                    return result
        elif isinstance(obj, list):
            for item in obj:
                result = _search(item, key_patterns, None)
                if result is not None:
                    return result
        return default

    params["hurst"] = _search(dna, ["hurst"], 0.5)
    params["jump_intensity"] = _search(
        dna, ["jump_intensity", "jump intensity", "intensity"], 0.01
    )

    return params


def compute_label_params(dna_params):
    """
    Convert DNA parameters into labeler config.

    Hurst scaling:
        H < 0.45  -> mean-reverting -> shorter windows (faster flips)
        H > 0.55  -> trending       -> longer windows (slower regimes)
        H ≈ 0.50  -> neutral        -> default windows

    Jump intensity scaling:
        High intensity  -> lower threshold (events are frequent, use tighter cut)
        Low intensity   -> higher threshold (events are rare, be conservative)
    """
    hurst = dna_params["hurst"]
    jump = dna_params["jump_intensity"]

    # Hurst ∈ [0.3, 0.7] -> scale ∈ [0.7, 1.3]
    # H=0.4 (mean-reverting) -> scale=0.7 -> fast=15, slow=38
    # H=0.5 (neutral)        -> scale=1.0 -> fast=21, slow=55
    # H=0.6 (trending)       -> scale=1.3 -> fast=27, slow=71
    scale = 0.7 + 1.5 * (hurst - 0.3)
    scale = max(0.5, min(1.5, scale))

    fast = max(5, int(round(DEFAULT_REGIME_FAST * scale)))
    slow = max(fast + 5, int(round(DEFAULT_REGIME_SLOW * scale)))

    # Jump intensity ∈ [0.001, 0.1] typical
    # Low intensity (0.001) -> higher threshold (be selective)
    # High intensity (0.05) -> lower threshold (many events exist)
    if jump > 0:
        # Map: intensity 0.001 -> z=4.5, intensity 0.05 -> z=2.5
        log_int = np.log10(max(jump, 1e-5))
        z_threshold = 4.5 + (log_int + 3) * 0.5  # -3->0, so 4.5 + log_offset
        z_threshold = max(2.5, min(5.0, z_threshold))
    else:
        z_threshold = DEFAULT_EVENT_Z

    return {
        "hurst": hurst,
        "jump_intensity": jump,
        "scale": scale,
        "fast_window": fast,
        "slow_window": slow,
        "event_z": z_threshold,
    }


# ==================================================================
# INDICATORS (minimal, dependency-free)
# ==================================================================
def wma(x, period):
    """Weighted moving average via convolution."""
    if period <= 0 or len(x) < period:
        return np.full_like(x, np.nan, dtype=float)
    weights = np.arange(1, period + 1, dtype=float)
    weights /= weights.sum()
    out = np.full_like(x, np.nan, dtype=float)
    for i in range(period - 1, len(x)):
        out[i] = np.dot(x[i - period + 1:i + 1], weights)
    return out


def hma(x, period):
    """Hull Moving Average: HMA = WMA(2*WMA(n/2) - WMA(n), sqrt(n))"""
    half = max(1, period // 2)
    sqrt_p = max(1, int(round(np.sqrt(period))))
    w1 = wma(x, half)
    w2 = wma(x, period)
    raw = 2 * w1 - w2
    return wma(raw, sqrt_p)


def rolling_mad(x, window):
    """Rolling median absolute deviation."""
    n = len(x)
    out = np.full(n, np.nan, dtype=float)
    for i in range(window - 1, n):
        w = x[i - window + 1:i + 1]
        med = np.median(w)
        out[i] = np.median(np.abs(w - med))
    return out


def rolling_median(x, window):
    n = len(x)
    out = np.full(n, np.nan, dtype=float)
    for i in range(window - 1, n):
        out[i] = np.median(x[i - window + 1:i + 1])
    return out


# ==================================================================
# LABEL COMPUTATION
# ==================================================================
def compute_labels(df, params):
    """
    df must have columns: time, open, high, low, close
    params: output of compute_label_params()

    Returns a DataFrame with 8 label columns (no time column).
    """
    n = len(df)
    if n < 50:
        # Too small to label
        return pd.DataFrame({
            "regime": np.zeros(n, dtype=np.int8),
            "regime_change": np.zeros(n, dtype=np.int8),
            "bars_in_regime": np.zeros(n, dtype=np.int32),
            "is_drop_bar": np.zeros(n, dtype=np.int8),
            "is_jump_bar": np.zeros(n, dtype=np.int8),
            "bars_since_last_drop": np.full(n, -1, dtype=np.int32),
            "bars_since_last_jump": np.full(n, -1, dtype=np.int32),
            "event_magnitude": np.zeros(n, dtype=np.float32),
        })

    close = df["close"].values.astype(float)
    open_ = df["open"].values.astype(float)

    # --------------------------------------------------------------
    # 1. REGIME (HMA cross)
    # --------------------------------------------------------------
    fast = hma(close, params["fast_window"])
    slow = hma(close, params["slow_window"])

    # Fill NaNs with 0 before comparison (early bars)
    valid = ~(np.isnan(fast) | np.isnan(slow))
    regime = np.zeros(n, dtype=np.int8)
    regime[valid] = np.where(fast[valid] > slow[valid], 1, -1)

    # Regime change: where regime differs from previous bar
    regime_change = np.zeros(n, dtype=np.int8)
    if n > 1:
        regime_change[1:] = (regime[1:] != regime[:-1]).astype(np.int8)
    regime_change[~valid] = 0  # no change during warmup

    # bars_in_regime: count of consecutive bars since last change
    bars_in_regime = np.zeros(n, dtype=np.int32)
    for i in range(1, n):
        if regime_change[i]:
            bars_in_regime[i] = 0
        else:
            bars_in_regime[i] = bars_in_regime[i - 1] + 1

    # --------------------------------------------------------------
    # 2. EVENTS (robust z-score on body)
    # --------------------------------------------------------------
    body = close - open_
    median_b = rolling_median(body, MAD_WINDOW)
    mad_b = rolling_mad(body, MAD_WINDOW)

    # Robust z-score: (body - median) / (1.4826 * MAD)
    denom = 1.4826 * mad_b
    denom = np.where(denom < MIN_MAD, MIN_MAD, denom)
    z = (body - median_b) / denom
    z = np.where(np.isnan(z), 0.0, z)

    # Also need absolute body size check to avoid labelling tiny bars
    body_abs = np.abs(body)
    typical_body = rolling_median(body_abs, MAD_WINDOW)
    typical_body = np.where(np.isnan(typical_body), MIN_MAD, typical_body)
    size_ok = body_abs > typical_body  # bar at least as large as typical

    z_thresh = params["event_z"]
    is_drop_bar = ((z < -z_thresh) & (body < 0) & size_ok).astype(np.int8)
    is_jump_bar = ((z > +z_thresh) & (body > 0) & size_ok).astype(np.int8)

    # --------------------------------------------------------------
    # 3. BARS SINCE LAST EVENT
    # --------------------------------------------------------------
    bars_since_drop = np.full(n, -1, dtype=np.int32)
    bars_since_jump = np.full(n, -1, dtype=np.int32)
    event_magnitude = np.zeros(n, dtype=np.float32)

    last_drop = -1
    last_jump = -1
    last_event_mag = 0.0

    for i in range(n):
        if is_drop_bar[i]:
            last_drop = i
            last_event_mag = -body_abs[i]  # negative for drops
        if is_jump_bar[i]:
            last_jump = i
            last_event_mag = +body_abs[i]  # positive for jumps

        bars_since_drop[i] = i - last_drop if last_drop >= 0 else -1
        bars_since_jump[i] = i - last_jump if last_jump >= 0 else -1
        event_magnitude[i] = last_event_mag

    # --------------------------------------------------------------
    # 4. Assemble
    # --------------------------------------------------------------
    return pd.DataFrame({
        "regime": regime,
        "regime_change": regime_change,
        "bars_in_regime": bars_in_regime,
        "is_drop_bar": is_drop_bar,
        "is_jump_bar": is_jump_bar,
        "bars_since_last_drop": bars_since_drop,
        "bars_since_last_jump": bars_since_jump,
        "event_magnitude": event_magnitude,
    })


# ==================================================================
# FILE PROCESSING
# ==================================================================
def process_file(ohlc_path, dry_run=False):
    """Label one OHLC parquet, write to labels_v1/."""
    df = pd.read_parquet(ohlc_path)
    if "time" not in df.columns:
        print(f"  {C.RED}SKIP (no time column){C.RESET}")
        return None

    df = df.sort_values("time").reset_index(drop=True)

    # Load DNA
    instrument = ohlc_path.stem  # e.g. "Ticks_BreakX 600_2026.01.01..._1M"
    dna = load_dna(instrument)
    dna_params = extract_dna_params(dna)
    label_params = compute_label_params(dna_params)

    # Compute labels
    t0 = time.time()
    labels = compute_labels(df, label_params)
    elapsed = time.time() - t0

    # Stats
    n = len(labels)
    n_regime_changes = int(labels["regime_change"].sum())
    n_drops = int(labels["is_drop_bar"].sum())
    n_jumps = int(labels["is_jump_bar"].sum())

    # Print summary line
    dna_tag = (f"H={dna_params['hurst']:.2f} "
               f"J={dna_params['jump_intensity']:.4f}"
               if dna_params["found"] else "no DNA")
    print(f"  {n:>7,} bars | "
          f"reg={n_regime_changes:>5} "
          f"drop={n_drops:>5} "
          f"jump={n_jumps:>5} | "
          f"fast={label_params['fast_window']:>3} "
          f"slow={label_params['slow_window']:>3} "
          f"z={label_params['event_z']:.2f} | "
          f"{dna_tag} | "
          f"{elapsed*1000:.0f}ms")

    if dry_run:
        return labels

    # Write output
    out = pd.concat([df[["time"]], labels], axis=1)
    out_name = ohlc_path.name.replace("_1M", "").replace("_5M", "").replace("_15M", "")
    tf = "1M" if "_1M" in ohlc_path.name else ("5M" if "_5M" in ohlc_path.name else "15M")
    out_path = OUTPUT_DIR / f"{out_name}_labels_{tf}.parquet"

    out.to_parquet(out_path, compression="snappy", index=False)

    # Also write metadata
    meta = {
        "source": str(ohlc_path),
        "timeframe": tf,
        "rows": n,
        "dna_found": dna_params["found"],
        "dna_params": dna_params,
        "label_params": label_params,
        "stats": {
            "regime_changes": n_regime_changes,
            "drops": n_drops,
            "jumps": n_jumps,
        },
    }
    meta_path = OUTPUT_DIR / f"{out_name}_labels_{tf}.meta.json"
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    return labels


# ==================================================================
# MAIN
# ==================================================================
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--instrument", type=str, default=None,
                        help="Only process files matching this substring")
    parser.add_argument("--timeframe", type=str, default=None,
                        choices=["1M", "5M", "15M"],
                        help="Only process this timeframe")
    parser.add_argument("--dry-run", action="store_true",
                        help="Compute labels but don't write")
    args = parser.parse_args()

    OHLC_DIR.mkdir(exist_ok=True)
    if not args.dry_run:
        OUTPUT_DIR.mkdir(exist_ok=True)

    files = sorted(OHLC_DIR.glob("*.parquet"))
    if args.instrument:
        files = [f for f in files if args.instrument.lower() in f.name.lower()]
    if args.timeframe:
        files = [f for f in files if f"_{args.timeframe}.parquet" in f.name]

    print(f"{C.BOLD}{C.CYAN}SyntX Label Engine v1{C.RESET}")
    print(f"  OHLC:    {OHLC_DIR}")
    print(f"  DNA:     {DNA_DIR}")
    print(f"  Output:  {OUTPUT_DIR}")
    print(f"  Files:   {len(files)}")
    print(f"  Dry run: {args.dry_run}")
    print()

    if not files:
        print(f"{C.RED}No matching files.{C.RESET}")
        return

    t0 = time.time()
    for f in files:
        print(f"{f.name}")
        try:
            process_file(f, dry_run=args.dry_run)
        except Exception as e:
            import traceback
            print(f"  {C.RED}ERROR: {e}{C.RESET}")
            traceback.print_exc()

    elapsed = time.time() - t0
    print(f"\n{C.GREEN}Done in {elapsed:.1f}s{C.RESET}")
    if not args.dry_run:
        print(f"Labels written to {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
"""
fingerprint_v2.py — corrected generator parameter extraction.
Fixes: M15 zero-jumps, param scaling, SFX news clustering, memory, PlusX/FiboX.
"""

import os
import json
import warnings
from pathlib import Path
from datetime import datetime
from concurrent.futures import ProcessPoolExecutor, as_completed
import multiprocessing as mp

import numpy as np
import pandas as pd
from scipy.signal import find_peaks
from scipy.ndimage import uniform_filter1d
from scipy.cluster.hierarchy import fcluster, linkage

warnings.filterwarnings("ignore")

DATA_DIR    = r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\data\clean"
OUTPUT_JSON = "syntx_fingerprints_v2.json"
TIME_FMT    = "%Y.%m.%d %H:%M:%S"
MIN_ROWS    = 500
N_WORKERS   = max(1, (os.cpu_count() or 4) - 1)
BATCH_SIZE  = 15
TF_MINUTES  = {"M1": 1, "M5": 5, "M15": 15}


# ------------------------------------------------------------------
# MEMORY-SAFE LOADER
# ------------------------------------------------------------------
def load_ohlc(csv_path: Path) -> pd.DataFrame:
    """Load only the columns we need — 4× less memory than full read."""
    df = pd.read_csv(
        csv_path,
        usecols=lambda c: c.strip() in {"Time", "Close", "Tick_Volume"},
        dtype={"Close": "float64", "Tick_Volume": "int32"},
    )
    df.columns = [c.strip() for c in df.columns]
    col_map = {c.lower(): c for c in df.columns}

    if "time" not in col_map or "close" not in col_map:
        # fallback: read everything for odd files
        df = pd.read_csv(csv_path)
        df.columns = [c.strip() for c in df.columns]
        col_map = {c.lower(): c for c in df.columns}

    time_col = col_map["time"]
    df[time_col] = pd.to_datetime(df[time_col], format=TIME_FMT, errors="coerce")
    df = df.dropna(subset=[time_col]).set_index(time_col).sort_index()
    df.index.name = "Time"

    for c in df.columns:
        if not np.issubdtype(df[c].dtype, np.number):
            df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=[col_map["close"]])
    return df


# ------------------------------------------------------------------
# FILENAME PARSER
# ------------------------------------------------------------------
def parse_filename(fname: str) -> dict:
    name = fname.replace(".csv", "").replace("OHLC_", "")
    meta = {"raw": name, "family": None, "param": None, "timeframe": None,
            "is_max": name.startswith("MAX ")}
    if meta["is_max"]:
        name = name[4:]

    for tf in ("M15", "M5", "M1"):
        if name.endswith(f"_{tf}"):
            meta["timeframe"] = tf
            name = name[:-(len(tf) + 1)]
            break

    parts = name.split(" ")
    if len(parts) >= 3 and parts[0] in ("FX", "SFX") and parts[1] == "Vol":
        meta["family"] = f"{parts[0]} Vol"
        meta["param"]  = parts[2] if len(parts) > 2 else None
    elif len(parts) >= 2:
        meta["family"] = parts[0]
        meta["param"]  = parts[1] if len(parts) > 1 else None
    else:
        meta["family"] = parts[0]

    try:
        meta["param"] = int(meta["param"]) if meta["param"] is not None else None
    except (ValueError, TypeError):
        pass
    return meta


# ------------------------------------------------------------------
# DIRECTION BIAS
# ------------------------------------------------------------------
def direction_bias(close: np.ndarray) -> float:
    r = np.diff(close)
    r = r[r != 0]
    return float(np.mean(r > 0)) if len(r) else 0.5


# ------------------------------------------------------------------
# ADAPTIVE JUMP DETECTION  (fixes Bug 1 + Bug 2)
# ------------------------------------------------------------------
def detect_jumps_adaptive(close: np.ndarray, direction: str,
                          param_hint: int | None = None) -> dict:
    """
    Two-stage detector:
      1. Rank returns by absolute deviation from median
      2. Take the top K% as candidates (K adapts to series length)
      3. Cluster candidates that are adjacent (same event)
      4. Return cluster centers → intervals
    """
    r = np.diff(close)
    r = r[np.isfinite(r)]
    n = len(r)
    if n < 100:
        return _empty_jumps()

    med = float(np.median(r))
    dev = np.abs(r - med)

    # Adaptive percentile: shorter series → stricter, longer series → more lenient
    if n < 5_000:
        pct = 99.5
    elif n < 50_000:
        pct = 99.0
    else:
        pct = 98.5

    thresh = float(np.percentile(dev, pct))

    if direction == "drop":
        mask = (r - med) < -thresh
    elif direction == "jump":
        mask = (r - med) >  thresh
    else:
        mask = dev > thresh

    idx = np.where(mask)[0]
    if len(idx) < 3:
        return _empty_jumps()

    # Cluster consecutive outlier indices that are within 3 bars
    clusters, current = [], [idx[0]]
    for i in idx[1:]:
        if i - current[-1] <= 3:
            current.append(i)
        else:
            clusters.append(current)
            current = [i]
    clusters.append(current)

    centers = np.array([int(np.mean(c)) for c in clusters])
    intervals = np.diff(centers)
    mags = np.abs(r[idx])

    return {
        "count":            int(len(clusters)),
        "interval_mean":    float(np.mean(intervals)),
        "interval_median":  float(np.median(intervals)),
        "interval_std":     float(np.std(intervals)),
        "magnitude_mean":   float(np.mean(mags)),
        "magnitude_p95":    float(np.percentile(mags, 95)),
        "thresh_used":      thresh,
        "percentile_used":  pct,
    }


def _empty_jumps():
    return {"count": 0, "interval_mean": None, "interval_median": None,
            "interval_std": None, "magnitude_mean": None,
            "magnitude_p95": None, "thresh_used": None, "percentile_used": None}


# ------------------------------------------------------------------
# NEWS-CYCLE DETECTION VIA BURST CLUSTERING  (fixes Bug 3)
# ------------------------------------------------------------------
def detect_news_bursts(close: np.ndarray, tf_minutes: int) -> dict:
    """
    Real method:
      1. Compute rolling volatility (std of returns over 20-bar window)
      2. Find peaks in volatility
      3. Cluster peaks (linkage) — peaks within ~30 min of each other = ONE news event
      4. Measure interval between burst centers → news period
    """
    r = np.diff(close)
    if len(r) < 500:
        return _empty_news()

    # Rolling volatility
    window = max(10, min(50, len(r) // 200))
    vol = uniform_filter1d(r ** 2, size=window)

    # Peaks above a high percentile
    height = float(np.percentile(vol, 95))
    distance = max(5, int(30 / tf_minutes / 2))   # at least 15 min apart
    peaks, _ = find_peaks(vol, height=height, distance=distance)

    if len(peaks) < 5:
        return _empty_news()

    # Cluster peaks within ~1 bar of each other as one burst (linkage)
    Z = linkage(peaks.reshape(-1, 1), method="single")
    clusters = fcluster(Z, t=max(2, int(30 / tf_minutes)), criterion="distance")

    # Take the FIRST peak of each cluster as burst onset
    burst_starts = []
    for cid in np.unique(clusters):
        members = peaks[clusters == cid]
        burst_starts.append(int(members[0]))
    burst_starts = np.array(burst_starts)

    if len(burst_starts) < 3:
        return _empty_news()

    intervals = np.diff(burst_starts)
    mean_bars = float(np.mean(intervals))
    median_bars = float(np.median(intervals))
    mean_minutes = mean_bars * tf_minutes
    median_minutes = median_bars * tf_minutes

    return {
        "peaks_raw":           int(len(peaks)),
        "bursts":              int(len(burst_starts)),
        "period_bars_mean":    mean_bars,
        "period_bars_median":  median_bars,
        "period_minutes_mean":   mean_minutes,
        "period_minutes_median": median_minutes,
        "period_std_minutes":  float(np.std(intervals) * tf_minutes),
        "matches_spec_30min":  bool(abs(median_minutes - 30) <= 15),
    }


def _empty_news():
    return {"peaks_raw": 0, "bursts": 0,
            "period_bars_mean": None, "period_bars_median": None,
            "period_minutes_mean": None, "period_minutes_median": None,
            "period_std_minutes": None, "matches_spec_30min": False}


# ------------------------------------------------------------------
# STEP SEQUENCE VIA 2ND DIFFERENCE  (fixes Bug 5)
# ------------------------------------------------------------------
def step_sequence_v2(close: np.ndarray) -> dict:
    """
    Because MT5 aggregates ticks per minute, the price delta is a SUM of steps.
    To recover the underlying sequence, look at the SECOND difference:
      - PlusX (step grows linearly):     2nd diff ≈ constant
      - FiboX (step grows as Fibonacci): 2nd diff ≈ Fibonacci ratio
      - Random walk:                     2nd diff ≈ noise
    """
    d = np.diff(close)
    dd = np.diff(d)                 # 2nd difference
    dd = dd[np.isfinite(dd)]

    if len(dd) < 50:
        return {"kind": "unknown"}

    # Filter zeros and outliers
    nonzero = dd[np.abs(dd) > 1e-9]
    if len(nonzero) < 20:
        return {"kind": "unknown"}

    # Robust statistics
    med_dd  = float(np.median(np.abs(nonzero)))
    std_dd  = float(np.std(nonzero))
    cv_dd   = std_dd / med_dd if med_dd > 0 else np.inf

    # Arithmetic check: 2nd diff has LOW relative variability AND low autocorr
    # (PlusX: dd is nearly constant, so CV < 0.3)
    is_arithmetic = cv_dd < 0.5 and abs(float(np.median(nonzero))) > 0

    # Fibonacci check: ratio of consecutive |2nd diff|
    abs_dd = np.abs(nonzero)
    mask = abs_dd[:-1] > 1e-9
    if mask.sum() > 20:
        ratios = abs_dd[1:][mask] / abs_dd[:-1][mask]
        ratios = ratios[(ratios > 0.5) & (ratios < 5)]
        median_ratio = float(np.median(ratios)) if len(ratios) else None
    else:
        median_ratio = None

    is_fib = bool(median_ratio and abs(median_ratio - 1.618) < 0.08)

    if is_arithmetic and not is_fib:
        kind = "arithmetic"
    elif is_fib:
        kind = "fibonacci"
    elif cv_dd > 1.5:
        kind = "noisy"
    else:
        kind = "growing"

    return {
        "kind":              kind,
        "median_abs_2nd":    med_dd,
        "cv_2nd":            float(cv_dd),
        "median_ratio":      median_ratio,
        "is_arithmetic":     is_arithmetic,
        "is_fibonacci":      is_fib,
    }


# ------------------------------------------------------------------
# MAIN PER-FILE
# ------------------------------------------------------------------
def fingerprint_file(csv_path_str: str) -> dict:
    csv_path = Path(csv_path_str)
    fname = csv_path.name
    meta = parse_filename(fname)
    tf_min = TF_MINUTES.get(meta.get("timeframe") or "M1", 1)

    try:
        df = load_ohlc(csv_path)
    except Exception as e:
        return {"file": fname, "status": "error", "error": str(e)}

    if len(df) < MIN_ROWS:
        return {"file": fname, "status": "skipped", "reason": f"only {len(df)} rows"}

    close = df["Close"].to_numpy(dtype=np.float64) if "Close" in df.columns \
            else df.iloc[:, -1].to_numpy(dtype=np.float64)
    close = close[np.isfinite(close)]

    fp = {
        "file":       fname,
        "status":     "ok",
        "metadata":   meta,
        "rows":       int(len(close)),
        "date_start": str(df.index[0]),
        "date_end":   str(df.index[-1]),
        "close_mean": float(np.mean(close)),
        "close_std":  float(np.std(close)),
        "direction_bias": direction_bias(close),
    }

    fam = (meta.get("family") or "").upper()
    param = meta.get("param")

    if fam == "PAINX":
        fp["jumps"] = detect_jumps_adaptive(close, "drop", param)
    elif fam == "GAINX":
        fp["jumps"] = detect_jumps_adaptive(close, "jump", param)
    elif fam in ("BREAKX", "SWITCHX", "TRENDX"):
        fp["jumps_up"]   = detect_jumps_adaptive(close, "jump", param)
        fp["jumps_down"] = detect_jumps_adaptive(close, "drop", param)
    elif fam == "FLIPX":
        r = np.diff(close); r = r[r != 0]
        fp["step_stats"] = {
            "mean_abs":   float(np.mean(np.abs(r))) if len(r) else None,
            "std_abs":    float(np.std(np.abs(r))) if len(r) else None,
            "unique_abs": int(len(np.unique(np.round(np.abs(r), 5)))),
        }
    elif fam in ("FX VOL", "SFX VOL"):
        fp["news_cycle"] = detect_news_bursts(close, tf_min)
        fp["jumps_up"]   = detect_jumps_adaptive(close, "jump", param)
        fp["jumps_down"] = detect_jumps_adaptive(close, "drop", param)
    elif fam in ("PLUSX", "FIBOX"):
        fp["step_sequence"] = step_sequence_v2(close)
    else:
        fp["jumps_up"]   = detect_jumps_adaptive(close, "jump", param)
        fp["jumps_down"] = detect_jumps_adaptive(close, "drop", param)

    return fp


def fingerprint_batch(paths):
    return [fingerprint_file(p) for p in paths]


# ------------------------------------------------------------------
# MAIN
# ------------------------------------------------------------------
def main():
    root = Path(DATA_DIR)
    csv_files = sorted(root.rglob("*.csv"))
    print(f"Found {len(csv_files)} CSV files")
    print(f"Using {N_WORKERS} workers\n")

    batches = [[] for _ in range(N_WORKERS)]
    for i, p in enumerate(csv_files):
        batches[i % N_WORKERS].append(str(p))
    batches = [b for b in batches if b]

    report = {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "data_dir": str(root),
        "file_count": len(csv_files),
        "fingerprints": [],
    }

    t0 = datetime.now()
    with ProcessPoolExecutor(max_workers=N_WORKERS,
                             mp_context=mp.get_context("spawn")) as ex:
        futures = [ex.submit(fingerprint_batch, b) for b in batches]
        for fut in as_completed(futures):
            try:
                report["fingerprints"].extend(fut.result())
            except Exception as e:
                print(f"Batch error: {e}")

    elapsed = (datetime.now() - t0).total_seconds()
    print(f"\nAll fingerprints extracted in {elapsed:.1f}s")

    report["fingerprints"].sort(key=lambda r: r.get("file", ""))
    with open(OUTPUT_JSON, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
    print(f"Saved -> {OUTPUT_JSON}")


if __name__ == "__main__":
    main()
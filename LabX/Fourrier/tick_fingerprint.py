"""
tick_fingerprint.py — v2
Adapted for MT5 "Time_MSC,Bid,Ask,Last,Volume,Flags" format.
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

warnings.filterwarnings("ignore")

DATA_DIR    = r"C:\Users\PC\GenomeX\LabX\Fourrier\data"
OUTPUT_JSON = "syntx_tick_fingerprints.json"
N_WORKERS   = max(1, (os.cpu_count() or 4) - 1)
MIN_TICKS   = 10_000
MAX_TICKS   = 5_000_000   # cap per file (~58 days @ 1 tick/sec)


# ==================================================================
# FILENAME PARSER (unchanged)
# ==================================================================
def parse_tick_filename(fname: str) -> dict:
    base = fname.replace(".csv", "")
    if not base.startswith("Ticks_"):
        return {"family": None}
    body = base[6:]

    if "_" not in body:
        return {"family": None}
    idx = body.rfind("_")
    name = body[:idx]
    date_range = body[idx + 1:]

    meta = {
        "raw": name,
        "family": None,
        "param": None,
        "date_range": date_range,
        "is_max": name.startswith("MAX "),
    }
    if meta["is_max"]:
        name = name[4:]

    parts = name.split(" ")
    if len(parts) >= 3 and parts[0] in ("FX", "SFX") and parts[1] == "Vol":
        meta["family"] = f"{parts[0]} Vol"
        meta["param"]  = parts[2]
    elif len(parts) >= 2:
        meta["family"] = parts[0]
        meta["param"]  = parts[1]
    else:
        meta["family"] = parts[0]

    try:
        meta["param"] = int(meta["param"]) if meta["param"] is not None else None
    except (ValueError, TypeError):
        pass

    return meta


# ==================================================================
# LOADER — adapted for "Time_MSC,Bid,Ask,Last,Volume,Flags"
# ==================================================================
def load_ticks(path: Path, max_rows: int | None = MAX_TICKS) -> pd.DataFrame:
    """
    MT5 tick export: Time_MSC,Bid,Ask,Last,Volume,Flags
    Reads only Bid and Ask (Last is always 0 for FX-style data).
    """
    df = pd.read_csv(
        path,
        header=0,
        usecols=["Time_MSC", "Bid", "Ask"],
        dtype={"Bid": "float64", "Ask": "float64"},
        nrows=max_rows,
        engine="c",
    )
    df = df.rename(columns={"Time_MSC": "time"})

    # Timestamps: "2026.01.01 00:01:00.189" — always have ms
    df["time"] = pd.to_datetime(df["time"], format="%Y.%m.%d %H:%M:%S.%f",
                                 errors="coerce")
    # Fallback for rows without ms
    mask = df["time"].isna()
    if mask.any():
        df.loc[mask, "time"] = pd.to_datetime(
            df.loc[mask, "time"], format="%Y.%m.%d %H:%M:%S", errors="coerce"
        )

    df = df.dropna(subset=["time", "Bid"]).reset_index(drop=True)

    # Use mid price
    df["price_mid"] = ((df["Bid"] + df["Ask"]) / 2.0).astype("float64")

    return df[["time", "Bid", "Ask", "price_mid"]]


# ==================================================================
# TICK-LEVEL METRICS (mostly unchanged)
# ==================================================================
def inter_tick_stats(df: pd.DataFrame) -> dict:
    t = df["time"].values
    if len(t) < 10:
        return {"median_gap_ms": None, "mean_gap_ms": None,
                "ticks_per_second": None, "is_uniform_1s": None}

    gaps_ms = np.diff(t).astype("timedelta64[ms]").astype(np.float64)
    gaps_ms = gaps_ms[gaps_ms >= 0]
    if len(gaps_ms) == 0:
        return {"median_gap_ms": None, "mean_gap_ms": None,
                "ticks_per_second": None, "is_uniform_1s": None}

    med = float(np.median(gaps_ms))
    # Is this regular 1s snapshot data?
    is_uniform = bool(abs(med - 1000) < 100 and np.std(gaps_ms) < 100)

    return {
        "median_gap_ms":    med,
        "mean_gap_ms":      float(np.mean(gaps_ms)),
        "std_gap_ms":       float(np.std(gaps_ms)),
        "p5_gap_ms":        float(np.percentile(gaps_ms, 5)),
        "p95_gap_ms":       float(np.percentile(gaps_ms, 95)),
        "ticks_per_second": float(1000.0 / med) if med > 0 else None,
        "is_uniform_1s":    is_uniform,
    }


def tick_increment_stats(df: pd.DataFrame) -> dict:
    p = df["price_mid"].values
    if len(p) < 100:
        return {"n_ticks": len(p)}
    d = np.diff(p)
    d = d[np.isfinite(d)]
    nz = d[d != 0]
    return {
        "n_ticks":           int(len(p)),
        "n_nonzero_moves":   int(len(nz)),
        "frac_nonzero":      float(len(nz) / len(d)) if len(d) else 0.0,
        "mean_abs_move":     float(np.mean(np.abs(nz))) if len(nz) else 0.0,
        "median_abs_move":   float(np.median(np.abs(nz))) if len(nz) else 0.0,
        "std_abs_move":      float(np.std(np.abs(nz))) if len(nz) else 0.0,
        "unique_abs_moves":  int(len(np.unique(np.round(np.abs(nz), 4)))),
        "direction_bias":    float(np.mean(nz > 0)) if len(nz) else 0.5,
    }


def tick_jump_detection(df: pd.DataFrame, direction: str = "drop",
                         z_thresh: float = 8.0) -> dict:
    """
    At 1-sec resolution, the generator's jumps are still visible as
    large single-tick deltas — MUCH cleaner than bar-level diffs.
    """
    p = df["price_mid"].values
    if len(p) < 1000:
        return _empty_jumps()

    d = np.diff(p)
    d = d[np.isfinite(d)]
    d_nz = d[d != 0]
    if len(d_nz) < 100:
        return _empty_jumps()

    med = np.median(d_nz)
    mad = np.median(np.abs(d_nz - med))
    sigma = 1.4826 * mad if mad > 0 else np.std(d_nz)
    if sigma == 0:
        return _empty_jumps()

    z = (d_nz - med) / sigma
    if direction == "drop":
        mask = z < -z_thresh
    elif direction == "jump":
        mask = z > z_thresh
    else:
        mask = np.abs(z) > z_thresh

    # Find indices in the FULL diff array (need to skip zeros for position)
    # Rebuild: index of d_nz[i] in original d
    nz_positions = np.where(d != 0)[0]
    idx = nz_positions[np.where(mask)[0]]
    if len(idx) < 3:
        return _empty_jumps()

    # Cluster adjacent indices (within 5 ticks)
    clusters, cur = [], [idx[0]]
    for i in idx[1:]:
        if i - cur[-1] <= 5:
            cur.append(i)
        else:
            clusters.append(cur)
            cur = [i]
    clusters.append(cur)

    centers = np.array([c[0] for c in clusters])
    intervals = np.diff(centers)
    mags = np.abs(d[idx])

    return {
        "count":             int(len(clusters)),
        "interval_mean":     float(np.mean(intervals)) if len(intervals) else None,
        "interval_median":   float(np.median(intervals)) if len(intervals) else None,
        "interval_std":      float(np.std(intervals)) if len(intervals) else None,
        "interval_p5":       float(np.percentile(intervals, 5)) if len(intervals) else None,
        "interval_p95":      float(np.percentile(intervals, 95)) if len(intervals) else None,
        "magnitude_mean":    float(np.mean(mags)),
        "magnitude_p95":     float(np.percentile(mags, 95)),
        "z_threshold":       z_thresh,
        "sigma_used":        float(sigma),
    }


def _empty_jumps():
    return {"count": 0, "interval_mean": None, "interval_median": None,
            "interval_std": None, "interval_p5": None, "interval_p95": None,
            "magnitude_mean": None, "magnitude_p95": None,
            "z_threshold": None, "sigma_used": None}


def tick_step_histogram(df: pd.DataFrame, top_n: int = 30) -> dict:
    p = df["price_mid"].values
    if len(p) < 100:
        return {}
    d = np.diff(p)
    d = d[np.isfinite(d) & (d != 0)]
    if len(d) < 100:
        return {}

    rounded = np.round(d, 3)
    vals, counts = np.unique(rounded, return_counts=True)
    order = np.argsort(-counts)[:top_n]
    total = len(d)

    return {
        "top_steps": [
            {"step": float(vals[i]), "count": int(counts[i]),
             "fraction": float(counts[i] / total)}
            for i in order
        ],
        "total_nonzero_moves": int(total),
    }


def tick_news_cycle(df: pd.DataFrame, window_sec: int = 60) -> dict:
    """
    Detect volatility bursts. On 1-sec data, window = 60 ticks.
    """
    p = df["price_mid"].values
    if len(p) < 5000:
        return {"period_seconds": None}

    d = np.diff(p)
    d = d[np.isfinite(d)]

    from scipy.ndimage import uniform_filter1d
    from scipy.signal import find_peaks

    win = max(10, window_sec)
    vol = uniform_filter1d(np.abs(d), size=win)

    height = float(np.percentile(vol, 95))
    peaks, _ = find_peaks(vol, height=height, distance=win)

    if len(peaks) < 3:
        return {"period_seconds": None, "n_peaks": len(peaks)}

    t = df["time"].values[1:][:len(vol)]   # align with vol length
    peak_times = t[peaks]
    intervals_s = np.diff(peak_times).astype("timedelta64[s]").astype(np.float64)
    intervals_s = intervals_s[intervals_s > 0]

    if len(intervals_s) < 2:
        return {"period_seconds": None, "n_peaks": len(peaks)}

    return {
        "n_peaks":               int(len(peaks)),
        "period_seconds_mean":   float(np.mean(intervals_s)),
        "period_seconds_median": float(np.median(intervals_s)),
        "period_seconds_std":    float(np.std(intervals_s)),
        "period_minutes_median": float(np.median(intervals_s)) / 60.0,
    }


# ==================================================================
# PER-FILE PIPELINE (unchanged logic, new loader)
# ==================================================================
def fingerprint_tick_file(path_str: str) -> dict:
    path = Path(path_str)
    fname = path.name
    meta = parse_tick_filename(fname)

    try:
        df = load_ticks(path)
    except Exception as e:
        return {"file": fname, "status": "error", "error": str(e)}

    if len(df) < MIN_TICKS:
        return {"file": fname, "status": "skipped",
                "reason": f"only {len(df)} ticks"}

    fp = {
        "file":         fname,
        "status":       "ok",
        "metadata":     meta,
        "n_ticks":      int(len(df)),
        "time_start":   str(df["time"].iloc[0]),
        "time_end":     str(df["time"].iloc[-1]),
        "price_first":  float(df["price_mid"].iloc[0]),
        "price_last":   float(df["price_mid"].iloc[-1]),
        "price_min":    float(df["price_mid"].min()),
        "price_max":    float(df["price_mid"].max()),
    }

    fp["inter_tick"]     = inter_tick_stats(df)
    fp["increments"]     = tick_increment_stats(df)
    fp["step_histogram"] = tick_step_histogram(df)

    fam = (meta.get("family") or "").upper()

    if fam in ("PAINX", "GAINX"):
        direction = "drop" if fam == "PAINX" else "jump"
        fp["jumps_z6"]  = tick_jump_detection(df, direction, z_thresh=6.0)
        fp["jumps_z8"]  = tick_jump_detection(df, direction, z_thresh=8.0)
        fp["jumps_z10"] = tick_jump_detection(df, direction, z_thresh=10.0)
    elif fam in ("BREAKX", "SWITCHX", "TRENDX"):
        fp["jumps_up"]   = tick_jump_detection(df, "jump", z_thresh=8.0)
        fp["jumps_down"] = tick_jump_detection(df, "drop", z_thresh=8.0)
    elif fam in ("FX VOL", "SFX VOL"):
        fp["news_cycle"] = tick_news_cycle(df)

    return fp


# ==================================================================
# MAIN
# ==================================================================
def main():
    root = Path(DATA_DIR)
    if not root.exists():
        raise SystemExit(f"Data folder not found: {root}")

    tick_files = sorted(root.rglob("Ticks_*.csv"))
    print(f"Found {len(tick_files)} tick files under {root}")
    if not tick_files:
        print("No tick files found.")
        return

    # Estimate file sizes
    total_mb = sum(p.stat().st_size for p in tick_files) / 1e6
    print(f"Total size: {total_mb:.0f} MB")
    print(f"Using up to {N_WORKERS} workers\n")

    paths = [str(p) for p in tick_files]
    report = {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "data_dir":     str(root),
        "file_count":   len(tick_files),
        "fingerprints": [],
    }

    t0 = datetime.now()
    # Use fewer workers for memory (each loads up to 5M rows ≈ 400 MB)
    n_workers = max(1, min(3, N_WORKERS))

    with ProcessPoolExecutor(max_workers=n_workers,
                             mp_context=mp.get_context("spawn")) as ex:
        futures = {ex.submit(fingerprint_tick_file, p): p for p in paths}
        done = 0
        for fut in as_completed(futures):
            done += 1
            p = futures[fut]
            name = Path(p).name
            try:
                res = fut.result()
                report["fingerprints"].append(res)
                n = res.get("n_ticks", "?")
                st = res.get("status")
                print(f"  [{done}/{len(paths)}] {name}  -> {n} ticks, {st}")
            except Exception as e:
                print(f"  [{done}/{len(paths)}] {name}  ERROR: {e}")
                report["fingerprints"].append(
                    {"file": name, "status": "error", "error": str(e)})

    elapsed = (datetime.now() - t0).total_seconds()
    print(f"\nAll tick files processed in {elapsed:.1f}s")

    report["fingerprints"].sort(key=lambda r: r.get("file", ""))

    with open(OUTPUT_JSON, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, default=str)
    print(f"Saved -> {OUTPUT_JSON}")

    # ---- SUMMARY TABLE ----
    print("\n" + "=" * 110)
    print(f"{'file':<55} {'ticks':>10} {'gap_ms':>8} {'step':>10} {'uniq':>5} {'bias':>7}")
    print("=" * 110)
    for r in report["fingerprints"]:
        if r.get("status") != "ok":
            continue
        name = r["file"][:53]
        n = r.get("n_ticks", 0)
        gap = r.get("inter_tick", {}).get("median_gap_ms")
        gap_s = f"{gap:.0f}" if gap is not None else "-"
        inc = r.get("increments", {})
        step = inc.get("median_abs_move")
        step_s = f"{step:.3f}" if step is not None else "-"
        uniq = inc.get("unique_abs_moves", 0)
        bias = inc.get("direction_bias", 0.5)
        print(f"{name:<55} {n:>10} {gap_s:>8} {step_s:>10} {uniq:>5} {bias:>7.3f}")

    # ---- JUMP SUMMARY (if any PainX/GainX found) ----
    print("\n=== JUMP INTERVALS (PainX/GainX) ===")
    for r in report["fingerprints"]:
        if r.get("status") != "ok":
            continue
        meta = r.get("metadata", {})
        fam = (meta.get("family") or "").upper()
        if fam not in ("PAINX", "GAINX"):
            continue
        j = r.get("jumps_z8", {})
        n = j.get("count", 0)
        med = j.get("interval_median")
        med_s = f"{med:.0f}" if med is not None else "-"
        param = meta.get("param")
        print(f"  {r['file']:<50}  spec={param:>5}  "
              f"jumps={n:>6}  interval_median={med_s:>8} ticks")


if __name__ == "__main__":
    main()
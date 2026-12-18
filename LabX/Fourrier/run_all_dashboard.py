"""
run_all_visual.py — Complete pipeline + animated dashboard
Fully self-contained, Windows-safe, single-threaded by default.
"""

import os
import sys
import json
import time
import webbrowser
import argparse
import warnings
from pathlib import Path
from datetime import datetime

import multiprocessing as mp
# CRITICAL — must be before any other imports that could spawn
if __name__ == "__main__":
    mp.freeze_support()
    try:
        mp.set_start_method("spawn", force=True)
    except RuntimeError:
        pass

from concurrent.futures import ProcessPoolExecutor, as_completed

import numpy as np
import pandas as pd
from scipy.stats import ks_2samp

warnings.filterwarnings("ignore")


# ==================================================================
# CONFIG  — flip SINGLE_THREADED to False once verified
# ==================================================================
DATA_DIR   = r"C:\Users\PC\GenomeX\LabX\Fourrier\data"
OUTPUT_DIR = r"C:\Users\PC\GenomeX\LabX\Fourrier"

N_SIM     = 200
N_WORKERS = 3
MAX_ROWS  = 2_000_000
MIN_TICKS = 5_000

SINGLE_THREADED = True   # ← bulletproof mode. Set False for parallel speed.


# ==================================================================
# Detach worker processes from stdout
# ==================================================================
IS_MAIN = (mp.current_process().name == "MainProcess")


# ==================================================================
# ANSI terminal helpers (safe no-ops in workers)
# ==================================================================
class C:
    RESET  = "\033[0m"
    BOLD   = "\033[1m"
    DIM    = "\033[2m"
    RED    = "\033[91m"
    GREEN  = "\033[92m"
    YELLOW = "\033[93m"
    BLUE   = "\033[94m"
    MAGENTA= "\033[95m"
    CYAN   = "\033[96m"
    WHITE  = "\033[97m"


def clear_screen():
    if not IS_MAIN:
        return
    try:
        os.system("cls" if os.name == "nt" else "clear")
    except Exception:
        pass


def typewriter(text, delay=0.015, color=C.CYAN, end="\n"):
    if not IS_MAIN:
        return
    try:
        for ch in text:
            sys.stdout.write(color + ch + C.RESET)
            sys.stdout.flush()
            time.sleep(delay)
        sys.stdout.write(end)
    except Exception:
        pass


def colored_progress(done, total, width=50, label=""):
    if not IS_MAIN:
        return
    try:
        pct = done / total if total else 0
        filled = int(width * pct)
        bar = "█" * filled + "░" * (width - filled)
        col = C.RED if pct < 0.4 else (C.YELLOW if pct < 0.8 else C.GREEN)
        sys.stdout.write(f"\r  {label:<40} {col}{bar}{C.RESET} {done}/{total} ({pct*100:5.1f}%)")
        sys.stdout.flush()
        if done >= total:
            sys.stdout.write("\n")
    except Exception:
        pass


def splash():
    if not IS_MAIN:
        return
    clear_screen()
    banner = r"""
    ███████╗██╗   ██╗███╗   ██╗████████╗██╗  ██╗    ██╗      █████╗ ██████╗
    ██╔════╝╚██╗ ██╔╝████╗  ██║╚══██╔══╝╚██╗██╔╝    ██║     ██╔══██╗██╔══██╗
    ███████╗ ╚████╔╝ ██╔██╗ ██║   ██║    ╚███╔╝     ██║     ███████║██████╔╝
    ╚════██║  ╚██╔╝  ██║╚██╗██║   ██║    ██╔██╗     ██║     ██╔══██║██╔══██╗
    ███████║   ██║   ██║ ╚████║   ██║   ██╔╝ ██╗    ███████╗██║  ██║██████╔╝
    ╚══════╝   ╚═╝   ╚═╝  ╚═══╝   ╚═╝   ╚═╝  ╚═╝    ╚══════╝╚═╝  ╚═╝╚═════╝
    """
    print(C.CYAN + banner + C.RESET)
    print(f"{C.DIM}    Synthetic Index Reverse-Engineering & Tradeability Analysis{C.RESET}")
    print(f"{C.DIM}    Monte Carlo  ·  Edge Detection  ·  Final Verdict{C.RESET}\n")
    typewriter("  Initializing pipeline...", delay=0.02, color=C.MAGENTA)
    time.sleep(0.3)


# ==================================================================
# Loader & filename parsing
# ==================================================================
def load_ticks(path, max_rows=None):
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
            df.loc[mask, "time"], format="%Y.%m.%d %H:%M:%S", errors="coerce")
    df = df.dropna(subset=["time", "Bid"]).reset_index(drop=True)
    df["mid"] = (df["Bid"] + df["Ask"]) / 2.0
    return df[["time", "Bid", "Ask", "mid"]]


def parse_filename(fname):
    base = fname.replace(".csv", "")
    if not base.startswith("Ticks_"):
        return {"family": None}
    body = base[6:]
    idx = body.rfind("_")
    name = body[:idx]
    meta = {"raw": name, "family": None, "param": None,
            "is_max": name.startswith("MAX ")}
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


def find_ticks(root):
    return sorted(Path(root).rglob("Ticks_*.csv"))


# ==================================================================
# Runtime config (env-based so spawned workers see the same values)
# ==================================================================
def _n_sim():
    return int(os.environ.get("N_SIM_OVERRIDE", N_SIM))

def _max_rows():
    return int(os.environ.get("MAX_ROWS_OVERRIDE", MAX_ROWS))


# ==================================================================
# MC VALIDATION
# ==================================================================
def fit_generator(meta, ticks):
    fam = (meta.get("family") or "").upper()
    mid = ticks["mid"].values
    d = np.diff(mid)
    d_nz = d[d != 0]
    if len(d_nz) < 100:
        return None
    params = {"family": fam, "param": meta.get("param")}

    if fam == "FLIPX":
        abs_steps = np.abs(d_nz)
        unique = np.unique(np.round(abs_steps, 3))
        params["step_sizes"] = [float(x) for x in unique[:5]]
        params["step_probs"] = [
            float(np.mean(np.abs(abs_steps - s) < 0.01)) for s in unique[:5]
        ]
        params["up_prob"] = float(np.mean(d_nz > 0))
    elif fam in ("PAINX", "GAINX"):
        step_normal = float(np.median(d_nz))
        med = float(np.median(d_nz))
        sigma = 1.4826 * np.median(np.abs(d_nz - med))
        if sigma <= 0:
            return params
        z = (d_nz - med) / sigma
        mask = (z < -8) if fam == "PAINX" else (z > 8)
        idx = np.where(mask)[0]
        if len(idx) < 5:
            return params
        intervals = np.diff(idx)
        intervals = intervals[intervals > 5]
        jump_mags = np.abs(d_nz[idx])
        params["step_normal"] = step_normal
        params["jump_interval_mean"] = float(np.mean(intervals))
        params["jump_interval_std"]  = float(np.std(intervals))
        params["jump_magnitude_mean"] = float(np.mean(jump_mags))
        params["jump_magnitude_std"]  = float(np.std(jump_mags))
        params["direction_bias"] = float(np.mean(d_nz > 0))
    else:
        params["step_mean"] = float(np.mean(d_nz))
        params["step_std"]  = float(np.std(d_nz))
        params["direction_bias"] = float(np.mean(d_nz > 0))
    return params


def simulate(params, n_ticks, seed):
    fam = params.get("family", "")
    rng = np.random.default_rng(seed)
    price = np.zeros(n_ticks)

    if fam == "FLIPX":
        sizes = np.array(params.get("step_sizes", [1.0]))
        probs = np.array(params.get("step_probs", [1.0]))
        if probs.sum() == 0:
            probs = np.ones_like(probs)
        probs = probs / probs.sum()
        up_p = params.get("up_prob", 0.5)
        for i in range(1, n_ticks):
            size = rng.choice(sizes, p=probs)
            sign = 1 if rng.random() < up_p else -1
            price[i] = price[i-1] + sign * size
    elif fam in ("PAINX", "GAINX"):
        step = params.get("step_normal", 0.05)
        im = params.get("jump_interval_mean", 500)
        is_ = params.get("jump_interval_std", 100)
        mm = params.get("jump_magnitude_mean", 30)
        ms = params.get("jump_magnitude_std", 10)
        jump_sign = -1 if fam == "PAINX" else 1
        ticks_since = 0
        next_jump = max(5, int(rng.normal(im, is_)))
        for i in range(1, n_ticks):
            ticks_since += 1
            if ticks_since >= next_jump:
                mag = abs(rng.normal(mm, ms))
                price[i] = price[i-1] + jump_sign * mag
                ticks_since = 0
                next_jump = max(5, int(rng.normal(im, is_)))
            else:
                price[i] = price[i-1] + step
    else:
        mu = params.get("step_mean", 0)
        sigma = params.get("step_std", 1)
        steps = rng.normal(mu, sigma, size=n_ticks-1)
        price[1:] = np.cumsum(steps)
    return price


def extract_stats(prices):
    d = np.diff(prices)
    d_nz = d[d != 0]
    if len(d_nz) < 10:
        return {}
    abs_moves = np.abs(d_nz)
    return {
        "step_median":    float(np.median(abs_moves)),
        "step_mean":      float(np.mean(abs_moves)),
        "step_std":       float(np.std(abs_moves)),
        "direction_bias": float(np.mean(d_nz > 0)),
        "n_nonzero":      int(len(d_nz)),
        "all_steps":      d_nz,
    }


def mc_analyze_file(path_str):
    path = Path(path_str)
    fname = path.name
    meta = parse_filename(fname)
    try:
        ticks = load_ticks(path, max_rows=_max_rows())
    except Exception as e:
        return {"file": fname, "status": "error", "error": str(e)}
    if len(ticks) < MIN_TICKS:
        return {"file": fname, "status": "skipped", "n": len(ticks)}
    real_prices = ticks["mid"].values
    params = fit_generator(meta, ticks)
    if not params:
        return {"file": fname, "status": "skipped", "reason": "fit failed"}

    real_stats = extract_stats(real_prices)
    if not real_stats:
        return {"file": fname, "status": "skipped", "reason": "no stats"}

    sim_stats_list = []
    n_ticks = len(real_prices)
    n_sim = _n_sim()
    for seed in range(n_sim):
        s = extract_stats(simulate(params, n_ticks, seed))
        if s:
            sim_stats_list.append(s)
    if not sim_stats_list:
        return {"file": fname, "status": "error", "error": "no sim stats"}

    # Pop the array field BEFORE any list-comp (mutation safety)
    real_steps = np.asarray(real_stats.pop("all_steps"), dtype=float)
    sim_steps_arrays = []
    for s in sim_stats_list:
        arr = s.pop("all_steps", None)
        if arr is not None and len(arr) > 0:
            sim_steps_arrays.append(np.asarray(arr, dtype=float)[:5000])

    if not sim_steps_arrays:
        return {"file": fname, "status": "error", "error": "no sim steps"}

    sim_steps_pool = np.concatenate(sim_steps_arrays)
    ks = ks_2samp(real_steps[:5000], sim_steps_pool)

    # Now safe to build summaries — all remaining values are floats
    stats_keys = list(real_stats.keys())
    sim_summary = {}
    for k in stats_keys:
        vals = np.asarray([s[k] for s in sim_stats_list], dtype=float)
        sim_summary[k] = {"mean": float(np.mean(vals)),
                          "std":  float(np.std(vals))}

    def pval(real_v, sim_vals):
        sim_vals = np.asarray(sim_vals, dtype=float)
        real_v = float(real_v)
        mean_sim = float(np.mean(sim_vals))
        # Two-sided: how often is a random draw at least as extreme?
        deviations = np.abs(sim_vals - mean_sim)
        real_dev = abs(real_v - mean_sim)
        return float(np.mean(deviations >= real_dev))

    p_values = {}
    for k in stats_keys:
        try:
            sim_vals = [s[k] for s in sim_stats_list]
            p_values[k] = pval(real_stats[k], sim_vals)
        except Exception as e:
            p_values[k] = None

    return {
        "file": fname, "status": "ok", "metadata": meta,
        "n_ticks": int(len(real_prices)),
        "generator": params,
        "real": real_stats,
        "simulated": sim_summary,
        "p_values": p_values,
        "ks_test": {"statistic": float(ks.statistic),
                    "p_value": float(ks.pvalue)},
        "verdict": "RECOVERED" if ks.pvalue > 0.05 else "INCOMPLETE",
    }


# ==================================================================
# EDGE DETECTION — 4 batteries
# ==================================================================
def battery_predictability(prices, lookback=20):
    d = np.diff(prices); d = d[np.isfinite(d)]
    if len(d) < lookback + 500:
        return {"error": "not enough data"}
    X = np.lib.stride_tricks.sliding_window_view(d, lookback)[:-1]
    y = np.sign(d[lookback:]); y[y == 0] = 1
    n = len(y)
    if n < 1000:
        return {"error": "too few samples"}
    split = int(n * 0.7)
    X_train, X_test = X[:split], X[split:]
    y_train, y_test = y[:split], y[split:]
    mu = X_train.mean(axis=0); sd = X_train.std(axis=0) + 1e-9
    X_train = (X_train - mu) / sd; X_test = (X_test - mu) / sd
    try:
        from sklearn.linear_model import LogisticRegression
        clf = LogisticRegression(max_iter=200, C=0.1)
        clf.fit(X_train, y_train)
        acc = float(np.mean(clf.predict(X_test) == y_test))
    except Exception as e:
        return {"error": str(e)}
    baseline = float(max(np.mean(y_test == 1), np.mean(y_test == -1)))
    n_test = len(y_test)
    se = np.sqrt(0.25 / n_test)
    z = (acc - 0.5) / se if se > 0 else 0
    return {"accuracy": acc, "baseline": baseline, "edge_over_50": acc - 0.5,
            "z_score": float(z), "n_test": int(n_test),
            "is_significant": bool(z > 1.96)}


def battery_structure(prices):
    d = np.diff(prices); d = d[np.isfinite(d)]
    if len(d) < 1000:
        return {"error": "not enough data"}
    d_c = d - d.mean(); n = len(d_c)
    acov = np.correlate(d_c, d_c, mode='full')[n-1:] / n
    acf = acov / (acov[0] + 1e-12)
    acf_lags = [float(acf[k]) for k in range(1, 11)]
    a = np.abs(d); a_c = a - a.mean()
    acov_a = np.correlate(a_c, a_c, mode='full')[n-1:] / n
    acf_a = acov_a / (acov_a[0] + 1e-12)
    acf_a_lags = [float(acf_a[k]) for k in range(1, 11)]
    lb_stat = float(n * (n + 2) * sum((acf[k] ** 2) / (n - k) for k in range(1, 21)))

    def hurst_rs(x, max_lag=500):
        x = np.asarray(x, dtype=float)
        lags = np.unique(np.logspace(1, np.log10(min(max_lag, len(x)//4)), 15).astype(int))
        rs = []; used = []
        for lag in lags:
            n_chunks = len(x) // lag
            if n_chunks < 2:
                continue
            chunks = x[:n_chunks*lag].reshape(n_chunks, lag)
            dev = chunks - chunks.mean(axis=1, keepdims=True)
            cumdev = dev.cumsum(axis=1)
            R = cumdev.max(axis=1) - cumdev.min(axis=1)
            S = chunks.std(axis=1)
            mask = S > 0
            if mask.sum() < 2:
                continue
            rs.append(np.mean(R[mask] / S[mask])); used.append(lag)
        if len(rs) < 3:
            return None
        return float(np.polyfit(np.log(used), np.log(rs), 1)[0])

    hurst = hurst_rs(d[::10])
    return {"acf_returns": [round(x, 5) for x in acf_lags],
            "acf_abs_returns": [round(x, 5) for x in acf_a_lags],
            "volatility_clustering": float(np.mean(np.abs(acf_a_lags))),
            "ljung_box_stat": float(lb_stat), "hurst": hurst,
            "is_vol_clustered": bool(np.abs(acf_a_lags[0]) > 0.05)}


def battery_microstructure(prices, max_order=4):
    d = np.diff(prices); d = d[np.isfinite(d) & (d != 0)]
    if len(d) < 5000:
        return {"error": "not enough data"}
    signs = np.sign(d).astype(np.int8); signs[signs == 0] = 1
    base_rate = float(np.mean(signs == 1))
    results = {}
    for order in range(2, max_order + 1):
        patterns = {}
        windows = np.lib.stride_tricks.sliding_window_view(signs, order + 1)
        if len(windows) < 1000:
            continue
        for w in windows:
            key = tuple(int(x) for x in w[:-1])
            if key not in patterns:
                patterns[key] = [0, 0]
            patterns[key][0] += 1
            if int(w[-1]) == 1:
                patterns[key][1] += 1
        probs = {}
        for key, (count, up) in patterns.items():
            if count < 100:
                continue
            probs[key] = {"count": int(count), "p_up": up / count,
                          "deviation": (up / count) - base_rate}
        results[f"order_{order}"] = {
            "n_patterns": len(probs),
            "max_deviation": float(max((abs(v["deviation"]) for v in probs.values()), default=0)),
            "top_deviations": sorted(
                [{"pattern": k, **v} for k, v in probs.items()],
                key=lambda x: -abs(x["deviation"]))[:5]}
    return {"base_rate_up": base_rate, "by_order": results}


def battery_regime(prices, times):
    d = np.diff(prices); times_arr = np.array(times[1:])
    m = min(len(d), len(times_arr)); d = d[:m]; times_arr = times_arr[:m]
    if len(d) < 5000:
        return {"error": "not enough data"}
    hours = pd.DatetimeIndex(times_arr).hour
    stats_by_hour = {}
    for h in range(24):
        mask = hours == h
        if mask.sum() < 100:
            continue
        sub = d[mask]; sub_nz = sub[sub != 0]
        if len(sub_nz) == 0:
            continue
        stats_by_hour[h] = {"n": int(mask.sum()),
                            "step_mean_abs": float(np.mean(np.abs(sub_nz))),
                            "bias_up": float(np.mean(sub_nz > 0)),
                            "std": float(np.std(sub))}
    if len(stats_by_hour) < 6:
        return {"error": "insufficient hours"}
    biases = [v["bias_up"] for v in stats_by_hour.values()]
    stds = [v["step_mean_abs"] for v in stats_by_hour.values()]
    return {"by_hour": stats_by_hour,
            "bias_range": float(max(biases) - min(biases)),
            "step_range": float(max(stds) - min(stds)),
            "bias_std_across_hours": float(np.std(biases)),
            "step_std_across_hours": float(np.std(stds)),
            "hour_effect_strong": bool(np.std(biases) > 0.02)}


def edge_analyze_file(path_str):
    path = Path(path_str); fname = path.name
    meta = parse_filename(fname)
    try:
        ticks = load_ticks(path, max_rows=_max_rows())
    except Exception as e:
        return {"file": fname, "status": "error", "error": str(e)}
    if len(ticks) < MIN_TICKS:
        return {"file": fname, "status": "skipped", "n": len(ticks)}
    prices = ticks["mid"].values; times = ticks["time"].values
    return {"file": fname, "status": "ok", "metadata": meta,
            "n_ticks": int(len(prices)),
            "battery_1_predictability": battery_predictability(prices),
            "battery_2_structure": battery_structure(prices),
            "battery_3_microstructure": battery_microstructure(prices),
            "battery_4_regime": battery_regime(prices, times)}


# ==================================================================
# FINAL VERDICT
# ==================================================================
def verdict_for_file(mc, edge):
    fam = (mc.get("metadata", {}).get("family") or "").upper()
    param = mc.get("metadata", {}).get("param")
    b1 = edge.get("battery_1_predictability", {}) or {}
    b2 = edge.get("battery_2_structure", {}) or {}
    b3 = edge.get("battery_3_microstructure", {}) or {}
    b4 = edge.get("battery_4_regime", {}) or {}

    recovered = mc.get("verdict") == "RECOVERED"
    ks_p = mc.get("ks_test", {}).get("p_value", 0)
    acc = b1.get("accuracy", 0.5)
    sig = b1.get("is_significant", False)
    has_dir = sig and acc > 0.52
    vol = b2.get("volatility_clustering", 0)
    h = b2.get("hurst") or 0.5
    has_struct = vol > 0.1 or h > 0.55 or h < 0.45
    max_dev = (b3.get("by_order", {}).get("order_3", {}) or {}).get("max_deviation", 0)
    has_micro = max_dev > 0.05
    has_regime = b4.get("hour_effect_strong", False)

    reasons = []
    if not recovered:
        reasons.append(f"generator incomplete (KS p={ks_p:.3f})")
    if has_dir:
        reasons.append(f"directional edge ({acc:.3f})")
    if has_struct:
        reasons.append(f"structure (vol={vol:.3f}, H={h:.3f})")
    if has_micro:
        reasons.append(f"n-gram dev {max_dev:.3f}")
    if has_regime:
        reasons.append("hour-of-day effect")

    if has_dir:
        verdict = "TRADEABLE (directional)"
    elif has_micro:
        verdict = "POSSIBLY TRADEABLE (patterns)"
    elif has_struct or has_regime:
        verdict = "MARGINAL"
    else:
        verdict = "NOT TRADEABLE"

    return {"file": mc.get("file"), "family": fam, "param": param,
            "recovered": recovered, "ks_p": ks_p, "b1_accuracy": acc,
            "b1_sig": sig, "b2_vol": vol, "b2_hurst": h, "b3_max_dev": max_dev,
            "b4_hour_effect": has_regime, "verdict": verdict, "reasons": reasons}


# ==================================================================
# DASHBOARD HTML
# ==================================================================
def build_dashboard_html(mc_report, edge_report, final_report):
    mc_by = {r["file"]: r for r in mc_report["results"] if r.get("status") == "ok"}
    edge_by = {r["file"]: r for r in edge_report["results"] if r.get("status") == "ok"}

    rows = []
    for v in final_report["verdicts"]:
        fname = v["file"]
        mc = mc_by.get(fname, {})
        rows.append({
            "file": fname, "family": v["family"], "param": v["param"],
            "verdict": v["verdict"], "recovered": v["recovered"],
            "ks_p": round(v["ks_p"], 4),
            "b1_acc": round(v["b1_accuracy"], 4), "b1_sig": v["b1_sig"],
            "b2_vol": round(v["b2_vol"], 4), "b2_hurst": round(v["b2_hurst"], 3),
            "b3_max_dev": round(v["b3_max_dev"], 4),
            "b4_hour": v["b4_hour_effect"],
            "n_ticks": mc.get("n_ticks", 0),
            "generator": mc.get("generator", {}),
            "reasons": v["reasons"],
        })

    rows_json = json.dumps(rows)
    summary_json = json.dumps(final_report["summary_by_family"])
    gen_time = datetime.now().strftime("%Y-%m-%d %H:%M")

    html = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>SyntX Reverse Engineering · Dashboard</title>
<style>
  * { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0; background: #05070d; color: #e6eefc;
    font-family: 'JetBrains Mono', 'Fira Code', Consolas, monospace;
    overflow-x: hidden;
  }
  body.light { background: #f5f7fb; color: #0a0e17; }
  #matrix-canvas { position: fixed; top:0; left:0; width:100%; height:100%;
    z-index:0; opacity:0.15; pointer-events:none; }
  body.light #matrix-canvas { opacity: 0.06; }
  #particle-canvas { position: fixed; top:0; left:0; width:100%; height:100%;
    z-index:1; opacity:0.5; pointer-events:none; }
  .container { position: relative; z-index:2; max-width: 1400px;
    margin: 0 auto; padding: 30px 24px 80px; }
  header { text-align: center; padding: 40px 0 30px; }
  header h1 { font-size: 3.2em; font-weight: 900; letter-spacing: 4px;
    background: linear-gradient(90deg, #00ffe1, #00b3ff, #ff00e5, #00ffe1);
    background-size: 300% auto;
    -webkit-background-clip: text; -webkit-text-fill-color: transparent;
    background-clip: text; animation: shine 6s linear infinite; margin: 0; }
  @keyframes shine { to { background-position: 300% center; } }
  header .sub { margin-top: 12px; color: #6a8fb5; font-size: 0.95em;
    letter-spacing: 2px; }
  .status-bar { display:flex; justify-content:center; gap:16px;
    margin: 20px 0 30px; flex-wrap: wrap; }
  .status-pill { padding: 8px 16px; border-radius: 20px; font-size: 0.85em;
    border: 1px solid rgba(0, 255, 225, 0.3);
    background: rgba(0, 255, 225, 0.05); color: #00ffe1;
    animation: pulse 3s ease-in-out infinite; }
  @keyframes pulse {
    0%, 100% { box-shadow: 0 0 0 0 rgba(0, 255, 225, 0.4); }
    50% { box-shadow: 0 0 0 8px rgba(0, 255, 225, 0); } }
  .controls { display:flex; justify-content:center; gap:12px;
    margin: 20px 0; flex-wrap: wrap; }
  .btn { padding: 10px 20px; border-radius: 8px;
    background: rgba(0, 179, 255, 0.1);
    border: 1px solid rgba(0, 179, 255, 0.4);
    color: #00b3ff; cursor: pointer; font-family: inherit; font-size: 0.9em;
    transition: all 0.2s; }
  .btn:hover { background: rgba(0, 179, 255, 0.25);
    box-shadow: 0 0 20px rgba(0, 179, 255, 0.5);
    transform: translateY(-2px); }
  .family-grid { display: grid;
    grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 16px; margin: 30px 0; }
  .family-card { padding: 20px; border-radius: 12px;
    background: rgba(10, 18, 30, 0.7);
    border: 1px solid rgba(0, 255, 225, 0.2);
    backdrop-filter: blur(10px); transition: all 0.3s; }
  body.light .family-card { background: rgba(255,255,255,0.7);
    border-color: rgba(0,150,200,0.3); }
  .family-card:hover { transform: translateY(-4px);
    border-color: rgba(0, 255, 225, 0.6);
    box-shadow: 0 8px 40px rgba(0, 255, 225, 0.2); }
  .family-name { font-size: 1.1em; font-weight: 700; color: #00ffe1;
    margin-bottom: 12px; letter-spacing: 1px; }
  .family-stats { font-size: 0.85em; line-height: 1.8; color: #8ab5d5; }
  .family-stats .num { color: #fff; font-weight: 600; }
  .family-stats .tradeable { color: #00ff7f; }
  .family-stats .marginal { color: #ffd700; }
  .family-stats .not { color: #ff4560; }
  .search-box { width: 100%; max-width: 400px; padding: 12px 20px;
    background: rgba(10, 18, 30, 0.8);
    border: 1px solid rgba(0, 179, 255, 0.3);
    border-radius: 8px; color: #e6eefc; font-family: inherit;
    font-size: 0.95em; outline: none; transition: all 0.2s; }
  body.light .search-box { background: #fff; color: #000; }
  .search-box:focus { border-color: #00ffe1;
    box-shadow: 0 0 20px rgba(0, 255, 225, 0.4); }
  table { width: 100%; border-collapse: collapse; margin-top: 20px;
    background: rgba(10, 18, 30, 0.5); border-radius: 12px;
    overflow: hidden; border: 1px solid rgba(0, 179, 255, 0.2);
    backdrop-filter: blur(8px); }
  body.light table { background: rgba(255,255,255,0.9); }
  th { background: rgba(0, 179, 255, 0.15);
    padding: 14px 12px; text-align: left; font-size: 0.8em;
    text-transform: uppercase; letter-spacing: 1.5px; color: #00b3ff;
    cursor: pointer; user-select: none;
    border-bottom: 2px solid rgba(0, 179, 255, 0.3); white-space: nowrap; }
  th:hover { background: rgba(0, 179, 255, 0.3); }
  td { padding: 12px; font-size: 0.85em;
    border-bottom: 1px solid rgba(0, 179, 255, 0.1); }
  tr { transition: background 0.15s; }
  tr:hover { background: rgba(0, 255, 225, 0.05); }
  .verdict { padding: 4px 10px; border-radius: 12px;
    font-size: 0.75em; font-weight: 700;
    letter-spacing: 0.5px; white-space: nowrap; }
  .verdict-TRADEABLE { background: rgba(0,255,127,0.15);
    color: #00ff7f; border: 1px solid rgba(0,255,127,0.4); }
  .verdict-POSSIBLY { background: rgba(0,255,200,0.15);
    color: #00ffc8; border: 1px solid rgba(0,255,200,0.4); }
  .verdict-MARGINAL { background: rgba(255,215,0,0.15);
    color: #ffd700; border: 1px solid rgba(255,215,0,0.4); }
  .verdict-NOT { background: rgba(255,69,96,0.15);
    color: #ff4560; border: 1px solid rgba(255,69,96,0.4); }
  .tag-yes { color: #00ff7f; font-weight: 700; }
  .tag-no  { color: #ff4560; }
  .numeric { font-variant-numeric: tabular-nums; }
  .progress-mini { display:inline-block; width:60px; height:6px;
    background: rgba(255,255,255,0.1); border-radius: 3px;
    overflow: hidden; vertical-align: middle; margin-right: 8px; }
  .progress-mini > div { height: 100%;
    background: linear-gradient(90deg, #00ffe1, #00b3ff);
    transition: width 0.5s; }
  footer { text-align: center; color: #4a6785; font-size: 0.8em;
    margin-top: 60px; padding: 30px 0;
    border-top: 1px solid rgba(0, 179, 255, 0.15); }
  footer .heart { color: #ff4560; }
  .toggle { position: fixed; top: 20px; right: 20px; z-index: 10;
    cursor: pointer; background: rgba(10, 18, 30, 0.9);
    border: 1px solid rgba(0, 255, 225, 0.4);
    padding: 10px 16px; border-radius: 20px;
    color: #00ffe1; font-size: 1.2em; transition: all 0.2s; }
  .toggle:hover { background: rgba(0, 255, 225, 0.2); }
  @media (max-width: 700px) {
    header h1 { font-size: 1.8em; letter-spacing: 2px; }
    td, th { font-size: 0.7em; padding: 8px 6px; } }
</style>
</head>
<body>
<canvas id="matrix-canvas"></canvas>
<canvas id="particle-canvas"></canvas>
<div class="toggle" onclick="toggleTheme()">🌗</div>

<div class="container">
  <header>
    <h1>SYNTX · REVERSE ENGINEERING</h1>
    <div class="sub">MONTE CARLO · EDGE DETECTION · FINAL VERDICT</div>
    <div class="status-bar">
      <div class="status-pill" id="total-files">Files: —</div>
      <div class="status-pill" id="total-tradeable">Tradeable: —</div>
      <div class="status-pill" id="total-recovered">Recovered: —</div>
      <div class="status-pill" id="gen-time">Generated: —</div>
    </div>
  </header>
  <div class="family-grid" id="family-grid"></div>
  <div class="controls">
    <input class="search-box" type="text" id="search" placeholder="🔍 Search..." oninput="filterRows()">
    <button class="btn" onclick="exportJSON()">⬇ JSON</button>
    <button class="btn" onclick="exportCSV()">⬇ CSV</button>
    <button class="btn" onclick="location.reload()">⟳ Refresh</button>
  </div>
  <div style="overflow-x:auto;">
  <table id="main-table">
    <thead><tr>
      <th onclick="sortBy('file')">File</th>
      <th onclick="sortBy('family')">Family</th>
      <th onclick="sortBy('param')">Param</th>
      <th onclick="sortBy('recovered')">Rec</th>
      <th onclick="sortBy('ks_p')">KS p</th>
      <th onclick="sortBy('b1_acc')">B1 Acc</th>
      <th onclick="sortBy('b2_hurst')">Hurst</th>
      <th onclick="sortBy('b2_vol')">Vol Clust</th>
      <th onclick="sortBy('b3_max_dev')">n-gram</th>
      <th onclick="sortBy('verdict')">Verdict</th>
    </tr></thead>
    <tbody id="table-body"></tbody>
  </table>
  </div>
  <footer>
    <div>Pipeline built with <span class="heart">♥</span> by GenX</div>
    <div style="margin-top:8px;">See pipeline_result.json for full data</div>
  </footer>
</div>

<script>
const ROWS = __ROWS__;
const SUMMARY = __SUMMARY__;
const GEN_TIME = "__GEN_TIME__";
let sortKey = 'family', sortAsc = true;

function verdictClass(v) {
  if (v.startsWith('TRADEABLE')) return 'verdict-TRADEABLE';
  if (v.startsWith('POSSIBLY')) return 'verdict-POSSIBLY';
  if (v.startsWith('MARGINAL')) return 'verdict-MARGINAL';
  return 'verdict-NOT';
}

function renderTable() {
  const tbody = document.getElementById('table-body');
  const q = (document.getElementById('search').value || '').toLowerCase();
  let filtered = ROWS.filter(r => !q ||
    r.file.toLowerCase().includes(q) ||
    (r.family||'').toLowerCase().includes(q) ||
    (r.verdict||'').toLowerCase().includes(q));
  filtered.sort((a, b) => {
    let x = a[sortKey], y = b[sortKey];
    if (typeof x === 'string') x = x.toLowerCase();
    if (typeof y === 'string') y = y.toLowerCase();
    if (x === undefined) x = ''; if (y === undefined) y = '';
    return sortAsc ? (x > y ? 1 : -1) : (x < y ? 1 : -1);
  });
  tbody.innerHTML = filtered.map(r => {
    const ksPct = Math.min(100, r.ks_p * 100);
    const rec = r.recovered ? '<span class="tag-yes">✔</span>' : '<span class="tag-no">✘</span>';
    const accClass = r.b1_acc > 0.52 ? 'tag-yes' : (r.b1_acc > 0.5 ? '' : 'tag-no');
    return `<tr>
      <td style="font-size:0.75em;">${r.file}</td>
      <td>${r.family}</td>
      <td class="numeric">${r.param ?? '—'}</td>
      <td>${rec}</td>
      <td class="numeric"><span class="progress-mini"><div style="width:${ksPct}%"></div></span>${r.ks_p}</td>
      <td class="numeric ${accClass}">${r.b1_acc.toFixed(4)}</td>
      <td class="numeric">${r.b2_hurst}</td>
      <td class="numeric">${r.b2_vol.toFixed(4)}</td>
      <td class="numeric">${r.b3_max_dev.toFixed(4)}</td>
      <td><span class="verdict ${verdictClass(r.verdict)}">${r.verdict}</span></td>
    </tr>`;
  }).join('');
}

function filterRows() { renderTable(); }
function sortBy(key) {
  if (sortKey === key) sortAsc = !sortAsc;
  else { sortKey = key; sortAsc = true; }
  renderTable();
}

function renderFamilies() {
  const grid = document.getElementById('family-grid');
  grid.innerHTML = Object.entries(SUMMARY).map(([fam, s]) => `
    <div class="family-card">
      <div class="family-name">${fam}</div>
      <div class="family-stats">
        <div>Total: <span class="num">${s.total}</span></div>
        <div>Tradeable: <span class="num tradeable">${s.tradeable}</span></div>
        <div>Marginal: <span class="num marginal">${s.marginal}</span></div>
        <div>Not: <span class="num not">${s.not}</span></div>
      </div>
    </div>`).join('');
}

function renderStatus() {
  document.getElementById('total-files').textContent = 'Files: ' + ROWS.length;
  const tr = ROWS.filter(r => r.verdict.startsWith('TRADEABLE') || r.verdict.startsWith('POSSIBLY')).length;
  document.getElementById('total-tradeable').textContent = 'Tradeable: ' + tr;
  const rc = ROWS.filter(r => r.recovered).length;
  document.getElementById('total-recovered').textContent = 'Recovered: ' + rc + '/' + ROWS.length;
  document.getElementById('gen-time').textContent = 'Generated: ' + GEN_TIME;
}

function exportJSON() {
  const blob = new Blob([JSON.stringify(ROWS, null, 2)], {type:'application/json'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'verdicts.json'; a.click();
}
function exportCSV() {
  const headers = Object.keys(ROWS[0] || {}).filter(k => k !== 'generator' && k !== 'reasons');
  const rows = [headers.join(',')];
  ROWS.forEach(r => rows.push(headers.map(h => JSON.stringify(r[h] ?? '')).join(',')));
  const blob = new Blob([rows.join('\\n')], {type:'text/csv'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'verdicts.csv'; a.click();
}

function toggleTheme() {
  document.body.classList.toggle('light');
  localStorage.setItem('theme', document.body.classList.contains('light') ? 'light' : 'dark');
}
if (localStorage.getItem('theme') === 'light') document.body.classList.add('light');

// Matrix rain
const mcanvas = document.getElementById('matrix-canvas');
const mctx = mcanvas.getContext('2d');
function resizeMatrix() { mcanvas.width = innerWidth; mcanvas.height = innerHeight; }
resizeMatrix();
addEventListener('resize', resizeMatrix);
const chars = '01ABCDEFアイウエオカキクケコ';
const cols = Math.floor(mcanvas.width / 16);
const drops = Array(cols).fill(1);
function matrixTick() {
  mctx.fillStyle = 'rgba(5, 7, 13, 0.08)';
  mctx.fillRect(0, 0, mcanvas.width, mcanvas.height);
  mctx.fillStyle = '#00ffe1';
  mctx.font = '14px JetBrains Mono, monospace';
  drops.forEach((y, i) => {
    const ch = chars[Math.floor(Math.random() * chars.length)];
    mctx.fillText(ch, i * 16, y * 16);
    if (y * 16 > mcanvas.height && Math.random() > 0.975) drops[i] = 0;
    drops[i]++;
  });
}
setInterval(matrixTick, 55);

// Particle flow
const pcanvas = document.getElementById('particle-canvas');
const pctx = pcanvas.getContext('2d');
function resizeParticles() { pcanvas.width = innerWidth; pcanvas.height = innerHeight; }
resizeParticles();
addEventListener('resize', resizeParticles);
const particles = Array.from({length: 60}, () => ({
  x: Math.random() * pcanvas.width, y: Math.random() * pcanvas.height,
  vx: (Math.random() - 0.5) * 0.6, vy: (Math.random() - 0.5) * 0.6,
  r: Math.random() * 2 + 1
}));
function particleTick() {
  pctx.clearRect(0, 0, pcanvas.width, pcanvas.height);
  particles.forEach(p => {
    p.x += p.vx; p.y += p.vy;
    if (p.x < 0 || p.x > pcanvas.width) p.vx *= -1;
    if (p.y < 0 || p.y > pcanvas.height) p.vy *= -1;
    pctx.beginPath();
    pctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
    pctx.fillStyle = 'rgba(0, 179, 255, 0.6)';
    pctx.fill();
  });
  for (let i = 0; i < particles.length; i++) {
    for (let j = i + 1; j < particles.length; j++) {
      const dx = particles[i].x - particles[j].x;
      const dy = particles[i].y - particles[j].y;
      const dist = Math.sqrt(dx*dx + dy*dy);
      if (dist < 120) {
        pctx.beginPath();
        pctx.moveTo(particles[i].x, particles[i].y);
        pctx.lineTo(particles[j].x, particles[j].y);
        pctx.strokeStyle = `rgba(0, 255, 225, ${0.15 * (1 - dist/120)})`;
        pctx.lineWidth = 0.5;
        pctx.stroke();
      }
    }
  }
}
setInterval(particleTick, 40);

renderStatus();
renderFamilies();
renderTable();
</script>
</body>
</html>"""

    html = html.replace("__ROWS__", rows_json)
    html = html.replace("__SUMMARY__", summary_json)
    html = html.replace("__GEN_TIME__", gen_time)
    return html


# ==================================================================
# STAGE RUNNER  (single-threaded or parallel)
# ==================================================================
def run_stage_visual(name, worker, files, workers=3):
    if not IS_MAIN:
        return []

    print(f"\n{C.BOLD}{C.MAGENTA}┌─ STAGE: {name}{C.RESET}")
    mode = "single-threaded" if SINGLE_THREADED else f"workers={workers}"
    print(f"{C.DIM}│ Files: {len(files)}  ·  {mode}{C.RESET}")

    t0 = time.time()
    results = []

    if SINGLE_THREADED:
        for i, p in enumerate(files, 1):
            try:
                res = worker(str(p))
            except Exception as e:
                res = {"file": Path(p).name, "status": "error", "error": str(e)}
            results.append(res)
            label = f"└─ {Path(p).name[:36]:<36}"
            colored_progress(i, len(files), label=label)
    else:
        with ProcessPoolExecutor(max_workers=workers,
                                 mp_context=mp.get_context("spawn")) as ex:
            futures = {ex.submit(worker, str(p)): p for p in files}
            done = 0
            for fut in as_completed(futures):
                done += 1
                try:
                    res = fut.result()
                except Exception as e:
                    res = {"file": Path(futures[fut]).name,
                           "status": "error", "error": str(e)}
                results.append(res)
                label = f"└─ {res.get('file','?')[:36]:<36}"
                colored_progress(done, len(files), label=label)

    elapsed = time.time() - t0
    print(f"{C.DIM}│ Stage completed in {elapsed:.1f}s{C.RESET}")
    results.sort(key=lambda r: r.get("file", ""))
    return results


# ==================================================================
# MAIN
# ==================================================================
def main():
    if not IS_MAIN:
        return

    parser = argparse.ArgumentParser()
    parser.add_argument("--open", action="store_true",
                        help="Open dashboard in browser when done")
    parser.add_argument("--fast", action="store_true",
                        help="Dry run: N_SIM=30, MAX_ROWS=200k")
    args = parser.parse_args()

    # Set env for spawned workers (harmless in single-threaded mode)
    if args.fast:
        os.environ["N_SIM_OVERRIDE"] = "30"
        os.environ["MAX_ROWS_OVERRIDE"] = "200000"
        n_sim = 30; max_rows = 200_000
    else:
        os.environ["N_SIM_OVERRIDE"] = str(N_SIM)
        os.environ["MAX_ROWS_OVERRIDE"] = str(MAX_ROWS)
        n_sim = N_SIM; max_rows = MAX_ROWS

    splash()

    root = Path(DATA_DIR)
    if not root.exists():
        print(f"{C.RED}Data folder not found: {root}{C.RESET}")
        return

    files = find_ticks(root)
    if not files:
        print(f"{C.RED}No Ticks_*.csv files found under {root}{C.RESET}")
        return

    print(f"  {C.CYAN}→{C.RESET} Found {C.BOLD}{len(files)}{C.RESET} tick files")
    print(f"  {C.CYAN}→{C.RESET} N_SIM={C.BOLD}{n_sim}{C.RESET}, "
          f"MAX_ROWS={C.BOLD}{max_rows:,}{C.RESET}")
    print(f"  {C.CYAN}→{C.RESET} Mode: "
          f"{C.BOLD}{'SINGLE-THREADED' if SINGLE_THREADED else 'PARALLEL'}{C.RESET}")
    print(f"  {C.CYAN}→{C.RESET} Output dir: {C.DIM}{OUTPUT_DIR}{C.RESET}")
    time.sleep(0.5)

    overall_t0 = time.time()

    # ---- Stage 1: MC ----
    mc_results = run_stage_visual("Monte Carlo Validation",
                                   mc_analyze_file, files,
                                   workers=min(3, N_WORKERS))
    mc_report = {"generated_at": datetime.utcnow().isoformat() + "Z",
                 "n_simulations": n_sim, "file_count": len(files),
                 "results": mc_results}
    Path(os.path.join(OUTPUT_DIR, "mc_validation.json")).write_text(
        json.dumps(mc_report, indent=2, default=str))
    print(f"  {C.GREEN}✔{C.RESET} mc_validation.json")

    # ---- Stage 2: Edge ----
    edge_results = run_stage_visual("Edge Detection",
                                     edge_analyze_file, files,
                                     workers=min(3, N_WORKERS))
    edge_report = {"generated_at": datetime.utcnow().isoformat() + "Z",
                   "file_count": len(files), "results": edge_results}
    Path(os.path.join(OUTPUT_DIR, "edge_report.json")).write_text(
        json.dumps(edge_report, indent=2, default=str))
    print(f"  {C.GREEN}✔{C.RESET} edge_report.json")

    # ---- Stage 3: Verdict ----
    print(f"\n{C.BOLD}{C.MAGENTA}┌─ STAGE: Final Verdict{C.RESET}")
    mc_by = {r["file"]: r for r in mc_results if r.get("status") == "ok"}
    edge_by = {r["file"]: r for r in edge_results if r.get("status") == "ok"}
    verdicts = [verdict_for_file(mc_by[f], edge_by[f])
                for f in sorted(mc_by.keys()) if f in edge_by]

    summary = {}
    for v in verdicts:
        fam = v["family"]
        summary.setdefault(fam, {"total": 0, "tradeable": 0, "marginal": 0, "not": 0})
        summary[fam]["total"] += 1
        if v["verdict"].startswith("TRADEABLE") or v["verdict"].startswith("POSSIBLY"):
            summary[fam]["tradeable"] += 1
        elif v["verdict"].startswith("MARGINAL"):
            summary[fam]["marginal"] += 1
        else:
            summary[fam]["not"] += 1

    final_report = {"verdicts": verdicts, "summary_by_family": summary}
    Path(os.path.join(OUTPUT_DIR, "final_verdict.json")).write_text(
        json.dumps(final_report, indent=2, default=str))
    print(f"  {C.GREEN}✔{C.RESET} final_verdict.json")

    combined = {"generated_at": datetime.utcnow().isoformat() + "Z",
                "config": {"data_dir": DATA_DIR, "n_simulations": n_sim,
                           "file_count": len(files)},
                "mc_validation": mc_report, "edge_report": edge_report,
                "final_verdict": final_report}
    Path(os.path.join(OUTPUT_DIR, "pipeline_result.json")).write_text(
        json.dumps(combined, indent=2, default=str))
    print(f"  {C.GREEN}✔{C.RESET} pipeline_result.json")

    # ---- Dashboard ----
    print(f"\n{C.BOLD}{C.MAGENTA}┌─ STAGE: Building Dashboard{C.RESET}")
    html = build_dashboard_html(mc_report, edge_report, final_report)
    dash_path = os.path.join(OUTPUT_DIR, "dashboard.html")
    Path(dash_path).write_text(html, encoding="utf-8")
    print(f"  {C.GREEN}✔{C.RESET} dashboard.html "
          f"({len(html):,} bytes)")

    overall_elapsed = time.time() - overall_t0

    # ---- Final report ----
    print(f"\n{C.BOLD}{C.CYAN}{'═'*100}{C.RESET}")
    print(f"{C.BOLD}{C.CYAN}  FINAL RESULTS{C.RESET}")
    print(f"{C.BOLD}{C.CYAN}{'═'*100}{C.RESET}\n")

    print(f"{C.BOLD}MONTE CARLO VALIDATION{C.RESET}")
    print(f"{C.DIM}{'─'*100}{C.RESET}")
    print(f"  {'file':<52} {'real':>10} {'sim':>10} {'KS_p':>8} {'status':>12}")
    for r in mc_results:
        if r.get("status") != "ok":
            continue
        rs = r["real"].get("step_median", 0)
        ss = r["simulated"].get("step_median", {}).get("mean", 0)
        ks = r["ks_test"]["p_value"]
        v = r["verdict"]
        col = C.GREEN if v == "RECOVERED" else C.YELLOW
        print(f"  {r['file'][:50]:<52} {rs:>10.4f} {ss:>10.4f} "
              f"{ks:>8.4f} {col}{v:>12}{C.RESET}")

    print(f"\n{C.BOLD}EDGE DETECTION{C.RESET}")
    print(f"{C.DIM}{'─'*100}{C.RESET}")
    print(f"  {'file':<52} {'B1acc':>8} {'sig':>4} {'Hurst':>7} "
          f"{'VolC':>7} {'nGram':>7}")
    for r in edge_results:
        if r.get("status") != "ok":
            continue
        b1 = r.get("battery_1_predictability", {}) or {}
        b2 = r.get("battery_2_structure", {}) or {}
        b3 = r.get("battery_3_microstructure", {}) or {}
        acc = b1.get("accuracy", 0.5)
        sig = "✔" if b1.get("is_significant") else "·"
        sig_col = C.GREEN if b1.get("is_significant") else C.DIM
        h = b2.get("hurst") or 0
        vol = b2.get("volatility_clustering", 0)
        o3 = b3.get("by_order", {}).get("order_3", {}) or {}
        dev = o3.get("max_deviation", 0)
        acc_col = C.GREEN if acc > 0.52 else C.WHITE
        print(f"  {r['file'][:50]:<52} {acc_col}{acc:>8.4f}{C.RESET} "
              f"{sig_col}{sig:>4}{C.RESET} {h:>7.3f} {vol:>7.4f} {dev:>7.4f}")

    print(f"\n{C.BOLD}FINAL VERDICT{C.RESET}")
    print(f"{C.DIM}{'─'*100}{C.RESET}")
    for v in verdicts:
        verdict = v["verdict"]
        if verdict.startswith("TRADEABLE"):
            col = C.GREEN
        elif verdict.startswith("POSSIBLY"):
            col = C.CYAN
        elif verdict.startswith("MARGINAL"):
            col = C.YELLOW
        else:
            col = C.RED
        rec = f"{C.GREEN}✔{C.RESET}" if v["recovered"] else f"{C.YELLOW}~{C.RESET}"
        print(f"  {rec} {v['file'][:50]:<52} {col}{verdict:<30}{C.RESET}")

    print(f"\n{C.BOLD}SUMMARY BY FAMILY{C.RESET}")
    print(f"{C.DIM}{'─'*100}{C.RESET}")
    for fam, s in sorted(summary.items()):
        bar_t = "█" * s["tradeable"]
        bar_m = "▓" * s["marginal"]
        bar_n = "░" * s["not"]
        print(f"  {fam:<15} total={s['total']:>3}  "
              f"{C.GREEN}{bar_t}{C.RESET}{C.YELLOW}{bar_m}{C.RESET}"
              f"{C.RED}{bar_n}{C.RESET}")

    print(f"\n{C.BOLD}{C.CYAN}{'═'*100}{C.RESET}")
    print(f"  {C.GREEN}✔{C.RESET} Pipeline complete in "
          f"{C.BOLD}{overall_elapsed:.1f}s{C.RESET}")
    print(f"  {C.CYAN}→{C.RESET} Dashboard: {C.BOLD}{dash_path}{C.RESET}")
    print(f"{C.BOLD}{C.CYAN}{'═'*100}{C.RESET}\n")

    if args.open:
        try:
            webbrowser.open(f"file:///{dash_path.replace(chr(92), '/')}")
        except Exception as e:
            print(f"{C.YELLOW}Could not auto-open browser: {e}{C.RESET}")

    print(f"{C.DIM}Press Enter to exit...{C.RESET}")
    try:
        input()
    except (EOFError, KeyboardInterrupt):
        pass


if __name__ == "__main__":
    main()
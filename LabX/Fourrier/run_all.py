"""
run_all.py — Complete pipeline in one file.

Runs, in order:
  1. Monte Carlo validation  (is the generator recovered?)
  2. Edge detection          (predictability + structure + regime + patterns)
  3. Final verdict           (is it tradeable?)

Usage:
    python run_all.py

Outputs:
    mc_validation.json
    edge_report.json
    final_verdict.json
    (plus a combined pipeline_result.json)
"""

import os, json, warnings, time
from pathlib import Path
from datetime import datetime
from concurrent.futures import ProcessPoolExecutor, as_completed
import multiprocessing as mp

import numpy as np
import pandas as pd
from scipy.stats import ks_2samp

warnings.filterwarnings("ignore")

# ==================================================================
# CONFIG
# ==================================================================
DATA_DIR   = r"C:\Users\PC\GenomeX\LabX\Fourrier\data"
OUTPUT_DIR = r"C:\Users\PC\GenomeX\LabX\Fourrier"

MC_OUTPUT    = os.path.join(OUTPUT_DIR, "mc_validation.json")
EDGE_OUTPUT  = os.path.join(OUTPUT_DIR, "edge_report.json")
FINAL_OUTPUT = os.path.join(OUTPUT_DIR, "final_verdict.json")
COMBINED_OUT = os.path.join(OUTPUT_DIR, "pipeline_result.json")

N_SIM     = 200                # simulations per file
N_WORKERS = max(1, (os.cpu_count() or 4) - 1)
MAX_ROWS  = 2_000_000          # cap per file (~23 days @ 1Hz)
MIN_TICKS = 5_000


# ==================================================================
# SHARED UTILITIES
# ==================================================================
def load_ticks(path, max_rows=None):
    """MT5 tick export: Time_MSC,Bid,Ask,Last,Volume,Flags"""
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
# PART 1 — MONTE CARLO VALIDATION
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
        params["step_normal"]        = step_normal
        params["jump_interval_mean"] = float(np.mean(intervals))
        params["jump_interval_std"]  = float(np.std(intervals))
        params["jump_magnitude_mean"] = float(np.mean(jump_mags))
        params["jump_magnitude_std"]  = float(np.std(jump_mags))
        params["direction_bias"]     = float(np.mean(d_nz > 0))

    elif fam in ("FX VOL", "SFX VOL", "BREAKX", "SWITCHX", "TRENDX"):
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
        ticks = load_ticks(path, max_rows=MAX_ROWS)
    except Exception as e:
        return {"file": fname, "status": "error", "error": str(e)}

    if len(ticks) < MIN_TICKS:
        return {"file": fname, "status": "skipped", "n": len(ticks)}

    real_prices = ticks["mid"].values
    params = fit_generator(meta, ticks)
    if not params:
        return {"file": fname, "status": "skipped", "reason": "fit failed"}

    real_stats = extract_stats(real_prices)
    sim_stats_list = []
    n_ticks = len(real_prices)
    for seed in range(N_SIM):
        sim_prices = simulate(params, n_ticks, seed)
        s = extract_stats(sim_prices)
        if s:
            sim_stats_list.append(s)

    if not sim_stats_list:
        return {"file": fname, "status": "error", "error": "no sim stats"}

    real_steps = real_stats.pop("all_steps")
    sim_steps_pool = np.concatenate([s.pop("all_steps")[:5000] for s in sim_stats_list])
    ks = ks_2samp(real_steps[:5000], sim_steps_pool)

    sim_summary = {
        k: {
            "mean": float(np.mean([s[k] for s in sim_stats_list])),
            "std":  float(np.std([s[k] for s in sim_stats_list])),
        }
        for k in real_stats.keys()
    }

    def pval(real_v, sim_vals):
        return float(np.mean(np.abs(sim_vals - real_v) >=
                              np.abs(real_v - np.mean(sim_vals))))

    p_values = {
        k: pval(real_stats[k], [s[k] for s in sim_stats_list])
        for k in real_stats.keys()
    }

    return {
        "file":       fname,
        "status":     "ok",
        "metadata":   meta,
        "n_ticks":    int(len(real_prices)),
        "generator":  params,
        "real":       real_stats,
        "simulated":  sim_summary,
        "p_values":   p_values,
        "ks_test": {
            "statistic": float(ks.statistic),
            "p_value":   float(ks.pvalue),
        },
        "verdict": "RECOVERED" if ks.pvalue > 0.05 else "INCOMPLETE",
    }


# ==================================================================
# PART 2 — EDGE DETECTION
# ==================================================================
def battery_predictability(prices, lookback=20):
    d = np.diff(prices)
    d = d[np.isfinite(d)]
    if len(d) < lookback + 500:
        return {"error": "not enough data"}

    X = np.lib.stride_tricks.sliding_window_view(d, lookback)[:-1]
    y = np.sign(d[lookback:])
    y[y == 0] = 1

    n = len(y)
    if n < 1000:
        return {"error": "too few samples"}

    split = int(n * 0.7)
    X_train, X_test = X[:split], X[split:]
    y_train, y_test = y[:split], y[split:]

    mu = X_train.mean(axis=0)
    sd = X_train.std(axis=0) + 1e-9
    X_train = (X_train - mu) / sd
    X_test  = (X_test  - mu) / sd

    try:
        from sklearn.linear_model import LogisticRegression
        clf = LogisticRegression(max_iter=200, C=0.1)
        clf.fit(X_train, y_train)
        preds = clf.predict(X_test)
        acc = float(np.mean(preds == y_test))
    except Exception as e:
        return {"error": str(e)}

    baseline = float(max(np.mean(y_test == 1), np.mean(y_test == -1)))
    n_test = len(y_test)
    se = np.sqrt(0.25 / n_test)
    z = (acc - 0.5) / se if se > 0 else 0

    return {
        "accuracy":       acc,
        "baseline":       baseline,
        "edge_over_50":   acc - 0.5,
        "z_score":        float(z),
        "n_test":         int(n_test),
        "is_significant": bool(z > 1.96),
    }


def battery_structure(prices):
    d = np.diff(prices)
    d = d[np.isfinite(d)]
    if len(d) < 1000:
        return {"error": "not enough data"}

    d_c = d - d.mean()
    n = len(d_c)
    acov = np.correlate(d_c, d_c, mode='full')[n-1:] / n
    acf = acov / (acov[0] + 1e-12)
    acf_lags = [float(acf[k]) for k in range(1, 11)]

    a = np.abs(d)
    a_c = a - a.mean()
    acov_a = np.correlate(a_c, a_c, mode='full')[n-1:] / n
    acf_a = acov_a / (acov_a[0] + 1e-12)
    acf_a_lags = [float(acf_a[k]) for k in range(1, 11)]

    lb_stat = float(n * (n + 2) * sum((acf[k] ** 2) / (n - k) for k in range(1, 21)))

    def hurst_rs(x, max_lag=500):
        x = np.asarray(x, dtype=float)
        lags = np.unique(np.logspace(1, np.log10(min(max_lag, len(x)//4)), 15).astype(int))
        rs = []
        used_lags = []
        for lag in lags:
            n_chunks = len(x) // lag
            if n_chunks < 2:
                continue
            chunks = x[:n_chunks*lag].reshape(n_chunks, lag)
            mean_c = chunks.mean(axis=1, keepdims=True)
            dev = chunks - mean_c
            cumdev = dev.cumsum(axis=1)
            R = cumdev.max(axis=1) - cumdev.min(axis=1)
            S = chunks.std(axis=1)
            mask = S > 0
            if mask.sum() < 2:
                continue
            rs.append(np.mean(R[mask] / S[mask]))
            used_lags.append(lag)
        if len(rs) < 3:
            return None
        log_lags = np.log(used_lags)
        log_rs = np.log(rs)
        h = np.polyfit(log_lags, log_rs, 1)[0]
        return float(h)

    hurst = hurst_rs(d[::10])

    return {
        "acf_returns":     [round(x, 5) for x in acf_lags],
        "acf_abs_returns": [round(x, 5) for x in acf_a_lags],
        "volatility_clustering": float(np.mean(np.abs(acf_a_lags))),
        "ljung_box_stat":  float(lb_stat),
        "hurst":           hurst,
        "is_vol_clustered": bool(np.abs(acf_a_lags[0]) > 0.05),
    }


def battery_microstructure(prices, max_order=4):
    d = np.diff(prices)
    d = d[np.isfinite(d) & (d != 0)]
    if len(d) < 5000:
        return {"error": "not enough data"}

    signs = np.sign(d).astype(np.int8)
    signs[signs == 0] = 1
    base_rate = float(np.mean(signs == 1))

    results = {}
    for order in range(2, max_order + 1):
        patterns = {}
        windows = np.lib.stride_tricks.sliding_window_view(signs, order + 1)
        if len(windows) < 1000:
            continue
        for w in windows:
            key = tuple(int(x) for x in w[:-1])
            next_val = int(w[-1])
            if key not in patterns:
                patterns[key] = [0, 0]
            patterns[key][0] += 1
            if next_val == 1:
                patterns[key][1] += 1

        probs = {}
        for key, (count, up) in patterns.items():
            if count < 100:
                continue
            p_up = up / count
            probs[key] = {
                "count":     int(count),
                "p_up":      p_up,
                "deviation": p_up - base_rate,
            }
        results[f"order_{order}"] = {
            "n_patterns":    len(probs),
            "max_deviation": float(max((abs(v["deviation"]) for v in probs.values()), default=0)),
            "top_deviations": sorted(
                [{"pattern": k, **v} for k, v in probs.items()],
                key=lambda x: -abs(x["deviation"])
            )[:5],
        }

    return {
        "base_rate_up": base_rate,
        "by_order":     results,
    }


def battery_regime(prices, times):
    d = np.diff(prices)
    times_arr = np.array(times[1:])
    m = min(len(d), len(times_arr))
    d = d[:m]
    times_arr = times_arr[:m]
    if len(d) < 5000:
        return {"error": "not enough data"}

    hours = pd.DatetimeIndex(times_arr).hour

    stats_by_hour = {}
    for h in range(24):
        mask = hours == h
        if mask.sum() < 100:
            continue
        sub = d[mask]
        sub_nz = sub[sub != 0]
        if len(sub_nz) == 0:
            continue
        stats_by_hour[h] = {
            "n":             int(mask.sum()),
            "step_mean_abs": float(np.mean(np.abs(sub_nz))),
            "bias_up":       float(np.mean(sub_nz > 0)),
            "std":           float(np.std(sub)),
        }

    if len(stats_by_hour) < 6:
        return {"error": "insufficient hours"}

    biases = [v["bias_up"] for v in stats_by_hour.values()]
    stds   = [v["step_mean_abs"] for v in stats_by_hour.values()]

    return {
        "by_hour":               stats_by_hour,
        "bias_range":            float(max(biases) - min(biases)),
        "step_range":            float(max(stds) - min(stds)),
        "bias_std_across_hours": float(np.std(biases)),
        "step_std_across_hours": float(np.std(stds)),
        "hour_effect_strong":    bool(np.std(biases) > 0.02),
    }


def edge_analyze_file(path_str):
    path = Path(path_str)
    fname = path.name
    meta = parse_filename(fname)

    try:
        ticks = load_ticks(path, max_rows=MAX_ROWS)
    except Exception as e:
        return {"file": fname, "status": "error", "error": str(e)}

    if len(ticks) < MIN_TICKS:
        return {"file": fname, "status": "skipped", "n": len(ticks)}

    prices = ticks["mid"].values
    times  = ticks["time"].values

    return {
        "file":     fname,
        "status":   "ok",
        "metadata": meta,
        "n_ticks":  int(len(prices)),
        "battery_1_predictability": battery_predictability(prices),
        "battery_2_structure":      battery_structure(prices),
        "battery_3_microstructure": battery_microstructure(prices),
        "battery_4_regime":         battery_regime(prices, times),
    }


# ==================================================================
# PART 3 — FINAL VERDICT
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
    has_directional_edge = sig and acc > 0.52

    vol_cluster = b2.get("volatility_clustering", 0)
    hurst = b2.get("hurst") or 0.5
    has_structure = vol_cluster > 0.1 or hurst > 0.55 or hurst < 0.45

    o3 = b3.get("by_order", {}).get("order_3", {})
    max_dev = o3.get("max_deviation", 0)
    has_microstructure = max_dev > 0.05

    has_regime = b4.get("hour_effect_strong", False)

    reasons = []
    if not recovered:
        reasons.append(f"generator not fully recovered (KS p={ks_p:.3f})")
    if has_directional_edge:
        reasons.append(f"directional accuracy {acc:.3f}")
    if has_structure:
        reasons.append(f"vol_cluster={vol_cluster:.3f}, Hurst={hurst:.3f}")
    if has_microstructure:
        reasons.append(f"n-gram max deviation {max_dev:.3f}")
    if has_regime:
        reasons.append("hour-of-day effect")

    if has_directional_edge:
        verdict = "TRADEABLE (directional)"
    elif has_microstructure:
        verdict = "POSSIBLY TRADEABLE (patterns)"
    elif has_structure or has_regime:
        verdict = "MARGINAL (structure, no edge)"
    else:
        verdict = "NOT TRADEABLE"

    return {
        "file":              mc.get("file"),
        "family":            fam,
        "param":             param,
        "recovered":         recovered,
        "ks_p":              ks_p,
        "b1_accuracy":       acc,
        "b1_sig":            sig,
        "b2_vol":            vol_cluster,
        "b2_hurst":          hurst,
        "b3_max_dev":        max_dev,
        "b4_hour_effect":    has_regime,
        "verdict":           verdict,
        "reasons":           reasons,
    }


# ==================================================================
# ORCHESTRATOR
# ==================================================================
def run_stage(name, worker, files, workers=3):
    """Run one parallel stage over all files."""
    print(f"\n{'='*90}")
    print(f"STAGE: {name}")
    print(f"{'='*90}")
    print(f"Files: {len(files)}  |  Workers: {workers}")

    t0 = time.time()
    results = []
    with ProcessPoolExecutor(max_workers=workers,
                             mp_context=mp.get_context("spawn")) as ex:
        futures = {ex.submit(worker, str(p)): p for p in files}
        for i, fut in enumerate(as_completed(futures), 1):
            try:
                res = fut.result()
            except Exception as e:
                res = {"file": Path(futures[fut]).name,
                       "status": "error", "error": str(e)}
            results.append(res)
            name_ = res.get("file", "?")
            status = res.get("status", res.get("verdict", "?"))
            print(f"  [{i}/{len(files)}] {name_:<55} {status}")

    elapsed = time.time() - t0
    print(f"Stage done in {elapsed:.1f}s")
    results.sort(key=lambda r: r.get("file", ""))
    return results


def main():
    root = Path(DATA_DIR)
    if not root.exists():
        raise SystemExit(f"Data folder not found: {root}")

    files = find_ticks(root)
    if not files:
        raise SystemExit(f"No Ticks_*.csv found under {root}")

    print(f"Found {len(files)} tick files under {root}")
    print(f"Config: N_SIM={N_SIM} | MAX_ROWS={MAX_ROWS} | Workers={N_WORKERS}")

    overall_t0 = time.time()

    # ---- STAGE 1: MC validation ----
    mc_results = run_stage("Monte Carlo Validation", mc_analyze_file, files,
                            workers=min(4, N_WORKERS))
    mc_report = {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "n_simulations": N_SIM,
        "file_count": len(files),
        "results": mc_results,
    }
    Path(MC_OUTPUT).write_text(json.dumps(mc_report, indent=2, default=str))
    print(f"Saved → {MC_OUTPUT}")

    # ---- STAGE 2: Edge detection ----
    edge_results = run_stage("Edge Detection", edge_analyze_file, files,
                             workers=min(3, N_WORKERS))
    edge_report = {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "file_count": len(files),
        "results": edge_results,
    }
    Path(EDGE_OUTPUT).write_text(json.dumps(edge_report, indent=2, default=str))
    print(f"Saved → {EDGE_OUTPUT}")

    # ---- STAGE 3: Final verdict ----
    print(f"\n{'='*90}")
    print("STAGE: Final Verdict")
    print(f"{'='*90}")

    mc_by_file = {r["file"]: r for r in mc_results if r.get("status") == "ok"}
    edge_by_file = {r["file"]: r for r in edge_results if r.get("status") == "ok"}

    verdicts = []
    for fname in sorted(mc_by_file.keys()):
        if fname not in edge_by_file:
            continue
        verdicts.append(verdict_for_file(mc_by_file[fname], edge_by_file[fname]))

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
    Path(FINAL_OUTPUT).write_text(json.dumps(final_report, indent=2, default=str))
    print(f"Saved → {FINAL_OUTPUT}")

    # ---- COMBINED ----
    combined = {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "config": {
            "data_dir": DATA_DIR,
            "n_simulations": N_SIM,
            "file_count": len(files),
        },
        "mc_validation": mc_report,
        "edge_report":   edge_report,
        "final_verdict": final_report,
    }
    Path(COMBINED_OUT).write_text(json.dumps(combined, indent=2, default=str))
    print(f"Saved → {COMBINED_OUT}")

    overall_elapsed = time.time() - overall_t0

    # ================================================================
    # FINAL CONSOLE REPORT
    # ================================================================
    print("\n" + "="*110)
    print("MONTE CARLO VALIDATION")
    print("="*110)
    print(f"{'file':<50} {'real_step':>10} {'sim_step':>10} {'KS_p':>8} {'verdict':>12}")
    print("-"*110)
    for r in mc_results:
        if r.get("status") != "ok":
            continue
        rs = r["real"].get("step_median", 0)
        ss = r["simulated"].get("step_median", {}).get("mean", 0)
        ks = r["ks_test"]["p_value"]
        print(f"{r['file'][:48]:<50} {rs:>10.4f} {ss:>10.4f} {ks:>8.4f} {r['verdict']:>12}")

    print("\n" + "="*110)
    print("EDGE DETECTION")
    print("="*110)
    print(f"{'file':<50} {'B1_acc':>8} {'B1_sig':>8} {'B2_H':>6} {'B2_vol':>8} {'B3_dev':>8} {'B4_hr':>7}")
    print("-"*110)
    for r in edge_results:
        if r.get("status") != "ok":
            continue
        b1 = r.get("battery_1_predictability", {}) or {}
        b2 = r.get("battery_2_structure", {}) or {}
        b3 = r.get("battery_3_microstructure", {}) or {}
        b4 = r.get("battery_4_regime", {}) or {}
        acc = b1.get("accuracy", 0.5)
        sig = "YES" if b1.get("is_significant") else "no"
        h   = b2.get("hurst") or 0
        vol = b2.get("volatility_clustering", 0)
        o3  = b3.get("by_order", {}).get("order_3", {})
        dev = o3.get("max_deviation", 0)
        b4_hr = b4.get("hour_effect_strong", False)
        print(f"{r['file'][:48]:<50} {acc:>8.4f} {sig:>8} {h:>6.3f} {vol:>8.4f} {dev:>8.4f} {str(b4_hr):>7}")

    print("\n" + "="*110)
    print("FINAL VERDICT")
    print("="*110)
    print(f"{'file':<50} {'recovered':>10} {'B1_acc':>8} {'verdict':<32}")
    print("-"*110)
    for v in verdicts:
        print(f"{v['file'][:48]:<50} {str(v['recovered']):>10} "
              f"{v['b1_accuracy']:>8.4f} {v['verdict']:<32}")

    print("\n" + "="*80)
    print("SUMMARY BY FAMILY")
    print("="*80)
    for fam, s in sorted(summary.items()):
        print(f"  {fam:<15}  total={s['total']:>3}  "
              f"tradeable={s['tradeable']:>3}  "
              f"marginal={s['marginal']:>3}  not={s['not']:>3}")

    print(f"\nTotal pipeline runtime: {overall_elapsed:.1f}s")
    print(f"Outputs written to: {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
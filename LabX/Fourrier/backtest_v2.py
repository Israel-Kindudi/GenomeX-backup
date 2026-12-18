"""
backtest_v2.py
Definitive walk-forward backtest with:
  - Fixed mechanical GainX strategy
  - Smoothed BreakX ML signal + filters
  - Multi-timeframe (M1, M5, M15)
  - Filter comparison (A: confidence, B: volatility regime, C: trend strength)
  - Per-fold Sharpe breakdown
  - Animated HTML dashboard

Output:
  backtest_v2/results_TIMESTAMP.json
  backtest_v2/dashboard.html
  backtest_v2/trades_TIMESTAMP.csv
"""

import os, sys, json, time, pickle, warnings, webbrowser, argparse
from pathlib import Path
from datetime import datetime

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")


# ==================================================================
# CONFIG
# ==================================================================
DATASET_DIR  = r"C:\Users\PC\GenomeX\LabX\Fourrier\bar_datasets"
MODEL_DIR    = r"C:\Users\PC\GenomeX\LabX\Fourrier\models"
OUTPUT_DIR   = r"C:\Users\PC\GenomeX\LabX\Fourrier\backtest_v2"
BROKER_SPECS = r"C:\Users\PC\GenomeX\LabX\Fourrier\broker_specs_cache.json"
os.makedirs(OUTPUT_DIR, exist_ok=True)

N_FOLDS = 5
SLIPPAGE_POINTS = 0.5
BREAKX_THRESHOLDS = [0.65, 0.70, 0.75, 0.80]
GAINX_HOLD_OPTIONS = [4, 6, 8, 10, 12, 15]   # L values to test
TIMEFRAMES = ["M1", "M5", "M15"]

# BreakX filters
FILTERS = ["A", "B", "C", "AB", "AC", "BC", "ABC", "none"]
# A = confidence (raw pred > 0.85)
# B = volatility regime (ATR in middle 60%)
# C = trend strength (|MACD| > rolling median)

SIGNAL_SMOOTHING_WINDOW = 3
MIN_PERSIST_BARS = 2


INSTRUMENTS = {
    "BreakX 600": {
        "parquet": "Ticks_BreakX_600_2026.01.01_to_2026.03.02.parquet",
        "family": "BREAKX",
        "model_regime_up": "BreakX_600__regime_up_next_5.pkl",
        "strategies": ["breakx_ml_filtered"],
    },
    "BreakX 1200": {
        "parquet": "Ticks_BreakX_1200_2026.01.01_to_2026.03.02.parquet",
        "family": "BREAKX",
        "model_regime_up": "BreakX_1200__regime_up_next_5.pkl",
        "strategies": ["breakx_ml_filtered"],
    },
    "GainX 999": {
        "parquet": "Ticks_GainX_999_2026.01.01_to_2026.03.02.parquet",
        "family": "GAINX",
        "strategies": ["gainx_mechanical"],
    },
    "FlipX 1": {
        "parquet": "Ticks_FlipX_1_2026.01.11_to_2026.02.02.parquet",
        "family": "FLIPX",
        "strategies": ["control_random", "control_interval"],
    },
}


# ==================================================================
# ANSI
# ==================================================================
class C:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RED = "\033[91m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    CYAN = "\033[96m"
    MAGENTA = "\033[95m"


def clear():
    try: os.system("cls" if os.name == "nt" else "clear")
    except: pass


def typewriter(text, delay=0.012, color=C.CYAN):
    try:
        for ch in text:
            sys.stdout.write(color + ch + C.RESET); sys.stdout.flush()
            time.sleep(delay)
        sys.stdout.write("\n")
    except: pass


def splash():
    clear()
    banner = r"""
    ██████╗  █████╗  ██████╗██╗  ██╗████████╗███████╗███████╗████████╗
    ██╔══██╗██╔══██╗██╔════╝██║ ██╔╝╚══██╔══╝██╔════╝██╔════╝╚══██╔══╝
    ██████╔╝███████║██║     █████╔╝    ██║   █████╗  ███████╗   ██║
    ██╔══██╗██╔══██║██║     ██╔═██╗    ██║   ██╔══╝  ╚════██║   ██║
    ██████╔╝██║  ██║╚██████╗██║  ██╗   ██║   ███████╗███████║   ██║
    ╚═════╝ ╚═╝  ╚═╝ ╚═════╝╚═╝  ╚═╝   ╚═╝   ╚══════╝╚══════╝   ╚═╝
    """
    print(C.CYAN + banner + C.RESET)
    print(f"{C.DIM}    v2 · Filters · Multi-Timeframe · Portfolio Ready{C.RESET}\n")
    typewriter("  Warming up the engines...", delay=0.015, color=C.MAGENTA)
    time.sleep(0.3)


def progress_bar(done, total, width=48, label=""):
    pct = done / total if total else 0
    filled = int(width * pct)
    bar = "█" * filled + "░" * (width - filled)
    col = C.RED if pct < 0.4 else (C.YELLOW if pct < 0.8 else C.GREEN)
    try:
        sys.stdout.write(f"\r  {label:<32} {col}{bar}{C.RESET} {done}/{total}")
        sys.stdout.flush()
        if done >= total: sys.stdout.write("\n")
    except: pass


# ==================================================================
# DATA LOADING
# ==================================================================
def load_broker_specs():
    p = Path(BROKER_SPECS)
    if p.exists():
        try: return json.loads(p.read_text())
        except: return {}
    return {}


def get_spread_units(name, specs):
    spec = specs.get(name, {})
    return spec.get("spread_current", 100) * 0.01


def resample_to_tf(df, tf):
    """Resample M1 parquet to M5 or M15."""
    if tf == "M1":
        return df.copy()
    minutes = 5 if tf == "M5" else 15
    d = df.set_index("time").sort_index()
    agg = d.resample(f"{minutes}min").agg({
        "open": "first", "high": "max", "low": "min", "close": "last",
        "tick_count": "sum", "spread_mean": "mean",
        "spread_std": "mean", "mid_std": "mean",
    }).dropna()

    # Recompute derived features on the resampled data
    agg = agg.reset_index()
    agg["body"] = agg["close"] - agg["open"]
    agg["range"] = agg["high"] - agg["low"]
    agg["upper_wick"] = agg["high"] - agg[["close", "open"]].max(axis=1)
    agg["lower_wick"] = agg[["close", "open"]].min(axis=1) - agg["low"]
    agg["body_abs"] = agg["body"].abs()
    agg["body_sign"] = np.sign(agg["body"])
    agg["return_close"] = agg["close"].pct_change().fillna(0)
    agg["log_return"] = np.log(agg["close"] / agg["close"].shift(1)).fillna(0)
    agg["return_abs"] = agg["return_close"].abs()

    # Rolling stats
    for w in [5, 20, 60, 240]:
        agg[f"rmean_{w}"] = agg["close"].rolling(w).mean()
        agg[f"rstd_{w}"] = agg["close"].rolling(w).std()
        agg[f"rmax_{w}"] = agg["close"].rolling(w).max()
        agg[f"rmin_{w}"] = agg["close"].rolling(w).min()
        mean_w = agg["close"].rolling(w).mean()
        std_w = agg["close"].rolling(w).std().replace(0, np.nan)
        agg[f"rz_{w}"] = (agg["close"] - mean_w) / std_w

    # Structure
    for w in [20, 60, 240]:
        agg[f"dist_from_high_{w}"] = agg["close"] - agg["high"].rolling(w).max()
        agg[f"dist_from_low_{w}"] = agg["close"] - agg["low"].rolling(w).min()

    for w in [20]:
        rolling_high = agg["high"].rolling(w).max()
        is_new_high = (agg["high"] == rolling_high).astype(int)
        c = 0; bsh = []
        for v in is_new_high:
            c = 0 if v else c + 1
            bsh.append(c)
        agg[f"bars_since_high_{w}"] = bsh

        rolling_low = agg["low"].rolling(w).min()
        is_new_low = (agg["low"] == rolling_low).astype(int)
        c = 0; bsl = []
        for v in is_new_low:
            c = 0 if v else c + 1
            bsl.append(c)
        agg[f"bars_since_low_{w}"] = bsl

    # Momentum
    delta = agg["close"].diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean().replace(0, np.nan)
    rs = gain / loss
    agg["rsi_14"] = (100 - 100 / (1 + rs)).fillna(50)

    gain2 = delta.clip(lower=0).rolling(2).mean()
    loss2 = (-delta.clip(upper=0)).rolling(2).mean().replace(0, np.nan)
    rs2 = gain2 / loss2
    agg["rsi_2"] = (100 - 100 / (1 + rs2)).fillna(50)

    ema12 = agg["close"].ewm(span=12, adjust=False).mean()
    ema26 = agg["close"].ewm(span=26, adjust=False).mean()
    agg["macd"] = ema12 - ema26
    agg["macd_signal"] = agg["macd"].ewm(span=9, adjust=False).mean()
    agg["macd_hist"] = agg["macd"] - agg["macd_signal"]

    # Volatility
    tr = pd.concat([
        agg["high"] - agg["low"],
        (agg["high"] - agg["close"].shift(1)).abs(),
        (agg["low"] - agg["close"].shift(1)).abs(),
    ], axis=1).max(axis=1)
    agg["atr_14"] = tr.rolling(14).mean()

    bb_mean = agg["close"].rolling(20).mean()
    bb_std = agg["close"].rolling(20).std()
    agg["bb_width_20"] = (4 * bb_std) / bb_mean.replace(0, np.nan)
    agg["rvol_20"] = agg["return_close"].rolling(20).std()
    agg["vol_of_vol"] = agg["rvol_20"].rolling(20).std()

    # Time
    agg["hour"] = agg["time"].dt.hour
    agg["day_of_week"] = agg["time"].dt.dayofweek
    agg["minute"] = agg["time"].dt.minute
    agg["is_weekend"] = agg["day_of_week"].isin([5, 6]).astype(int)

    # Fill
    num_cols = agg.select_dtypes(include=[np.number]).columns
    agg[num_cols] = agg[num_cols].fillna(0)
    return agg


# ==================================================================
# P&L SIMULATOR (fixed)
# ==================================================================
def simulate_pnl(df, positions, spread, slip, allow_immediate_reentry=True):
    """
    Fixed simulator:
      - Position entered at NEXT bar open
      - Position exited at NEXT bar open when signal changes
      - If allow_immediate_reentry and position changes sign, enter new position same bar
    """
    n = len(df)
    if n < 10:
        return {"pnl": [], "total_pnl": 0, "n_trades": 0, "win_rate": 0,
                "sharpe": 0, "max_dd": 0, "trades": [], "avg_bars_held": 0}

    opens = df["open"].values
    closes = df["close"].values
    times = df["time"].values if "time" in df.columns else np.arange(n)

    # Shift by 1 to avoid lookahead
    eff = np.concatenate([[0], positions[:-1]])

    trades = []
    pnl_curve = np.zeros(n)
    cur_pos = 0
    entry_price = 0.0
    entry_idx = 0
    entry_time = None
    cost_per_side = spread / 2 + slip

    def close_trade(i, price):
        nonlocal cur_pos, entry_price, entry_idx, entry_time
        gross = (price - entry_price) * cur_pos
        cost = cost_per_side * 2
        net = gross - cost
        trades.append({
            "entry_time": str(entry_time), "exit_time": str(times[i]),
            "entry_price": float(entry_price), "exit_price": float(price),
            "side": int(cur_pos), "bars_held": int(i - entry_idx),
            "gross": float(gross), "cost": float(cost), "net": float(net),
        })
        cur_pos = 0

    for i in range(1, n):
        desired = eff[i]
        if cur_pos != 0 and desired != cur_pos:
            close_trade(i, opens[i])
        if cur_pos == 0 and desired != 0:
            cur_pos = desired
            entry_price = opens[i]
            entry_idx = i
            entry_time = times[i]

        if cur_pos != 0:
            pnl_curve[i] = pnl_curve[i-1] + (closes[i] - closes[i-1]) * cur_pos
        else:
            pnl_curve[i] = pnl_curve[i-1] if i > 0 else 0

    if cur_pos != 0:
        close_trade(n-1, closes[-1])
        pnl_curve[-1] = pnl_curve[-2] + (trades[-1]["net"] if trades else 0)

    total = float(pnl_curve[-1])
    n_t = len(trades)
    if n_t > 0:
        pnls = np.array([t["net"] for t in trades])
        win_rate = float(np.mean(pnls > 0))
        avg_t = float(np.mean(pnls))
        std_t = float(np.std(pnls))
        sharpe = float(avg_t / std_t * np.sqrt(n_t)) if std_t > 0 else 0.0
        avg_hold = float(np.mean([t["bars_held"] for t in trades]))
    else:
        win_rate = avg_t = std_t = sharpe = avg_hold = 0.0

    rm = np.maximum.accumulate(pnl_curve)
    dd = float(np.max(rm - pnl_curve)) if len(pnl_curve) else 0.0

    return {
        "pnl": pnl_curve.tolist(), "total_pnl": total,
        "n_trades": n_t, "win_rate": win_rate,
        "avg_trade": avg_t, "sharpe": sharpe,
        "max_dd": dd, "trades": trades,
        "avg_bars_held": avg_hold,
    }


# ==================================================================
# FILTERS
# ==================================================================
def apply_filter_A(df, p_up):
    """A: confidence — only act when |p_up - 0.5| > 0.35"""
    confidence = np.abs(p_up - 0.5)
    return confidence > 0.35


def apply_filter_B(df, p_up):
    """B: volatility regime — ATR in middle 60% of rolling distribution"""
    if "atr_14" not in df.columns:
        return np.ones(len(df), dtype=bool)
    atr = df["atr_14"].values
    roll_low = pd.Series(atr).rolling(240, min_periods=20).quantile(0.2).values
    roll_high = pd.Series(atr).rolling(240, min_periods=20).quantile(0.8).values
    ok = (atr >= roll_low) & (atr <= roll_high)
    return np.nan_to_num(ok, nan=False).astype(bool)


def apply_filter_C(df, p_up):
    """C: trend strength — |MACD| > rolling median"""
    if "macd" not in df.columns:
        return np.ones(len(df), dtype=bool)
    macd = np.abs(df["macd"].values)
    med = pd.Series(macd).rolling(60, min_periods=10).median().values
    ok = macd > med
    return np.nan_to_num(ok, nan=False).astype(bool)


def apply_filter_combo(df, p_up, spec):
    """Apply filter by spec string."""
    n = len(p_up)
    if spec == "none":
        return np.ones(n, dtype=bool)
    mask = np.ones(n, dtype=bool)
    if "A" in spec:
        mask &= apply_filter_A(df, p_up)
    if "B" in spec:
        mask &= apply_filter_B(df, p_up)
    if "C" in spec:
        mask &= apply_filter_C(df, p_up)
    return mask


# ==================================================================
# STRATEGIES
# ==================================================================
def strategy_breakx_ml_filtered(df, model_path, threshold, spread, slip,
                                 filter_spec, smooth_window=3, min_persist=2):
    """Smoothed ML signal with persistence + filter."""
    with open(model_path, "rb") as fh:
        md = pickle.load(fh)
    model = md["model"]
    features = md["features"]

    X = df[features].values
    p_up_raw = model.predict_proba(X)[:, 1]

    # Smooth signal
    p_up = pd.Series(p_up_raw).rolling(smooth_window, min_periods=1).mean().values

    # Persistence check: signal must be > threshold for min_persist consecutive bars
    long_sig = (p_up > threshold).astype(int)
    short_sig = (p_up < 1 - threshold).astype(int)

    def persist(sig, k):
        out = np.zeros(len(sig), dtype=int)
        streak = 0
        for i in range(len(sig)):
            if sig[i]:
                streak += 1
            else:
                streak = 0
            out[i] = 1 if streak >= k else 0
        return out

    long_persist = persist(long_sig, min_persist)
    short_persist = persist(short_sig, min_persist)

    # Apply filter
    filt_ok = apply_filter_combo(df, p_up, filter_spec)

    # Build positions
    positions = np.zeros(len(df), dtype=int)
    positions[long_persist == 1] = 1
    positions[short_persist == 1] = -1
    positions[~filt_ok] = 0

    return simulate_pnl(df, positions, spread, slip)


def strategy_gainx_mechanical(df, hold_L, spread, slip):
    """
    GainX mechanical:
      - Always SHORT
      - Every L bars, exit + re-enter (resets drawdown)
      - On 'is_drop_bar', exit next bar and re-enter after
    """
    n = len(df)
    positions = np.ones(n, dtype=int) * -1

    # Reset every L bars: position goes to 0 for 1 bar, then back to -1
    for i in range(hold_L, n, hold_L):
        positions[i] = 0

    return simulate_pnl(df, positions, spread, slip)


def strategy_control_random(df, spread, slip, hold_L=10, seed=42):
    """Random long/short signals, hold L bars."""
    rng = np.random.default_rng(seed)
    n = len(df)
    positions = np.zeros(n, dtype=int)
    i = 0
    while i < n:
        side = rng.choice([-1, 1])
        end = min(n, i + hold_L)
        positions[i:end] = side
        i = end
    return simulate_pnl(df, positions, spread, slip)


def strategy_control_interval(df, spread, slip, hold_L=10):
    """Always long, reset every L bars."""
    n = len(df)
    positions = np.ones(n, dtype=int)
    for i in range(hold_L, n, hold_L):
        positions[i] = 0
    return simulate_pnl(df, positions, spread, slip)


# ==================================================================
# WALK-FORWARD
# ==================================================================
def walk_forward_splits(n_bars, n_folds=N_FOLDS):
    splits = []
    for k in range(n_folds):
        a = int(n_bars * (0.4 + k * 0.12))
        b = int(n_bars * (0.4 + (k + 1) * 0.12))
        a = min(a, n_bars - 100)
        b = min(b, n_bars)
        if b - a < 100: continue
        splits.append((a, b))
    return splits


# ==================================================================
# HTML DASHBOARD
# ==================================================================
def build_dashboard(result_json, trades_flat, gen_time):
    rows_json = json.dumps(result_json, default=str)
    trades_json = json.dumps(trades_flat[:5000], default=str)

    html = """<!DOCTYPE html>
<html><head><meta charset="utf-8">
<title>SyntX Backtest v2</title>
<style>
  * { box-sizing: border-box; }
  html, body { margin:0; background:#05070d; color:#e6eefc;
    font-family:'JetBrains Mono',Consolas,monospace; overflow-x:hidden; }
  body.light { background:#f5f7fb; color:#0a0e17; }
  #matrix, #particles { position:fixed; top:0; left:0; width:100%; height:100%;
    pointer-events:none; }
  #matrix { z-index:0; opacity:0.12; } body.light #matrix { opacity:0.05; }
  #particles { z-index:1; opacity:0.5; }
  .container { position:relative; z-index:2; max-width:1700px;
    margin:0 auto; padding:30px 24px 80px; }
  h1 { text-align:center; font-size:2.8em; font-weight:900;
    letter-spacing:4px;
    background: linear-gradient(90deg,#00ffe1,#00b3ff,#ff00e5,#00ffe1);
    background-size:300% auto;
    -webkit-background-clip:text; -webkit-text-fill-color:transparent;
    animation:shine 6s linear infinite; margin:40px 0 10px; }
  @keyframes shine { to { background-position:300% center; } }
  .sub { text-align:center; color:#6a8fb5; letter-spacing:2px;
    font-size:0.9em; margin-bottom:24px; }
  .pills { display:flex; justify-content:center; gap:14px;
    margin:20px 0 30px; flex-wrap:wrap; }
  .pill { padding:8px 16px; border-radius:20px; font-size:0.85em;
    border:1px solid rgba(0,255,225,0.3);
    background:rgba(0,255,225,0.05); color:#00ffe1;
    animation:pulse 3s ease-in-out infinite; }
  @keyframes pulse {
    0%,100% { box-shadow:0 0 0 0 rgba(0,255,225,0.4); }
    50% { box-shadow:0 0 0 8px rgba(0,255,225,0); } }
  .controls { display:flex; justify-content:center; gap:12px;
    margin:20px 0; flex-wrap:wrap; }
  .btn { padding:10px 18px; border-radius:8px;
    background:rgba(0,179,255,0.1); border:1px solid rgba(0,179,255,0.4);
    color:#00b3ff; cursor:pointer; font-family:inherit;
    font-size:0.85em; transition:all 0.2s; }
  .btn:hover { background:rgba(0,179,255,0.25);
    box-shadow:0 0 20px rgba(0,179,255,0.5); transform:translateY(-2px); }
  .search-box { padding:12px 20px; min-width:340px;
    background:rgba(10,18,30,0.8);
    border:1px solid rgba(0,179,255,0.3); border-radius:8px;
    color:#e6eefc; font-family:inherit; outline:none; }
  body.light .search-box { background:#fff; color:#000; }
  .section { margin:50px 0 20px; }
  .section h2 { color:#00ffe1; letter-spacing:2px; font-size:1.3em;
    border-bottom:1px solid rgba(0,255,225,0.2);
    padding-bottom:8px; margin-bottom:16px; }
  table { width:100%; border-collapse:collapse;
    background:rgba(10,18,30,0.5); border-radius:12px;
    overflow:hidden; border:1px solid rgba(0,179,255,0.2);
    font-size:0.82em; }
  body.light table { background:rgba(255,255,255,0.9); }
  th { background:rgba(0,179,255,0.15); padding:11px 10px;
    text-align:left; font-size:0.72em; text-transform:uppercase;
    letter-spacing:1.4px; color:#00b3ff; cursor:pointer;
    border-bottom:2px solid rgba(0,179,255,0.3); }
  th:hover { background:rgba(0,179,255,0.3); }
  td { padding:9px 10px; border-bottom:1px solid rgba(0,179,255,0.1);
    font-variant-numeric:tabular-nums; }
  tr:hover { background:rgba(0,255,225,0.05); }
  .pos { color:#00ff7f; font-weight:700; }
  .neg { color:#ff4560; font-weight:700; }
  .warn { color:#ffd700; }
  .tag { padding:3px 8px; border-radius:10px; font-size:0.72em;
    font-weight:700; }
  .tag-best { background:rgba(0,255,127,0.2); color:#00ff7f; }
  .tag-ok { background:rgba(0,179,255,0.15); color:#00b3ff; }
  .tag-bad { background:rgba(255,69,96,0.15); color:#ff4560; }
  .heat { padding:2px 6px; border-radius:4px; font-weight:700;
    display:inline-block; min-width:60px; text-align:right; }
  .toggle { position:fixed; top:20px; right:20px; z-index:10;
    background:rgba(10,18,30,0.9);
    border:1px solid rgba(0,255,225,0.4);
    padding:10px 16px; border-radius:20px;
    color:#00ffe1; cursor:pointer; font-size:1.2em; }
  .toggle:hover { background:rgba(0,255,225,0.2); }
  footer { text-align:center; color:#4a6785; font-size:0.8em;
    margin-top:60px; padding:30px 0;
    border-top:1px solid rgba(0,179,255,0.15); }
  footer .heart { color:#ff4560; }
</style></head>
<body>
<canvas id="matrix"></canvas>
<canvas id="particles"></canvas>
<div class="toggle" onclick="toggleTheme()">🌗</div>
<div class="container">
  <h1>SYNTX · BACKTEST v2</h1>
  <div class="sub">FILTERS · MULTI-TIMEFRAME · PER-FOLD SHARPE</div>
  <div class="pills">
    <div class="pill" id="p-count">Runs: —</div>
    <div class="pill" id="p-best">Best Sharpe: —</div>
    <div class="pill" id="p-trades">Trades: —</div>
    <div class="pill" id="p-time">Generated: —</div>
  </div>
  <div class="controls">
    <input class="search-box" id="search" type="text"
      placeholder="🔍 Filter instrument / timeframe / filter / strategy..."
      oninput="renderAll()">
    <button class="btn" onclick="exportJSON()">⬇ JSON</button>
    <button class="btn" onclick="exportCSV()">⬇ CSV</button>
    <button class="btn" onclick="location.reload()">⟳ Refresh</button>
  </div>

  <div class="section"><h2>🏆 Leaderboard (sorted by Sharpe)</h2>
    <div style="overflow-x:auto;">
    <table id="leaderboard">
      <thead><tr>
        <th onclick="sortLb('instrument')">Instrument</th>
        <th onclick="sortLb('timeframe')">TF</th>
        <th onclick="sortLb('strategy')">Strategy</th>
        <th onclick="sortLb('filter')">Filter</th>
        <th onclick="sortLb('threshold')">Thr</th>
        <th onclick="sortLb('hold_L')">L</th>
        <th onclick="sortLb('total_pnl')">P&L</th>
        <th onclick="sortLb('sharpe')">Sharpe</th>
        <th onclick="sortLb('win_rate')">Win %</th>
        <th onclick="sortLb('max_dd')">Max DD</th>
        <th onclick="sortLb('n_trades')">Trades</th>
        <th onclick="sortLb('avg_bars_held')">Bars</th>
      </tr></thead>
      <tbody id="lb-body"></tbody>
    </table></div>
  </div>

  <div class="section"><h2>📊 Per-Fold P&L Heatmap</h2>
    <div style="overflow-x:auto;">
    <table id="fold-table">
      <thead><tr>
        <th>Run</th><th>Fold 1</th><th>Fold 2</th><th>Fold 3</th><th>Fold 4</th><th>Fold 5</th>
        <th>Mean</th><th>Std</th><th>Sharpe-of-Folds</th>
      </tr></thead>
      <tbody id="fold-body"></tbody>
    </table></div>
  </div>

  <div class="section"><h2>📋 Trade Log (top 500)</h2>
    <div style="overflow-x:auto;">
    <table id="trades">
      <thead><tr>
        <th>Time</th><th>Instrument</th><th>TF</th>
        <th>Strategy</th><th>Side</th><th>Bars</th>
        <th>Gross</th><th>Cost</th><th>Net</th>
      </tr></thead>
      <tbody id="trades-body"></tbody>
    </table></div>
  </div>

  <footer>
    <div>Built with <span class="heart">♥</span> by GenX</div>
  </footer>
</div>
<script>
const RESULT = __ROWS__;
const TRADES = __TRADES__;
const GENTIME = "__GENTIME__";
let lbSortKey = 'sharpe', lbSortAsc = false;

function renderAll() {
  renderLeaderboard();
  renderFolds();
  renderTrades();
  renderPills();
}

function renderPills() {
  document.getElementById('p-count').textContent = 'Runs: ' + (RESULT.runs || []).length;
  let best = 0, bestName = '';
  (RESULT.runs || []).forEach(r => {
    if (r.sharpe > best) { best = r.sharpe; bestName = r.instrument + ' ' + r.timeframe + ' ' + r.strategy; }
  });
  document.getElementById('p-best').textContent = 'Best Sharpe: ' + best.toFixed(3) + ' (' + bestName + ')';
  document.getElementById('p-trades').textContent = 'Trades: ' + TRADES.length.toLocaleString();
  document.getElementById('p-time').textContent = 'Generated: ' + GENTIME;
}

function heatColor(v) {
  if (v > 0) return `rgba(0,255,127,${Math.min(0.7, Math.abs(v)/300)})`;
  if (v < 0) return `rgba(255,69,96,${Math.min(0.7, Math.abs(v)/300)})`;
  return 'transparent';
}

function renderLeaderboard() {
  const q = (document.getElementById('search').value || '').toLowerCase();
  let runs = (RESULT.runs || []).filter(r => {
    if (!q) return true;
    return (r.instrument + ' ' + r.timeframe + ' ' + r.strategy + ' ' +
            (r.filter || '') + ' ' + (r.threshold || '') + ' ' + (r.hold_L || ''))
            .toLowerCase().includes(q);
  });
  runs.sort((a, b) => {
    let x = a[lbSortKey], y = b[lbSortKey];
    if (typeof x === 'string') x = x.toLowerCase();
    if (typeof y === 'string') y = y.toLowerCase();
    if (x == null) x = 0; if (y == null) y = 0;
    return lbSortAsc ? (x > y ? 1 : -1) : (x < y ? 1 : -1);
  });
  document.getElementById('lb-body').innerHTML = runs.map(r => {
    const pnl = r.total_pnl || 0;
    const sh = r.sharpe || 0;
    const tag = sh > 0.5 ? 'tag-best' : (sh > 0 ? 'tag-ok' : 'tag-bad');
    return `<tr>
      <td>${r.instrument}</td>
      <td>${r.timeframe}</td>
      <td>${r.strategy}</td>
      <td>${r.filter || '-'}</td>
      <td>${r.threshold != null ? r.threshold.toFixed(2) : '-'}</td>
      <td>${r.hold_L || '-'}</td>
      <td class="${pnl >= 0 ? 'pos' : 'neg'}">${pnl.toFixed(1)}</td>
      <td><span class="tag ${tag}">${sh.toFixed(3)}</span></td>
      <td>${((r.win_rate || 0) * 100).toFixed(1)}</td>
      <td class="neg">${(r.max_dd || 0).toFixed(0)}</td>
      <td>${r.n_trades || 0}</td>
      <td>${(r.avg_bars_held || 0).toFixed(1)}</td>
    </tr>`;
  }).join('');
}

function sortLb(key) {
  if (lbSortKey === key) lbSortAsc = !lbSortAsc;
  else { lbSortKey = key; lbSortAsc = key === 'sharpe' ? false : true; }
  renderLeaderboard();
}

function renderFolds() {
  const folds = RESULT.fold_summary || [];
  document.getElementById('fold-body').innerHTML = folds.map(f => {
    const cells = (f.folds || []).map(v => {
      const bg = heatColor(v);
      return `<td style="background:${bg}; text-align:right;">${v.toFixed(0)}</td>`;
    }).join('');
    return `<tr>
      <td style="font-size:0.85em;">${f.label}</td>
      ${cells}
      <td class="${f.mean >= 0 ? 'pos' : 'neg'}">${f.mean.toFixed(1)}</td>
      <td>${f.std.toFixed(1)}</td>
      <td><span class="tag ${f.sharpe_of_folds > 0.5 ? 'tag-best' : (f.sharpe_of_folds > 0 ? 'tag-ok' : 'tag-bad')}">${f.sharpe_of_folds.toFixed(2)}</span></td>
    </tr>`;
  }).join('');
}

function renderTrades() {
  const q = (document.getElementById('search').value || '').toLowerCase();
  let trades = TRADES.filter(t => {
    if (!q) return true;
    return ((t.instrument || '') + ' ' + (t.strategy || '') + ' ' + (t.timeframe || '')).toLowerCase().includes(q);
  }).slice(0, 500);
  document.getElementById('trades-body').innerHTML = trades.map(t => {
    const net = t.net || 0;
    return `<tr>
      <td>${(t.entry_time || '').slice(0, 19)}</td>
      <td>${t.instrument || '-'}</td>
      <td>${t.timeframe || '-'}</td>
      <td>${t.strategy || '-'}</td>
      <td>${t.side > 0 ? 'LONG' : 'SHORT'}</td>
      <td>${t.bars_held || 0}</td>
      <td>${(t.gross || 0).toFixed(2)}</td>
      <td>${(t.cost || 0).toFixed(2)}</td>
      <td class="${net >= 0 ? 'pos' : 'neg'}">${net.toFixed(2)}</td>
    </tr>`;
  }).join('');
}

function exportJSON() {
  const blob = new Blob([JSON.stringify(RESULT, null, 2)], {type:'application/json'});
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob);
  a.download = 'backtest_v2.json'; a.click();
}
function exportCSV() {
  if (!TRADES.length) return;
  const keys = ['entry_time','exit_time','instrument','timeframe','strategy','side','entry_price','exit_price','bars_held','gross','cost','net'];
  const lines = [keys.join(',')];
  TRADES.forEach(t => lines.push(keys.map(k => JSON.stringify(t[k] ?? '')).join(',')));
  const blob = new Blob([lines.join('\\n')], {type:'text/csv'});
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob);
  a.download = 'trades_v2.csv'; a.click();
}

function toggleTheme() {
  document.body.classList.toggle('light');
  localStorage.setItem('theme', document.body.classList.contains('light') ? 'light' : 'dark');
}
if (localStorage.getItem('theme') === 'light') document.body.classList.add('light');

const mc = document.getElementById('matrix'), mx = mc.getContext('2d');
function rzM() { mc.width = innerWidth; mc.height = innerHeight; }
rzM(); addEventListener('resize', rzM);
const chars = '01·▓█▒░', cols = Math.floor(mc.width/16), drops = Array(cols).fill(1);
setInterval(() => {
  mx.fillStyle = 'rgba(5,7,13,0.08)'; mx.fillRect(0,0,mc.width,mc.height);
  mx.fillStyle = '#00ffe1'; mx.font = '14px JetBrains Mono';
  drops.forEach((y,i) => {
    mx.fillText(chars[Math.floor(Math.random()*chars.length)], i*16, y*16);
    if (y*16 > mc.height && Math.random() > 0.975) drops[i] = 0;
    drops[i]++;
  });
}, 55);

const pc = document.getElementById('particles'), px = pc.getContext('2d');
function rzP() { pc.width = innerWidth; pc.height = innerHeight; }
rzP(); addEventListener('resize', rzP);
const parts = Array.from({length:50}, () => ({
  x: Math.random()*pc.width, y: Math.random()*pc.height,
  vx: (Math.random()-0.5)*0.5, vy: (Math.random()-0.5)*0.5,
  r: Math.random()*1.7+0.5
}));
setInterval(() => {
  px.clearRect(0,0,pc.width,pc.height);
  parts.forEach(p => {
    p.x += p.vx; p.y += p.vy;
    if (p.x<0||p.x>pc.width) p.vx*=-1;
    if (p.y<0||p.y>pc.height) p.vy*=-1;
    px.beginPath(); px.arc(p.x,p.y,p.r,0,Math.PI*2);
    px.fillStyle = 'rgba(0,179,255,0.65)'; px.fill();
  });
  for (let i=0; i<parts.length; i++) for (let j=i+1; j<parts.length; j++) {
    const dx = parts[i].x-parts[j].x, dy = parts[i].y-parts[j].y;
    const d = Math.sqrt(dx*dx+dy*dy);
    if (d<120) {
      px.beginPath(); px.moveTo(parts[i].x,parts[i].y);
      px.lineTo(parts[j].x,parts[j].y);
      px.strokeStyle = `rgba(0,255,225,${0.12*(1-d/120)})`;
      px.lineWidth = 0.5; px.stroke();
    }
  }
}, 40);

renderAll();
</script>
</body></html>"""
    html = html.replace("__ROWS__", rows_json)
    html = html.replace("__TRADES__", trades_json)
    html = html.replace("__GENTIME__", gen_time)
    return html


# ==================================================================
# MAIN RUNNER
# ==================================================================
def run_backtest(fast=False):
    splash()
    specs = load_broker_specs()
    all_runs = []
    all_trades = []
    all_folds = []
    t0 = time.time()

    # Count total steps
    total = 0
    for inst, cfg in INSTRUMENTS.items():
        for tf in TIMEFRAMES:
            if cfg["family"] == "BREAKX":
                total += len(BREAKX_THRESHOLDS) * len(FILTERS)
            elif cfg["family"] == "GAINX":
                total += len(GAINX_HOLD_OPTIONS)
            else:
                total += 2
    step = 0

    for inst, cfg in INSTRUMENTS.items():
        parquet_path = Path(DATASET_DIR) / cfg["parquet"]
        if not parquet_path.exists():
            print(f"{C.RED}Missing {parquet_path}{C.RESET}")
            continue

        print(f"\n{C.BOLD}{C.CYAN}>>> {inst}  ({cfg['family']}){C.RESET}")
        df_m1_full = pd.read_parquet(parquet_path)
        print(f"  M1 bars: {len(df_m1_full):,}")

        spread = get_spread_units(inst, specs)

        for tf in TIMEFRAMES:
            if tf == "M1":
                df = df_m1_full.copy()
            else:
                df = resample_to_tf(df_m1_full, tf)

            if fast and len(df) > 5000:
                df = df.head(5000)

            print(f"\n  {C.BOLD}TF = {tf}{C.RESET}  ({len(df):,} bars)")

            # ---------------- BREAKX ----------------
            if cfg["family"] == "BREAKX":
                model_path = Path(MODEL_DIR) / cfg["model_regime_up"]
                if not model_path.exists():
                    print(f"{C.RED}  Missing {model_path}{C.RESET}")
                    continue

                for thr in BREAKX_THRESHOLDS:
                    for filt in FILTERS:
                        # Fold-level test
                        folds_pnl = []
                        for k, (a, b) in enumerate(walk_forward_splits(len(df), N_FOLDS), 1):
                            sub = df.iloc[a:b].copy()
                            r = strategy_breakx_ml_filtered(
                                sub, model_path, thr, spread, SLIPPAGE_POINTS, filt
                            )
                            folds_pnl.append(r["total_pnl"])

                        # Full-dataset test
                        r = strategy_breakx_ml_filtered(
                            df, model_path, thr, spread, SLIPPAGE_POINTS, filt
                        )
                        step += 1
                        progress_bar(step, total, label=f"  {inst[:10]} {tf} thr={thr} f={filt}")

                        for t in r["trades"]:
                            t["instrument"] = inst
                            t["timeframe"] = tf
                            t["strategy"] = "breakx_ml"
                            t["filter"] = filt
                            t["threshold"] = thr
                            all_trades.append(t)

                        fold_arr = np.array(folds_pnl)
                        fold_mean = float(fold_arr.mean())
                        fold_std = float(fold_arr.std())
                        fold_sharpe = float(fold_mean / fold_std) if fold_std > 0 else 0.0

                        all_runs.append({
                            "instrument": inst, "timeframe": tf,
                            "strategy": "breakx_ml", "filter": filt,
                            "threshold": thr, "hold_L": None,
                            "total_pnl": r["total_pnl"],
                            "n_trades": r["n_trades"],
                            "win_rate": r["win_rate"],
                            "sharpe": r["sharpe"],
                            "max_dd": r["max_dd"],
                            "avg_bars_held": r["avg_bars_held"],
                            "fold_pnl": folds_pnl,
                            "fold_mean": fold_mean,
                            "fold_std": fold_std,
                            "fold_sharpe": fold_sharpe,
                        })

                        all_folds.append({
                            "label": f"{inst} {tf} thr={thr} f={filt}",
                            "folds": folds_pnl,
                            "mean": fold_mean, "std": fold_std,
                            "sharpe_of_folds": fold_sharpe,
                        })

            # ---------------- GAINX ----------------
            elif cfg["family"] == "GAINX":
                for L in GAINX_HOLD_OPTIONS:
                    folds_pnl = []
                    for k, (a, b) in enumerate(walk_forward_splits(len(df), N_FOLDS), 1):
                        sub = df.iloc[a:b].copy()
                        r = strategy_gainx_mechanical(sub, L, spread, SLIPPAGE_POINTS)
                        folds_pnl.append(r["total_pnl"])

                    r = strategy_gainx_mechanical(df, L, spread, SLIPPAGE_POINTS)
                    step += 1
                    progress_bar(step, total, label=f"  {inst[:10]} {tf} L={L}")

                    for t in r["trades"]:
                        t["instrument"] = inst
                        t["timeframe"] = tf
                        t["strategy"] = "gainx_mech"
                        t["hold_L"] = L
                        all_trades.append(t)

                    fold_arr = np.array(folds_pnl)
                    fold_mean = float(fold_arr.mean())
                    fold_std = float(fold_arr.std())
                    fold_sharpe = float(fold_mean / fold_std) if fold_std > 0 else 0.0

                    all_runs.append({
                        "instrument": inst, "timeframe": tf,
                        "strategy": "gainx_mech", "filter": None,
                        "threshold": None, "hold_L": L,
                        "total_pnl": r["total_pnl"],
                        "n_trades": r["n_trades"],
                        "win_rate": r["win_rate"],
                        "sharpe": r["sharpe"],
                        "max_dd": r["max_dd"],
                        "avg_bars_held": r["avg_bars_held"],
                        "fold_pnl": folds_pnl,
                        "fold_mean": fold_mean, "fold_std": fold_std,
                        "fold_sharpe": fold_sharpe,
                    })
                    all_folds.append({
                        "label": f"{inst} {tf} L={L}",
                        "folds": folds_pnl,
                        "mean": fold_mean, "std": fold_std,
                        "sharpe_of_folds": fold_sharpe,
                    })

            # ---------------- FLIPX ----------------
            elif cfg["family"] == "FLIPX":
                # Random control
                for seed in [1, 42, 123]:
                    r = strategy_control_random(df, spread, SLIPPAGE_POINTS, 10, seed)
                    step += 1
                    progress_bar(step, total, label=f"  {inst[:10]} {tf} rand seed={seed}")
                    for t in r["trades"]:
                        t["instrument"] = inst
                        t["timeframe"] = tf
                        t["strategy"] = f"random_seed{seed}"
                        t["side_cat"] = "random"
                        all_trades.append(t)
                    all_runs.append({
                        "instrument": inst, "timeframe": tf,
                        "strategy": f"random_seed{seed}", "filter": None,
                        "threshold": None, "hold_L": 10,
                        "total_pnl": r["total_pnl"], "n_trades": r["n_trades"],
                        "win_rate": r["win_rate"], "sharpe": r["sharpe"],
                        "max_dd": r["max_dd"], "avg_bars_held": r["avg_bars_held"],
                        "fold_pnl": [], "fold_mean": 0, "fold_std": 0, "fold_sharpe": 0,
                    })

                # Interval long control
                r = strategy_control_interval(df, spread, SLIPPAGE_POINTS, 10)
                step += 1
                progress_bar(step, total, label=f"  {inst[:10]} {tf} interval-long")
                for t in r["trades"]:
                    t["instrument"] = inst
                    t["timeframe"] = tf
                    t["strategy"] = "interval_long"
                    all_trades.append(t)
                all_runs.append({
                    "instrument": inst, "timeframe": tf,
                    "strategy": "interval_long", "filter": None,
                    "threshold": None, "hold_L": 10,
                    "total_pnl": r["total_pnl"], "n_trades": r["n_trades"],
                    "win_rate": r["win_rate"], "sharpe": r["sharpe"],
                    "max_dd": r["max_dd"], "avg_bars_held": r["avg_bars_held"],
                    "fold_pnl": [], "fold_mean": 0, "fold_std": 0, "fold_sharpe": 0,
                })

    elapsed = time.time() - t0

    # Save
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    result = {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "elapsed": round(elapsed, 1),
        "runs": all_runs,
        "fold_summary": all_folds,
    }
    json_path = Path(OUTPUT_DIR) / f"results_{ts}.json"
    json_path.write_text(json.dumps(result, indent=2, default=str))
    trades_csv = Path(OUTPUT_DIR) / f"trades_{ts}.csv"
    if all_trades:
        pd.DataFrame(all_trades).to_csv(trades_csv, index=False)

    html = build_dashboard(result, all_trades,
                            datetime.now().strftime("%Y-%m-%d %H:%M"))
    dash_path = Path(OUTPUT_DIR) / "dashboard.html"
    dash_path.write_text(html, encoding="utf-8")

    # ---- Summary ----
    print(f"\n{C.CYAN}{'='*100}{C.RESET}")
    print(f"{C.BOLD}{C.GREEN}  BACKTEST v2 COMPLETE{C.RESET}  ({elapsed:.1f}s)")
    print(f"{C.CYAN}{'='*100}{C.RESET}\n")
    print(f"  Report:    {json_path}")
    print(f"  Trades:    {trades_csv}")
    print(f"  Dashboard: {dash_path}\n")

    # Top 10 by Sharpe
    runs_sorted = sorted(all_runs, key=lambda r: -(r.get("sharpe") or 0))[:10]
    print(f"{C.BOLD}{C.CYAN}  TOP 10 BY SHARPE{C.RESET}")
    print(f"  {'instrument':<14} {'tf':<5} {'strategy':<18} {'thr/f':<10} {'P&L':>10} {'sharpe':>8} {'trades':>7}")
    print(f"  {'-'*14} {'-'*5} {'-'*18} {'-'*10} {'-'*10} {'-'*8} {'-'*7}")
    for r in runs_sorted:
        thr_f = f"{r.get('threshold', '-')}/{r.get('filter', '-')}" if r.get("threshold") else "-"
        print(f"  {r['instrument']:<14} {r['timeframe']:<5} {r['strategy']:<18} {thr_f:<10} "
              f"{r['total_pnl']:>+10.1f} {r['sharpe']:>+8.3f} {r['n_trades']:>7}")

    return dash_path, result, all_trades


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fast", action="store_true")
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()

    dash_path, _, _ = run_backtest(fast=args.fast)

    if args.open:
        try:
            webbrowser.open(f"file:///{str(dash_path).replace(chr(92), '/')}")
        except Exception as e:
            print(f"{C.YELLOW}Browser: {e}{C.RESET}")

    print(f"{C.DIM}Press Enter to exit...{C.RESET}")
    try: input()
    except: pass


if __name__ == "__main__":
    main()
"""
strategies_cv_fade.py — Same as strategies_cv.py but inverts every signal.

BUY  →  SELL  (open short)
CLOSE_LONG  →  CLOSE_SHORT
"""

import os
import sys
import json
import argparse
import numpy as np
import pandas as pd
from pathlib import Path
from datetime import datetime

STRATEGIES_ROOT = Path(r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement")
sys.path.insert(0, str(STRATEGIES_ROOT))

from strategies.scalping import ScalpingStrategy
from strategies.scalping_rsi_vwma import ScalpingStrategyRSI_VWMA
from strategies.scalping_dmi_macd import ScalpingStrategyDMI_MACD
from strategies.scalping_bb_macd_tm import ScalpingStrategyBB_MACD_TM
from strategies.scalping_hma_stoch import ScalpingStrategyHMA_Stoch
from strategies.scalping_vwap_stochrsi import ScalpingStrategyVWAP_StochRSI
from strategies.trend_aroon_rsi_sma import TrendStrategyAroonRSI_SMA
from strategies.trend_following import TrendFollowingStrategy
from strategies.trend_following_adx import TrendFollowingADX
from strategies.trend_pmax_nsm import TrendStrategyPMax_NSM
from strategies.trend_vwma_sott import TrendStrategyVWMA_SOTT


# ==================================================================
# CONFIG
# ==================================================================
OHLC_DIR   = Path(r"C:\Users\PC\GenomeX\LabX\Fourrier\ohlc_clean")
NEW_DIR = Path(r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\data\clean")           # <-- adjust to where your CSVs live
OUT_DIR    = Path(r"C:\Users\PC\GenomeX\LabX\Fourrier\cv_results_fade")
OUT_DIR.mkdir(parents=True, exist_ok=True)

K_WINDOWS          = 3
MIN_BARS_PER_WIN   = 500
SLIPPAGE           = 0.5
DEFAULT_SPREAD     = 1.5

INSTRUMENT_SPREADS = {
    "BreakX 600": 1.30, "BreakX 1200": 0.74, "BreakX 1800": 0.44,
    "GainX 400": 0.80, "GainX 800": 0.90, "GainX 999": 0.96,
    "PainX 600": 0.80, "FiboX": 2.00, "PlusX 1": 2.00, "QuadX": 2.00,
    "FlipX 1": 1.00, "FlipX 2": 1.00, "FlipX 3": 1.00, "FlipX 4": 1.00,
    "FX Vol 20": 1.50, "FX Vol 40": 1.50, "FX Vol 60": 1.50,
    "FX Vol 80": 1.50, "FX Vol 99": 1.50,
    "SFX Vol 20": 1.50, "SFX Vol 40": 1.50, "SFX Vol 60": 1.50,
    "TrendX 600": 1.20, "TrendX 1200": 1.20,
}

STRATEGIES = {
    "scalping_meanrev":    (ScalpingStrategy, {}),
    "rsi_vwma":            (ScalpingStrategyRSI_VWMA, {}),
    "dmi_macd":            (ScalpingStrategyDMI_MACD, {}),
    "bb_macd_tm":          (ScalpingStrategyBB_MACD_TM, {}),
    "hma_stoch":           (ScalpingStrategyHMA_Stoch, {}),
    "vwap_stochrsi":       (ScalpingStrategyVWAP_StochRSI, {}),
    "aroon_rsi_sma":       (TrendStrategyAroonRSI_SMA, {}),
    "trend_following":     (TrendFollowingStrategy, {}),
    "trend_adx":           (TrendFollowingADX, {}),
    "pmax_nsm":            (TrendStrategyPMax_NSM, {}),
    "vwma_sott":           (TrendStrategyVWMA_SOTT, {}),
}


# ==================================================================
# LOADING (same as original)
# ==================================================================
def load_clean_parquet(path):
    df = pd.read_parquet(path)
    if "time" not in df.columns:
        return None
    df = df.sort_values("time").reset_index(drop=True)
    ren = {}
    for src, dst in [("open","Open"),("high","High"),("low","Low"),("close","Close")]:
        if src in df.columns:
            ren[src] = dst
    df = df.rename(columns=ren)
    if "Volume" not in df.columns:
        df["Volume"] = 1.0
    return df


def load_mt5_csv(path):
    head = pd.read_csv(path, nrows=2)
    cols_l = [c.strip().lower() for c in head.columns]

    time_col = None
    for cand in ["time", "date", "datetime", "timestamp", "<date>", "<time>"]:
        if cand in cols_l:
            time_col = head.columns[cols_l.index(cand)]
            break
    if time_col is None:
        return None

    ohlc = {}
    for f, cands in {
        "Open":  ["open", "<open>"],
        "High":  ["high", "<high>"],
        "Low":   ["low",  "<low>"],
        "Close": ["close", "<close>"],
    }.items():
        for c in cands:
            if c in cols_l:
                ohlc[f] = head.columns[cols_l.index(c)]
                break
    if len(ohlc) < 4:
        return None

    usecols = [time_col] + list(ohlc.values())
    df = pd.read_csv(path, usecols=usecols)
    df = df.rename(columns={v: k for k, v in ohlc.items()})
    df["time"] = pd.to_datetime(df[time_col], errors="coerce")
    df = df.dropna(subset=["time", "Close"]).sort_values("time").reset_index(drop=True)
    if "Volume" not in df.columns:
        df["Volume"] = 1.0
    return df[["time", "Open", "High", "Low", "Close", "Volume"]]


def discover_sources():
    sources = []
    if OHLC_DIR.exists():
        for p in sorted(OHLC_DIR.glob("*.parquet")):
            stem = p.stem
            tf = "?"
            for sfx in ["_1M", "_5M", "_15M"]:
                if stem.endswith(sfx):
                    tf = sfx[1:]
                    stem = stem[:-len(sfx)]
                    break
            name = stem.replace("Ticks_", "").strip()
            df = load_clean_parquet(p)
            if df is not None and len(df) >= MIN_BARS_PER_WIN * K_WINDOWS:
                sources.append((name, tf, df))

    if NEW_DIR.exists():
        for p in sorted(NEW_DIR.glob("*.csv")):
            stem = p.stem
            tf = "?"
            for sfx in ["PERIOD_M1", "PERIOD_M5", "PERIOD_M15"]:
                if sfx in stem:
                    tf = sfx.replace("PERIOD_", "")
                    stem = stem.replace("_" + sfx + "_data", "")
                    break
            name = stem.replace("_", " ").strip()
            df = load_mt5_csv(p)
            if df is not None and len(df) >= MIN_BARS_PER_WIN * K_WINDOWS:
                sources.append((name, tf, df))
    return sources


# ==================================================================
# EXECUTION — with FADE flag
# ==================================================================
def execute_window(df_win, strategy_instance, spread, slippage, fade=False):
    try:
        ind = strategy_instance.precompute_indicators(df_win)
    except Exception as e:
        return None, f"precompute error: {e}"

    close = df_win["Close"].values
    high = df_win["High"].values
    low = df_win["Low"].values
    n = len(df_win)

    atr_arr = ind.get("atr", None)

    trades = []
    in_pos = False
    direction = 0
    entry = 0.0
    sl = 0.0
    tp = 0.0

    for i in range(n):
        try:
            sig = strategy_instance.generate_signal_with_indicators(df_win, ind, i)
        except Exception:
            continue

        action = sig.get("action", "HOLD")

        # ==========================================
        # APPLY FADE: invert every directional signal
        # ==========================================
        if fade:
            if action == "BUY":
                action = "SELL"
            elif action == "SELL":
                action = "BUY"
            elif action == "CLOSE_LONG":
                action = "CLOSE_SHORT"
            elif action == "CLOSE_SHORT":
                action = "CLOSE_LONG"

        # Manage open position
        if in_pos:
            hit = None
            if direction == 1:
                if high[i] >= tp: hit = tp
                elif low[i] <= sl: hit = sl
            else:
                if low[i] <= tp: hit = tp
                elif high[i] >= sl: hit = sl

            if hit is not None:
                gross = (hit - entry) * direction
                cost = (spread + slippage * 2)
                trades.append(gross - cost)
                in_pos = False
                continue

            # Close signal (direction-aware)
            close_now = False
            if direction == 1 and action == "CLOSE_LONG":
                close_now = True
            elif direction == -1 and action == "CLOSE_SHORT":
                close_now = True

            if close_now:
                gross = (close[i] - entry) * direction
                cost = (spread + slippage * 2)
                trades.append(gross - cost)
                in_pos = False
                continue

        # Open position
        if not in_pos and action in ("BUY", "SELL"):
            new_dir = 1 if action == "BUY" else -1
            entry = sig.get("entry", close[i])
            a = atr_arr[i] if atr_arr is not None else 1.0
            if not np.isfinite(a) or a <= 0:
                a = 1.0

            if new_dir == 1:
                sl = sig.get("stop_loss", entry - 1.5 * a)
                tp = sig.get("take_profit", entry + 2.0 * a)
            else:
                sl = sig.get("stop_loss", entry + 1.5 * a)
                tp = sig.get("take_profit", entry - 2.0 * a)

            direction = new_dir
            in_pos = True

    if in_pos:
        gross = (close[-1] - entry) * direction
        cost = (spread + slippage * 2)
        trades.append(gross - cost)

    return trades, None


def run_cv_on_source(name, tf, df, k_windows, spread, fade=False):
    results = {}
    n = len(df)
    bounds = np.linspace(0, n, k_windows + 1).astype(int)

    for sname, (cls, params) in STRATEGIES.items():
        per_window = []
        for k in range(k_windows):
            a, b = bounds[k], bounds[k + 1]
            win = df.iloc[a:b].reset_index(drop=True)
            if len(win) < MIN_BARS_PER_WIN:
                continue
            try:
                strat = cls(**params)
            except Exception as e:
                per_window.append({"error": f"init error: {e}"})
                continue
            trades, err = execute_window(win, strat, spread, SLIPPAGE, fade=fade)
            if err is not None or trades is None:
                per_window.append({"error": err, "bars": len(win), "trades": 0})
                continue
            pnls = np.array(trades) if trades else np.array([])
            per_window.append({
                "bars": len(win),
                "trades": int(len(pnls)),
                "total_pnl": float(pnls.sum()) if len(pnls) else 0.0,
                "sharpe": float(pnls.mean() / (pnls.std() + 1e-10)) if len(pnls) > 1 else 0.0,
                "win_rate": float((pnls > 0).mean()) if len(pnls) else 0.0,
            })

        valid = [w for w in per_window if "error" not in w]
        if not valid:
            results[sname] = {"error": "all windows failed", "windows": per_window}
            continue

        sharpes = [w["sharpe"] for w in valid]
        pnls = [w["total_pnl"] for w in valid]
        positives = sum(1 for s in sharpes if s > 0)

        results[sname] = {
            "windows": per_window,
            "n_windows": len(valid),
            "positive_windows": positives,
            "consistency": positives / len(valid),
            "mean_sharpe": float(np.mean(sharpes)),
            "std_sharpe": float(np.std(sharpes)),
            "total_pnl": float(sum(pnls)),
            "total_trades": int(sum(w["trades"] for w in valid)),
        }
    return results


# ==================================================================
# MAIN
# ==================================================================
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--k", type=int, default=K_WINDOWS)
    parser.add_argument("--filter", type=str, default=None)
    parser.add_argument("--strategy", type=str, default=None)
    args = parser.parse_args()

    print("=" * 100)
    print(f"FADE Cross-Validation  |  K={args.k}  |  ALL SIGNALS INVERTED")
    print("=" * 100)

    sources = discover_sources()
    print(f"\nDiscovered {len(sources)} data sources\n")

    all_results = []
    for name, tf, df in sources:
        if args.filter and args.filter.lower() not in name.lower():
            continue
        spread = INSTRUMENT_SPREADS.get(name, DEFAULT_SPREAD)
        print(f"\n{name} [{tf}]  ({len(df):,} bars, spread={spread})")
        res = run_cv_on_source(name, tf, df, args.k, spread, fade=True)

        for sname, r in res.items():
            if args.strategy and args.strategy.lower() not in sname.lower():
                continue
            if "error" in r:
                print(f"  {sname:<18} ERROR: {r['error']}")
                continue
            s = r
            flag = ""
            if s["consistency"] >= 0.67 and s["mean_sharpe"] > 0.1:
                flag = " <-- FADE WORKS"
            print(f"  {sname:<18} cons {s['positive_windows']}/{s['n_windows']}  "
                  f"mean_sh {s['mean_sharpe']:>+6.3f}  "
                  f"std_sh {s['std_sharpe']:>5.3f}  "
                  f"pnl {s['total_pnl']:>+10.1f}  "
                  f"trades {s['total_trades']:>4}{flag}")
            all_results.append({
                "instrument": name, "tf": tf, "strategy": sname,
                "summary": {
                    "consistency": s["consistency"],
                    "mean_sharpe": s["mean_sharpe"],
                    "std_sharpe": s["std_sharpe"],
                    "total_pnl": s["total_pnl"],
                    "total_trades": s["total_trades"],
                },
                "windows": r["windows"],
            })

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = OUT_DIR / f"cv_fade_{ts}.json"
    out.write_text(json.dumps({
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "k_windows": args.k,
        "fade": True,
        "results": all_results,
    }, indent=2), encoding="utf-8")

    print("\n" + "=" * 100)
    print("TOP 25 FADE RESULTS BY (consistency × mean_sharpe)")
    print("=" * 100)
    print(f"\n{'instrument':<32} {'TF':<4} {'strategy':<18} "
          f"{'cons':<6} {'mean_sh':<9} {'std_sh':<8} {'pnl':<11} {'trades':<7}")
    print("-" * 100)
    def score(r):
        s = r["summary"]
        return s["consistency"] * max(0.0, s["mean_sharpe"])
    for r in sorted(all_results, key=score, reverse=True)[:25]:
        s = r["summary"]
        print(f"{r['instrument'][:30]:<32} {r['tf']:<4} {r['strategy']:<18} "
              f"{s['consistency']:.2f}  "
              f"{s['mean_sharpe']:>+8.3f}  "
              f"{s['std_sharpe']:>6.3f}  "
              f"{s['total_pnl']:>+10.1f}  "
              f"{s['total_trades']:>5}")
    print(f"\nSaved: {out}")


if __name__ == "__main__":
    main()
"""
backtest_indicators.py
Run all 10 hand-crafted indicator strategies on every SyntX instrument.

Strategies:
  1. RSI + VWMA
  2. DMI Stochastic + MACD
  3. BB + MACD + Trend Magic
  4. HMA + Stochastic
  5. VWAP Bands + Stochastic RSI
  6. Aroon + RSI + SMA
  7. PMax + NSM
  8. VWMA + SOTT
  9. Trend Following (BB breakout)
  10. Trend ADX

Output:
  backtest_indicators/results_TIMESTAMP.json
  backtest_indicators/leaderboard.html
"""

import os, sys, json, time, warnings, webbrowser, argparse
from pathlib import Path
from datetime import datetime

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")


# ==================================================================
# CONFIG
# ==================================================================
DATASET_DIR  = r"C:\Users\PC\GenomeX\LabX\Fourrier\ohlc_clean"
OUTPUT_DIR   = r"C:\Users\PC\GenomeX\LabX\Fourrier\backtest_indicators"
BROKER_SPECS = r"C:\Users\PC\GenomeX\LabX\Fourrier\broker_specs_cache.json"
os.makedirs(OUTPUT_DIR, exist_ok=True)

SLIPPAGE = 0.5
TP_ATR_MULT = 2.0
SL_ATR_MULT = 1.5


# ==================================================================
# ANSI
# ==================================================================
class C:
    RESET="\033[0m"; BOLD="\033[1m"; DIM="\033[2m"
    RED="\033[91m"; GREEN="\033[92m"; YELLOW="\033[93m"
    CYAN="\033[96m"; MAGENTA="\033[95m"


def clear():
    try: os.system("cls" if os.name == "nt" else "clear")
    except: pass


def splash():
    clear()
    print(C.CYAN + """
    ██╗███╗   ██╗██████╗ ██╗ ██████╗
    ██║████╗  ██║██╔══██╗██║██╔════╝
    ██║██╔██╗ ██║██║  ██║██║██║  ███╗
    ██║██║╚██╗██║██║  ██║██║██║   ██║
    ██║██║ ╚████║██████╔╝██║╚██████╔╝
    ╚═╝╚═╝  ╚═══╝╚═════╝ ╚═╝ ╚═════╝
    """ + C.RESET)
    print(f"{C.DIM}    Track B — 10 Hand-crafted strategies on all instruments{C.RESET}\n")
    time.sleep(0.3)


# ==================================================================
# UTILS
# ==================================================================
def load_broker_specs():
    p = Path(BROKER_SPECS)
    return json.loads(p.read_text()) if p.exists() else {}


def get_spread(key, specs):
    """Best-effort spread lookup from broker specs."""
    if key in specs:
        return specs[key].get("spread_current", 100) * 0.01

    # Match family-param
    parts = key.replace("Ticks_", "").split("_")
    family = parts[0]
    param = parts[1] if len(parts) >= 2 and parts[1].isdigit() else None

    for k, spec in specs.items():
        if family.lower() in k.lower():
            if param is None or param in k:
                return spec.get("spread_current", 100) * 0.01
    return 1.5   # neutral fallback


def list_parquets():
    return sorted(Path(DATASET_DIR).glob("*.parquet"))


# ==================================================================
# INDICATOR PRECOMPUTE
# ==================================================================
def precompute_indicators(df):
    close = df["close"].values.astype(float)
    high  = df["high"].values.astype(float)
    low   = df["low"].values.astype(float)
    if "tick_count" in df.columns:
        volume = df["tick_count"].values.astype(float)
        volume = np.where(volume <= 0, 1.0, volume)
    else:
        volume = np.ones(len(df), dtype=float)

    n = len(df)

    # --- ATR ---
    tr = np.zeros(n)
    if n > 1:
        tr[1:] = np.maximum(
            high[1:] - low[1:],
            np.maximum(np.abs(high[1:] - close[:-1]),
                       np.abs(low[1:] - close[:-1]))
        )
    atr = pd.Series(tr).rolling(14, min_periods=1).mean().values

    # --- Moving averages ---
    sma_10  = pd.Series(close).rolling(10).mean().values
    sma_12  = pd.Series(close).rolling(12).mean().values
    sma_30  = pd.Series(close).rolling(30).mean().values
    sma_200 = pd.Series(close).rolling(200).mean().values
    sma_500 = pd.Series(close).rolling(500).mean().values
    ema_12  = pd.Series(close).ewm(span=12, adjust=False).mean().values
    ema_26  = pd.Series(close).ewm(span=26, adjust=False).mean().values
    ema_20  = pd.Series(close).ewm(span=20, adjust=False).mean().values

    # --- RSI 14 / RSI 9 ---
    delta = pd.Series(close).diff()
    gain = delta.where(delta > 0, 0).rolling(14).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi_14 = (100 - 100 / (1 + rs)).fillna(50).values

    gain9 = delta.where(delta > 0, 0).rolling(9).mean()
    loss9 = (-delta.where(delta < 0, 0)).rolling(9).mean()
    rs9 = gain9 / loss9.replace(0, np.nan)
    rsi_9 = (100 - 100 / (1 + rs9)).fillna(50).values

    # --- VWMA of RSI(9) ---
    def vwma(x, v, w):
        vol_sum = pd.Series(v).rolling(w, min_periods=1).sum().values
        xw_sum = pd.Series(x * v).rolling(w, min_periods=1).sum().values
        return np.where(vol_sum > 0, xw_sum / vol_sum, x)

    vwma_rsi = vwma(rsi_9, volume, 20)

    # --- MACD ---
    macd_line = ema_12 - ema_26
    signal_line = pd.Series(macd_line).ewm(span=9, adjust=False).mean().values
    macd_hist = macd_line - signal_line

    # --- Bollinger on MACD ---
    macd_sma = pd.Series(macd_line).rolling(20).mean().values
    macd_std = pd.Series(macd_line).rolling(20).std().values
    macd_upper = macd_sma + 2.0 * macd_std
    macd_lower = macd_sma - 2.0 * macd_std

    # --- Trend Magic = EMA(20) ---
    tm_line = ema_20

    # --- ADX / DMI ---
    plus_dm = np.zeros(n)
    minus_dm = np.zeros(n)
    if n > 1:
        up = high[1:] - high[:-1]
        down = low[:-1] - low[1:]
        plus_dm[1:] = np.where((up > down) & (up > 0), up, 0)
        minus_dm[1:] = np.where((down > up) & (down > 0), down, 0)

    tr_s = pd.Series(tr).rolling(14, min_periods=1).mean().values
    plus_s = pd.Series(plus_dm).rolling(14, min_periods=1).mean().values
    minus_s = pd.Series(minus_dm).rolling(14, min_periods=1).mean().values
    plus_di = 100 * plus_s / (tr_s + 1e-10)
    minus_di = 100 * minus_s / (tr_s + 1e-10)
    dx = 100 * np.abs(plus_di - minus_di) / (plus_di + minus_di + 1e-10)
    adx = pd.Series(dx).rolling(14, min_periods=1).mean().values

    # ADX stochastic
    adx_stoch = np.zeros(n)
    for i in range(14, n):
        w = adx[i-14:i+1]
        rng = np.max(w) - np.min(w)
        if rng > 0:
            adx_stoch[i] = (adx[i] - np.min(w)) / rng * 100

    # --- HMA(30) ---
    def wma(x, p):
        return pd.Series(x).rolling(p).apply(
            lambda s: np.sum(s * np.arange(1, len(s)+1)) / (len(s)*(len(s)+1)/2),
            raw=True
        ).values

    wma_half = wma(close, 15)
    wma_full = wma(close, 30)
    raw_hma = 2 * wma_half - wma_full
    hma = wma(raw_hma, 5)

    # --- Stochastic(14,3,3) ---
    hh = pd.Series(high).rolling(14).max().values
    ll = pd.Series(low).rolling(14).min().values
    k_raw = 100 * (close - ll) / (hh - ll + 1e-10)
    k_smooth = pd.Series(k_raw).rolling(3).mean().values
    d_smooth = pd.Series(k_smooth).rolling(3).mean().values

    # --- Stoch RSI ---
    rsi_min = pd.Series(rsi_14).rolling(14).min().values
    rsi_max = pd.Series(rsi_14).rolling(14).max().values
    stoch_rsi_raw = 100 * (rsi_14 - rsi_min) / (rsi_max - rsi_min + 1e-10)
    stoch_rsi_k = pd.Series(stoch_rsi_raw).rolling(3).mean().values
    stoch_rsi_d = pd.Series(stoch_rsi_k).rolling(3).mean().values

    # --- VWAP (rolling 500) ---
    typical = (high + low + close) / 3.0
    cum_vol = pd.Series(volume).rolling(500, min_periods=1).sum().values
    cum_tp_vol = pd.Series(typical * volume).rolling(500, min_periods=1).sum().values
    vwap = cum_tp_vol / (cum_vol + 1e-10)
    dev = typical - vwap
    dev_std = pd.Series(dev).rolling(100).std().fillna(0).values
    vwap_upper = vwap + 1.5 * dev_std
    vwap_lower = vwap - 1.5 * dev_std

    # --- Aroon(14) ---
    aroon_up = np.zeros(n)
    aroon_down = np.zeros(n)
    for i in range(14, n):
        wh = high[i-14:i+1]
        wl = low[i-14:i+1]
        since_high = 14 - int(np.argmax(wh))
        since_low = 14 - int(np.argmin(wl))
        aroon_up[i] = (14 - since_high) / 14 * 100
        aroon_down[i] = (14 - since_low) / 14 * 100

    # --- VWMA(8), VWMA(30) ---
    vwma_8  = vwma(close, volume, 8)
    vwma_30 = vwma(close, volume, 30)

    return {
        "close": close, "high": high, "low": low, "volume": volume, "n": n,
        "atr": atr,
        "sma_10": sma_10, "sma_12": sma_12, "sma_30": sma_30,
        "sma_200": sma_200, "sma_500": sma_500,
        "rsi_14": rsi_14, "rsi_9": rsi_9, "vwma_rsi": vwma_rsi,
        "macd_line": macd_line, "signal_line": signal_line,
        "macd_hist": macd_hist,
        "macd_upper": macd_upper, "macd_lower": macd_lower,
        "tm_line": tm_line,
        "adx": adx, "adx_stoch": adx_stoch,
        "hma": hma,
        "k_smooth": k_smooth, "d_smooth": d_smooth,
        "stoch_rsi_k": stoch_rsi_k, "stoch_rsi_d": stoch_rsi_d,
        "vwap": vwap, "vwap_upper": vwap_upper, "vwap_lower": vwap_lower,
        "aroon_up": aroon_up, "aroon_down": aroon_down,
        "vwma_8": vwma_8, "vwma_30": vwma_30,
    }


# ==================================================================
# STRATEGY SIGNAL GENERATORS
# ==================================================================
def strat_rsi_vwma(ind):
    n = ind["n"]; sig = np.zeros(n, dtype=int)
    rsi, vwma, s200, s12, close = (ind["rsi_9"], ind["vwma_rsi"],
                                    ind["sma_200"], ind["sma_12"], ind["close"])
    for i in range(1, n):
        if np.isnan(s200[i]) or np.isnan(s12[i]): continue
        if close[i] > s200[i] and rsi[i-1] <= vwma[i-1] and rsi[i] > vwma[i] and close[i] > s12[i]:
            sig[i] = 1
        elif close[i] < s12[i] or (rsi[i-1] >= vwma[i-1] and rsi[i] < vwma[i]):
            sig[i] = -1
    return sig


def strat_dmi_macd(ind):
    n = ind["n"]; sig = np.zeros(n, dtype=int)
    adx_s, d_s, mh = ind["adx_stoch"], ind["d_smooth"], ind["macd_hist"]
    for i in range(1, n):
        if np.isnan(adx_s[i]) or np.isnan(d_s[i]): continue
        macd_green = (mh[i] > 0 and mh[i-1] <= 0) or (mh[i] > 0 and mh[i] > mh[i-1])
        dmi_buy = (adx_s[i] < 30 and adx_s[i] > adx_s[i-1]) or (d_s[i] < 30 and d_s[i] > d_s[i-1])
        if macd_green and dmi_buy:
            sig[i] = 1
        elif (mh[i] < 0 and mh[i-1] >= 0) or (mh[i] < 0 and mh[i] < mh[i-1]):
            sig[i] = -1
    return sig


def strat_bb_macd_tm(ind):
    n = ind["n"]; sig = np.zeros(n, dtype=int)
    macd, upper, lower, tm, close = (ind["macd_line"], ind["macd_upper"],
                                      ind["macd_lower"], ind["tm_line"], ind["close"])
    for i in range(1, n):
        if np.isnan(upper[i]) or np.isnan(lower[i]): continue
        macd_green = macd[i] > upper[i]
        tm_blue = close[i] > tm[i]
        buy = macd_green and tm_blue and close[i-1] <= tm[i-1] and close[i] > tm[i]
        sell = macd[i] < lower[i] or (close[i-1] >= tm[i-1] and close[i] < tm[i])
        if buy: sig[i] = 1
        elif sell: sig[i] = -1
    return sig


def strat_hma_stoch(ind):
    n = ind["n"]; sig = np.zeros(n, dtype=int)
    hma, k, d, close = ind["hma"], ind["k_smooth"], ind["d_smooth"], ind["close"]
    for i in range(1, n):
        if np.isnan(hma[i]) or np.isnan(k[i]) or np.isnan(d[i]): continue
        stoch_buy = k[i-1] <= d[i-1] and k[i] > d[i] and k[i] < 50 and d[i] < 50
        hma_buy = close[i] > hma[i] and close[i-1] <= hma[i-1]
        if stoch_buy and hma_buy:
            sig[i] = 1
        elif close[i] < hma[i] and close[i-1] >= hma[i-1]:
            sig[i] = -1
    return sig


def strat_vwap_stochrsi(ind):
    n = ind["n"]; sig = np.zeros(n, dtype=int)
    close, low, high = ind["close"], ind["low"], ind["high"]
    s500, vl, vu = ind["sma_500"], ind["vwap_lower"], ind["vwap_upper"]
    k = ind["stoch_rsi_k"]
    for i in range(1, n):
        if np.isnan(s500[i]) or np.isnan(vl[i]) or np.isnan(k[i]): continue
        if close[i] > s500[i] and low[i] <= vl[i] and k[i-1] <= 30 and k[i] > 30:
            sig[i] = 1
        elif (k[i-1] >= 70 and k[i] < 70) or high[i] >= vu[i]:
            sig[i] = -1
    return sig


def strat_aroon_rsi_sma(ind):
    n = ind["n"]; sig = np.zeros(n, dtype=int)
    rsi, sma, au, ad, close = (ind["rsi_14"], ind["sma_10"],
                                ind["aroon_up"], ind["aroon_down"], ind["close"])
    for i in range(1, n):
        if np.isnan(rsi[i]) or np.isnan(sma[i]): continue
        if (rsi[i-1] <= 50 and rsi[i] > 50
            and close[i] > sma[i]
            and au[i-1] <= ad[i-1] and au[i] > ad[i]):
            sig[i] = 1
        elif ((close[i-1] >= sma[i-1] and close[i] < sma[i])
              or (au[i-1] >= 80 and au[i] < 80)):
            sig[i] = -1
    return sig


def strat_pmax_nsm(ind):
    n = ind["n"]; sig = np.zeros(n, dtype=int)
    close, tm, atr, mh = ind["close"], ind["tm_line"], ind["atr"], ind["macd_hist"]
    for i in range(1, n):
        if np.isnan(tm[i]) or np.isnan(mh[i]): continue
        pmax_green = close[i] > tm[i] + 0.3 * atr[i]
        nsm_cross = mh[i-1] <= 0 and mh[i] > 0
        if pmax_green and nsm_cross:
            sig[i] = 1
        elif close[i] < tm[i] - 0.3 * atr[i] or (mh[i-1] >= 0 and mh[i] < 0):
            sig[i] = -1
    return sig


def strat_vwma_sott(ind):
    n = ind["n"]; sig = np.zeros(n, dtype=int)
    close, vf, vs, k = (ind["close"], ind["vwma_8"],
                         ind["vwma_30"], ind["k_smooth"])
    for i in range(1, n):
        if np.isnan(vf[i]) or np.isnan(vs[i]) or np.isnan(k[i]): continue
        cross_up = vf[i-1] <= vs[i-1] and vf[i] > vs[i]
        sott_up = k[i-1] <= 50 and k[i] > 50
        if (cross_up or sott_up) and close[i] > vs[i]:
            sig[i] = 1
        elif ((close[i-1] >= vs[i-1] and close[i] < vs[i])
              or (k[i-1] >= 50 and k[i] < 50)):
            sig[i] = -1
    return sig


def strat_trend_following(ind):
    n = ind["n"]; sig = np.zeros(n, dtype=int)
    close = ind["close"]
    sma = pd.Series(close).rolling(30).mean().values
    std = pd.Series(close).rolling(30).std().values
    upper = sma + 1.5 * std
    for i in range(30, n):
        if np.isnan(sma[i]) or np.isnan(upper[i]): continue
        if close[i] > upper[i]:
            sig[i] = 1
        elif close[i] < sma[i]:
            sig[i] = -1
    return sig


def strat_trend_adx(ind):
    n = ind["n"]; sig = np.zeros(n, dtype=int)
    adx, mf, ms = ind["adx"], ind["sma_10"], ind["sma_30"]
    for i in range(1, n):
        if np.isnan(adx[i]) or np.isnan(mf[i]) or np.isnan(ms[i]): continue
        if adx[i] > 25 and mf[i-1] <= ms[i-1] and mf[i] > ms[i]:
            sig[i] = 1
        elif adx[i] < 20 or (mf[i-1] >= ms[i-1] and mf[i] < ms[i]):
            sig[i] = -1
    return sig


STRATEGIES = {
    "rsi_vwma":         strat_rsi_vwma,
    "dmi_macd":         strat_dmi_macd,
    "bb_macd_tm":       strat_bb_macd_tm,
    "hma_stoch":        strat_hma_stoch,
    "vwap_stochrsi":    strat_vwap_stochrsi,
    "aroon_rsi_sma":    strat_aroon_rsi_sma,
    "pmax_nsm":         strat_pmax_nsm,
    "vwma_sott":        strat_vwma_sott,
    "trend_following":  strat_trend_following,
    "trend_adx":        strat_trend_adx,
}


# ==================================================================
# EXECUTION ENGINE (v6-plain style, LONG ONLY)
# ==================================================================
def _stats(trades, pnl_curve):
    total = float(pnl_curve[-1]) if len(pnl_curve) else 0.0
    n = len(trades)
    if n > 0:
        pnls = np.array([t["net"] for t in trades])
        win  = float(np.mean(pnls > 0))
        avg  = float(np.mean(pnls))
        std  = float(np.std(pnls))
        sharpe = float(avg / std) if std > 0 else 0.0
        hold = float(np.mean([t["bars_held"] for t in trades]))
    else:
        win = avg = std = sharpe = hold = 0.0

    rm = np.maximum.accumulate(pnl_curve) if len(pnl_curve) else np.array([0])
    dd = float(np.max(rm - pnl_curve)) if len(pnl_curve) else 0.0

    return {
        "total_pnl": total, "n_trades": n, "win_rate": win,
        "sharpe": sharpe, "max_dd": dd, "avg_bars_held": hold,
        "avg_trade": avg, "trades": trades,
    }


def execute_signals(df, signals, ind, spread, slip):
    n = len(df)
    if n < 10:
        return _stats([], np.zeros(1))

    opens = df["open"].values
    closes = df["close"].values
    times = df["time"].values if "time" in df.columns else np.arange(n)
    atr = ind["atr"]

    trades = []
    pnl_curve = np.zeros(n)
    in_pos = False
    entry_price = 0.0
    entry_idx = 0
    entry_time = None
    bars_held = 0
    tp_price = 0.0
    sl_price = 0.0

    def close_trade(idx, price, reason):
        nonlocal in_pos, entry_price, entry_idx, entry_time, bars_held, tp_price, sl_price
        if not in_pos: return
        gross = price - entry_price
        cost = (spread / 2 + slip) * 2
        net = gross - cost
        trades.append({
            "entry_time": str(entry_time),
            "exit_time": str(times[idx]),
            "entry_price": float(entry_price),
            "exit_price": float(price),
            "bars_held": int(bars_held),
            "gross": float(gross), "cost": float(cost),
            "net": float(net), "exit_reason": reason,
        })
        pnl_curve[idx] = pnl_curve[idx-1] + net
        in_pos = False
        bars_held = 0

    for i in range(1, n):
        sig = signals[i-1]

        if in_pos:
            bars_held += 1
            exit_open = opens[i]
            if exit_open >= tp_price:
                close_trade(i, exit_open, "take_profit"); continue
            if exit_open <= sl_price:
                close_trade(i, exit_open, "stop_loss"); continue
            if sig == -1:
                close_trade(i, opens[i], "signal_flip"); continue

        if not in_pos and sig == 1:
            atr_val = atr[i]
            if not np.isfinite(atr_val) or atr_val <= 0:
                atr_val = max(0.01, np.std(closes[max(0, i-20):i+1]))
            entry_price = opens[i]
            tp_price = entry_price + TP_ATR_MULT * atr_val
            sl_price = entry_price - SL_ATR_MULT * atr_val
            entry_idx = i
            entry_time = times[i]
            bars_held = 0
            in_pos = True

        if in_pos:
            pnl_curve[i] = pnl_curve[i-1] + (closes[i] - closes[i-1])
        else:
            pnl_curve[i] = pnl_curve[i-1] if i > 0 else 0

    if in_pos:
        close_trade(n-1, closes[-1], "end_of_data")

    return _stats(trades, pnl_curve)


# ==================================================================
# LEADERBOARD HTML
# ==================================================================
def build_leaderboard_html(runs, gen_time):
    R = json.dumps(runs, default=str)
    G = gen_time
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Indicator Leaderboard</title>
<style>
* {{ box-sizing: border-box; }}
html, body {{ margin:0; background:#05070d; color:#e6eefc;
  font-family:'JetBrains Mono',Consolas,monospace; }}
body.light {{ background:#f5f7fb; color:#0a0e17; }}
.container {{ max-width:1700px; margin:0 auto; padding:30px 24px 80px; }}
h1 {{ text-align:center; font-size:2.4em;
  background:linear-gradient(90deg,#00ffe1,#00b3ff,#ff00e5,#00ffe1);
  background-size:300% auto;
  -webkit-background-clip:text; -webkit-text-fill-color:transparent;
  animation:shine 6s linear infinite; margin:30px 0; }}
@keyframes shine {{ to {{ background-position:300% center; }} }}
.pills {{ display:flex; justify-content:center; gap:14px;
  margin:20px 0 30px; flex-wrap:wrap; }}
.pill {{ padding:8px 16px; border-radius:20px; font-size:0.85em;
  border:1px solid rgba(0,255,225,0.3);
  background:rgba(0,255,225,0.05); color:#00ffe1; }}
table {{ width:100%; border-collapse:collapse;
  background:rgba(10,18,30,0.6); border-radius:12px;
  overflow:hidden; border:1px solid rgba(0,179,255,0.2);
  font-size:0.82em; }}
body.light table {{ background:rgba(255,255,255,0.9); }}
th {{ background:rgba(0,179,255,0.15); padding:11px 10px;
  text-align:left; color:#00b3ff; text-transform:uppercase;
  font-size:0.72em; letter-spacing:1.4px; cursor:pointer; }}
th:hover {{ background:rgba(0,179,255,0.3); }}
td {{ padding:9px 10px; border-bottom:1px solid rgba(0,179,255,0.1);
  font-variant-numeric:tabular-nums; }}
tr:hover {{ background:rgba(0,255,225,0.05); }}
.pos {{ color:#00ff7f; font-weight:700; }}
.neg {{ color:#ff4560; font-weight:700; }}
.tag {{ padding:3px 8px; border-radius:10px;
  font-size:0.72em; font-weight:700; }}
.t-best {{ background:rgba(0,255,127,0.2); color:#00ff7f; }}
.t-ok {{ background:rgba(0,179,255,0.15); color:#00b3ff; }}
.t-bad {{ background:rgba(255,69,96,0.15); color:#ff4560; }}
.toggle {{ position:fixed; top:20px; right:20px;
  background:rgba(10,18,30,0.9);
  border:1px solid rgba(0,255,225,0.4);
  padding:10px 16px; border-radius:20px;
  color:#00ffe1; cursor:pointer; }}
</style></head>
<body>
<div class="toggle" onclick="toggleTheme()">◐</div>
<div class="container">
  <h1>INDICATOR STRATEGY LEADERBOARD</h1>
  <div class="pills">
    <div class="pill" id="p-count">Runs: —</div>
    <div class="pill" id="p-best">Best Sharpe: —</div>
    <div class="pill" id="p-time">Generated: {G}</div>
  </div>
  <table><thead><tr>
    <th onclick="sortBy('instrument')">Instrument</th>
    <th onclick="sortBy('strategy')">Strategy</th>
    <th onclick="sortBy('total_pnl')">P&L</th>
    <th onclick="sortBy('sharpe')">Sharpe</th>
    <th onclick="sortBy('win_rate')">Win %</th>
    <th onclick="sortBy('max_dd')">Max DD</th>
    <th onclick="sortBy('n_trades')">Trades</th>
    <th onclick="sortBy('avg_bars_held')">Bars</th>
  </tr></thead><tbody id="lb"></tbody></table>
</div>
<script>
const RUNS = {R};
let sortKey = 'sharpe', sortAsc = false;

function render() {{
  const sorted = RUNS.slice().sort((a, b) => {{
    let x = a[sortKey], y = b[sortKey];
    if (typeof x === 'string') x = x.toLowerCase();
    if (typeof y === 'string') y = y.toLowerCase();
    return sortAsc ? (x > y ? 1 : -1) : (x < y ? 1 : -1);
  }});

  document.getElementById('p-count').textContent =
    'Runs: ' + RUNS.length;

  const best = RUNS.reduce((a, b) => (a.sharpe > b.sharpe ? a : b), RUNS[0]);
  if (best) {{
    document.getElementById('p-best').textContent =
      'Best Sharpe: ' + best.sharpe.toFixed(3) +
      ' (' + best.instrument + ' / ' + best.strategy + ')';
  }}

  const lb = document.getElementById('lb');
  lb.innerHTML = '';
  sorted.forEach(r => {{
    const pnl = r.total_pnl || 0;
    const sh = r.sharpe || 0;
    const tag = sh > 0.5 ? 't-best' : (sh > 0.1 ? 't-ok' : 't-bad');
    lb.innerHTML += `<tr>
      <td>${{r.instrument}}</td>
      <td>${{r.strategy}}</td>
      <td class="${{pnl >= 0 ? 'pos' : 'neg'}}">${{pnl.toFixed(1)}}</td>
      <td><span class="tag ${{tag}}">${{sh.toFixed(3)}}</span></td>
      <td>${{(r.win_rate * 100).toFixed(1)}}%</td>
      <td class="neg">${{r.max_dd.toFixed(1)}}</td>
      <td>${{r.n_trades}}</td>
      <td>${{r.avg_bars_held.toFixed(1)}}</td>
    </tr>`;
  }});
}}

function sortBy(key) {{
  if (sortKey === key) sortAsc = !sortAsc;
  else {{ sortKey = key; sortAsc = false; }}
  render();
}}

function toggleTheme() {{
  document.body.classList.toggle('light');
}}

render();
</script>
</body></html>"""


# ==================================================================
# MAIN
# ==================================================================
def run(filter_key=None):
    splash()
    specs = load_broker_specs()
    parquets = list_parquets()

    if filter_key:
        parquets = [p for p in parquets if filter_key.lower() in p.name.lower()]

    print(f"  Found {len(parquets)} parquets")
    print(f"  Running {len(STRATEGIES)} strategies per parquet\n")

    all_runs = []
    t0 = time.time()

    for pq in parquets:
        # Skip the huge FiboX/PlusX/QuadX 415-day files — they take too long.
        # We'll get to them once the smaller ones are done.
        try:
            df = pd.read_parquet(pq)
        except Exception as e:
            print(f"  Skipping {pq.name}: {e}")
            continue

        if len(df) < 200:
            continue

        key = pq.stem.replace("Ticks_", "").replace("_to_", " → ")
        instrument_name = pq.stem.replace("Ticks_", "")
        spread = get_spread(instrument_name, specs)

        print(f"  {C.BOLD}{pq.name}{C.RESET}")
        print(f"    {len(df):,} bars, spread {spread:.2f}")

        # Precompute once per parquet
        try:
            ind = precompute_indicators(df)
        except Exception as e:
            print(f"    {C.RED}Indicator error: {e}{C.RESET}")
            continue

        for sname, sfunc in STRATEGIES.items():
            try:
                sig = sfunc(ind)
                if sig.sum() == 0:
                    continue
                result = execute_signals(df, sig, ind, spread, SLIPPAGE)
                all_runs.append({
                    "instrument": key,
                    "strategy": sname,
                    "total_pnl": result["total_pnl"],
                    "n_trades": result["n_trades"],
                    "win_rate": result["win_rate"],
                    "sharpe": result["sharpe"],
                    "max_dd": result["max_dd"],
                    "avg_bars_held": result["avg_bars_held"],
                })
                col = C.GREEN if result["total_pnl"] > 0 else C.RED
                print(f"      {sname:<18} "
                      f"{col}{result['total_pnl']:>+8.1f}{C.RESET}  "
                      f"sharpe {result['sharpe']:+.3f}  "
                      f"trades {result['n_trades']}")
            except Exception as e:
                print(f"      {sname:<18} {C.RED}ERR: {e}{C.RESET}")

    elapsed = time.time() - t0

    # Save
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = Path(OUTPUT_DIR) / f"results_{ts}.json"
    json_path.write_text(
        json.dumps({
            "generated_at": datetime.utcnow().isoformat() + "Z",
            "elapsed": round(elapsed, 1),
            "n_runs": len(all_runs),
            "runs": all_runs,
        }, indent=2, default=str),
        encoding="utf-8",
    )

    html = build_leaderboard_html(all_runs, datetime.now().strftime("%Y-%m-%d %H:%M"))
    dash_path = Path(OUTPUT_DIR) / "leaderboard.html"
    dash_path.write_text(html, encoding="utf-8")

    # Console summary
    print(f"\n{C.CYAN}{'='*100}{C.RESET}")
    print(f"{C.BOLD}{C.GREEN}  INDICATOR BACKTEST COMPLETE{C.RESET}  ({elapsed:.1f}s)")
    print(f"{C.CYAN}{'='*100}{C.RESET}\n")

    top = sorted(all_runs, key=lambda r: -r["sharpe"])[:15]
    print(f"  {C.BOLD}TOP 15 BY SHARPE{C.RESET}")
    print(f"  {'instrument':<45} {'strategy':<18} {'P&L':>10} "
          f"{'sharpe':>8} {'win%':>7} {'trades':>7}{C.RESET}")
    print(f"  {'-'*45} {'-'*18} {'-'*10} {'-'*8} {'-'*7} {'-'*7}")

    for r in top:
        pnl_col = C.GREEN if r["total_pnl"] > 0 else C.RED
        sh_col = C.GREEN if r["sharpe"] > 0.3 else (
                 C.YELLOW if r["sharpe"] > 0 else C.RED)
        print(f"  {r['instrument'][:43]:<45} {r['strategy']:<18} "
              f"{pnl_col}{r['total_pnl']:>+10.1f}{C.RESET} "
              f"{sh_col}{r['sharpe']:>+8.3f}{C.RESET} "
              f"{r['win_rate']*100:>6.1f}% {r['n_trades']:>7}")

    print(f"\n  Files:")
    print(f"    Report:    {json_path}")
    print(f"    Dashboard: {dash_path}")

    return dash_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--filter", type=str, default=None,
                        help="Only run on parquets matching substring")
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()

    dash = run(filter_key=args.filter)

    if args.open:
        try:
            webbrowser.open(f"file:///{str(dash).replace(chr(92), '/')}")
        except Exception:
            pass

    print(f"\n{C.DIM}Press Enter to exit...{C.RESET}")
    try: input()
    except: pass


if __name__ == "__main__":
    main()
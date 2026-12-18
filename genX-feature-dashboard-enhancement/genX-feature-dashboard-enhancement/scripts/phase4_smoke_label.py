"""
Smoke test for labeling.py.

Loads one cell, runs the primary strategy over it, labels the signals with
that cell's fold-0 multipliers, and prints the label distribution and a few
sample rows.

Matches walkforward_v3's data slicing: the walk-forward tails the last
--tail rows before calling make_folds, so fold 0's test_range [12000, 16000]
refers to rows 92000-96000 of the raw CSV, not rows 12000-16000. This script
replicates that tail so the windows line up.

One-position-at-a-time: after emitting a BUY/SELL, skip forward until the
simulator would have exited, then resume collecting. Mirrors the simulator's
"one trade at a time" rule.
"""

import os
import sys
import numpy as np
import pandas as pd

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from strategies.new.scalping_vol_breakout import ScalpingVolBreakout
from strategies.research.labeling import triple_barrier_labels, propose_max_hold_bars


SYMBOL = "SwitchX 1800"
TF = "M1"
DATA = f"data/clean/OHLC_{SYMBOL}_{TF}.csv"
TAIL = 20000  # must match walkforward_v3 --tail

FOLD0_PARAMS = {
    "channel_lookback": 23,
    "vol_period": 12,
    "vol_lookback": 151,
    "vol_percentile_threshold": 0.5862918172053208,
    "atr_period": 19,
    "stop_multiplier": 1.1064648367840006,
    "take_profit_multiplier": 2.449572511977707,
    "use_midline_exit": 1,
    "symbol": SYMBOL,
}

# Fold 0 test window, in the coordinate system of the TAILED dataframe.
TEST_START = 12000
TEST_END = 16000


def load_df(path):
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    df = pd.read_csv(path)
    df.columns = [c.strip() for c in df.columns]
    rename = {}
    for c in df.columns:
        lc = c.lower()
        if lc == "time":
            rename[c] = "Time"
        elif lc == "open":
            rename[c] = "Open"
        elif lc == "high":
            rename[c] = "High"
        elif lc == "low":
            rename[c] = "Low"
        elif lc == "close":
            rename[c] = "Close"
        elif lc == "tick_volume":
            rename[c] = "Volume"
    df = df.rename(columns=rename)
    if "Time" in df.columns:
        df = df.set_index("Time")
    return df


def collect_signals_one_at_a_time(strat, df, ind, start, end, max_hold_bars):
    signals = []
    blocked_until = -1
    warmup_skipped = 0
    broker_rejected = 0

    for i in range(start, min(end, len(df))):
        if i <= blocked_until:
            continue
        sig = strat.generate_signal_with_indicators(df, ind, i)
        action = sig.get("action")
        if action in ("BUY", "SELL"):
            signals.append({
                "signal_idx": i,
                "entry": sig["entry"],
                "action": action,
                "sl": sig["stop_loss"],
                "tp": sig["take_profit"],
            })
            exit_idx = _simulate_exit_idx(
                df, i, sig["entry"], sig["stop_loss"], sig["take_profit"],
                action, max_hold_bars,
            )
            blocked_until = exit_idx
        elif action == "HOLD":
            reason = sig.get("reason", "")
            if "Warmup" in reason or "NaN" in reason:
                warmup_skipped += 1
            elif "Broker constraint" in reason:
                broker_rejected += 1

    print(f"  warmup/NaN holds skipped: {warmup_skipped}")
    print(f"  broker-constraint holds skipped: {broker_rejected}")
    return pd.DataFrame(signals)


def _simulate_exit_idx(df, i, entry, sl, tp, action, max_hold_bars):
    highs = df["High"].to_numpy()
    lows = df["Low"].to_numpy()
    end = min(i + max_hold_bars, len(df) - 1)
    if action == "BUY":
        for j in range(i + 1, end + 1):
            if lows[j] <= sl or highs[j] >= tp:
                return j
    else:
        for j in range(i + 1, end + 1):
            if highs[j] >= sl or lows[j] <= tp:
                return j
    return end


def main():
    df = load_df(DATA)
    print(f"loaded {DATA}: {len(df)} rows")

    if len(df) > TAIL:
        df = df.tail(TAIL).copy()
        print(f"tailed to last {TAIL} rows: {len(df)} rows remain")
    else:
        print(f"file shorter than TAIL={TAIL}, using all rows")

    strat = ScalpingVolBreakout(**FOLD0_PARAMS)
    ind = strat.precompute_indicators(df)
    df = df.copy()
    df["atr"] = ind["atr"]

    n_bars = TEST_END - TEST_START
    print(f"\ncollecting signals in [{TEST_START}, {TEST_END}) one-at-a-time...")

    signals = collect_signals_one_at_a_time(
        strat, df, ind, TEST_START, TEST_END, max_hold_bars=60
    )
    print(f"\nsignals collected (one-at-a-time): {len(signals)}")
    if len(signals) == 0:
        print("no signals; nothing to label")
        return

    signals["entry"] = signals["entry"].astype(float)

    proposed = propose_max_hold_bars(
        n_trades=len(signals), n_bars=n_bars, tp_exit_fraction=0.8
    )
    print(f"proposed max_hold_bars: {proposed}")

    for mhb in (20, 30, 60, 120, proposed):
        labels = triple_barrier_labels(
            df=df,
            signals=signals,
            tp_atr_mult=FOLD0_PARAMS["take_profit_multiplier"],
            sl_atr_mult=FOLD0_PARAMS["stop_multiplier"],
            max_hold_bars=mhb,
        )
        dist = labels["exit_kind"].value_counts(normalize=True).to_dict()
        win_rate = labels["label"].mean()
        print(
            f"\nmax_hold_bars={mhb}: "
            f"n={len(labels)} "
            f"tp={dist.get('tp', 0):.2f} "
            f"sl={dist.get('sl', 0):.2f} "
            f"time={dist.get('time', 0):.2f} "
            f"win_rate={win_rate:.3f}"
        )

    labels = triple_barrier_labels(
        df=df,
        signals=signals,
        tp_atr_mult=FOLD0_PARAMS["take_profit_multiplier"],
        sl_atr_mult=FOLD0_PARAMS["stop_multiplier"],
        max_hold_bars=60,
    )
    cols = ["signal_idx", "entry", "tp", "sl", "exit_idx", "exit_kind", "bars_held", "pnl", "label"]
    print("\nsample rows (first 10):")
    print(labels[cols].head(10).to_string())

    if len(labels) > 110:
        print("\nsample rows (rows 100-110):")
        print(labels[cols].iloc[100:110].to_string())

    assert (labels["exit_idx"] >= labels["signal_idx"]).all(), "exit before signal"
    assert labels["bars_held"].ge(0).all(), "negative bars held"

    raw_count = sum(
        1 for i in range(TEST_START, min(TEST_END, len(df)))
        if strat.generate_signal_with_indicators(df, ind, i).get("action") in ("BUY", "SELL")
    )
    print(f"\nraw signals (no gate): {raw_count}")
    print(f"gated signals:          {len(signals)}")
    print(f"gate ratio:             {len(signals) / max(raw_count, 1):.2f}")
    print("\nsanity checks passed")


if __name__ == "__main__":
    main()
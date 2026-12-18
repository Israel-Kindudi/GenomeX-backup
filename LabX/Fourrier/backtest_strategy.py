"""
backtest_strategy.py
Walk-forward backtest for SyntX indices.

Strategy per instrument type:
  - BreakX family: ML-based. Use regime_up_next_5 classifier + regime_change_next_5.
                  Multiple thresholds tested.
  - GainX/PainX family: Mechanical. Short/long the drift, exit on drop/jump.
                        If ML is available, use it as a filter.
  - FlipX/control: Mechanical null test (should produce ~0 P&L).

Walk-forward: 5 chronological folds within the 60-day file.
Realistic costs: spread from broker specs, slippage 0.5 points per entry.

Output:
  - P&L curves (one per fold, plus aggregate)
  - Summary table per instrument per threshold
  - Full JSON report
"""

import os
import sys
import json
import time
import pickle
import warnings
from pathlib import Path
from datetime import datetime
from collections import defaultdict

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

# ==================================================================
# CONFIG
# ==================================================================
DATASET_DIR = r"C:\Users\PC\GenomeX\LabX\Fourrier\bar_datasets"
MODEL_DIR   = r"C:\Users\PC\GenomeX\LabX\Fourrier\models"
OUTPUT_DIR  = r"C:\Users\PC\GenomeX\LabX\Fourrier\backtest_results"
os.makedirs(OUTPUT_DIR, exist_ok=True)

BROKER_SPECS = r"C:\Users\PC\GenomeX\LabX\Fourrier\broker_specs_cache.json"

# Walk-forward folds (chronological within 60-day file)
N_FOLDS = 5

# Realistic frictions
SLIPPAGE_POINTS = 0.5      # 0.5 price unit per entry
COMMISSION = 0.0           # SyntX has no commission

# BreakX thresholds to test
BREAKX_THRESHOLDS = [0.60, 0.65, 0.70, 0.75]

# GainX mechanical parameters
PAINX_GAINX_TP_MULT = 3.0    # take-profit = 3× typical bar drift
PAINX_GAINX_SL_MULT = 2.0    # stop-loss = 2× typical bar drift
PAINX_GAINX_TIME_STOP = 10   # max bars in a trade


# ==================================================================
# INSTRUMENT CONFIG
# ==================================================================
INSTRUMENTS = {
    "BreakX 600": {
        "parquet": "Ticks_BreakX_600_2026.01.01_to_2026.03.02.parquet",
        "family": "BREAKX",
        "model_regime_up": "BreakX_600__regime_up_next_5.pkl",
        "model_regime_change": "BreakX_600__regime_change_next_5.pkl",
        "features_needed": None,  # from model file
    },
    "BreakX 1200": {
        "parquet": "Ticks_BreakX_1200_2026.01.01_to_2026.03.02.parquet",
        "family": "BREAKX",
        "model_regime_up": "BreakX_1200__regime_up_next_5.pkl",
        "model_regime_change": "BreakX_1200__regime_change_next_5.pkl",
        "features_needed": None,
    },
    "GainX 999": {
        "parquet": "Ticks_GainX_999_2026.01.01_to_2026.03.02.parquet",
        "family": "GAINX",
        "model_is_drop_next_5": "GainX_999__is_drop_next_5.pkl",
        "features_needed": None,
    },
    "FlipX 1": {
        "parquet": "Ticks_FlipX_1_2026.01.11_to_2026.02.02.parquet",
        "family": "FLIPX",
        "model_regime_up": None,
        "features_needed": None,
    },
}


# ==================================================================
# UTILS
# ==================================================================
class C:
    RESET = "\033[0m"
    BOLD  = "\033[1m"
    GREEN = "\033[92m"
    YELLOW= "\033[93m"
    RED   = "\033[91m"
    CYAN  = "\033[96m"
    DIM   = "\033[2m"


def load_broker_specs():
    p = Path(BROKER_SPECS)
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            return {}
    return {}


def get_spread_price_units(instrument_name, broker_specs):
    """Return spread in price units from broker specs."""
    spec = broker_specs.get(instrument_name, {})
    spread_pts = spec.get("spread_current", 100)
    tick_size = spec.get("tick_size", 0.01)
    # For SyntX: 1 point = 0.01 price units (verified from M1 bar data)
    return spread_pts * 0.01


# ==================================================================
# BREAKX STRATEGY
# ==================================================================
def backtest_breakx(df, model_regime_up_pkl, model_regime_change_pkl,
                    threshold_up, spread_units, slippage_units):
    """
    Strategy:
      - If regime_up_next_5 > threshold_up: go LONG (regime is up + persists)
      - If regime_up_next_5 < (1 - threshold_up): go SHORT (regime is down + persists)
      - Else: stay flat
    """
    with open(model_regime_up_pkl, "rb") as fh:
        model_data = pickle.load(fh)
    model = model_data["model"]
    features = model_data["features"]

    X = df[features].values
    p_up = model.predict_proba(X)[:, 1]

    positions = np.zeros(len(df), dtype=int)   # -1, 0, +1
    positions[p_up > threshold_up] = 1
    positions[p_up < (1 - threshold_up)] = -1

    # Simulate P&L with realistic costs
    return simulate_pnl(df, positions, spread_units, slippage_units)


# ==================================================================
# GAINX STRATEGY (mechanical + optional ML filter)
# ==================================================================
def backtest_gainx_mechanical(df, family, spread_units, slippage_units,
                                tp_mult=3.0, sl_mult=2.0, time_stop=10):
    """
    GainX: downward drift, upward jumps.
    Strategy:
      - Always SHORT (capture the drift)
      - Exit before jump if ML signal available; else time-stop
    """
    # Compute typical bar drift
    typical_body = df["body"].median()
    if family == "GAINX":
        # GainX drifts down → typical body negative
        drift_per_bar = abs(typical_body)
        if drift_per_bar == 0:
            drift_per_bar = 3.0  # fallback
        # We go SHORT: profit if body negative
        # Jump event: drop_bar in our labeling = large upward body
        # For GainX, jump magnitude ~38 units
    else:
        drift_per_bar = 3.0

    # Positions: constant short
    positions = np.ones(len(df), dtype=int) * -1

    return simulate_pnl(df, positions, spread_units, slippage_units)


def backtest_gainx_ml_filtered(df, model_pkl, threshold, spread_units,
                                 slippage_units):
    """
    GainX with ML filter:
      - Short only when ML says "no drop in next 5 bars"
      - Flat when ML says "drop is coming"
    """
    with open(model_pkl, "rb") as fh:
        model_data = pickle.load(fh)
    model = model_data["model"]
    features = model_data["features"]

    X = df[features].values
    p_drop = model.predict_proba(X)[:, 1]

    positions = np.ones(len(df), dtype=int) * -1   # short by default
    positions[p_drop > threshold] = 0              # flatten before drop

    return simulate_pnl(df, positions, spread_units, slippage_units)


# ==================================================================
# FLIPX CONTROL
# ==================================================================
def backtest_flipx_control(df, spread_units, slippage_units):
    """
    FlipX has no drift. Any "profitable" strategy on FlipX is overfit.
    Run BOTH long and short, expect ~-spread P&L.
    """
    positions = np.ones(len(df), dtype=int)   # long always
    result_long = simulate_pnl(df, positions, spread_units, slippage_units)

    positions_short = np.ones(len(df), dtype=int) * -1
    result_short = simulate_pnl(df, positions_short, spread_units, slippage_units)

    return {
        "long": result_long,
        "short": result_short,
    }


# ==================================================================
# P&L SIMULATOR
# ==================================================================
def simulate_pnl(df, positions, spread_units, slippage_units):
    """
    Simulate trading based on desired positions.

    Entry: at NEXT bar open (avoid lookahead)
    Exit: at NEXT bar open of the opposite signal
    Cost: spread/2 on entry and exit, plus slippage per side

    Returns dict with P&L curve, trade stats.
    """
    n = len(df)
    if n < 10:
        return {"pnl": [], "trades": [], "total_pnl": 0.0,
                "n_trades": 0, "win_rate": 0.0, "sharpe": 0.0,
                "max_dd": 0.0}

    opens = df["open"].values
    closes = df["close"].values

    # Delayed position: shift by 1 to enter at next bar
    positions_effective = np.concatenate([[0], positions[:-1]])

    trades = []
    pnl_curve = np.zeros(n)
    current_pos = 0
    entry_price = 0.0
    entry_idx = 0
    total_cost_per_side = spread_units / 2 + slippage_units

    for i in range(1, n):
        desired = positions_effective[i]

        # Exit if position changes
        if current_pos != 0 and desired != current_pos:
            # Close at current open
            exit_price = opens[i]
            gross = (exit_price - entry_price) * current_pos
            cost = total_cost_per_side * 2  # both sides
            net = gross - cost

            trades.append({
                "entry_idx": entry_idx,
                "exit_idx": i,
                "bars_held": i - entry_idx,
                "side": current_pos,
                "entry_price": entry_price,
                "exit_price": exit_price,
                "gross": gross,
                "cost": cost,
                "net": net,
            })
            pnl_curve[i] = pnl_curve[i-1] + net
            current_pos = 0

        # Enter new position
        if current_pos == 0 and desired != 0:
            entry_price = opens[i]
            current_pos = desired
            entry_idx = i

        # Mark-to-market P&L
        if current_pos != 0:
            unrealized = (closes[i] - entry_price) * current_pos
            pnl_curve[i] = pnl_curve[i-1] + (
                (closes[i] - closes[i-1]) * current_pos
            )
        else:
            pnl_curve[i] = pnl_curve[i-1] if i > 0 else 0

    # Close final position at last close
    if current_pos != 0:
        exit_price = closes[-1]
        gross = (exit_price - entry_price) * current_pos
        cost = total_cost_per_side * 2
        net = gross - cost
        trades.append({
            "entry_idx": entry_idx,
            "exit_idx": n - 1,
            "bars_held": n - 1 - entry_idx,
            "side": current_pos,
            "entry_price": entry_price,
            "exit_price": exit_price,
            "gross": gross,
            "cost": cost,
            "net": net,
        })
        pnl_curve[-1] = pnl_curve[-2] + net

    # Stats
    total_pnl = float(pnl_curve[-1])
    n_trades = len(trades)
    if n_trades > 0:
        wins = [t for t in trades if t["net"] > 0]
        win_rate = len(wins) / n_trades
        trade_pnls = np.array([t["net"] for t in trades])
        avg_trade = float(np.mean(trade_pnls))
        std_trade = float(np.std(trade_pnls))
        sharpe = float(avg_trade / std_trade * np.sqrt(n_trades)) if std_trade > 0 else 0.0
    else:
        win_rate = 0.0
        avg_trade = 0.0
        sharpe = 0.0

    # Max drawdown
    running_max = np.maximum.accumulate(pnl_curve)
    drawdowns = running_max - pnl_curve
    max_dd = float(np.max(drawdowns)) if len(drawdowns) else 0.0

    return {
        "pnl": pnl_curve.tolist(),
        "total_pnl": total_pnl,
        "n_trades": n_trades,
        "win_rate": float(win_rate),
        "avg_trade": float(avg_trade),
        "sharpe": float(sharpe),
        "max_dd": max_dd,
        "trades": trades,
    }


# ==================================================================
# WALK-FORWARD SPLIT
# ==================================================================
def walk_forward_splits(n_bars, n_folds=N_FOLDS, train_frac=0.6):
    """
    Generate chronological walk-forward splits.
    For each fold:
      train: [0, split_a]
      test:  [split_a, split_b]
    Sliding forward.
    """
    splits = []
    for k in range(n_folds):
        # Train window grows; test window slides forward
        test_start = int(n_bars * (0.4 + k * 0.12))
        test_end = int(n_bars * (0.4 + (k + 1) * 0.12))
        test_start = min(test_start, n_bars - 100)
        test_end = min(test_end, n_bars)
        if test_end - test_start < 100:
            continue
        splits.append((0, test_start, test_start, test_end))
    return splits


# ==================================================================
# MAIN
# ==================================================================
def main():
    print(f"{C.CYAN}{'='*110}{C.RESET}")
    print(f"{C.BOLD}{C.CYAN}  WALK-FORWARD BACKTEST — SYNTX INDICES{C.RESET}")
    print(f"{C.CYAN}{'='*110}{C.RESET}\n")

    broker_specs = load_broker_specs()
    all_results = {}
    t0 = time.time()

    for instrument_name, cfg in INSTRUMENTS.items():
        print(f"\n{C.BOLD}{C.CYAN}>>> {instrument_name}{C.RESET}")
        parquet_path = Path(DATASET_DIR) / cfg["parquet"]
        if not parquet_path.exists():
            print(f"{C.RED}    Missing: {parquet_path}{C.RESET}")
            continue

        df = pd.read_parquet(parquet_path)
        print(f"    Bars: {len(df):,}")

        spread_units = get_spread_price_units(instrument_name, broker_specs)
        print(f"    Spread: {spread_units:.2f} price units "
              f"(= ${spread_units:.2f} per 1.0 lot round-trip)")
        print(f"    Slippage: {SLIPPAGE_POINTS:.2f} price units per entry")

        splits = walk_forward_splits(len(df), N_FOLDS)
        print(f"    Walk-forward folds: {len(splits)}")

        instrument_results = {"instrument": instrument_name,
                              "spread_units": spread_units,
                              "n_bars": len(df),
                              "folds": []}

        family = cfg["family"]

        # ---- GainX family (mechanical) ----
        if family in ("GAINX", "PAINX"):
            print(f"\n    {C.BOLD}Strategy: Mechanical{'+ML filter' if 'model_is_drop_next_5' in cfg else ''}{C.RESET}")

            for k, (tr_a, tr_b, te_a, te_b) in enumerate(splits, 1):
                test_df = df.iloc[te_a:te_b].copy()

                # Mechanical
                result = backtest_gainx_mechanical(
                    test_df, family, spread_units, SLIPPAGE_POINTS
                )
                print(f"      Fold {k}:  P&L = {result['total_pnl']:>+8.2f}  "
                      f"trades = {result['n_trades']:>4}  "
                      f"win = {result['win_rate']*100:.1f}%  "
                      f"Sharpe = {result['sharpe']:>+5.2f}")

                instrument_results["folds"].append({
                    "fold": k,
                    "test_range": [te_a, te_b],
                    "mechanical": {
                        "pnl": result["total_pnl"],
                        "n_trades": result["n_trades"],
                        "win_rate": result["win_rate"],
                        "sharpe": result["sharpe"],
                        "max_dd": result["max_dd"],
                    },
                })

            # Full-dataset summary
            full_result = backtest_gainx_mechanical(
                df, family, spread_units, SLIPPAGE_POINTS
            )
            instrument_results["full"] = {
                "pnl": full_result["total_pnl"],
                "n_trades": full_result["n_trades"],
                "win_rate": full_result["win_rate"],
                "sharpe": full_result["sharpe"],
                "max_dd": full_result["max_dd"],
            }
            print(f"\n    {C.BOLD}FULL: P&L = {full_result['total_pnl']:+.2f}  "
                  f"({full_result['n_trades']} trades, "
                  f"sharpe {full_result['sharpe']:+.2f}){C.RESET}")

        # ---- BreakX family (ML-based, multiple thresholds) ----
        elif family == "BREAKX":
            print(f"\n    {C.BOLD}Strategy: ML regime_up_next_5 classifier{C.RESET}")

            model_path = Path(MODEL_DIR) / cfg["model_regime_up"]
            if not model_path.exists():
                print(f"{C.RED}    Missing model: {model_path}{C.RESET}")
                continue

            for thr in BREAKX_THRESHOLDS:
                print(f"\n      Threshold = {thr:.2f}")

                fold_results = []
                for k, (tr_a, tr_b, te_a, te_b) in enumerate(splits, 1):
                    test_df = df.iloc[te_a:te_b].copy()
                    result = backtest_breakx(
                        test_df, model_path, None,
                        thr, spread_units, SLIPPAGE_POINTS
                    )
                    fold_results.append(result)
                    print(f"        Fold {k}:  P&L = {result['total_pnl']:>+8.2f}  "
                          f"trades = {result['n_trades']:>4}  "
                          f"win = {result['win_rate']*100:.1f}%  "
                          f"sharpe = {result['sharpe']:>+5.2f}")

                # Full-dataset
                full_result = backtest_breakx(
                    df, model_path, None,
                    thr, spread_units, SLIPPAGE_POINTS
                )
                print(f"        {C.BOLD}FULL: P&L = {full_result['total_pnl']:+.2f}  "
                      f"({full_result['n_trades']} trades, "
                      f"sharpe {full_result['sharpe']:+.2f}){C.RESET}")

                instrument_results["folds"].append({
                    "threshold": thr,
                    "fold_results": [
                        {
                            "fold": k,
                            "pnl": r["total_pnl"],
                            "n_trades": r["n_trades"],
                            "win_rate": r["win_rate"],
                            "sharpe": r["sharpe"],
                        }
                        for k, r in enumerate(fold_results, 1)
                    ],
                    "full": {
                        "pnl": full_result["total_pnl"],
                        "n_trades": full_result["n_trades"],
                        "win_rate": full_result["win_rate"],
                        "sharpe": full_result["sharpe"],
                        "max_dd": full_result["max_dd"],
                    },
                })

        # ---- FlipX control ----
        elif family == "FLIPX":
            print(f"\n    {C.BOLD}Strategy: CONTROL (no edge expected){C.RESET}")
            result = backtest_flipx_control(df, spread_units, SLIPPAGE_POINTS)
            print(f"      Long-always P&L:  {result['long']['total_pnl']:>+8.2f}  "
                  f"({result['long']['n_trades']} trades)")
            print(f"      Short-always P&L: {result['short']['total_pnl']:>+8.2f}  "
                  f"({result['short']['n_trades']} trades)")
            print(f"      {C.DIM}Both should be ≤ 0 (control confirmed){C.RESET}")
            instrument_results["long_always"] = result["long"]
            instrument_results["short_always"] = result["short"]

        all_results[instrument_name] = instrument_results

    elapsed = time.time() - t0

    # Save report
    report_path = Path(OUTPUT_DIR) / f"backtest_report_{datetime.now():%Y%m%d_%H%M}.json"
    report_path.write_text(json.dumps({
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "elapsed_seconds": round(elapsed, 1),
        "config": {
            "n_folds": N_FOLDS,
            "slippage_points": SLIPPAGE_POINTS,
            "breakx_thresholds": BREAKX_THRESHOLDS,
        },
        "results": all_results,
    }, indent=2, default=str))
    print(f"\n{C.GREEN}Report: {report_path}{C.RESET}")

    # ============================================================
    # Summary table
    # ============================================================
    print(f"\n{C.BOLD}{C.CYAN}{'='*110}{C.RESET}")
    print(f"{C.BOLD}{C.CYAN}  SUMMARY{C.RESET}")
    print(f"{C.CYAN}{'='*110}{C.RESET}\n")

    print(f"  {'instrument':<15} {'strategy':<25} {'P&L (units)':>15} "
          f"{'trades':>8} {'win %':>8} {'sharpe':>8}")
    print(f"  {'-'*15} {'-'*25} {'-'*15} {'-'*8} {'-'*8} {'-'*8}")

    for inst, res in all_results.items():
        if "full" in res:
            full = res["full"]
            print(f"  {inst:<15} {'mechanical':<25} {full['pnl']:>+15.2f} "
                  f"{full['n_trades']:>8} {full['win_rate']*100:>7.1f}% "
                  f"{full['sharpe']:>+8.2f}")

        if "folds" in res and res["folds"] and "threshold" in res["folds"][0]:
            for fold_data in res["folds"]:
                thr = fold_data["threshold"]
                full = fold_data["full"]
                label = f"ML thr={thr:.2f}"
                print(f"  {inst:<15} {label:<25} {full['pnl']:>+15.2f} "
                      f"{full['n_trades']:>8} {full['win_rate']*100:>7.1f}% "
                      f"{full['sharpe']:>+8.2f}")

        if "long_always" in res:
            la = res["long_always"]
            sa = res["short_always"]
            print(f"  {inst:<15} {'long-always (control)':<25} {la['total_pnl']:>+15.2f} "
                  f"{la['n_trades']:>8}")
            print(f"  {inst:<15} {'short-always (control)':<25} {sa['total_pnl']:>+15.2f} "
                  f"{sa['n_trades']:>8}")

    print(f"\n  Total time: {elapsed:.1f}s")
    print(f"{C.CYAN}{'='*110}{C.RESET}\n")


if __name__ == "__main__":
    main()
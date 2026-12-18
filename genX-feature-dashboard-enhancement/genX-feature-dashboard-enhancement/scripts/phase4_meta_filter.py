"""
Phase 4 harness — meta-filter on a single walk-forward cell.

For each fold:
  1. slice the tailed df exactly like walkforward_v3 (df.iloc[test_start:test_end])
  2. instantiate the strategy with the fold's chosen_params
  3. collect signals with one-position-at-a-time
  4. label them with the fold's multipliers (triple-barrier)

Then:
  5. stack all folds' labeled signals
  6. purged K-fold to get out-of-fold probabilities
  7. report AUC, calibration, and accepted-vs-rejected win rate + Calmar

Output is a small table. If rejected signals have meaningfully lower empirical
win rate than accepted signals, the filter is real. If not, it isn't.
"""

import os
import sys
import json
import argparse
from pathlib import Path

import numpy as np
import pandas as pd

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from strategies.new.scalping_vol_breakout import ScalpingVolBreakout
from strategies.new.scalping_ema_ribbon import ScalpingEMARibbon
from strategies.research.labeling import (
    triple_barrier_labels,
    purged_kfold_indices,
)
from strategies.research.prob_models import (
    fit_meta_model,
    calibrate,
    features_frame,
    apply_ev_gate,
    expected_value,
    FEATURE_NAMES,
)

from sklearn.metrics import roc_auc_score, brier_score_loss


# ---------------------------------------------------------------------------
# Cell registry
# ---------------------------------------------------------------------------

CELLS = {
    "primary": {
        "strategy": "ScalpingVolBreakout",
        "cls": ScalpingVolBreakout,
        "symbol": "SwitchX 1800",
        "tf": "M1",
        "wf_dir": "backtest_reports/walkforward/ScalpingVolBreakout_SwitchX_1800_M1",
    },
    "validation": {
        "strategy": "ScalpingEMARibbon",
        "cls": ScalpingEMARibbon,
        "symbol": "SwitchX 1200",
        "tf": "M5",
        "wf_dir": "backtest_reports/walkforward/ScalpingEMARibbon_SwitchX_1200_M5",
    },
    "stress": {
        "strategy": "ScalpingVolBreakout",
        "cls": ScalpingVolBreakout,
        "symbol": "TrendX 600",
        "tf": "M5",
        "wf_dir": "backtest_reports/walkforward/ScalpingVolBreakout_TrendX_600_M5",
    },
}

TAIL = 20000
MAX_HOLD = 60
MIN_EV = 0.0
MIN_PROB = 0.5
EMBARGO_PCT = 0.01
N_SPLITS = 5


# ---------------------------------------------------------------------------
# Loaders
# ---------------------------------------------------------------------------

def load_df(path: str) -> pd.DataFrame:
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


def load_summary(wf_dir: str) -> dict:
    p = Path(wf_dir) / "summary.json"
    if not p.exists():
        raise FileNotFoundError(f"no summary.json at {p}")
    return json.loads(p.read_text())


# ---------------------------------------------------------------------------
# Signal collection (one position at a time)
# ---------------------------------------------------------------------------

def collect_signals(strat, df, ind, max_hold_bars):
    signals = []
    blocked_until = -1
    for i in range(len(df)):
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
            blocked_until = _exit_idx(
                df, i, sig["stop_loss"], sig["take_profit"], action, max_hold_bars
            )
    return pd.DataFrame(signals)


def _exit_idx(df, i, sl, tp, action, max_hold_bars):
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


# ---------------------------------------------------------------------------
# Per-fold work
# ---------------------------------------------------------------------------

def run_fold(cell: dict, df: pd.DataFrame, fold_meta: dict) -> dict:
    """
    Returns dict with:
      signals  : DataFrame of gated signals in the fold's test window
      labels   : DataFrame of triple-barrier labels aligned by position
      feats    : DataFrame of features aligned by position
    """
    train_start, train_end = fold_meta["train_range"]
    test_start, test_end = fold_meta["test_range"]
    params = fold_meta["chosen_params"].copy()
    params["symbol"] = None  # skip broker-spec check in the harness

    # Match walk-forward: slice a fresh test window and run indicators on it.
    test_df = df.iloc[test_start:test_end].copy().reset_index(drop=True)

    strat = cell["cls"](**params)
    ind = strat.precompute_indicators(test_df)
    test_df["atr"] = ind["atr"]

    signals = collect_signals(strat, test_df, ind, MAX_HOLD)
    if len(signals) == 0:
        return {"signals": signals, "labels": pd.DataFrame(), "feats": pd.DataFrame()}

    labels = triple_barrier_labels(
        df=test_df,
        signals=signals,
        tp_atr_mult=params["take_profit_multiplier"],
        sl_atr_mult=params["stop_multiplier"],
        max_hold_bars=MAX_HOLD,
    )
    feats = features_frame(test_df, ind, signals)

    return {"signals": signals, "labels": labels, "feats": feats}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cell", default="primary", choices=list(CELLS.keys()))
    ap.add_argument("--model", default="gbm", choices=["gbm", "hgbm", "log"])
    ap.add_argument("--min-ev", type=float, default=MIN_EV)
    ap.add_argument("--min-prob", type=float, default=MIN_PROB)
    args = ap.parse_args()

    cell = CELLS[args.cell]
    print(f"cell: {args.cell}  ({cell['strategy']} / {cell['symbol']} / {cell['tf']})")

    data_path = f"data/clean/OHLC_{cell['symbol']}_{cell['tf']}.csv"
    df = load_df(data_path)
    if len(df) > TAIL:
        df = df.tail(TAIL).copy()
    print(f"loaded {len(df)} rows from {data_path}")

    summary = load_summary(cell["wf_dir"])
    folds = summary["folds"]
    print(f"loaded {len(folds)} folds from {cell['wf_dir']}/summary.json")

    # Run each fold
    all_signals = []
    all_labels = []
    all_feats = []
    for fold_meta in folds:
        k = fold_meta["fold"]
        out = run_fold(cell, df, fold_meta)
        n = len(out["signals"])
        print(f"  fold {k}: {n} signals in test window")
        if n == 0:
            continue
        out["signals"] = out["signals"].copy()
        out["signals"]["fold"] = k
        out["labels"] = out["labels"].copy()
        out["labels"]["fold"] = k
        out["feats"] = out["feats"].copy()
        out["feats"]["fold"] = k
        all_signals.append(out["signals"])
        all_labels.append(out["labels"])
        all_feats.append(out["feats"])

    if not all_signals:
        print("no signals in any fold")
        return

    signals = pd.concat(all_signals, ignore_index=True)
    labels = pd.concat(all_labels, ignore_index=True)
    feats = pd.concat(all_feats, ignore_index=True)

    # Feature matrix: FEATURE_NAMES columns only.
    X = feats[FEATURE_NAMES].reset_index(drop=True)
    y = labels["label"].reset_index(drop=True).astype(int)

    print(f"\ntotal signals: {len(signals)}")
    print(f"overall win rate: {y.mean():.3f}")
    print(f"label distribution: {labels['exit_kind'].value_counts(normalize=True).to_dict()}")

    # Purged K-fold to get out-of-fold probabilities.
    print(f"\nfitting {args.model} with purged {N_SPLITS}-fold (embargo={EMBARGO_PCT}, horizon={MAX_HOLD})...")
    oof_p = np.full(len(X), np.nan)
    fold_id = signals["fold"].to_numpy()

    for train_idx, test_idx in purged_kfold_indices(
        n_samples=len(X),
        n_splits=N_SPLITS,
        embargo_pct=EMBARGO_PCT,
        label_horizon=MAX_HOLD,
    ):
        X_tr, y_tr = X.iloc[train_idx], y.iloc[train_idx]
        X_te = X.iloc[test_idx]

        # Split train into fit / calibration to avoid calibrating on fit data.
        n_tr = len(X_tr)
        n_cal = max(20, n_tr // 5)
        cal_idx = np.arange(n_tr - n_cal, n_tr)
        fit_idx = np.arange(0, n_tr - n_cal)
        if len(fit_idx) < 20 or len(np.unique(y_tr.iloc[fit_idx])) < 2:
            continue
        if len(np.unique(y_tr.iloc[cal_idx])) < 2:
            continue

        try:
            model = fit_meta_model(X_tr.iloc[fit_idx], y_tr.iloc[fit_idx], model_type=args.model)
            cal = calibrate(model, X_tr.iloc[cal_idx], y_tr.iloc[cal_idx], method="sigmoid")
            oof_p[test_idx] = cal.predict_proba(X_te)[:, 1]
        except Exception as e:
            print(f"  fold fit error: {type(e).__name__}: {e}")
            continue

    valid = ~np.isnan(oof_p)
    if valid.sum() < 20:
        print("not enough out-of-fold predictions; aborting")
        return

    X_v = X[valid].reset_index(drop=True)
    y_v = y[valid].reset_index(drop=True)
    p_v = oof_p[valid]
    labels_v = labels[valid].reset_index(drop=True)
    signals_v = signals[valid].reset_index(drop=True)

    auc = roc_auc_score(y_v, p_v)
    brier = brier_score_loss(y_v, p_v)
    print(f"\nout-of-fold AUC:    {auc:.4f}")
    print(f"out-of-fold Brier:  {brier:.4f}")

    # Apply EV gate.
    gated = apply_ev_gate(
        signals=signals_v,
        X=X_v,
        calibrated_model=_FixedProbModel(p_v),
        min_ev=args.min_ev,
        min_prob=args.min_prob,
    )
    accepted = gated[gated["keep"]]
    rejected = gated[~gated["keep"]]

    def stats(idx_df):
        if len(idx_df) == 0:
            return {"n": 0, "wr": 0.0, "pnl": 0.0}
        m = labels_v.iloc[idx_df.index]
        return {
            "n": int(len(m)),
            "wr": float(m["label"].mean()),
            "pnl": float(m["pnl"].sum()),
        }

    s_all = stats(gated)
    s_acc = stats(accepted)
    s_rej = stats(rejected)

    print("\n" + "=" * 78)
    print(f"{'set':<12} {'n':>6} {'win_rate':>10} {'pnl':>12}")
    print("-" * 78)
    print(f"{'all':<12} {s_all['n']:>6} {s_all['wr']:>10.3f} {s_all['pnl']:>12.2f}")
    print(f"{'accepted':<12} {s_acc['n']:>6} {s_acc['wr']:>10.3f} {s_acc['pnl']:>12.2f}")
    print(f"{'rejected':<12} {s_rej['n']:>6} {s_rej['wr']:>10.3f} {s_rej['pnl']:>12.2f}")
    print("=" * 78)

    if s_rej["n"] > 0:
        lift = s_acc["wr"] - s_rej["wr"]
        print(f"\nwin-rate lift (accepted - rejected): {lift:+.3f}")
    print(f"accept rate: {s_acc['n'] / max(s_all['n'], 1):.3f}")


class _FixedProbModel:
    """Wraps a precomputed probability vector so apply_ev_gate can be reused."""
    def __init__(self, p):
        self._p = np.asarray(p)

    def predict_proba(self, X):
        return np.column_stack([1.0 - self._p, self._p])


if __name__ == "__main__":
    main()
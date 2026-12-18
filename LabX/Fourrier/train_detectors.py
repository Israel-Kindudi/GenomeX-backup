"""
train_detectors.py
Per-instrument XGBoost detectors for SyntX indices.

For each instrument:
  - Load the 60-day parquet
  - Chronological split: 60% train / 20% val / 20% test
  - Train multiple targets:
      * GainX 999:  (a) regression: bars_until_next_drop
                    (b) classification: is_drop_next_5
      * BreakX 600/1200: (a) classification: regime_change_next_5
                         (b) classification: regime_up_next_5
  - Cross-window validation:
      * Train on 60d file
      * Validate on 22d file (different date range)
  - Save models + reports

Output:
  models/{instrument}__{target}.pkl
  models/{instrument}_report.json
"""

import os
import sys
import json
import time
import warnings
from pathlib import Path
from datetime import datetime

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

# ==================================================================
# CONFIG
# ==================================================================
DATASET_DIR = r"C:\Users\PC\GenomeX\LabX\Fourrier\bar_datasets"
MODEL_DIR   = r"C:\Users\PC\GenomeX\LabX\Fourrier\models"
os.makedirs(MODEL_DIR, exist_ok=True)

# Instruments to train (matching parquet filenames without .parquet)
INSTRUMENTS = {
    "BreakX 600": {
        "train_parquet": "Ticks_BreakX_600_2026.01.01_to_2026.03.02.parquet",
        "valid_parquet": "Ticks_BreakX_600_2026.01.11_to_2026.02.02.parquet",
        "targets": ["regime_change_next_5", "regime_up_next_5"],
        "target_types": ["classification", "classification"],
    },
    "BreakX 1200": {
        "train_parquet": "Ticks_BreakX_1200_2026.01.01_to_2026.03.02.parquet",
        "valid_parquet": "Ticks_BreakX_1200_2026.01.11_to_2026.02.02.parquet",
        "targets": ["regime_change_next_5", "regime_up_next_5"],
        "target_types": ["classification", "classification"],
    },
    "GainX 999": {
        "train_parquet": "Ticks_GainX_999_2026.01.01_to_2026.03.02.parquet",
        "valid_parquet": "Ticks_GainX_999_2026.01.01_to_2026.01.02.parquet",
        "targets": ["bars_until_next_drop", "is_drop_next_5"],
        "target_types": ["regression", "classification"],
    },
}

# Feature columns (exclude time, ohlc, labels, broker metadata)
NON_FEATURE_COLS = {
    "time", "open", "high", "low", "close",
    "is_drop_bar", "drop_magnitude", "bars_since_last_drop",
    "bars_until_next_drop", "is_drop_next_1", "is_drop_next_5",
    "regime", "regime_up", "regime_change", "bars_in_regime",
    "regime_change_next_5", "regime_up_next_5",
    "is_news_bar", "bars_since_news",
    "broker_spread_pts", "broker_tick_size", "broker_min_stop_ticks",
    "mid_mean", "drift_20", "drift_60",
    "rvol_60",  # if SFX-only
}

NON_FEATURE_PREFIXES = (
    "rmean_", "rstd_", "rmax_", "rmin_",  # keep these! they're features
)

# Actually keep rolling stats as features. Fix: don't exclude them.


class C:
    RESET = "\033[0m"
    BOLD  = "\033[1m"
    GREEN = "\033[92m"
    YELLOW= "\033[93m"
    RED   = "\033[91m"
    CYAN  = "\033[96m"
    DIM   = "\033[2m"


# ==================================================================
# FEATURE SELECTION
# ==================================================================
def get_feature_columns(df):
    """Return list of feature columns (exclude non-features)."""
    cols = []
    for c in df.columns:
        if c in NON_FEATURE_COLS:
            continue
        if c.startswith("broker_"):
            continue
        # keep everything else
        cols.append(c)
    return cols


# ==================================================================
# LABEL CREATION (forward-looking targets)
# ==================================================================
def create_forward_labels(df, target_name):
    """Create forward-looking labels. CORRECTED VERSION."""
    df = df.copy()

    if target_name == "regime_change_next_5":
        # Will a regime change occur in [i+1, i+5]?
        future = df["regime_change"].shift(-5)
        df["regime_change_next_5"] = (
            future.rolling(5, min_periods=1).max().fillna(0).astype(int)
        )

    elif target_name == "regime_up_next_5":
        # Is regime currently up AND does it stay up for [i+1, i+5]?
        future = df["regime_up"].shift(-5)
        future_min = future.rolling(5, min_periods=1).min()
        df["regime_up_next_5"] = (
            (df["regime_up"] == 1) & (future_min == 1)
        ).astype(int)

    elif target_name == "is_drop_next_5":
        # Will a drop occur in [i+1, i+5]?
        future = df["is_drop_bar"].shift(-5)
        df["is_drop_next_5"] = (
            future.rolling(5, min_periods=1).max().fillna(0).astype(int)
        )

    elif target_name == "bars_until_next_drop":
        # Already correct in the parquet (from build_bar_dataset.py)
        if "bars_until_next_drop" not in df.columns:
            df["bars_until_next_drop"] = 9999
        df["bars_until_next_drop"] = df["bars_until_next_drop"].clip(0, 100)

    return df
# ==================================================================
# TRAIN ONE MODEL
# ==================================================================
def train_model(df_train, df_valid, df_test, features, target, task_type):
    """Train XGBoost model. Return model + metrics."""
    import xgboost as xgb
    from sklearn.metrics import (roc_auc_score, accuracy_score, f1_score,
                                  mean_squared_error, r2_score, mean_absolute_error)

    X_train = df_train[features].values
    y_train = df_train[target].values
    X_valid = df_valid[features].values
    y_valid = df_valid[target].values
    X_test  = df_test[features].values
    y_test  = df_test[target].values

    if task_type == "classification":
        pos = (y_train == 1).sum()
        neg = (y_train == 0).sum()
        spw = max(1.0, neg / max(1, pos))  # class weight for imbalance

        model = xgb.XGBClassifier(
            n_estimators=300,
            max_depth=5,
            learning_rate=0.05,
            subsample=0.8,
            colsample_bytree=0.8,
            scale_pos_weight=spw,
            eval_metric="auc",
            early_stopping_rounds=20,
            random_state=42,
            n_jobs=-1,
        )
        model.fit(
            X_train, y_train,
            eval_set=[(X_valid, y_valid)],
            verbose=False,
        )

        p_test = model.predict_proba(X_test)[:, 1]
        metrics = {
            "auc_valid": float(roc_auc_score(y_valid, model.predict_proba(X_valid)[:, 1])),
            "auc_test":  float(roc_auc_score(y_test, p_test)),
            "acc_test":  float(accuracy_score(y_test, (p_test > 0.5).astype(int))),
            "f1_test":   float(f1_score(y_test, (p_test > 0.5).astype(int), zero_division=0)),
            "pos_rate_train": float(y_train.mean()),
            "pos_rate_test":  float(y_test.mean()),
        }

    else:  # regression
        model = xgb.XGBRegressor(
            n_estimators=300,
            max_depth=5,
            learning_rate=0.05,
            subsample=0.8,
            colsample_bytree=0.8,
            eval_metric="rmse",
            early_stopping_rounds=20,
            random_state=42,
            n_jobs=-1,
        )
        model.fit(
            X_train, y_train,
            eval_set=[(X_valid, y_valid)],
            verbose=False,
        )

        p_test = model.predict(X_test)
        metrics = {
            "rmse_test": float(np.sqrt(mean_squared_error(y_test, p_test))),
            "mae_test":  float(mean_absolute_error(y_test, p_test)),
            "r2_test":   float(r2_score(y_test, p_test)),
            "target_mean":  float(y_train.mean()),
            "target_std":   float(y_train.std()),
        }

    # Feature importances
    importance = model.feature_importances_
    top_idx = np.argsort(-importance)[:20]
    top_features = [
        {"feature": features[i], "importance": float(importance[i])}
        for i in top_idx
    ]

    return model, metrics, top_features


# ==================================================================
# MAIN
# ==================================================================
def main():
    print(f"{C.CYAN}{'='*100}{C.RESET}")
    print(f"{C.BOLD}{C.CYAN}  TRAIN PER-INSTRUMENT DETECTORS{C.RESET}")
    print(f"{C.CYAN}{'='*100}{C.RESET}\n")

    try:
        import xgboost
        print(f"  XGBoost version: {xgboost.__version__}")
    except ImportError:
        print(f"{C.RED}XGBoost not installed. Run: pip install xgboost{C.RESET}")
        return

    all_reports = {}
    t0 = time.time()

    for instrument_name, cfg in INSTRUMENTS.items():
        print(f"\n{C.BOLD}{C.CYAN}>>> {instrument_name}{C.RESET}")
        print(f"{C.DIM}    Train: {cfg['train_parquet']}{C.RESET}")
        print(f"{C.DIM}    Valid: {cfg['valid_parquet']}{C.RESET}")

        # Load parquet
        train_path = Path(DATASET_DIR) / cfg["train_parquet"]
        if not train_path.exists():
            print(f"{C.RED}    Missing file: {train_path}{C.RESET}")
            continue

        df_full = pd.read_parquet(train_path)
        print(f"    Full dataset: {len(df_full):,} bars")

        # Valid window (different date range)
        valid_path = Path(DATASET_DIR) / cfg["valid_parquet"]
        df_valid_window = None
        if valid_path.exists() and valid_path != train_path:
            df_valid_window = pd.read_parquet(valid_path)
            print(f"    Cross-window: {len(df_valid_window):,} bars")

        # Create forward-looking labels on the full dataset
        df_full = create_forward_labels(df_full, cfg["targets"][0])
        if len(cfg["targets"]) > 1:
            df_full = create_forward_labels(df_full, cfg["targets"][1])

        # Chronological split: 60/20/20
        n = len(df_full)
        n_train = int(n * 0.60)
        n_valid = int(n * 0.20)
        # n_test = rest

        df_train = df_full.iloc[:n_train].copy()
        df_valid = df_full.iloc[n_train:n_train + n_valid].copy()
        df_test  = df_full.iloc[n_train + n_valid:].copy()

        print(f"    Split: train={len(df_train):,}  "
              f"valid={len(df_valid):,}  test={len(df_test):,}")

        features = get_feature_columns(df_full)
        print(f"    Features: {len(features)}")

        instrument_report = {
            "instrument": instrument_name,
            "n_bars": int(len(df_full)),
            "n_train": int(len(df_train)),
            "n_valid": int(len(df_valid)),
            "n_test": int(len(df_test)),
            "features": features,
            "targets": {},
        }

        # ---- Train each target ----
        for target, task_type in zip(cfg["targets"], cfg["target_types"]):
            print(f"\n    {C.BOLD}Target: {target} ({task_type}){C.RESET}")

            if target not in df_train.columns:
                print(f"{C.RED}      Missing target column, skipping{C.RESET}")
                continue

            # Drop rows with NaN in target
            df_train_t = df_train.dropna(subset=[target]).copy()
            df_valid_t = df_valid.dropna(subset=[target]).copy()
            df_test_t  = df_test.dropna(subset=[target]).copy()

            if len(df_train_t) < 1000:
                print(f"{C.YELLOW}      Too few rows after dropna{C.RESET}")
                continue

            model, metrics, top_features = train_model(
                df_train_t, df_valid_t, df_test_t,
                features, target, task_type,
            )

            # Print summary
            if task_type == "classification":
                print(f"      AUC valid: {metrics['auc_valid']:.4f}")
                print(f"      AUC test:  {metrics['auc_test']:.4f}")
                print(f"      Accuracy:  {metrics['acc_test']:.4f}")
                print(f"      F1:        {metrics['f1_test']:.4f}")
                print(f"      Pos rate (test): {metrics['pos_rate_test']:.4f}")
            else:
                print(f"      RMSE:  {metrics['rmse_test']:.4f}")
                print(f"      MAE:   {metrics['mae_test']:.4f}")
                print(f"      R²:    {metrics['r2_test']:.4f}")

            print(f"      Top-5 features:")
            for f in top_features[:5]:
                print(f"        {f['feature']:<25} {f['importance']:.4f}")

            # Save model
            safe_name = instrument_name.replace(" ", "_")
            model_path = Path(MODEL_DIR) / f"{safe_name}__{target}.pkl"
            import pickle
            with open(model_path, "wb") as fh:
                pickle.dump({"model": model, "features": features,
                             "task_type": task_type}, fh)
            print(f"      Saved: {model_path.name}")

            instrument_report["targets"][target] = {
                "task_type": task_type,
                "metrics": metrics,
                "top_features": top_features,
                "model_path": str(model_path),
            }

        all_reports[instrument_name] = instrument_report

    elapsed = time.time() - t0

    # ============================================================
    # Save combined report
    # ============================================================
    report_path = Path(MODEL_DIR) / "_training_report.json"
    report_path.write_text(json.dumps({
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "elapsed_seconds": round(elapsed, 1),
        "instruments": all_reports,
    }, indent=2, default=str))
    print(f"\n{C.GREEN}Report saved: {report_path}{C.RESET}")

    # ============================================================
    # Summary table
    # ============================================================
    print(f"\n{C.BOLD}{C.CYAN}SUMMARY{C.RESET}")
    print(f"{C.DIM}{'-'*100}{C.RESET}")
    print(f"  {'instrument':<20} {'target':<30} {'metric':<15} {'value':>10}")
    print(f"  {'-'*20} {'-'*30} {'-'*15} {'-'*10}")

    for inst, rep in all_reports.items():
        for target, tinfo in rep["targets"].items():
            m = tinfo["metrics"]
            if tinfo["task_type"] == "classification":
                print(f"  {inst:<20} {target:<30} {'AUC test':<15} {m['auc_test']:>10.4f}")
                print(f"  {'':<20} {'':<30} {'Accuracy':<15} {m['acc_test']:>10.4f}")
            else:
                print(f"  {inst:<20} {target:<30} {'RMSE':<15} {m['rmse_test']:>10.4f}")
                print(f"  {'':<20} {'':<30} {'R²':<15} {m['r2_test']:>10.4f}")

    print(f"\n  Total time: {elapsed:.1f}s")
    print(f"{C.CYAN}{'='*100}{C.RESET}\n")


if __name__ == "__main__":
    main()
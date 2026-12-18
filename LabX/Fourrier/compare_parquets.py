"""
compare_parquets.py — Diagnostic

Compare fresh OHLC aggregation (ohlc_clean/) to existing bar_datasets parquets.
Handles mismatched columns, time indexes, and label columns.
"""

import numpy as np
import pandas as pd
from pathlib import Path

CLEAN_DIR = r"C:\Users\PC\GenomeX\LabX\Fourrier\ohlc_clean"
OLD_DIR   = r"C:\Users\PC\GenomeX\LabX\Fourrier\bar_datasets"


def _find_time_col(df):
    """Old parquets may use 'time', 'timestamp', 'datetime', or have time as index."""
    for c in ["time", "timestamp", "datetime", "date", "Time"]:
        if c in df.columns:
            return c
    if isinstance(df.index, pd.DatetimeIndex):
        return "__index__"
    return None


def _load_with_time(path):
    df = pd.read_parquet(path)
    tcol = _find_time_col(df)
    if tcol == "__index__":
        df = df.reset_index().rename(columns={"index": "time"})
    elif tcol and tcol != "time":
        df = df.rename(columns={tcol: "time"})
    elif tcol is None:
        return None
    df["time"] = pd.to_datetime(df["time"], errors="coerce")
    df = df.dropna(subset=["time"]).sort_values("time")
    return df


def compare_pair(clean_path, old_path):
    print(f"\n{'='*100}")
    print(f"CLEAN: {clean_path.name}")
    print(f"OLD:   {old_path.name}")
    print(f"{'='*100}")

    clean = _load_with_time(clean_path)
    old = _load_with_time(old_path)

    if clean is None:
        print("  [clean] no time column found")
        return
    if old is None:
        print("  [old] no time column found")
        return

    print(f"  Clean rows: {len(clean):>9,}   "
          f"span: {clean['time'].min()} → {clean['time'].max()}")
    print(f"  Old rows:   {len(old):>9,}   "
          f"span: {old['time'].min()} → {old['time'].max()}")

    # Align on time (inner join)
    c = clean.set_index("time")
    o = old.set_index("time")

    # Handle duplicate timestamps in either
    if c.index.has_duplicates:
        print(f"  [!] Clean has {c.index.duplicated().sum()} duplicate timestamps — keeping first")
        c = c[~c.index.duplicated(keep="first")]
    if o.index.has_duplicates:
        print(f"  [!] Old has {o.index.duplicated().sum()} duplicate timestamps — keeping first")
        o = o[~o.index.duplicated(keep="first")]

    common = c.index.intersection(o.index)
    print(f"  Common timestamps: {len(common):,}")

    if len(common) < 10:
        print("  Too few common timestamps to compare.")
        return

    # Compare OHLC
    for col in ["open", "high", "low", "close"]:
        if col not in c.columns or col not in o.columns:
            print(f"  [{col}] missing from one side")
            continue
        cc = c.loc[common, col].astype(float)
        oo = o.loc[common, col].astype(float)
        diff = (cc - oo).abs()
        n_exact = int((diff < 1e-9).sum())
        print(f"  {col:<6}  "
              f"exact={n_exact:>7,}/{len(common):,}  "
              f"mean|Δ|={float(diff.mean()):.6f}  "
              f"max|Δ|={float(diff.max()):.6f}")

    # Check if old has labels
    label_cols = [c for c in old.columns
                  if c in ("is_drop_bar", "regime", "regime_change",
                           "bars_since_last_drop", "bars_in_regime")]
    if label_cols:
        print(f"\n  Labels in old parquet: {label_cols}")
        for lc in label_cols:
            try:
                vc = old[lc].value_counts(dropna=False).head(5).to_dict()
                print(f"    {lc}: {vc}")
            except Exception as e:
                print(f"    {lc}: err {e}")

        # If is_drop_bar is binary, check against a naive body heuristic on clean
        if "is_drop_bar" in old.columns:
            old_drops = int(old.loc[common, "is_drop_bar"].sum())
            c_body = (c.loc[common, "close"] - c.loc[common, "open"]).values
            med_abs = float(np.median(np.abs(c_body)))
            naive_drops = int((c_body < -1.5 * med_abs).sum())
            print(f"\n  is_drop_bar comparison on {len(common):,} aligned bars:")
            print(f"    old pipeline:      {old_drops:>7}  "
                  f"({old_drops/len(common)*100:.2f}%)")
            print(f"    naive body<−1.5×M: {naive_drops:>7}  "
                  f"({naive_drops/len(common)*100:.2f}%)")
            print(f"    median |body|:     {med_abs:.6f}")
    else:
        print(f"\n  No known label columns in old parquet.")
        print(f"  Old columns (first 20): {list(old.columns)[:20]}")


def main():
    clean_dir = Path(CLEAN_DIR)
    old_dir = Path(OLD_DIR)

    clean_files = sorted(clean_dir.glob("*_1M.parquet"))
    print(f"Found {len(clean_files)} clean M1 files")
    print(f"Found {len(list(old_dir.glob('*.parquet')))} old parquets")

    for cf in clean_files:
        # Strip timeframe suffix to find base
        base = cf.stem.replace("_1M", "")

        # Try exact match first
        old_candidates = list(old_dir.glob(f"{base}*.parquet"))
        if not old_candidates:
            # Try looser match on instrument family
            family = base.split("_")[0]
            old_candidates = list(old_dir.glob(f"{family}*.parquet"))

        if not old_candidates:
            print(f"\n[{cf.name}] no old match found")
            continue

        # Prefer the M1 old file if multiple exist
        old_pick = old_candidates[0]
        for c in old_candidates:
            if "_M1" in c.name or c.name == old_candidates[0].name:
                old_pick = c
                break

        try:
            compare_pair(cf, old_pick)
        except Exception as e:
            print(f"\n[{cf.name}] comparison failed: {e}")


if __name__ == "__main__":
    main()
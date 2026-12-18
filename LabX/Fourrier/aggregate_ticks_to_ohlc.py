"""
aggregate_ticks_to_ohlc.py — FIXED
Direct tick → OHLC aggregation. No label detection, no feature engineering.

Key fix: single .agg() call so all columns share the same index.
"""

import numpy as np
import pandas as pd
from pathlib import Path

DATA_DIR = r"C:\Users\PC\GenomeX\LabX\Fourrier\data"
OUTPUT_DIR = r"C:\Users\PC\GenomeX\LabX\Fourrier\ohlc_clean"

TIMEFRAMES = ["1min", "5min", "15min"]
MAX_TICKS = 10_000_000


def load_ticks(path):
    """MT5 tick CSV: Time_MSC,Bid,Ask,Last,Volume,Flags"""
    df = pd.read_csv(
        path, header=0,
        usecols=["Time_MSC", "Bid", "Ask"],
        dtype={"Bid": "float64", "Ask": "float64"},
        nrows=MAX_TICKS,
    )
    df = df.rename(columns={"Time_MSC": "time"})
    df["time"] = pd.to_datetime(df["time"], format="%Y.%m.%d %H:%M:%S.%f", errors="coerce")
    mask = df["time"].isna()
    if mask.any():
        df.loc[mask, "time"] = pd.to_datetime(df.loc[mask, "time"], errors="coerce")
    df = df.dropna(subset=["time", "Bid"]).reset_index(drop=True)

    df["mid"] = (df["Bid"] + df["Ask"]) / 2.0
    df["spread"] = df["Ask"] - df["Bid"]
    return df


def aggregate_to_ohlc(df, rule):
    """
    Aggregate ticks to OHLC using mid price.
    Returns DataFrame with columns: time, open, high, low, close,
                                    tick_count, spread_mean
    """
    indexed = df.set_index("time").sort_index()

    # Single .agg() call — all columns aligned by construction
    bars = indexed.resample(rule).agg(
        open=("mid", "first"),
        high=("mid", "max"),
        low=("mid", "min"),
        close=("mid", "last"),
        tick_count=("mid", "size"),          # size = row count, no NaN
        spread_mean=("spread", "mean"),
    )

    # Drop minutes that had no ticks (open will be NaN)
    bars = bars.dropna(subset=["open"])

    if len(bars) == 0:
        return None

    bars = bars.reset_index()
    return bars


def process_file(tick_path, out_dir):
    name = tick_path.stem
    print(f"\n{name}")

    df = load_ticks(tick_path)
    print(f"  Loaded {len(df):,} ticks  "
          f"({df['time'].min()} → {df['time'].max()})")

    for rule in TIMEFRAMES:
        try:
            bars = aggregate_to_ohlc(df, rule)
            if bars is None or len(bars) < 50:
                print(f"  {rule}: too few bars, skipping")
                continue

            out_name = f"{name}_{rule.replace('min', 'M')}.parquet"
            out_path = out_dir / out_name
            bars.to_parquet(out_path, compression="snappy")

            body = bars["close"] - bars["open"]
            mean_body = float(np.mean(body))
            std_body = float(np.std(body))

            # Sanity: how many gap-minutes did we drop?
            span_min = int((df["time"].max() - df["time"].min()).total_seconds() // 60) + 1
            coverage = len(bars) / span_min if span_min > 0 else 0

            print(f"  {rule}: {len(bars):>8} bars "
                  f"(span {span_min:>7}, coverage {coverage*100:5.1f}%) | "
                  f"body μ={mean_body:+.4f} σ={std_body:.4f} | {out_name}")
        except Exception as e:
            import traceback
            print(f"  {rule}: ERROR {e}")
            traceback.print_exc()


def main():
    root = Path(DATA_DIR)
    out_dir = Path(OUTPUT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)

    tick_files = sorted(root.glob("Ticks_*.csv"))
    print(f"Found {len(tick_files)} tick files")
    print(f"Output: {out_dir}")
    print(f"Timeframes: {TIMEFRAMES}\n")

    for f in tick_files:
        process_file(f, out_dir)

    print(f"\nDone. Files written to {out_dir}")


if __name__ == "__main__":
    main()
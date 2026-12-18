"""
MT5 CSV loader.

Handles MT5 export format:
    Time,Open,High,Low,Close,Volume
    2026.05.23 04:38:00,104209.76000,...

Normalizes to canonical lowercase columns with a DatetimeIndex.
Keeps original capitalized columns intact for compatibility with existing
strategies that expect df['Close'] etc.
"""
import os
import sys

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)
    
from pathlib import Path
from typing import Union
import pandas as pd


MT5_TIME_FORMAT = "%Y.%m.%d %H:%M:%S"


def load_mt5_csv(path: Union[str, Path], tz: str = "UTC") -> pd.DataFrame:
    """
    Load an MT5 CSV export.

    Returns a DataFrame with:
      - DatetimeIndex named 'time'
      - lowercase columns: open, high, low, close, volume
      - original capitalized columns preserved: Open, High, Low, Close, Volume
      - a 'Time' column preserved as the original string
    """
    df = pd.read_csv(path)
    return normalize_mt5_df(df, tz=tz)


def normalize_mt5_df(df: pd.DataFrame, tz: str = "UTC") -> pd.DataFrame:
    """
    Normalize an already-loaded MT5 DataFrame.
    """
    df = df.copy()

    # Detect time column
    time_col = None
    for c in ("Time", "time", "Date", "date", "Datetime", "datetime"):
        if c in df.columns:
            time_col = c
            break
    if time_col is None:
        raise ValueError("No time column found (expected Time/time/Date/Datetime)")

    # Preserve original Time string
    if "Time" not in df.columns:
        df["Time"] = df[time_col].astype(str)

    parsed = pd.to_datetime(df[time_col], format=MT5_TIME_FORMAT, errors="coerce")
    if parsed.isna().all():
        parsed = pd.to_datetime(df[time_col], errors="coerce")
    if parsed.isna().any():
        bad = int(parsed.isna().sum())
        raise ValueError(f"Failed to parse {bad} timestamps in column {time_col}")

    df.index = pd.DatetimeIndex(parsed, name="time")
    if tz:
        df.index = df.index.tz_localize(tz, ambiguous="NaT", nonexistent="shift_forward")

    # Canonical lowercase columns
    rename = {"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"}
    for src, dst in rename.items():
        if src in df.columns and dst not in df.columns:
            df[dst] = df[src]

    # Sort and drop duplicate timestamps
    df = df.sort_index()
    df = df[~df.index.duplicated(keep="last")]

    return df


def ensure_ohlc(df: pd.DataFrame) -> pd.DataFrame:
    """
    Ensure lowercase ohlc columns exist. Returns a copy. Raises if missing.
    Accepts either capitalized or lowercase input.
    """
    out = df.copy()
    mapping = {"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"}
    for src, dst in mapping.items():
        if dst not in out.columns and src in out.columns:
            out[dst] = out[src]
    required = ["open", "high", "low", "close"]
    missing = [c for c in required if c not in out.columns]
    if missing:
        raise ValueError(f"Missing OHLC columns: {missing}")
    if "volume" not in out.columns:
        out["volume"] = 1.0
    return out
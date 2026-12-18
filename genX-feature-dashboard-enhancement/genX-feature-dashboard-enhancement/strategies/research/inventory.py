"""
Data inventory — scan root/data, classify CSVs, emit a manifest.

Does NOT assume any payoff structure. Only inspects what is on disk.
"""

from __future__ import annotations

import os
import sys

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import hashlib
import json
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from strategies.research.mt5_loader import normalize_mt5_df
from strategies.research.symbol_catalog import get_info, Family, ModelingApproach


DATA_ROOT_DEFAULT = Path("data")
MANIFEST_PATH_DEFAULT = Path("data/processed/inventory.json")


@dataclass
class FileReport:
    path: str
    symbol_raw: str          # e.g. "BreakX 1200"
    period: str              # e.g. "M1", "M5"
    family: Optional[str]    # from symbol_catalog
    approach: Optional[str]  # from symbol_catalog
    rows: int
    first_time: Optional[str]
    last_time: Optional[str]
    freq_guess: Optional[str]
    price_decimals_guess: int
    close_min: float
    close_max: float
    close_mean: float
    close_std: float
    ret_std: float
    nan_close: int
    monotonic_time: bool
    hash_sha256: str
    error: Optional[str] = None


def _parse_filename(name: str) -> tuple[str, str]:
    """
    'BreakX 1200_PERIOD_M1_data.csv' -> ('BreakX 1200', 'M1')
    'FiboX_PERIOD_M5_data.csv'       -> ('FiboX', 'M5')
    """
    stem = Path(name).stem  # drop .csv
    if "_PERIOD_" not in stem:
        return stem, "UNKNOWN"
    symbol, rest = stem.split("_PERIOD_", 1)
    period = rest.replace("_data", "").strip("_")
    return symbol.strip(), period.strip()


def _guess_freq(idx: pd.DatetimeIndex) -> Optional[str]:
    if len(idx) < 3:
        return None
    deltas = idx.to_series().diff().dropna()
    if deltas.empty:
        return None
    median = deltas.median()
    return str(median)


def _sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def inspect_file(path: Path) -> FileReport:
    symbol_raw, period = _parse_filename(path.name)

    family = None
    approach = None
    try:
        info = get_info(symbol_raw)
        family = info.family.value
        approach = info.approach.value
    except KeyError:
        pass

    try:
        raw = pd.read_csv(path)
        df = normalize_mt5_df(raw)
        close = df["close"].astype(float)
        ret = np.log(close / close.shift(1)).dropna()

        # guess decimals from string column if available, else from median diff
        decimals = 0
        if "Close" in raw.columns:
            sample = raw["Close"].astype(str).head(200)
            decimals = int(sample.str.split(".").str[-1].str.len().max() or 0)

        return FileReport(
            path=str(path),
            symbol_raw=symbol_raw,
            period=period,
            family=family,
            approach=approach,
            rows=int(len(df)),
            first_time=str(df.index[0]) if len(df) else None,
            last_time=str(df.index[-1]) if len(df) else None,
            freq_guess=_guess_freq(df.index),
            price_decimals_guess=decimals,
            close_min=float(close.min()),
            close_max=float(close.max()),
            close_mean=float(close.mean()),
            close_std=float(close.std()),
            ret_std=float(ret.std()) if len(ret) else 0.0,
            nan_close=int(close.isna().sum()),
            monotonic_time=bool(df.index.is_monotonic_increasing),
            hash_sha256=_sha256_file(path),
        )
    except Exception as e:
        return FileReport(
            path=str(path),
            symbol_raw=symbol_raw,
            period=period,
            family=family,
            approach=approach,
            rows=0, first_time=None, last_time=None, freq_guess=None,
            price_decimals_guess=0,
            close_min=float("nan"), close_max=float("nan"),
            close_mean=float("nan"), close_std=float("nan"), ret_std=float("nan"),
            nan_close=0, monotonic_time=False,
            hash_sha256="", error=str(e),
        )


def scan(data_root: Path = DATA_ROOT_DEFAULT) -> List[FileReport]:
    data_root = Path(data_root)
    reports: List[FileReport] = []
    for p in sorted(data_root.rglob("*.csv")):
        # skip processed/features to avoid recursion into derived data
        if "processed" in p.parts or "features" in p.parts:
            continue
        reports.append(inspect_file(p))
    return reports


def write_manifest(reports: List[FileReport], out: Path = MANIFEST_PATH_DEFAULT) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps([asdict(r) for r in reports], indent=2, default=str))
    return out


def to_dataframe(reports: List[FileReport]) -> pd.DataFrame:
    return pd.DataFrame([asdict(r) for r in reports])


if __name__ == "__main__":
    reports = scan()
    df = to_dataframe(reports)
    write_manifest(reports)
    cols = ["symbol_raw", "period", "family", "approach", "rows", "freq_guess",
            "price_decimals_guess", "close_mean", "close_std", "ret_std", "error"]
    print(df[cols].to_string(index=False))
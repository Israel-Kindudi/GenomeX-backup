"""
Backtest loader — lazily reads backtest_reports/*_summary.csv and *_trades.csv.

Design:
  - list_backtest_runs() : fast (parses filenames + reads 400-byte summaries)
  - load_backtest_trades(run_id) : slow per-run (reads the 3 MB CSV), cached
  - load_backtest_dna(run_id) : slow per-run (reads the 17 MB JSON), cached + sampled

Never appends to trades.jsonl. Backtest data stays in its native files.
"""

import os
import re
import json
import glob
import numpy as np
import pandas as pd
# --- Streamlit optional: works both inside and outside Streamlit ---
try:
    import streamlit as st
    _HAS_ST = True
except ImportError:
    _HAS_ST = False

    class _CacheStub:
        """No-op stand-in for st.cache_data when Streamlit isn't installed."""
        def __call__(self, *args, **kwargs):
            # Support both @st.cache_data and @st.cache_data(ttl=...)
            if args and callable(args[0]) and not kwargs:
                return args[0]
            def deco(fn):
                return fn
            return deco

    class _StreamlitStub:
        cache_data = _CacheStub()

    st = _StreamlitStub()
from typing import Optional, List


# ============================================================================
# PATHS
# ============================================================================
BACKTEST_DIR = "backtest_reports"

# Filename pattern:
#   <strategy>_<symbol>_PERIOD_data_<TF>_<YYYYMMDD>_<HHMMSS>_summary.csv
# Greedy-lazy parsing: strategy & symbol may contain spaces, dashes, parens.
_NAME_RE = re.compile(
    r"^(?P<strategy>.+?)_(?P<symbol>.+?)_PERIOD_data_"
    r"(?P<timeframe>[A-Za-z0-9]+)_(?P<date>\d{8})_(?P<time>\d{6})_(?P<kind>summary|trades|equity|trade_dna)"
)


# ============================================================================
# INDEX — parse filenames + read summary CSVs
# ============================================================================
@st.cache_data(ttl=600)
def list_backtest_runs() -> pd.DataFrame:
    """
    Fast index of all backtest runs.

    Reads only *_summary.csv files (≈400 bytes each).
    With ~1,900 runs, this is ~750 KB total — fast.

    Returns DataFrame with one row per run:
        run_id, strategy, symbol, timeframe, run_timestamp,
        total_trades, win_rate, profit_factor, total_pnl,
        avg_win, avg_loss, win_loss_ratio, max_drawdown,
        sharpe_ratio, return_pct,
        summary_path, trades_path, dna_path
    """
    if not os.path.exists(BACKTEST_DIR):
        return pd.DataFrame()

    summary_files = glob.glob(os.path.join(BACKTEST_DIR, "*_summary.csv"))
    rows = []

    for path in summary_files:
        fname = os.path.basename(path)
        m = _NAME_RE.match(fname)
        if not m:
            continue

        strategy = m.group("strategy")
        symbol = m.group("symbol")
        timeframe = m.group("timeframe")
        date = m.group("date")
        time_str = m.group("time")
        run_id = f"{strategy}__{symbol}__{timeframe}__{date}_{time_str}"

        # Read summary
        try:
            df = pd.read_csv(path)
            if df.empty:
                continue
            s = df.iloc[0].to_dict()
        except Exception:
            continue

        # Paths
        base = fname.replace("_summary.csv", "")
        trades_path = os.path.join(BACKTEST_DIR, base + "_trades.csv")
        dna_path = os.path.join(BACKTEST_DIR, base + "_trade_dna.json")

        rows.append({
            "run_id": run_id,
            "strategy": strategy,
            "symbol": symbol,
            "timeframe": timeframe,
            "run_timestamp": f"{date}_{time_str}",

            "total_trades": s.get("total_trades"),
            "win_rate": s.get("win_rate"),
            "profit_factor": s.get("profit_factor"),
            "total_pnl": s.get("total_pnl"),
            "avg_win": s.get("avg_win"),
            "avg_loss": s.get("avg_loss"),
            "win_loss_ratio": s.get("win_loss_ratio"),
            "max_drawdown": s.get("max_drawdown"),
            "sharpe_ratio": s.get("sharpe_ratio"),
            "return_pct": s.get("return_pct"),

            "summary_path": path,
            "trades_path": trades_path if os.path.exists(trades_path) else None,
            "dna_path": dna_path if os.path.exists(dna_path) else None,
        })

    if not rows:
        return pd.DataFrame()

    df = pd.DataFrame(rows)

    # Trim "_PERIOD_data" suffix from symbol (option A — user chose A)
    df["symbol"] = df["symbol"].str.replace(r"_PERIOD_data$", "", regex=True)

    # Coerce numeric columns
    numeric_cols = [
        "total_trades", "win_rate", "profit_factor", "total_pnl",
        "avg_win", "avg_loss", "win_loss_ratio", "max_drawdown",
        "sharpe_ratio", "return_pct",
    ]
    for c in numeric_cols:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")

    df = df.sort_values(["strategy", "symbol", "run_timestamp"]).reset_index(drop=True)
    return df


# ============================================================================
# PER-RUN TRADES — lazy load
# ============================================================================
@st.cache_data(ttl=600, show_spinner=False)
def load_backtest_trades(run_id: str, max_rows: Optional[int] = None) -> pd.DataFrame:
    """
    Load per-trade DataFrame for a single backtest run.

    Args:
        run_id: from list_backtest_runs()
        max_rows: if not None, sample to this size (deterministic)

    Returns DataFrame normalized to the live-trade schema:
        entry_time, exit_time, symbol, strategy, direction,
        entry_price, exit_price, lot, pnl, close_reason,
        source='backtest', run_id, timeframe
        + derived: holding_minutes, hour, is_win, pnl_per_lot
    """
    index = list_backtest_runs()
    if index.empty:
        return pd.DataFrame()

    row = index[index["run_id"] == run_id]
    if row.empty:
        return pd.DataFrame()
    row = row.iloc[0]

    path = row.get("trades_path")
    if not path or not os.path.exists(path):
        return pd.DataFrame()

    try:
        df = pd.read_csv(path)
    except Exception:
        return pd.DataFrame()

    if df.empty:
        return pd.DataFrame()

    # Sample if requested
    if max_rows and len(df) > max_rows:
        df = df.sample(n=max_rows, random_state=42).sort_values("entry_date").reset_index(drop=True)

    # Normalize columns → live schema
    rename = {
        "entry_date": "entry_time",
        "exit_date": "exit_time",
        "Direction": "direction",
        "Entry Price": "entry_price",
        "Exit Price": "exit_price",
        "Volume": "lot",
        "PnL": "pnl",
        "Reason": "close_reason",
    }
    df = df.rename(columns=rename)

    # Datetime
    for col in ("entry_time", "exit_time"):
        if col in df.columns:
            df[col] = pd.to_datetime(df[col], errors="coerce")

    # Constant metadata
    df["strategy"] = row["strategy"]
    df["symbol"] = row["symbol"]
    df["timeframe"] = row["timeframe"]
    df["run_id"] = run_id
    df["source"] = "backtest"
    df["status"] = "closed"

    # Derived
    if {"entry_time", "exit_time"}.issubset(df.columns):
        df["holding_minutes"] = (df["exit_time"] - df["entry_time"]).dt.total_seconds() / 60
    if "entry_time" in df.columns:
        df["hour"] = df["entry_time"].dt.hour
        df["day_of_week"] = df["entry_time"].dt.day_name()
    if "pnl" in df.columns:
        df["is_win"] = df["pnl"] > 0
    if {"pnl", "lot"}.issubset(df.columns):
        df["pnl_per_lot"] = df["pnl"] / df["lot"].replace(0, pd.NA)

    return df


# ============================================================================
# PER-RUN DNA — lazy load + sample
# ============================================================================
@st.cache_data(ttl=600, show_spinner=False)
def load_backtest_dna(run_id: str, max_trades: int = 500) -> pd.DataFrame:
    """
    Load trade_dna.json for a run, sampled to `max_trades`.
    Returns a DataFrame of DNA-enriched trades (schema mirrors the JSON).
    """
    index = list_backtest_runs()
    if index.empty:
        return pd.DataFrame()

    row = index[index["run_id"] == run_id]
    if row.empty:
        return pd.DataFrame()
    row = row.iloc[0]

    path = row.get("dna_path")
    if not path or not os.path.exists(path):
        return pd.DataFrame()

    try:
        with open(path, "r") as f:
            data = json.load(f)
    except Exception:
        return pd.DataFrame()

    if not isinstance(data, list) or not data:
        return pd.DataFrame()

    if len(data) > max_trades:
        # Deterministic sample
        rng = np.random.default_rng(42)
        idx = rng.choice(len(data), size=max_trades, replace=False)
        data = [data[i] for i in sorted(idx)]

    df = pd.DataFrame(data)
    df["run_id"] = run_id
    df["strategy"] = row["strategy"]
    df["symbol"] = row["symbol"]
    df["timeframe"] = row["timeframe"]
    return df


# ============================================================================
# COVERAGE MATRIX — aggregated view for Overview page
# ============================================================================
@st.cache_data(ttl=600)
def backtest_coverage() -> pd.DataFrame:
    """
    Aggregate runs by (strategy, symbol) for the Overview coverage matrix.
    Returns one row per (strategy, symbol):
        runs, total_trades, avg_win_rate, avg_sharpe, avg_pf, sum_pnl
    """
    df = list_backtest_runs()
    if df.empty:
        return pd.DataFrame()

    agg = df.groupby(["strategy", "symbol"]).agg(
        runs=("run_id", "count"),
        total_trades=("total_trades", "sum"),
        avg_win_rate=("win_rate", "mean"),
        avg_sharpe=("sharpe_ratio", "mean"),
        avg_pf=("profit_factor", "mean"),
        sum_pnl=("total_pnl", "sum"),
    ).reset_index()

    return agg.sort_values(["strategy", "symbol"]).reset_index(drop=True)
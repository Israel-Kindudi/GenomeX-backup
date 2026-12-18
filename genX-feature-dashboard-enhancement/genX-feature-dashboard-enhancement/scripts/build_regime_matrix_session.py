#!/usr/bin/env python
"""
Build the Strategy × Regime × Session matrix from live trades.

Option A: Recompute regime at each trade's ENTRY TIME using the extended
LiveRegimeDetector (with efficiency_ratio, vol_zscore, session).

Bars are fetched once per (symbol, timeframe) via mt5.copy_rates_range,
cached to parquet.

Outputs:
  - Rich tables to terminal
  - mining_results/regime_matrix_session_YYYYMMDD_HHMMSS.parquet
  - mining_results/bar_cache/<symbol>_<tf>_v1.parquet

Usage:
  python scripts/build_regime_matrix_s ession.py --max-trades 5
  python scripts/build_regime_matrix_session.py --symbols "PainX 1200"
  python scripts/build_regime_matrix_session.py
"""

import os
import sys
import json
import argparse
from datetime import datetime, timedelta

import pandas as pd
import numpy as np
import MetaTrader5 as mt5

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.progress import (
    Progress, SpinnerColumn, BarColumn, TextColumn,
    TimeElapsedColumn, MofNCompleteColumn,
)
from rich import box

# Project root
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from mining.market_regime_detector_live import LiveRegimeDetector, classify_session
from mt5_connection_multi_terminal_v1 import MT5Connection

console = Console()

TRADES_FILE  = "research_data/trades.jsonl"
OUT_DIR      = "mining_results"
CACHE_DIR    = os.path.join(OUT_DIR, "bar_cache")
CACHE_VERSION = "v1"
LOOKBACK_BARS = 200
MIN_TRADES_PER_CELL = 15

# ============================================================================
# BROKER TIMEZONE OFFSET
# ----------------------------------------------------------------------------
# MT5 copy_rates_range returns bar times in the BROKER'S server timezone.
# Live trade entry_time is written with datetime.now() — LOCAL machine time.
# If broker offset != machine-local offset, slicing breaks.
#
# Set this based on the timezone diagnostic output.
# Values: integer hours, e.g. +2 for EET (Weltrade winter), +3 for EEST (summer)
# If broker server is UTC, set to 0.
BROKER_UTC_OFFSET_HOURS = 3  # ← OVERRIDE AFTER RUNNING THE TIMEZONE DIAGNOSTIC
# ============================================================================


# ============================================================================
# LOAD TRADES
# ============================================================================
def load_live_trades(path=TRADES_FILE) -> pd.DataFrame:
    if not os.path.exists(path):
        console.print(f"[red]✗ {path} not found.[/red]")
        return pd.DataFrame()

    records = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    if not records:
        return pd.DataFrame()

    df = pd.DataFrame(records)
    for col in ("entry_time", "exit_time"):
        if col in df.columns:
            df[col] = pd.to_datetime(df[col], errors="coerce")

    # Closed only, with pnl
    df = df[(df["status"] == "closed") & df["pnl"].notna()].copy()
    df = df[df["entry_time"].notna()].copy()

    # Direction normalization
    if "action" in df.columns:
        df["direction"] = df["action"]

    # Derive holding
    if {"entry_time", "exit_time"}.issubset(df.columns):
        df["holding_minutes"] = (
            (df["exit_time"] - df["entry_time"]).dt.total_seconds() / 60
        )

    return df


# ============================================================================
# BAR FETCHING (direct mt5.copy_rates_range)
# ============================================================================
def _tf_to_mt5(timeframe: str):
    key = timeframe.upper()
    return {
        "M1":  mt5.TIMEFRAME_M1,
        "M5":  mt5.TIMEFRAME_M5,
        "M15": mt5.TIMEFRAME_M15,
        "M30": mt5.TIMEFRAME_M30,
        "H1":  mt5.TIMEFRAME_H1,
        "H4":  mt5.TIMEFRAME_H4,
        "D1":  mt5.TIMEFRAME_D1,
    }.get(key)


def _cache_path(symbol: str, timeframe: str) -> str:
    safe = symbol.replace(" ", "_").replace("/", "_")
    return os.path.join(CACHE_DIR, f"{safe}_{timeframe}_{CACHE_VERSION}.parquet")


def _fetch_bars_from_mt5(symbol: str, timeframe: str,
                          start_dt: datetime, end_dt: datetime,
                          bars_extra: int = 500) -> pd.DataFrame:
    """
    Fetch bars covering [start_dt - bars_extra, end_dt] for a symbol/timeframe.
    Returns DataFrame with columns: time, Open, High, Low, Close.
    """
    mt5_tf = _tf_to_mt5(timeframe)
    if mt5_tf is None:
        return pd.DataFrame()

    # Extend start backward for detector lookback at first trade
    tf_minutes = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440}
    minutes = tf_minutes.get(timeframe.upper(), 5)
    start_extended = start_dt - timedelta(minutes=minutes * bars_extra)

    # Sanity: symbol must be visible
    info = mt5.symbol_info(symbol)
    if info is None:
        return pd.DataFrame()
    if not info.visible:
        mt5.symbol_select(symbol, True)

    # copy_rates_range expects naive datetime (broker time)
    rates = mt5.copy_rates_range(symbol, mt5_tf, start_extended, end_dt)
    if rates is None or len(rates) == 0:
        return pd.DataFrame()

    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s", errors="coerce")
    df = df.rename(columns={
        "open": "Open", "high": "High", "low": "Low", "close": "Close"
    })
    df = df[["time", "Open", "High", "Low", "Close"]].dropna().reset_index(drop=True)

    # IMPORTANT: convert broker time → UTC-equivalent by subtracting broker offset
    # so it's comparable with live entry_time (assumed UTC)
    if BROKER_UTC_OFFSET_HOURS:
        df["time"] = df["time"] - timedelta(hours=BROKER_UTC_OFFSET_HOURS)

    return df


def load_or_fetch_bars(symbol: str, timeframe: str,
                        start_dt: datetime, end_dt: datetime,
                        use_cache: bool = True) -> pd.DataFrame:
    os.makedirs(CACHE_DIR, exist_ok=True)
    cp = _cache_path(symbol, timeframe)

    if use_cache and os.path.exists(cp):
        try:
            cached = pd.read_parquet(cp)
            cached["time"] = pd.to_datetime(cached["time"], errors="coerce")
            if (not cached.empty
                and cached["time"].min() <= start_dt
                and cached["time"].max() >= end_dt):
                return cached
        except Exception:
            pass

    # Resolve GenX → MT5 symbol if needed
    mt5_sym = MT5Connection().resolve_genx_symbol(symbol) or symbol
    df = _fetch_bars_from_mt5(mt5_sym, timeframe, start_dt, end_dt)
    if not df.empty:
        try:
            df.to_parquet(cp, index=False, compression="zstd")
        except Exception:
            pass
    return df


# ============================================================================
# REGIME COMPUTATION PER TRADE
# ============================================================================
def compute_regime_for_trades(trades: pd.DataFrame,
                               use_cache: bool = True) -> pd.DataFrame:
    detector = LiveRegimeDetector()

    trades = trades.copy()
    if "timeframe" not in trades.columns:
        trades["timeframe"] = "M5"

    groups = trades.groupby(["symbol", "timeframe"], dropna=False)
    results = []

    with Progress(
        SpinnerColumn(),
        TextColumn("[cyan]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Computing regimes…", total=len(groups))

        for (symbol, timeframe), grp in groups:
            progress.update(task, description=f"[cyan]{symbol} {timeframe}")

            start = grp["entry_time"].min()
            end   = grp["entry_time"].max()

            try:
                bars = load_or_fetch_bars(symbol, timeframe, start, end, use_cache)
            except Exception as e:
                console.print(f"[red]Bar fetch error {symbol} {timeframe}: {e}[/red]")
                bars = pd.DataFrame()

            if bars.empty:
                for _, t in grp.iterrows():
                    results.append({
                        **t.to_dict(),
                        "regime_new": "NO_BARS",
                        "session": classify_session(t["entry_time"]).value,
                        "efficiency_ratio": np.nan,
                        "vol_zscore": np.nan,
                        "adx": np.nan,
                        "atr_ratio_pct": np.nan,
                        "slope": np.nan,
                    })
                progress.advance(task)
                continue

            bars = bars.sort_values("time").reset_index(drop=True)
            times = bars["time"].values

            for _, trade in grp.iterrows():
                entry_time = trade["entry_time"]
                mask = bars["time"] <= entry_time
                window = bars.loc[mask].tail(LOOKBACK_BARS)

                if len(window) < 50:
                    regime_name = "INSUFFICIENT"
                    metrics = {}
                else:
                    try:
                        df_slice = window[["Open", "High", "Low", "Close"]]
                        regime, metrics = detector.detect(df_slice, dt_utc=entry_time)
                        regime_name = regime.name
                    except Exception as e:
                        regime_name = "ERROR"
                        metrics = {"error": str(e)}

                results.append({
                    **trade.to_dict(),
                    "regime_new": regime_name,
                    "session": metrics.get("session", classify_session(entry_time).value),
                    "efficiency_ratio": metrics.get("efficiency_ratio", np.nan),
                    "vol_zscore": metrics.get("vol_zscore", np.nan),
                    "adx": metrics.get("adx", np.nan),
                    "atr_ratio_pct": metrics.get("atr_ratio_pct", np.nan),
                    "slope": metrics.get("slope", np.nan),
                })

            progress.advance(task)

    return pd.DataFrame(results)


# ============================================================================
# AGGREGATIONS
# ============================================================================
def aggregate(df: pd.DataFrame, group_cols) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()

    def _sharpe(x):
        if len(x) < 2 or x.std() == 0:
            return np.nan
        return x.mean() / x.std()

    g = df.groupby(group_cols).agg(
        trades=("pnl", "count"),
        win_rate=("pnl", lambda x: (x > 0).mean() * 100),
        avg_pnl=("pnl", "mean"),
        total_pnl=("pnl", "sum"),
        std_pnl=("pnl", "std"),
        per_trade_sharpe=("pnl", _sharpe),
        avg_hold_min=("holding_minutes", "mean"),
    ).reset_index()

    for c in ("win_rate", "avg_pnl", "total_pnl", "per_trade_sharpe"):
        if c in g.columns:
            g[c] = g[c].round(3)
    if "avg_hold_min" in g.columns:
        g["avg_hold_min"] = g["avg_hold_min"].round(0)

    return g


# ============================================================================
# RENDER
# ============================================================================
def render_table(title, df, max_rows=40):
    if df.empty:
        console.print(f"[dim]No data for {title}[/dim]")
        return
    t = Table(title=title, box=box.ROUNDED, header_style="bold cyan")
    for col in df.columns:
        justify = "right" if df[col].dtype.kind in "if" else "left"
        t.add_column(str(col), justify=justify, no_wrap=False)
    for _, r in df.head(max_rows).iterrows():
        row_vals = []
        for col in df.columns:
            v = r[col]
            if pd.isna(v):
                row_vals.append("—")
            elif isinstance(v, float):
                if "sharpe" in col.lower():
                    color = "green" if v > 0.1 else ("red" if v < -0.1 else "yellow")
                    row_vals.append(f"[{color}]{v:.3f}[/{color}]")
                elif "rate" in col.lower():
                    row_vals.append(f"{v:.1f}%")
                elif "pnl" in col.lower():
                    color = "green" if v >= 0 else "red"
                    row_vals.append(f"[{color}]${v:+.2f}[/{color}]")
                else:
                    row_vals.append(f"{v:.3f}")
            else:
                row_vals.append(str(v))
        t.add_row(*row_vals)
    console.print(t)


# ============================================================================
# MAIN
# ============================================================================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-cache", action="store_true",
                    help="Ignore bar cache, force refetch from MT5")
    ap.add_argument("--symbols", nargs="*", default=None,
                    help="Restrict to these symbols")
    ap.add_argument("--max-trades", type=int, default=None,
                    help="Sample N trades for a fast test run")
    args = ap.parse_args()

    console.print()
    console.rule("[bold cyan]🌊 STRATEGY × REGIME × SESSION MATRIX[/bold cyan]")

    trades = load_live_trades()
    if trades.empty:
        console.print("[red]No live trades loaded.[/red]")
        return 1

    if args.symbols:
        trades = trades[trades["symbol"].isin(args.symbols)].copy()

    if args.max_trades and len(trades) > args.max_trades:
        trades = trades.sample(n=args.max_trades, random_state=42).copy()

    console.print(f"[cyan]Loaded {len(trades):,} closed live trades[/cyan]")
    console.print(f"[dim]Symbols: {sorted(trades['symbol'].unique().tolist())}[/dim]")
    console.print(f"[yellow]Broker UTC offset: {BROKER_UTC_OFFSET_HOURS:+d}h[/yellow]")

    # Connect MT5
    console.print("[dim]Connecting to MT5…[/dim]")
    conn = MT5Connection()
    if not conn.connect():
        console.print("[red]✗ MT5 connection failed.[/red]")
        return 1
    console.print("[green]✓ MT5 connected[/green]")

    # Compute regimes
    enriched = compute_regime_for_trades(trades, use_cache=not args.no_cache)
    conn.disconnect()

    if enriched.empty:
        console.print("[red]No trades enriched.[/red]")
        return 1

    # --- Aggregations ---
    by_regime  = aggregate(enriched, ["regime_new"])
    by_session = aggregate(enriched, ["session"])
    by_strategy = aggregate(enriched, ["strategy"])
    by_strat_regime  = aggregate(enriched, ["strategy", "regime_new"])
    by_strat_session = aggregate(enriched, ["strategy", "session"])
    by_regime_session = aggregate(enriched, ["regime_new", "session"])
    full_matrix = aggregate(enriched, ["strategy", "regime_new", "session"])

    # --- Render ---
    console.print()
    render_table("📊 Regime (recomputed, entry-time)", by_regime)
    console.print()
    render_table("📊 Session", by_session)
    console.print()
    render_table("📊 Strategy", by_strategy)
    console.print()
    render_table("📊 Strategy × Regime", by_strat_regime)
    console.print()
    render_table("📊 Strategy × Session", by_strat_session)
    console.print()
    render_table("📊 Regime × Session", by_regime_session)

    trusted = full_matrix[full_matrix["trades"] >= MIN_TRADES_PER_CELL]
    trusted = trusted.sort_values("per_trade_sharpe", ascending=False)
    console.print()
    render_table(
        f"📊 Strategy × Regime × Session (cells ≥ {MIN_TRADES_PER_CELL} trades, top 40)",
        trusted, max_rows=40,
    )

    # --- Save ---
    os.makedirs(OUT_DIR, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    parquet_path = os.path.join(OUT_DIR, f"regime_matrix_session_{ts}.parquet")
    enriched.to_parquet(parquet_path, index=False, compression="zstd")
    console.print()
    console.print(Panel.fit(
        f"[green]✅ Saved enriched trades:[/green] {parquet_path}",
        border_style="green",
    ))

    _print_session_summary(by_session, by_regime_session)

    return 0


def _print_session_summary(by_session, by_regime_session):
    console.print()
    console.rule("[bold cyan]🎯 SESSION SIGNAL SUMMARY[/bold cyan]")

    if not by_session.empty:
        sharpes = by_session["per_trade_sharpe"].dropna()
        if len(sharpes) >= 2:
            spread = sharpes.max() - sharpes.min()
            verdict = (
                "[green]STRONG[/green]"     if spread > 0.3 else
                "[yellow]MODERATE[/yellow]" if spread > 0.15 else
                "[red]WEAK[/red]"
            )
            console.print(f"  Session Sharpe spread: [bold]{spread:.3f}[/bold]  →  {verdict}")

    if not by_regime_session.empty:
        trusted = by_regime_session[by_regime_session["trades"] >= 15]
        if not trusted.empty:
            best = trusted.sort_values("per_trade_sharpe", ascending=False).head(3)
            worst = trusted.sort_values("per_trade_sharpe").head(3)

            console.print("\n  [green]Top 3 (regime × session):[/green]")
            for _, r in best.iterrows():
                console.print(
                    f"    {r['regime_new']:<22} {r['session']:<15} "
                    f"n={int(r['trades']):>4}  "
                    f"win={r['win_rate']:>5.1f}%  "
                    f"sharpe={r['per_trade_sharpe']:+.3f}"
                )
            console.print("\n  [red]Bottom 3 (regime × session):[/red]")
            for _, r in worst.iterrows():
                console.print(
                    f"    {r['regime_new']:<22} {r['session']:<15} "
                    f"n={int(r['trades']):>4}  "
                    f"win={r['win_rate']:>5.1f}%  "
                    f"sharpe={r['per_trade_sharpe']:+.3f}"
                )

    console.print()


if __name__ == "__main__":
    raise SystemExit(main())
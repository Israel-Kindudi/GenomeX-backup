"""
walkforward_v3.py — walk-forward parameter search + out-of-sample evaluation.

Protocol:
  - 5 folds (fold = 4000 bars), rolling windows on a 20000-bar history.
  - Per fold: train [8000], validate [4000], test [4000].
  - Random search N samples on train, top-K re-evaluated on validate,
    winner evaluated once on test.
  - Objective: pnl / abs(max_dd), min trades filter.
  - Spread + MM logic inherited from sim_addons_v3.

Outputs:
  backtest_reports/walkforward/<strategy>_<symbol>_<tf>/fold_<k>.json
  backtest_reports/walkforward/<strategy>_<symbol>_<tf>/summary.json
  backtest_reports/walkforward/summary.csv

Usage:
  python scripts/walkforward_v3.py --data-root data/clean --timeframes M1,M5 \
      --strategies ScalpingEMARibbon,ScalpingVolBreakout,TrendDonchianATR \
      --config cycles/mm_config.json --samples 50 --topk 5
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from dataclasses import dataclass, asdict, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Type, Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import numpy as np
import pandas as pd
from rich.console import Console
from rich.progress import (
    Progress, BarColumn, TextColumn, TimeElapsedColumn,
    TimeRemainingColumn, MofNCompleteColumn, SpinnerColumn,
)
from rich.table import Table
from rich.panel import Panel
from rich.text import Text

from scripts.sim_addons_v3 import (
    SimResult,
    simulate_one,
    load_mm_config,
    load_specs,
    discover_csvs,
    DEFAULT_MM_CONFIG,
    DEFAULT_SPECS_PATH,
)
from strategies.registry_addons import ADDON_REGISTRY
from strategies.research.mt5_loader import normalize_mt5_df

console = Console()

MIN_TEST_TRADES = 50
DEFAULT_SAMPLES = 50
DEFAULT_TOPK = 5
FOLD_SIZE = 4000
TRAIN_SIZE = 8000
VALIDATE_SIZE = 4000
TEST_SIZE = 4000


# ---------- objective ----------

def objective(r: SimResult, min_trades: int = MIN_TEST_TRADES) -> float:
    """pnl / abs(max_dd). Returns -inf if too few trades."""
    if r.trades < min_trades:
        return float("-inf")
    if r.max_dd == 0:
        return r.total_pnl
    return r.total_pnl / abs(r.max_dd)


# ---------- parameter sampling ----------

def sample_params(search_space: Dict[str, tuple], rng: random.Random) -> Dict[str, Any]:
    """Random sample from search_space. Integers stay integers."""
    params = {}
    for name, (lo, hi) in search_space.items():
        if isinstance(lo, int) and isinstance(hi, int):
            params[name] = rng.randint(lo, hi)
        else:
            params[name] = rng.uniform(float(lo), float(hi))
    return params


# ---------- fold slicing ----------

def make_folds(n_rows: int) -> List[Dict[str, int]]:
    """
    Returns a list of fold dicts with train/validate/test start/end indices.

    Fold k:
      train    = [k*FOLD_SIZE              : k*FOLD_SIZE + TRAIN_SIZE]
      validate = [k*FOLD_SIZE + TRAIN_SIZE : k*FOLD_SIZE + TRAIN_SIZE + VALIDATE_SIZE]
      test     = [k*FOLD_SIZE + TRAIN_SIZE + VALIDATE_SIZE
                  : k*FOLD_SIZE + TRAIN_SIZE + VALIDATE_SIZE + TEST_SIZE]

    Stops when the test window would exceed n_rows.
    """
    folds = []
    k = 0
    while True:
        train_start = k * FOLD_SIZE
        train_end = train_start + TRAIN_SIZE
        val_end = train_end + VALIDATE_SIZE
        test_end = val_end + TEST_SIZE
        if test_end > n_rows:
            break
        folds.append({
            "fold": k,
            "train_start": train_start,
            "train_end": train_end,
            "validate_start": train_end,
            "validate_end": val_end,
            "test_start": val_end,
            "test_end": test_end,
        })
        k += 1
    return folds


# ---------- per-fold walk-forward ----------

def walk_forward_one(
    strategy_name: str,
    strategy_cls: Type,
    df: pd.DataFrame,
    symbol: str,
    timeframe: str,
    use_spread: bool,
    slippage: float,
    point_size_fallback: float,
    symbol_spec: Optional[dict],
    mm_cfg: dict,
    samples: int,
    topk: int,
    seed: int,
    progress_cb=None,
) -> dict:
    """
    Run walk-forward for a single (strategy, symbol, timeframe) tuple.
    Returns a dict with per-fold results and aggregate OOS metrics.
    """
    rng = random.Random(seed)
    folds = make_folds(len(df))
    if not folds:
        return {"error": "not enough rows for any fold", "folds": []}

    search_space = getattr(strategy_cls, "search_space", {})
    if not search_space:
        return {"error": "strategy has no search_space", "folds": []}

    fold_results = []
    oos_pnl_curve = []

    for fold in folds:
        # slice the dataframe
        train_df = df.iloc[fold["train_start"]:fold["train_end"]].copy()
        val_df = df.iloc[fold["validate_start"]:fold["validate_end"]].copy()
        test_df = df.iloc[fold["test_start"]:fold["test_end"]].copy()

        # --- random search on train ---
        candidates = []
        for i in range(samples):
            params = sample_params(search_space, rng)
            try:
                strat = strategy_cls(**params)
            except TypeError:
                # if strategy doesn't accept these kwargs, skip
                continue
            r = simulate_one(
                strat, train_df, strategy_name, symbol, timeframe,
                use_spread=use_spread,
                slippage_per_side=slippage,
                point_size_fallback=point_size_fallback,
                symbol_spec=symbol_spec,
                mm_cfg=mm_cfg,
            )
            candidates.append((objective(r, min_trades=20), params, r))

            if progress_cb is not None:
                progress_cb(i + 1, samples, fold["fold"])

        # --- top-K on validate ---
        candidates.sort(key=lambda t: t[0], reverse=True)
        topk_list = candidates[:topk]

        val_scored = []
        for _, params, _ in topk_list:
            strat = strategy_cls(**params)
            r = simulate_one(
                strat, val_df, strategy_name, symbol, timeframe,
                use_spread=use_spread,
                slippage_per_side=slippage,
                point_size_fallback=point_size_fallback,
                symbol_spec=symbol_spec,
                mm_cfg=mm_cfg,
            )
            val_scored.append((objective(r, min_trades=20), params, r))

        val_scored.sort(key=lambda t: t[0], reverse=True)
        best_val_score, best_params, best_val_r = val_scored[0]

        # --- winner on test ---
        strat = strategy_cls(**best_params)
        test_r = simulate_one(
            strat, test_df, strategy_name, symbol, timeframe,
            use_spread=use_spread,
            slippage_per_side=slippage,
            point_size_fallback=point_size_fallback,
            symbol_spec=symbol_spec,
            mm_cfg=mm_cfg,
        )

        fold_results.append({
            "fold": fold["fold"],
            "train_range": [fold["train_start"], fold["train_end"]],
            "validate_range": [fold["validate_start"], fold["validate_end"]],
            "test_range": [fold["test_start"], fold["test_end"]],
            "chosen_params": best_params,
            "train_objective": best_val_score,  # actually validate
            "val_trades": best_val_r.trades,
            "val_pnl": best_val_r.total_pnl,
            "val_max_dd": best_val_r.max_dd,
            "val_pf": best_val_r.profit_factor if hasattr(best_val_r, "profit_factor") else None,
            "test_trades": test_r.trades,
            "test_pnl": test_r.total_pnl,
            "test_max_dd": test_r.max_dd,
            "test_win_rate": round(test_r.wins / test_r.trades, 4) if test_r.trades else 0.0,
            "test_pf": (
                round(test_r.gross_win / abs(test_r.gross_loss), 3)
                if test_r.gross_loss < 0 else None
            ),
            "test_objective": objective(test_r),
            "test_exit_sl": test_r.exit_sl,
            "test_exit_sl_moved": test_r.exit_sl_moved,
            "test_exit_tp": test_r.exit_tp,
        })

        oos_pnl_curve.append(test_r.total_pnl)

    # aggregate OOS
    total_oos_pnl = sum(f["test_pnl"] for f in fold_results)
    max_oos_dd = min((f["test_max_dd"] for f in fold_results), default=0.0)
    total_oos_trades = sum(f["test_trades"] for f in fold_results)
    total_oos_wins = sum(
        round(f["test_win_rate"] * f["test_trades"]) for f in fold_results
    )
    oos_calmar = total_oos_pnl / abs(max_oos_dd) if max_oos_dd < 0 else None

    return {
        "strategy": strategy_name,
        "symbol": symbol,
        "timeframe": timeframe,
        "folds": fold_results,
        "oos_total_pnl": total_oos_pnl,
        "oos_max_dd": max_oos_dd,
        "oos_trades": total_oos_trades,
        "oos_wins": total_oos_wins,
        "oos_win_rate": round(total_oos_wins / total_oos_trades, 4) if total_oos_trades else 0.0,
        "oos_calmar": oos_calmar,
        "oos_pnl_curve": oos_pnl_curve,
    }


# ---------- summary tables ----------

def make_summary_table(results: List[dict]) -> Table:
    t = Table(title="Walk-Forward Summary (OOS)", expand=True)
    t.add_column("Strategy", style="cyan", no_wrap=True)
    t.add_column("Symbol", style="magenta", no_wrap=True)
    t.add_column("TF", no_wrap=True)
    t.add_column("Folds", justify="right")
    t.add_column("OOS Trades", justify="right")
    t.add_column("OOS Win%", justify="right")
    t.add_column("OOS PF", justify="right")
    t.add_column("OOS PnL", justify="right")
    t.add_column("OOS MaxDD", justify="right")
    t.add_column("OOS Calmar", justify="right")

    def calmar_style(c):
        if c is None:
            return "dim"
        if c >= 1.0:
            return "bright_green"
        if c >= 0.5:
            return "yellow"
        return "bright_red"

    rows = []
    for r in results:
        if "error" in r:
            continue
        # reconstruct OOS PF from folds
        gw = sum(
            f["test_pnl"] for f in r["folds"] if f["test_pnl"] > 0
        )
        gl = sum(
            f["test_pnl"] for f in r["folds"] if f["test_pnl"] < 0
        )
        pf = gw / abs(gl) if gl < 0 else None
        rows.append((r, pf))

    rows.sort(key=lambda t: t[0].get("oos_calmar") or float("-inf"), reverse=True)

    for r, pf in rows:
        t.add_row(
            r["strategy"][:20],
            r["symbol"][:16],
            r["timeframe"],
            f"{len(r['folds'])}",
            f"{r['oos_trades']}",
            f"{100*r['oos_win_rate']:.1f}",
            f"{pf:.2f}" if pf is not None else "—",
            f"{r['oos_total_pnl']:+.0f}",
            f"{r['oos_max_dd']:.0f}",
            Text(
                f"{r['oos_calmar']:.2f}" if r['oos_calmar'] is not None else "—",
                style=calmar_style(r['oos_calmar']),
            ),
        )
    return t


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-root", default="data/clean")
    ap.add_argument("--out", default="backtest_reports/walkforward")
    ap.add_argument("--config", default=DEFAULT_MM_CONFIG)
    ap.add_argument("--specs", default=DEFAULT_SPECS_PATH)
    ap.add_argument("--strategies", default="ScalpingEMARibbon,ScalpingVolBreakout,TrendDonchianATR")
    ap.add_argument("--symbols", default="")
    ap.add_argument("--timeframes", default="M1,M5")
    ap.add_argument("--tail", type=int, default=20000)
    ap.add_argument("--no-spread", action="store_true")
    ap.add_argument("--slippage", type=float, default=0.0)
    ap.add_argument("--point-size", type=float, default=0.01)
    ap.add_argument("--samples", type=int, default=DEFAULT_SAMPLES)
    ap.add_argument("--topk", type=int, default=DEFAULT_TOPK)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    data_root = Path(args.data_root)
    if not data_root.exists():
        console.print(f"[red]Data root not found: {data_root}[/]")
        sys.exit(1)

    mm_cfg = load_mm_config(args.config)
    specs = load_specs(args.specs)
    use_spread = not args.no_spread

    symbols_filter = {s.strip() for s in args.symbols.split(",") if s.strip()} if args.symbols else None
    timeframes_filter = {s.strip() for s in args.timeframes.split(",") if s.strip()} if args.timeframes else None

    files = discover_csvs(data_root, symbols_filter, timeframes_filter)
    if not files:
        console.print("[red]No matching files.[/]")
        sys.exit(1)

    wanted = {s.strip() for s in args.strategies.split(",") if s.strip()}
    strategies = {k: v for k, v in ADDON_REGISTRY.items() if k in wanted}
    if not strategies:
        console.print("[red]No strategies matched.[/]")
        sys.exit(1)

    console.print(Panel.fit(
        f"[bold]Walk-Forward v3[/bold]\n"
        f"Data root:    {data_root}\n"
        f"Files:        {len(files)}\n"
        f"Strategies:   {list(strategies.keys())}\n"
        f"Timeframes:   {timeframes_filter or 'all'}\n"
        f"Total runs:   {len(files) * len(strategies)}\n"
        f"Samples/fold: {args.samples}\n"
        f"TopK:         {args.topk}\n"
        f"Spread:       {'ON' if use_spread else 'OFF'}\n"
        f"Objective:    pnl / abs(max_dd), min 50 trades",
        title="Configuration",
    ))

    work = [
        (name, cls, path, symbol, tf)
        for name, cls in strategies.items()
        for path, symbol, tf in files
    ]

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    results = []
    errors = []

    progress = Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
        console=console,
    )
    task = progress.add_task("walk-forward", total=len(work))

    t0 = time.time()
    with progress:
        for idx, (name, cls, path, symbol, tf) in enumerate(work, 1):
            progress.update(task, description=f"{name} | {symbol} | {tf}")
            try:
                df = normalize_mt5_df(pd.read_csv(path))
                if args.tail and len(df) > args.tail:
                    df = df.tail(args.tail).copy()
            except Exception as e:
                errors.append({"strategy": name, "symbol": symbol, "tf": tf, "error": str(e)})
                progress.advance(task)
                continue

            try:
                r = walk_forward_one(
                    strategy_name=name,
                    strategy_cls=cls,
                    df=df,
                    symbol=symbol,
                    timeframe=tf,
                    use_spread=use_spread,
                    slippage=args.slippage,
                    point_size_fallback=args.point_size,
                    symbol_spec=specs.get(symbol),
                    mm_cfg=mm_cfg,
                    samples=args.samples,
                    topk=args.topk,
                    seed=args.seed + idx,
                )
                results.append(r)
            except Exception as e:
                errors.append({"strategy": name, "symbol": symbol, "tf": tf, "error": str(e)})
            progress.advance(task)

    elapsed = time.time() - t0
    console.rule(f"[bold]Walk-forward complete in {elapsed/60:.1f} min[/]")
    console.print(make_summary_table(results))

    # write per-run JSON
    for r in results:
        if "error" in r:
            continue
        d = out_dir / f"{r['strategy']}_{r['symbol'].replace(' ', '_')}_{r['timeframe']}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "summary.json").write_text(json.dumps(r, indent=2, default=str))
        for f in r["folds"]:
            (d / f"fold_{f['fold']}.json").write_text(json.dumps(f, indent=2, default=str))

    # write aggregate CSV
    rows = []
    for r in results:
        if "error" in r:
            continue
        rows.append({
            "strategy": r["strategy"],
            "symbol": r["symbol"],
            "timeframe": r["timeframe"],
            "folds": len(r["folds"]),
            "oos_trades": r["oos_trades"],
            "oos_win_rate": r["oos_win_rate"],
            "oos_total_pnl": r["oos_total_pnl"],
            "oos_max_dd": r["oos_max_dd"],
            "oos_calmar": r["oos_calmar"],
        })
    pd.DataFrame(rows).to_csv(out_dir / "summary.csv", index=False)
    console.print(f"\n[green]Wrote[/green] {out_dir}/summary.csv")

    if errors:
        console.rule("[red]Errors[/red]")
        for e in errors[:20]:
            console.print(f"[red]{e['strategy']} {e['symbol']} {e['tf']}: {e['error']}[/]")


if __name__ == "__main__":
    main()
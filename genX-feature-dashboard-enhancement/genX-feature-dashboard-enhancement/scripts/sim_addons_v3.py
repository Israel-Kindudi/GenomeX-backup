"""
sim_addons_v3.py — live money-management simulator.

Models the EXACT SL-management logic from cycles/money_management_alpha.py:
  - breakeven move at BREAKEVEN_TRIGGER_PCT of TP progress
  - trailing profit-lock ratchet at PROFIT_LOCK_STEP_PCT / PROFIT_LOCK_KEEP_PCT
  - per-symbol point and stops_level from data/processed/broker_specs_cache.json
  - skips any SL move that violates broker minimum stop distance

Does NOT model per-symbol profit locks, reverse-on-loss, or global target.
Those need portfolio state and are out of scope for a single-position sim.

Exit categories: exit_tp, exit_sl (with exit_sl_original / exit_sl_moved split),
                 exit_tenor, exit_signal.
No exit_plock — the live system moves SL, it does not close on lock.

Optional callbacks (used by the dashboard wrapper):
  event_cb(kind, payload)      — emits trade_open, trade_close, sl_move, sl_skip, error
  progress_cb(current_bar, total_bars)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass, asdict, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Type

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import numpy as np
import pandas as pd
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.progress import (
    Progress, BarColumn, TextColumn, TimeElapsedColumn,
    TimeRemainingColumn, MofNCompleteColumn, SpinnerColumn,
)
from rich.table import Table
from rich.text import Text

from strategies.research.mt5_loader import normalize_mt5_df
from strategies.registry_addons import ADDON_REGISTRY

console = Console()

DEFAULT_SPECS_PATH = "data/processed/broker_specs_cache.json"
DEFAULT_MM_CONFIG = "cycles/mm_config.json"

# Fallback values if config file missing or incomplete — matches money_management_alpha.py defaults
MM_DEFAULTS = {
    "ENABLE_BREAKEVEN": True,
    "BREAKEVEN_TRIGGER_PCT": 10.0,
    "BREAKEVEN_OFFSET_POINTS": 20,
    "ENABLE_PROFIT_LOCK": True,
    "PROFIT_LOCK_STEP_PCT": 25.0,
    "PROFIT_LOCK_KEEP_PCT": 50.0,
}


# ---------- config & specs loaders ----------

def load_mm_config(path: str) -> dict:
    cfg = dict(MM_DEFAULTS)
    p = Path(path)
    if not p.exists():
        console.print(f"[yellow]⚠ MM config not found at {path}, using defaults[/]")
        return cfg
    try:
        raw = json.loads(p.read_text())
        for k in MM_DEFAULTS:
            if k in raw:
                cfg[k] = raw[k]
        console.print(f"[bright_green]✔ Loaded MM config:[/] {p.resolve()}")
    except Exception as e:
        console.print(f"[yellow]⚠ MM config unreadable ({e}), using defaults[/]")
    return cfg


def load_specs(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        console.print(f"[yellow]⚠ Broker specs not found at {path}, falling back to --point-size[/]")
        return {}
    try:
        specs = json.loads(p.read_text())
        console.print(f"[bright_green]✔ Loaded broker specs for {len(specs)} symbols[/]")
        return specs
    except Exception as e:
        console.print(f"[yellow]⚠ Broker specs unreadable ({e}), falling back to --point-size[/]")
        return {}


# ---------- result ----------

@dataclass
class SimResult:
    strategy: str
    symbol: str
    timeframe: str
    rows: int
    trades: int = 0
    wins: int = 0
    losses: int = 0
    total_pnl: float = 0.0
    gross_win: float = 0.0
    gross_loss: float = 0.0
    max_dd: float = 0.0
    avg_hold_bars: float = 0.0
    exit_sl: int = 0
    exit_sl_original: int = 0
    exit_sl_moved: int = 0
    exit_tp: int = 0
    exit_tenor: int = 0
    exit_signal: int = 0
    sl_moves_attempted: int = 0
    sl_moves_skipped_stops: int = 0
    seconds: float = 0.0
    errors: int = 0
    error_msg: str = ""
    avg_spread_price: float = 0.0
    point_used: float = 0.01

    def to_row(self) -> dict:
        d = asdict(self)
        d["win_rate"] = round(self.wins / self.trades, 4) if self.trades else 0.0
        d["profit_factor"] = (
            round(self.gross_win / abs(self.gross_loss), 3)
            if self.gross_loss < 0 else float("inf")
        )
        d["trades_per_1k"] = round(1000 * self.trades / self.rows, 3) if self.rows else 0.0
        return d


# ---------- discovery ----------

def discover_csvs(data_root: Path, symbols_filter=None, timeframes_filter=None):
    out = []
    for p in sorted(data_root.glob("OHLC_*.csv")):
        stem = p.stem
        if not stem.startswith("OHLC_"):
            continue
        rest = stem[len("OHLC_"):]
        if "_" not in rest:
            continue
        symbol, tf = rest.rsplit("_", 1)
        if symbols_filter and symbol not in symbols_filter:
            continue
        if timeframes_filter and tf not in timeframes_filter:
            continue
        out.append((p, symbol, tf))
    return out


# ---------- core simulation ----------

def simulate_one(
    strategy_cls: Type,
    df: pd.DataFrame,
    strategy_name: str,
    symbol: str,
    timeframe: str,
    use_spread: bool,
    slippage_per_side: float,
    point_size_fallback: float,
    symbol_spec: Optional[dict],
    mm_cfg: dict,
    event_cb=None,
    progress_cb=None,
) -> SimResult:
    res = SimResult(strategy=strategy_name, symbol=symbol, timeframe=timeframe, rows=len(df))
    t0 = time.perf_counter()

    # FIX: resolve class-or-instance ONCE. Previously this block built `strat`
    # correctly here, but a second unconditional `strat = strategy_cls()` inside
    # the precompute try/except below re-instantiated from the argument. When the
    # argument was an instance (walk-forward path), that call raised
    # `TypeError: 'X' object is not callable`, was swallowed by the except, and
    # returned a zero-trade SimResult. Hence every walk-forward cell read as
    # `oos_trades: 0`.
    if isinstance(strategy_cls, type):
        strat = strategy_cls()
    else:
        strat = strategy_cls

    # point size
    if symbol_spec and "point" in symbol_spec:
        point = float(symbol_spec["point"])
    else:
        point = float(point_size_fallback)
    res.point_used = point

    stops_level_points = int(symbol_spec.get("trade_stops_level", 0)) if symbol_spec else 0
    min_stop_distance = stops_level_points * point

    # FIX: do not re-instantiate. Use the already-resolved `strat` from above.
    try:
        ind = strat.precompute_indicators(df)
    except Exception as e:
        res.errors = 1
        res.error_msg = f"precompute: {type(e).__name__}: {e}"
        res.seconds = time.perf_counter() - t0
        if event_cb is not None:
            event_cb("error", {"strategy": strategy_name, "symbol": symbol,
                               "timeframe": timeframe, "error": res.error_msg})
        return res

    cols = {c.lower(): c for c in df.columns}
    highs = df[cols["high"]].values
    lows = df[cols["low"]].values
    closes = df[cols["close"]].values
    opens = df[cols["open"]].values if "open" in cols else closes

    if use_spread and "spread" in cols:
        spread_price = df[cols["spread"]].values.astype(float) * point
    elif use_spread:
        spread_price = np.full(len(df), 1.30, dtype=float)
    else:
        spread_price = np.zeros(len(df), dtype=float)

    if use_spread:
        res.avg_spread_price = float(np.nanmean(spread_price))

    slip = float(slippage_per_side)

    pnl_curve = [0.0]
    pos = 0
    entry_raw = 0.0
    entry_eff = 0.0
    sl = 0.0
    tp = 0.0
    entry_bar = 0
    sl_was_moved = False
    hold_bars: List[int] = []

    en_be = bool(mm_cfg.get("ENABLE_BREAKEVEN", True))
    be_trigger = float(mm_cfg.get("BREAKEVEN_TRIGGER_PCT", 10.0))
    be_offset_pts = float(mm_cfg.get("BREAKEVEN_OFFSET_POINTS", 20))
    be_offset = be_offset_pts * point

    en_lock = bool(mm_cfg.get("ENABLE_PROFIT_LOCK", True))
    lock_step = float(mm_cfg.get("PROFIT_LOCK_STEP_PCT", 25.0))
    lock_keep = float(mm_cfg.get("PROFIT_LOCK_KEEP_PCT", 50.0)) / 100.0

    def update_sl_long(current_close, i):
        nonlocal sl, sl_was_moved
        if pos != 1:
            return
        tp_distance = tp - entry_raw
        if tp_distance <= 0:
            return
        progress_pct = (current_close - entry_raw) / tp_distance * 100
        if progress_pct <= 0:
            return

        candidate = None
        reason = None

        if en_be and progress_pct >= be_trigger:
            be_sl = entry_raw + be_offset
            if be_sl > sl:
                candidate = be_sl
                reason = "be"

        if en_lock and progress_pct >= lock_step:
            steps = int(progress_pct // lock_step)
            if steps >= 1:
                lock_distance = tp_distance * (steps * lock_step / 100.0) * lock_keep
                lock_sl = current_close - lock_distance
                if lock_sl > sl and (candidate is None or lock_sl > candidate):
                    candidate = lock_sl
                    reason = f"lock{steps}"

        if candidate is None:
            return

        if abs(current_close - candidate) < min_stop_distance:
            res.sl_moves_skipped_stops += 1
            if event_cb is not None:
                event_cb("sl_skip", {
                    "strategy": strategy_name, "symbol": symbol, "timeframe": timeframe,
                    "candidate_sl": candidate, "current_close": current_close,
                    "min_stop_distance": min_stop_distance, "bar": i,
                })
            return

        res.sl_moves_attempted += 1
        if candidate > sl:
            old_sl = sl
            sl = candidate
            sl_was_moved = True
            if event_cb is not None:
                event_cb("sl_move", {
                    "strategy": strategy_name, "symbol": symbol, "timeframe": timeframe,
                    "old_sl": old_sl, "new_sl": sl, "reason": reason,
                    "progress_pct": progress_pct, "bar": i,
                })

    def update_sl_short(current_close, i):
        nonlocal sl, sl_was_moved
        if pos != -1:
            return
        tp_distance = entry_raw - tp
        if tp_distance <= 0:
            return
        progress_pct = (entry_raw - current_close) / tp_distance * 100
        if progress_pct <= 0:
            return

        candidate = None
        reason = None

        if en_be and progress_pct >= be_trigger:
            be_sl = entry_raw - be_offset
            if sl == 0 or be_sl < sl:
                candidate = be_sl
                reason = "be"

        if en_lock and progress_pct >= lock_step:
            steps = int(progress_pct // lock_step)
            if steps >= 1:
                lock_distance = tp_distance * (steps * lock_step / 100.0) * lock_keep
                lock_sl = current_close + lock_distance
                if (sl == 0 or lock_sl < sl) and (candidate is None or lock_sl < candidate):
                    candidate = lock_sl
                    reason = f"lock{steps}"

        if candidate is None:
            return

        if abs(current_close - candidate) < min_stop_distance:
            res.sl_moves_skipped_stops += 1
            if event_cb is not None:
                event_cb("sl_skip", {
                    "strategy": strategy_name, "symbol": symbol, "timeframe": timeframe,
                    "candidate_sl": candidate, "current_close": current_close,
                    "min_stop_distance": min_stop_distance, "bar": i,
                })
            return

        res.sl_moves_attempted += 1
        if sl == 0 or candidate < sl:
            old_sl = sl
            sl = candidate
            sl_was_moved = True
            if event_cb is not None:
                event_cb("sl_move", {
                    "strategy": strategy_name, "symbol": symbol, "timeframe": timeframe,
                    "old_sl": old_sl, "new_sl": sl, "reason": reason,
                    "progress_pct": progress_pct, "bar": i,
                })

    for i in range(len(df)):
        if progress_cb is not None and (i % 100 == 0 or i == len(df) - 1):
            progress_cb(i + 1, len(df))

        if pos != 0:
            hi = highs[i]
            lo = lows[i]
            sp = spread_price[i] if use_spread else 0.0
            half_sp = sp / 2.0

            exit_price = None
            exit_kind = None

            if pos == 1:
                if hi >= tp:
                    exit_price = tp - half_sp - slip
                    exit_kind = "tp"
                elif lo <= sl:
                    exit_price = sl - half_sp - slip
                    exit_kind = "sl"
            else:
                if lo <= tp:
                    exit_price = tp + half_sp + slip
                    exit_kind = "tp"
                elif hi >= sl:
                    exit_price = sl + half_sp + slip
                    exit_kind = "sl"

            if exit_price is not None:
                pnl = (exit_price - entry_eff) if pos == 1 else (entry_eff - exit_price)
                res.trades += 1
                res.total_pnl += pnl
                if pnl > 0:
                    res.wins += 1
                    res.gross_win += pnl
                else:
                    res.losses += 1
                    res.gross_loss += pnl
                pnl_curve.append(res.total_pnl)
                hold_bars.append(i - entry_bar)

                if exit_kind == "sl":
                    res.exit_sl += 1
                    if sl_was_moved:
                        res.exit_sl_moved += 1
                    else:
                        res.exit_sl_original += 1
                elif exit_kind == "tp":
                    res.exit_tp += 1

                if event_cb is not None:
                    event_cb("trade_close", {
                        "strategy": strategy_name, "symbol": symbol, "timeframe": timeframe,
                        "exit_kind": exit_kind, "pnl": pnl,
                        "held_bars": i - entry_bar, "sl_moved": sl_was_moved, "bar": i,
                    })

                pos = 0
                sl_was_moved = False
                continue

            if i > entry_bar:
                if pos == 1:
                    update_sl_long(closes[i], i)
                elif pos == -1:
                    update_sl_short(closes[i], i)

        try:
            sig = strat.generate_signal_with_indicators(df, ind, i)
        except Exception as e:
            res.errors += 1
            if not res.error_msg:
                res.error_msg = f"bar {i}: {type(e).__name__}: {e}"
            continue

        action = sig.get("action", "HOLD") if isinstance(sig, dict) else "HOLD"
        sp = spread_price[i] if use_spread else 0.0
        half_sp = sp / 2.0

        if action == "BUY" and pos == 0:
            entry_raw = float(sig["entry"])
            entry_eff = entry_raw + half_sp + slip
            sl = float(sig["stop_loss"])
            tp = float(sig["take_profit"])
            pos = 1
            entry_bar = i
            sl_was_moved = False
            if event_cb is not None:
                event_cb("trade_open", {
                    "strategy": strategy_name, "symbol": symbol, "timeframe": timeframe,
                    "side": "BUY", "entry": entry_eff, "sl": sl, "tp": tp, "bar": i,
                })

        elif action == "SELL" and pos == 0:
            entry_raw = float(sig["entry"])
            entry_eff = entry_raw - half_sp - slip
            sl = float(sig["stop_loss"])
            tp = float(sig["take_profit"])
            pos = -1
            entry_bar = i
            sl_was_moved = False
            if event_cb is not None:
                event_cb("trade_open", {
                    "strategy": strategy_name, "symbol": symbol, "timeframe": timeframe,
                    "side": "SELL", "entry": entry_eff, "sl": sl, "tp": tp, "bar": i,
                })

        elif action == "CLOSE_LONG" and pos == 1:
            exit_price = closes[i] - half_sp - slip
            pnl = exit_price - entry_eff
            res.trades += 1
            res.total_pnl += pnl
            if pnl > 0:
                res.wins += 1
                res.gross_win += pnl
            else:
                res.losses += 1
                res.gross_loss += pnl
            pnl_curve.append(res.total_pnl)
            hold_bars.append(i - entry_bar)
            res.exit_signal += 1
            if event_cb is not None:
                event_cb("trade_close", {
                    "strategy": strategy_name, "symbol": symbol, "timeframe": timeframe,
                    "exit_kind": "signal", "pnl": pnl,
                    "held_bars": i - entry_bar, "sl_moved": sl_was_moved, "bar": i,
                })
            pos = 0
            sl_was_moved = False

        elif action == "CLOSE_SHORT" and pos == -1:
            exit_price = closes[i] + half_sp + slip
            pnl = entry_eff - exit_price
            res.trades += 1
            res.total_pnl += pnl
            if pnl > 0:
                res.wins += 1
                res.gross_win += pnl
            else:
                res.losses += 1
                res.gross_loss += pnl
            pnl_curve.append(res.total_pnl)
            hold_bars.append(i - entry_bar)
            res.exit_signal += 1
            if event_cb is not None:
                event_cb("trade_close", {
                    "strategy": strategy_name, "symbol": symbol, "timeframe": timeframe,
                    "exit_kind": "signal", "pnl": pnl,
                    "held_bars": i - entry_bar, "sl_moved": sl_was_moved, "bar": i,
                })
            pos = 0
            sl_was_moved = False

    # force-close at end of data
    if pos != 0 and len(df) > 0:
        i = len(df) - 1
        sp = spread_price[i] if use_spread else 0.0
        half_sp = sp / 2.0
        if pos == 1:
            exit_price = closes[i] - half_sp - slip
            pnl = exit_price - entry_eff
        else:
            exit_price = closes[i] + half_sp + slip
            pnl = entry_eff - exit_price
        res.trades += 1
        res.total_pnl += pnl
        if pnl > 0:
            res.wins += 1
            res.gross_win += pnl
        else:
            res.losses += 1
            res.gross_loss += pnl
        pnl_curve.append(res.total_pnl)
        hold_bars.append(i - entry_bar)
        res.exit_tenor += 1
        if event_cb is not None:
            event_cb("trade_close", {
                "strategy": strategy_name, "symbol": symbol, "timeframe": timeframe,
                "exit_kind": "tenor", "pnl": pnl,
                "held_bars": i - entry_bar, "sl_moved": sl_was_moved, "bar": i,
            })

    if pnl_curve:
        arr = np.array(pnl_curve)
        peak = np.maximum.accumulate(arr)
        dd = arr - peak
        res.max_dd = float(dd.min())

    res.avg_hold_bars = float(np.mean(hold_bars)) if hold_bars else 0.0
    res.seconds = time.perf_counter() - t0
    return res


# ---------- tables ----------

def make_summary_table(results: List[SimResult]) -> Table:
    t = Table(title="Live-MM simulation summary", expand=True)
    t.add_column("Strategy", style="cyan", no_wrap=True)
    t.add_column("Symbol", style="magenta", no_wrap=True)
    t.add_column("TF", no_wrap=True)
    t.add_column("Trades", justify="right")
    t.add_column("Win%", justify="right")
    t.add_column("PF", justify="right")
    t.add_column("PnL", justify="right")
    t.add_column("MaxDD", justify="right")
    t.add_column("SL", justify="right")
    t.add_column("SLmv", justify="right")
    t.add_column("TP", justify="right")
    t.add_column("TN", justify="right")
    t.add_column("SG", justify="right")
    t.add_column("SLsk", justify="right")
    t.add_column("Spr", justify="right")

    def pf(r):
        return r.gross_win / abs(r.gross_loss) if r.gross_loss < 0 else 999

    for r in sorted(results, key=pf, reverse=True)[:30]:
        p = pf(r)
        style = "green" if p >= 1.15 else ("yellow" if p >= 1.0 else "red")
        t.add_row(
            r.strategy[:20], r.symbol[:16], r.timeframe, f"{r.trades}",
            f"{100*r.wins/max(r.trades,1):.1f}",
            Text(f"{p:.2f}", style=style),
            f"{r.total_pnl:+.0f}", f"{r.max_dd:.0f}",
            f"{r.exit_sl}", f"{r.exit_sl_moved}", f"{r.exit_tp}",
            f"{r.exit_tenor}", f"{r.exit_signal}",
            f"{r.sl_moves_skipped_stops}", f"{r.avg_spread_price:.2f}",
        )
    return t


def make_strategy_summary(results: List[SimResult]) -> Table:
    t = Table(title="By strategy (aggregated)", expand=True)
    t.add_column("Strategy", style="cyan")
    t.add_column("Runs", justify="right")
    t.add_column("Trades", justify="right")
    t.add_column("Win%", justify="right")
    t.add_column("PF", justify="right")
    t.add_column("PnL", justify="right")
    t.add_column("MaxDD", justify="right")
    t.add_column("SLsk", justify="right")

    for name in sorted({r.strategy for r in results}):
        subset = [r for r in results if r.strategy == name]
        trades = sum(r.trades for r in subset)
        wins = sum(r.wins for r in subset)
        gw = sum(r.gross_win for r in subset)
        gl = sum(r.gross_loss for r in subset)
        pnl = sum(r.total_pnl for r in subset)
        dd = min((r.max_dd for r in subset), default=0.0)
        sk = sum(r.sl_moves_skipped_stops for r in subset)
        pf = gw / abs(gl) if gl < 0 else float("inf")
        style = "green" if pf >= 1.15 else ("yellow" if pf >= 1.0 else "red")
        t.add_row(name, f"{len(subset)}", f"{trades}",
                  f"{100*wins/max(trades,1):.1f}",
                  Text(f"{pf:.2f}", style=style),
                  f"{pnl:+.0f}", f"{dd:.0f}", f"{sk}")
    return t


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-root", default="data/clean")
    ap.add_argument("--out", default="backtest_reports/experiments")
    ap.add_argument("--config", default=DEFAULT_MM_CONFIG)
    ap.add_argument("--specs", default=DEFAULT_SPECS_PATH)
    ap.add_argument("--strategies", default="")
    ap.add_argument("--symbols", default="")
    ap.add_argument("--timeframes", default="")
    ap.add_argument("--tail", type=int, default=0)
    ap.add_argument("--no-spread", action="store_true")
    ap.add_argument("--slippage", type=float, default=0.0)
    ap.add_argument("--point-size", type=float, default=0.01)
    args = ap.parse_args()

    data_root = Path(args.data_root)
    if not data_root.exists():
        console.print(f"[red]Data root not found:[/red] {data_root}")
        sys.exit(1)

    mm_cfg = load_mm_config(args.config)
    specs = load_specs(args.specs)

    symbols_filter = {s.strip() for s in args.symbols.split(",") if s.strip()} if args.symbols else None
    timeframes_filter = {s.strip() for s in args.timeframes.split(",") if s.strip()} if args.timeframes else None

    files = discover_csvs(data_root, symbols_filter, timeframes_filter)
    if not files:
        console.print("[red]No matching files.[/red]")
        sys.exit(1)

    if args.strategies:
        wanted = {s.strip() for s in args.strategies.split(",") if s.strip()}
        strategies = {k: v for k, v in ADDON_REGISTRY.items() if k in wanted}
    else:
        strategies = dict(ADDON_REGISTRY)

    if not strategies:
        console.print("[red]No strategies selected.[/red]")
        sys.exit(1)

    use_spread = not args.no_spread

    console.print(Panel.fit(
        f"[bold]Live-MM simulator v3[/bold]\n"
        f"Data root:      {data_root}\n"
        f"Files:          {len(files)}\n"
        f"Strategies:     {len(strategies)}\n"
        f"Total runs:     {len(files) * len(strategies)}\n"
        f"Spread:         {'ON' if use_spread else 'OFF'}\n"
        f"Slippage/side:  {args.slippage}\n"
        f"BE trigger:     {mm_cfg['BREAKEVEN_TRIGGER_PCT']}% (offset {mm_cfg['BREAKEVEN_OFFSET_POINTS']} pts)\n"
        f"Lock step:      {mm_cfg['PROFIT_LOCK_STEP_PCT']}% keep {mm_cfg['PROFIT_LOCK_KEEP_PCT']}%\n"
        f"Specs cache:    {args.specs} ({len(specs)} symbols)\n"
        f"Tail:           {args.tail if args.tail else 'full'}",
        title="Configuration",
    ))

    work = [(n, c, p, s, tf) for n, c in strategies.items() for p, s, tf in files]
    results: List[SimResult] = []
    errors: List[dict] = []

    progress = Progress(
        SpinnerColumn(), TextColumn("[progress.description]{task.description}"),
        BarColumn(), MofNCompleteColumn(), TimeElapsedColumn(), TimeRemainingColumn(),
        console=console,
    )
    task = progress.add_task("simulating", total=len(work))

    with Live(progress, console=console, refresh_per_second=8):
        for name, cls, path, symbol, tf in work:
            progress.update(task, description=f"{name} | {symbol} | {tf}")
            try:
                df = normalize_mt5_df(pd.read_csv(path))
                if args.tail and len(df) > args.tail:
                    df = df.tail(args.tail).copy()
            except Exception as e:
                errors.append({"strategy": name, "symbol": symbol, "tf": tf,
                               "stage": "load", "error": str(e)})
                progress.advance(task)
                continue

            try:
                r = simulate_one(
                    cls, df, name, symbol, tf,
                    use_spread=use_spread,
                    slippage_per_side=args.slippage,
                    point_size_fallback=args.point_size,
                    symbol_spec=specs.get(symbol),
                    mm_cfg=mm_cfg,
                )
                # FIX: surface simulator errors instead of silently accepting
                # zero-trade results. A precompute failure (or any caught
                # exception inside simulate_one) now appears in the error
                # report rather than masquerading as a strategy with no edge.
                if r.errors:
                    errors.append({
                        "strategy": name, "symbol": symbol, "tf": tf,
                        "stage": "sim_internal", "error": r.error_msg,
                    })
                results.append(r)
            except Exception as e:
                errors.append({"strategy": name, "symbol": symbol, "tf": tf,
                               "stage": "sim", "error": str(e)})
            progress.advance(task)

    console.rule("[bold]Simulation complete[/bold]")
    console.print(make_strategy_summary(results))
    console.rule()
    console.print(make_summary_table(results))

    if errors:
        console.rule("[red]Errors[/red]")
        for e in errors[:20]:
            console.print(f"[red]{e['strategy']}[/red] {e['symbol']} {e['tf']} [{e['stage']}]: {e['error']}")

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"addon_sim_v3_{ts}.csv"
    json_path = out_dir / f"addon_sim_v3_{ts}.json"
    pd.DataFrame([r.to_row() for r in results]).to_csv(csv_path, index=False)
    json_path.write_text(json.dumps([r.to_row() for r in results], indent=2, default=str))
    console.print(f"\n[green]Wrote[/green] {csv_path}")
    console.print(f"[green]Wrote[/green] {json_path}")


if __name__ == "__main__":
    main()
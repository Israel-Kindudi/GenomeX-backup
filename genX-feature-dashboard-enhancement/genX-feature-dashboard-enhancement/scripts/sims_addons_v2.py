"""
sim_addons_v2.py — cost-aware, profit-lock-aware trade simulator.

Extends sim_addons.py with:
  - spread (from the clean data Spread column, or a fixed value)
  - slippage (per-side, in price units)
  - profit-lock exit (closes when unrealized profit >= threshold)
  - optional max-hold-bars forced exit

Exit priority per bar:
  1. profit-lock hit (if enabled)
  2. SL hit
  3. TP hit
  4. max-hold-bars forced close (if enabled)

Usage:
    python scripts/sim_addons_v2.py --data-root data/clean
    python scripts/sim_addons_v2.py --data-root data/clean --tail 20000
    python scripts/sim_addons_v2.py --data-root data/clean --symbols "BreakX 600,BreakX 1200" --timeframes M1,M5
    python scripts/sim_addons_v2.py --data-root data/clean --strategies ScalpingEMARibbon,ScalpingVolBreakout
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass, asdict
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


# ---------- spread semantics ----------

SPREAD_POINT_SIZE = 0.01  # for 2-decimal instruments like BreakX/GainX/PainX
                          # adjust per-symbol if you have 1-decimal products


def spread_to_price(spread_col_value, point_size: float = SPREAD_POINT_SIZE) -> np.ndarray:
    """Convert MT5 point spread to price units."""
    return np.asarray(spread_col_value, dtype=float) * point_size


# ---------- results ----------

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
    exit_tp: int = 0
    exit_plock: int = 0
    exit_tenor: int = 0
    exit_signal: int = 0
    seconds: float = 0.0
    errors: int = 0
    error_msg: str = ""
    avg_spread_price: float = 0.0

    def to_row(self) -> dict:
        d = asdict(self)
        d["win_rate"] = round(self.wins / self.trades, 4) if self.trades else 0.0
        d["profit_factor"] = round(self.gross_win / abs(self.gross_loss), 3) if self.gross_loss < 0 else float("inf")
        d["trades_per_1k"] = round(1000 * self.trades / self.rows, 3) if self.rows else 0.0
        return d


# ---------- discovery ----------

def discover_csvs(data_root: Path,
                  symbols_filter: Optional[set] = None,
                  timeframes_filter: Optional[set] = None) -> List[tuple]:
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
    profit_lock_atr_mult: float,
    use_profit_lock: bool,
    max_hold_bars: int,
    point_size: float,
) -> SimResult:
    res = SimResult(strategy=strategy_name, symbol=symbol, timeframe=timeframe, rows=len(df))
    t0 = time.perf_counter()

    try:
        strat = strategy_cls()
        ind = strat.precompute_indicators(df)
    except Exception as e:
        res.errors = 1
        res.error_msg = f"precompute: {type(e).__name__}: {e}"
        res.seconds = time.perf_counter() - t0
        return res

    cols = {c.lower(): c for c in df.columns}
    highs = df[cols["high"]].values
    lows = df[cols["low"]].values
    closes = df[cols["close"]].values

    # Spread per bar (in price units)
    if use_spread and "spread" in cols:
        spread_price = spread_to_price(df[cols["spread"]].values, point_size=point_size)
    elif use_spread:
        spread_price = np.full(len(df), 1.30, dtype=float)   # fallback: 1.30 price units
    else:
        spread_price = np.zeros(len(df), dtype=float)

    if use_spread:
        res.avg_spread_price = float(np.nanmean(spread_price))

    slip = float(slippage_per_side)

    pnl_curve = [0.0]
    pos = 0
    entry_raw = 0.0       # strategy's intended entry price (pre-spread)
    entry_eff = 0.0       # effective fill (post-spread, post-slip)
    sl = 0.0
    tp = 0.0
    entry_bar = 0
    plock_level = None    # price at which profit-lock fires, computed at entry
    hold_bars: List[int] = []

    for i in range(len(df)):
        if pos != 0:
            hi = highs[i]
            lo = lows[i]
            sp = spread_price[i] if use_spread else 0.0

            # effective exit prices for this bar (we close at bid/ask, so subtract half-spread)
            # for a long, we sell at bid = price - half_spread; for a short, we buy at ask = price + half_spread
            half_sp = sp / 2.0

            exit_price = None
            exit_kind = None

            if pos == 1:
                # profit-lock first
                if use_profit_lock and plock_level is not None and hi >= plock_level:
                    exit_price = plock_level - half_sp - slip
                    exit_kind = "plock"
                elif lo <= sl:
                    exit_price = sl - half_sp - slip
                    exit_kind = "sl"
                elif hi >= tp:
                    exit_price = tp - half_sp - slip
                    exit_kind = "tp"
                elif max_hold_bars > 0 and (i - entry_bar) >= max_hold_bars:
                    exit_price = closes[i] - half_sp - slip
                    exit_kind = "tenor"
            else:  # pos == -1
                if use_profit_lock and plock_level is not None and lo <= plock_level:
                    exit_price = plock_level + half_sp + slip
                    exit_kind = "plock"
                elif hi >= sl:
                    exit_price = sl + half_sp + slip
                    exit_kind = "sl"
                elif lo <= tp:
                    exit_price = tp + half_sp + slip
                    exit_kind = "tp"
                elif max_hold_bars > 0 and (i - entry_bar) >= max_hold_bars:
                    exit_price = closes[i] + half_sp + slip
                    exit_kind = "tenor"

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
                elif exit_kind == "tp":
                    res.exit_tp += 1
                elif exit_kind == "plock":
                    res.exit_plock += 1
                elif exit_kind == "tenor":
                    res.exit_tenor += 1
                pos = 0
                plock_level = None
                continue

        # signal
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
            plock_level = None
            if use_profit_lock and profit_lock_atr_mult > 0:
                # Use ATR if available in indicators, else fall back to a fraction of (tp - entry)
                atr_val = None
                for key in ("atr", "atr14", "atr_14"):
                    if key in ind and ind[key] is not None:
                        try:
                            atr_val = float(ind[key][i])
                        except Exception:
                            atr_val = None
                        break
                if atr_val is None or not np.isfinite(atr_val):
                    atr_val = 0.5 * (tp - entry_raw)   # fallback
                plock_level = entry_raw + profit_lock_atr_mult * atr_val

        elif action == "SELL" and pos == 0:
            entry_raw = float(sig["entry"])
            entry_eff = entry_raw - half_sp - slip
            sl = float(sig["stop_loss"])
            tp = float(sig["take_profit"])
            pos = -1
            entry_bar = i
            plock_level = None
            if use_profit_lock and profit_lock_atr_mult > 0:
                atr_val = None
                for key in ("atr", "atr14", "atr_14"):
                    if key in ind and ind[key] is not None:
                        try:
                            atr_val = float(ind[key][i])
                        except Exception:
                            atr_val = None
                        break
                if atr_val is None or not np.isfinite(atr_val):
                    atr_val = 0.5 * (entry_raw - tp)
                plock_level = entry_raw - profit_lock_atr_mult * atr_val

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
            pos = 0
            plock_level = None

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
            pos = 0
            plock_level = None

    # Force close at end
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

    if pnl_curve:
        arr = np.array(pnl_curve)
        peak = np.maximum.accumulate(arr)
        dd = arr - peak
        res.max_dd = float(dd.min())

    res.avg_hold_bars = float(np.mean(hold_bars)) if hold_bars else 0.0
    res.seconds = time.perf_counter() - t0
    return res


# ---------- presentation ----------

def make_summary_table(results: List[SimResult]) -> Table:
    t = Table(title="Cost-aware simulation summary", expand=True)
    t.add_column("Strategy", style="cyan", no_wrap=True)
    t.add_column("Symbol", style="magenta", no_wrap=True)
    t.add_column("TF", no_wrap=True)
    t.add_column("Trades", justify="right")
    t.add_column("Win%", justify="right")
    t.add_column("PF", justify="right")
    t.add_column("PnL", justify="right")
    t.add_column("MaxDD", justify="right")
    t.add_column("SL", justify="right")
    t.add_column("TP", justify="right")
    t.add_column("PL", justify="right")
    t.add_column("TN", justify="right")
    t.add_column("SG", justify="right")
    t.add_column("Spr", justify="right")

    # Show top by PF
    for r in sorted(results, key=lambda x: (x.gross_win / abs(x.gross_loss) if x.gross_loss < 0 else 999), reverse=True)[:30]:
        pf = r.gross_win / abs(r.gross_loss) if r.gross_loss < 0 else float("inf")
        pf_style = "green" if pf >= 1.15 else ("yellow" if pf >= 1.0 else "red")
        t.add_row(
            r.strategy[:20],
            r.symbol[:16],
            r.timeframe,
            f"{r.trades}",
            f"{100*r.wins/max(r.trades,1):.1f}",
            Text(f"{pf:.2f}", style=pf_style),
            f"{r.total_pnl:+.0f}",
            f"{r.max_dd:.0f}",
            f"{r.exit_sl}",
            f"{r.exit_tp}",
            f"{r.exit_plock}",
            f"{r.exit_tenor}",
            f"{r.exit_signal}",
            f"{r.avg_spread_price:.2f}",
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

    for name in sorted({r.strategy for r in results}):
        subset = [r for r in results if r.strategy == name]
        trades = sum(r.trades for r in subset)
        wins = sum(r.wins for r in subset)
        gw = sum(r.gross_win for r in subset)
        gl = sum(r.gross_loss for r in subset)
        pnl = sum(r.total_pnl for r in subset)
        dd = min((r.max_dd for r in subset), default=0.0)
        pf = gw / abs(gl) if gl < 0 else float("inf")
        pf_style = "green" if pf >= 1.15 else ("yellow" if pf >= 1.0 else "red")
        t.add_row(
            name,
            f"{len(subset)}",
            f"{trades}",
            f"{100*wins/max(trades,1):.1f}",
            Text(f"{pf:.2f}", style=pf_style),
            f"{pnl:+.0f}",
            f"{dd:.0f}",
        )
    return t


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-root", default="data/clean")
    ap.add_argument("--out", default="backtest_reports/experiments")
    ap.add_argument("--strategies", default="")
    ap.add_argument("--symbols", default="")
    ap.add_argument("--timeframes", default="")
    ap.add_argument("--tail", type=int, default=0)
    ap.add_argument("--no-spread", action="store_true", help="disable spread (baseline mode)")
    ap.add_argument("--slippage", type=float, default=0.0, help="price units per side")
    ap.add_argument("--profit-lock-atr", type=float, default=0.0, help="close when profit >= N*ATR (0 disables)")
    ap.add_argument("--max-hold-bars", type=int, default=0, help="force close after N bars (0 disables)")
    ap.add_argument("--point-size", type=float, default=SPREAD_POINT_SIZE)
    args = ap.parse_args()

    data_root = Path(args.data_root)
    if not data_root.exists():
        console.print(f"[red]Data root not found:[/red] {data_root}")
        sys.exit(1)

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
        f"[bold]Cost-aware simulator v2[/bold]\n"
        f"Data root:      {data_root}\n"
        f"Files:          {len(files)}\n"
        f"Strategies:     {len(strategies)}\n"
        f"Total runs:     {len(files) * len(strategies)}\n"
        f"Spread:         {'ON' if use_spread else 'OFF'}\n"
        f"Slippage/side:  {args.slippage}\n"
        f"Profit-lock:    {args.profit_lock_atr} ATR" + (" (disabled)" if args.profit_lock_atr <= 0 else "") + "\n"
        f"Max-hold-bars:  {args.max_hold_bars}" + (" (disabled)" if args.max_hold_bars <= 0 else "") + "\n"
        f"Tail:           {args.tail if args.tail else 'full'}",
        title="Configuration",
    ))

    work = []
    for name, cls in strategies.items():
        for path, symbol, tf in files:
            work.append((name, cls, path, symbol, tf))

    results: List[SimResult] = []
    errors: List[dict] = []

    progress = Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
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
                errors.append({"strategy": name, "symbol": symbol, "tf": tf, "stage": "load", "error": str(e)})
                progress.advance(task)
                continue

            try:
                r = simulate_one(
                    cls, df, name, symbol, tf,
                    use_spread=use_spread,
                    slippage_per_side=args.slippage,
                    profit_lock_atr_mult=args.profit_lock_atr,
                    use_profit_lock=args.profit_lock_atr > 0,
                    max_hold_bars=args.max_hold_bars,
                    point_size=args.point_size,
                )
                results.append(r)
            except Exception as e:
                errors.append({"strategy": name, "symbol": symbol, "tf": tf, "stage": "sim", "error": str(e)})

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
    csv_path = out_dir / f"addon_sim_v2_{ts}.csv"
    json_path = out_dir / f"addon_sim_v2_{ts}.json"
    df_report = pd.DataFrame([r.to_row() for r in results])
    df_report.to_csv(csv_path, index=False)
    json_path.write_text(json.dumps([r.to_row() for r in results], indent=2, default=str))
    console.print(f"\n[green]Wrote[/green] {csv_path}")
    console.print(f"[green]Wrote[/green] {json_path}")


if __name__ == "__main__":
    main()
"""
sim_addons_v3_dashboard.py — Live-MM simulator with Rich dashboard.

Imports the simulation engine from sim_addons_v3 and adds a live dashboard:
  - Overall progress bar + ETA
  - Current run progress (bar-level) + live counters
  - Per-strategy running aggregate (trades, win%, PF, SLmoved, SLskipped, PnL)
  - Recent events (trade closes, SL moves, SL skips rate-limited 1:50, errors)
  - Ctrl+C clean stop — partial results written on exit

Same CLI as sim_addons_v3, plus --no-dashboard for headless mode.

Usage:
    python scripts/sim_addons_v3_dashboard.py --data-root data/clean --timeframes M1 --tail 20000 --config cycles/mm_config.json --out backtest_reports/experiments/m1_v3_spread_mm.json
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import pandas as pd

from rich.align import Align
from rich.box import ROUNDED, SIMPLE_HEAVY, DOUBLE
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from scripts.sim_addons_v3 import (  # noqa: E402
    SimResult,
    load_mm_config,
    load_specs,
    discover_csvs,
    simulate_one,
    make_strategy_summary,
    make_summary_table,
    DEFAULT_MM_CONFIG,
    DEFAULT_SPECS_PATH,
)
from strategies.registry_addons import ADDON_REGISTRY  # noqa: E402
from strategies.research.mt5_loader import normalize_mt5_df  # noqa: E402

console = Console()

SL_SKIP_DISPLAY_EVERY = 50
RECENT_EVENTS_MAX = 12


@dataclass
class DashboardState:
    started_at: float = field(default_factory=time.time)
    stopped: bool = False

    total_runs: int = 0
    runs_done: int = 0
    current_run_label: str = "—"
    current_bar: int = 0
    current_total_bars: int = 0

    config_path: str = ""
    specs_count: int = 0
    use_spread: bool = True
    be_trigger: float = 0.0
    be_offset: float = 0.0
    lock_step: float = 0.0
    lock_keep: float = 0.0

    strategy_agg: Dict[str, Dict[str, float]] = field(
        default_factory=lambda: defaultdict(lambda: {
            "runs": 0, "trades": 0, "wins": 0,
            "gw": 0.0, "gl": 0.0, "pnl": 0.0,
            "slmv": 0, "slsk": 0,
        })
    )

    current_strategy: str = ""
    current_symbol: str = ""
    current_timeframe: str = ""
    current_trades: int = 0
    current_wins: int = 0
    current_gw: float = 0.0
    current_gl: float = 0.0
    current_slmv: int = 0
    current_slsk: int = 0
    current_tp: int = 0

    recent_events: deque = field(default_factory=lambda: deque(maxlen=RECENT_EVENTS_MAX))

    errors: List[str] = field(default_factory=list)

    sl_skip_seen: int = 0
    sl_skip_total: int = 0

    def add_event(self, kind: str, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.recent_events.append((ts, kind, message))


STATE = DashboardState()


def make_event_cb():
    def _cb(kind: str, payload: Dict[str, Any]) -> None:
        if kind == "sl_skip":
            STATE.sl_skip_total += 1
            STATE.sl_skip_seen += 1
            if STATE.sl_skip_seen >= SL_SKIP_DISPLAY_EVERY:
                STATE.sl_skip_seen = 0
                STATE.add_event(
                    "sl_skip",
                    f"{payload.get('strategy','')[:14]} {payload.get('symbol','')[:14]} "
                    f"skip (min stop {payload.get('min_stop_distance', 0):.3f})"
                )
            STATE.current_slsk += 1
            return

        if kind == "sl_move":
            STATE.current_slmv += 1
            STATE.add_event(
                "sl_move",
                f"{payload.get('strategy','')[:14]} {payload.get('symbol','')[:14]} "
                f"SL {payload.get('old_sl', 0):.3f}→{payload.get('new_sl', 0):.3f} "
                f"({payload.get('reason','')})"
            )
            return

        if kind == "trade_close":
            STATE.current_trades += 1
            pnl = float(payload.get("pnl", 0.0))
            if pnl > 0:
                STATE.current_wins += 1
                STATE.current_gw += pnl
            else:
                STATE.current_gl += pnl
            if payload.get("exit_kind") == "tp":
                STATE.current_tp += 1
            STATE.add_event(
                "trade_close",
                f"{payload.get('strategy','')[:14]} {payload.get('symbol','')[:14]} "
                f"{payload.get('exit_kind',''):6s} {pnl:+.2f} "
                f"({payload.get('held_bars',0)}b)"
            )
            return

        if kind == "error":
            STATE.add_event("error",
                            f"{payload.get('strategy','')} {payload.get('symbol','')}: {payload.get('error','')}")
            return
    return _cb


def pf_from(gw: float, gl: float) -> float:
    return gw / abs(gl) if gl < 0 else float("inf")


def pf_style(p: float) -> str:
    if p >= 1.15:
        return "bright_green"
    if p >= 1.0:
        return "yellow"
    return "bright_red"


def build_header() -> Panel:
    elapsed = time.time() - STATE.started_at
    elapsed_str = str(pd.Timedelta(seconds=int(elapsed)))
    title = Text("◆ LIVE-MM SIMULATOR v3 ◆", style="bold bright_cyan", justify="center")
    sub = Text(
        f"config: {Path(STATE.config_path).name}   specs: {STATE.specs_count} symbols   "
        f"spread: {'ON' if STATE.use_spread else 'OFF'}   elapsed: {elapsed_str}",
        style="dim white", justify="center",
    )
    sub2 = Text(
        f"BE: {STATE.be_trigger:.0f}% (offset {STATE.be_offset:.0f} pts)   "
        f"Lock: step {STATE.lock_step:.0f}% / keep {STATE.lock_keep:.0f}%",
        style="dim cyan", justify="center",
    )
    return Panel(Align.center(Group(title, sub, sub2)),
                 border_style="bright_cyan", box=DOUBLE)


def build_progress_panel() -> Panel:
    total = max(STATE.total_runs, 1)
    done = STATE.runs_done
    pct = 100.0 * done / total
    bar_w = 40
    filled = int(bar_w * pct / 100)
    overall_bar = "█" * filled + "░" * (bar_w - filled)

    elapsed = time.time() - STATE.started_at
    if done > 0:
        rate = done / max(elapsed, 1e-6)
        eta = (total - done) / rate if rate > 0 else 0
    else:
        eta = 0.0

    cb_total = max(STATE.current_total_bars, 1)
    cb_done = STATE.current_bar
    cb_pct = 100.0 * cb_done / cb_total
    cb_filled = int(bar_w * cb_pct / 100)
    current_bar = "█" * cb_filled + "░" * (bar_w - cb_filled)

    txt = Text()
    txt.append("Overall  ", style="dim white")
    txt.append(overall_bar, style="bright_cyan")
    txt.append(f"  {pct:5.1f}%  ", style="bold bright_cyan")
    txt.append(f"({done}/{total} runs)  ", style="dim white")
    txt.append(f"eta {str(pd.Timedelta(seconds=int(eta)))}", style="dim white")
    txt.append("\n\n")
    txt.append("Current  ", style="dim white")
    txt.append(STATE.current_run_label or "—", style="bold white")
    txt.append("\n")
    txt.append("         ", style="dim white")
    txt.append(current_bar, style="bright_magenta")
    txt.append(f"  {cb_pct:5.1f}%  bar {cb_done}/{cb_total}", style="dim magenta")
    txt.append("\n\n")
    txt.append("This run ", style="dim white")
    txt.append(f"trades {STATE.current_trades}  ", style="white")
    txt.append(f"wins {STATE.current_wins}  ", style="bright_green")
    txt.append(f"TP {STATE.current_tp}  ", style="green")
    txt.append(f"SLmv {STATE.current_slmv}  ", style="cyan")
    txt.append(f"SLsk {STATE.current_slsk}", style="yellow")

    return Panel(txt, title="[bold]⏳ Progress[/]",
                 border_style="bright_magenta", box=ROUNDED)


def build_strategy_panel() -> Panel:
    t = Table(box=SIMPLE_HEAVY, expand=True, show_edge=False,
              header_style="bold bright_white on grey23")
    t.add_column("Strategy", style="cyan", no_wrap=True)
    t.add_column("Runs", justify="right")
    t.add_column("Trades", justify="right")
    t.add_column("Win%", justify="right")
    t.add_column("PF", justify="right")
    t.add_column("SLmv", justify="right")
    t.add_column("SLsk", justify="right")
    t.add_column("PnL", justify="right")

    rows = []
    for name, agg in STATE.strategy_agg.items():
        pf = pf_from(agg["gw"], agg["gl"])
        rows.append((name, agg, pf))
    rows.sort(key=lambda r: r[1]["pnl"], reverse=True)

    for name, agg, pf in rows:
        wr = 100.0 * agg["wins"] / agg["trades"] if agg["trades"] else 0.0
        t.add_row(
            name[:24],
            f"{int(agg['runs'])}",
            f"{int(agg['trades'])}",
            f"{wr:5.1f}",
            Text(f"{pf:.2f}" if pf != float('inf') else "inf", style=pf_style(pf)),
            f"{int(agg['slmv'])}",
            f"{int(agg['slsk'])}",
            Text(f"{agg['pnl']:+,.0f}",
                 style="bright_green" if agg["pnl"] >= 0 else "bright_red"),
        )
    if not rows:
        t.add_row("—", "", "", "", "", "", "", "")
    return Panel(t, title="[bold]📊 Strategy Aggregate (running)[/]",
                 border_style="bright_blue", box=ROUNDED)


def build_events_panel() -> Panel:
    txt = Text()
    if not STATE.recent_events:
        txt.append("(waiting…)", style="dim white")
    else:
        for ts, kind, msg in list(STATE.recent_events)[-RECENT_EVENTS_MAX:]:
            style = {
                "trade_close": "white",
                "sl_move": "cyan",
                "sl_skip": "yellow",
                "error": "bright_red",
            }.get(kind, "white")
            tag = {
                "trade_close": "CLS",
                "sl_move": "SLm",
                "sl_skip": "SLs",
                "error": "ERR",
            }.get(kind, "---")
            txt.append(f"{ts} ", style="dim white")
            txt.append(f"{tag} ", style=style)
            txt.append(f"{msg}\n", style=style)
    return Panel(txt, title="[bold]📜 Recent Events[/]",
                 border_style="grey50", box=ROUNDED)


def build_errors_panel() -> Panel:
    txt = Text()
    if not STATE.errors:
        txt.append("(none)", style="dim white")
    else:
        for e in STATE.errors[-6:]:
            txt.append(f"• {e}\n", style="bright_red")
    return Panel(txt, title="[bold]⚠ Errors[/]",
                 border_style="bright_red" if STATE.errors else "grey50",
                 box=ROUNDED)


def build_layout() -> Layout:
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=5),
        Layout(name="progress", size=9),
        Layout(name="mid", ratio=3),
        Layout(name="bottom", ratio=2),
    )
    layout["mid"].split_row(
        Layout(name="strategy", ratio=3),
        Layout(name="errors", ratio=2),
    )
    layout["bottom"].update(build_events_panel())

    layout["header"].update(build_header())
    layout["progress"].update(build_progress_panel())
    layout["mid"]["strategy"].update(build_strategy_panel())
    layout["mid"]["errors"].update(build_errors_panel())
    return layout


def run_with_dashboard(
    work,
    specs,
    mm_cfg,
    use_spread,
    slippage,
    point_size_fallback,
    tail,
    out_dir,
    config_path,
    enable_dashboard=True,
):
    STATE.total_runs = len(work)
    STATE.config_path = config_path
    STATE.specs_count = len(specs)
    STATE.use_spread = use_spread
    STATE.be_trigger = mm_cfg.get("BREAKEVEN_TRIGGER_PCT", 0.0)
    STATE.be_offset = mm_cfg.get("BREAKEVEN_OFFSET_POINTS", 0.0)
    STATE.lock_step = mm_cfg.get("PROFIT_LOCK_STEP_PCT", 0.0)
    STATE.lock_keep = mm_cfg.get("PROFIT_LOCK_KEEP_PCT", 0.0)

    event_cb = make_event_cb()
    results: List[SimResult] = []

    def _on_bar(i, n):
        STATE.current_bar = i
        STATE.current_total_bars = n

    def _one_run(name, cls, path, symbol, tf):
        STATE.current_strategy = name
        STATE.current_symbol = symbol
        STATE.current_timeframe = tf
        STATE.current_run_label = f"{name} | {symbol} | {tf}"
        STATE.current_bar = 0
        STATE.current_total_bars = 0
        STATE.current_trades = 0
        STATE.current_wins = 0
        STATE.current_gw = 0.0
        STATE.current_gl = 0.0
        STATE.current_slmv = 0
        STATE.current_slsk = 0
        STATE.current_tp = 0

        try:
            df = normalize_mt5_df(pd.read_csv(path))
            if tail and len(df) > tail:
                df = df.tail(tail).copy()
        except Exception as e:
            STATE.errors.append(f"{name} {symbol} {tf} load: {e}")
            return None

        STATE.current_total_bars = len(df)

        try:
            r = simulate_one(
                cls, df, name, symbol, tf,
                use_spread=use_spread,
                slippage_per_side=slippage,
                point_size_fallback=point_size_fallback,
                symbol_spec=specs.get(symbol),
                mm_cfg=mm_cfg,
                event_cb=event_cb,
                progress_cb=_on_bar,
            )
        except Exception as e:
            STATE.errors.append(f"{name} {symbol} {tf} sim: {e}")
            return None
        return r

    if enable_dashboard:
        with Live(build_layout(), console=console, refresh_per_second=4, screen=True) as live:
            for idx, (name, cls, path, symbol, tf) in enumerate(work, 1):
                if STATE.stopped:
                    break
                r = _one_run(name, cls, path, symbol, tf)
                if r is not None:
                    results.append(r)
                    agg = STATE.strategy_agg[name]
                    agg["runs"] += 1
                    agg["trades"] += r.trades
                    agg["wins"] += r.wins
                    agg["gw"] += r.gross_win
                    agg["gl"] += r.gross_loss
                    agg["pnl"] += r.total_pnl
                    agg["slmv"] += r.exit_sl_moved
                    agg["slsk"] += r.sl_moves_skipped_stops

                STATE.runs_done = idx
                live.update(build_layout())
    else:
        for idx, (name, cls, path, symbol, tf) in enumerate(work, 1):
            if STATE.stopped:
                break
            r = _one_run(name, cls, path, symbol, tf)
            if r is not None:
                results.append(r)
                agg = STATE.strategy_agg[name]
                agg["runs"] += 1
                agg["trades"] += r.trades
                agg["wins"] += r.wins
                agg["gw"] += r.gross_win
                agg["gl"] += r.gross_loss
                agg["pnl"] += r.total_pnl
                agg["slmv"] += r.exit_sl_moved
                agg["slsk"] += r.sl_moves_skipped_stops
            STATE.runs_done = idx
            if idx % 5 == 0 or idx == len(work):
                console.print(f"[dim]{idx}/{len(work)} runs done[/]")

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"addon_sim_v3_{ts}.csv"
    json_path = out_dir / f"addon_sim_v3_{ts}.json"

    if results:
        pd.DataFrame([r.to_row() for r in results]).to_csv(csv_path, index=False)
        json_path.write_text(json.dumps([r.to_row() for r in results], indent=2, default=str))

    console.rule("[bold]Simulation complete[/bold]")
    if results:
        console.print(make_strategy_summary(results))
        console.rule()
        console.print(make_summary_table(results))
    console.print(f"\n[green]Wrote[/green] {csv_path}")
    console.print(f"[green]Wrote[/green] {json_path}")
    return results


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
    ap.add_argument("--no-dashboard", action="store_true")
    args = ap.parse_args()

    def _sigint(signum, frame):
        STATE.stopped = True
        console.print("\n[yellow]⏹ Ctrl+C — finishing current run then stopping…[/]")

    signal.signal(signal.SIGINT, _sigint)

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
    work = [(n, c, p, s, tf) for n, c in strategies.items() for p, s, tf in files]

    run_with_dashboard(
        work=work,
        specs=specs,
        mm_cfg=mm_cfg,
        use_spread=use_spread,
        slippage=args.slippage,
        point_size_fallback=args.point_size,
        tail=args.tail,
        out_dir=args.out,
        config_path=args.config,
        enable_dashboard=not args.no_dashboard,
    )


if __name__ == "__main__":
    main()
"""
walkforward_v3_dashboard.py — walk-forward with a Rich live dashboard.

Same engine as walkforward_v3.py, plus:
  - Overall progress bar + ETA
  - Current run + current fold + current sample progress
  - Running survivors table (per strategy/symbol/tf with OOS Calmar)
  - Recent events feed
  - Ctrl+C clean stop with partial results written

Usage:
  python scripts/walkforward_v3_dashboard.py --data-root data/clean \
      --timeframes M1,M5 \
      --strategies ScalpingEMARibbon,ScalpingVolBreakout,TrendDonchianATR \
      --config cycles/mm_config.json --samples 50 --topk 5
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

from scripts.sim_addons_v3 import (
    load_mm_config,
    load_specs,
    discover_csvs,
    DEFAULT_MM_CONFIG,
    DEFAULT_SPECS_PATH,
)
from scripts.walkforward_v3 import (
    walk_forward_one,
    make_summary_table,
    MIN_TEST_TRADES,
)
from strategies.registry_addons import ADDON_REGISTRY
from strategies.research.mt5_loader import normalize_mt5_df

console = Console()

RECENT_EVENTS_MAX = 12


@dataclass
class DashState:
    started_at: float = field(default_factory=time.time)
    stopped: bool = False

    total_runs: int = 0
    runs_done: int = 0
    current_label: str = "—"
    current_fold: int = 0
    total_folds: int = 0
    current_sample: int = 0
    total_samples: int = 0

    config_path: str = ""
    specs_count: int = 0
    use_spread: bool = True
    samples_per_fold: int = 50
    topk: int = 5

    recent_events: deque = field(default_factory=lambda: deque(maxlen=RECENT_EVENTS_MAX))

    # running survivor table rows
    completed: List[dict] = field(default_factory=list)

    errors: List[str] = field(default_factory=list)

    def add_event(self, kind: str, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.recent_events.append((ts, kind, message))


STATE = DashState()


# ---------- renderers ----------

def build_header() -> Panel:
    elapsed = time.time() - STATE.started_at
    elapsed_str = str(pd.Timedelta(seconds=int(elapsed)))
    title = Text("◆ WALK-FORWARD v3 ◆", style="bold bright_cyan", justify="center")
    sub = Text(
        f"config: {Path(STATE.config_path).name}   specs: {STATE.specs_count}   "
        f"spread: {'ON' if STATE.use_spread else 'OFF'}   elapsed: {elapsed_str}",
        style="dim white", justify="center",
    )
    sub2 = Text(
        f"samples/fold: {STATE.samples_per_fold}   topK: {STATE.topk}   "
        f"objective: pnl / abs(max_dd)",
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
    rate = done / max(elapsed, 1e-6) if done else 0
    eta = (total - done) / rate if rate > 0 else 0

    fold_pct = 100.0 * STATE.current_fold / max(STATE.total_folds, 1)
    fold_filled = int(bar_w * fold_pct / 100)
    fold_bar = "█" * fold_filled + "░" * (bar_w - fold_filled)

    sample_pct = 100.0 * STATE.current_sample / max(STATE.total_samples, 1)
    sample_filled = int(bar_w * sample_pct / 100)
    sample_bar = "█" * sample_filled + "░" * (bar_w - sample_filled)

    txt = Text()
    txt.append("Overall  ", style="dim white")
    txt.append(overall_bar, style="bright_cyan")
    txt.append(f"  {pct:5.1f}%  ", style="bold bright_cyan")
    txt.append(f"({done}/{total})  eta {str(pd.Timedelta(seconds=int(eta)))}", style="dim white")
    txt.append("\n\n")
    txt.append("Current  ", style="dim white")
    txt.append(STATE.current_label or "—", style="bold white")
    txt.append("\n")
    txt.append("Folds    ", style="dim white")
    txt.append(fold_bar, style="bright_magenta")
    txt.append(f"  fold {STATE.current_fold}/{STATE.total_folds}", style="dim magenta")
    txt.append("\n")
    txt.append("Samples  ", style="dim white")
    txt.append(sample_bar, style="bright_yellow")
    txt.append(f"  {STATE.current_sample}/{STATE.total_samples}", style="dim yellow")
    return Panel(txt, title="[bold]⏳ Progress[/]",
                 border_style="bright_magenta", box=ROUNDED)


def build_survivors_panel() -> Panel:
    t = Table(box=SIMPLE_HEAVY, expand=True, show_edge=False,
              header_style="bold bright_white on grey23")
    t.add_column("Strategy", style="cyan", no_wrap=True)
    t.add_column("Symbol", style="magenta", no_wrap=True)
    t.add_column("TF", no_wrap=True)
    t.add_column("Trades", justify="right")
    t.add_column("Win%", justify="right")
    t.add_column("PnL", justify="right")
    t.add_column("MaxDD", justify="right")
    t.add_column("Calmar", justify="right")

    rows = [r for r in STATE.completed if "error" not in r]
    rows.sort(key=lambda r: r.get("oos_calmar") or float("-inf"), reverse=True)

    for r in rows[:12]:
        c = r.get("oos_calmar")
        style = "dim" if c is None else (
            "bright_green" if c >= 1.0 else ("yellow" if c >= 0.5 else "bright_red")
        )
        t.add_row(
            r["strategy"][:20],
            r["symbol"][:16],
            r["timeframe"],
            f"{r['oos_trades']}",
            f"{100*r['oos_win_rate']:.1f}",
            Text(f"{r['oos_total_pnl']:+.0f}",
                 style="bright_green" if r["oos_total_pnl"] >= 0 else "bright_red"),
            f"{r['oos_max_dd']:.0f}",
            Text(f"{c:.2f}" if c is not None else "—", style=style),
        )
    if not rows:
        t.add_row("—", "", "", "", "", "", "", "")
    return Panel(t, title="[bold]🏆 Survivors (OOS Calmar)[/]",
                 border_style="bright_blue", box=ROUNDED)


def build_events_panel() -> Panel:
    txt = Text()
    if not STATE.recent_events:
        txt.append("(waiting…)", style="dim white")
    else:
        for ts, kind, msg in list(STATE.recent_events):
            style = {
                "run_done": "bright_green",
                "fold_done": "cyan",
                "error": "bright_red",
                "info": "white",
            }.get(kind, "white")
            tag = {
                "run_done": "RUN",
                "fold_done": "FLD",
                "error": "ERR",
                "info": "INF",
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
        Layout(name="progress", size=11),
        Layout(name="mid", ratio=3),
        Layout(name="bottom", ratio=2),
    )
    layout["mid"].split_row(
        Layout(name="survivors", ratio=3),
        Layout(name="errors", ratio=2),
    )
    layout["bottom"].update(build_events_panel())

    layout["header"].update(build_header())
    layout["progress"].update(build_progress_panel())
    layout["mid"]["survivors"].update(build_survivors_panel())
    layout["mid"]["errors"].update(build_errors_panel())
    return layout


# ---------- run loop ----------

def run(
    work,
    specs,
    mm_cfg,
    use_spread,
    slippage,
    point_size_fallback,
    samples,
    topk,
    seed,
    out_dir,
    config_path,
    enable_dashboard=True,
):
    STATE.total_runs = len(work)
    STATE.config_path = config_path
    STATE.specs_count = len(specs)
    STATE.use_spread = use_spread
    STATE.samples_per_fold = samples
    STATE.topk = topk

    results = []

    def _on_sample(done, total, fold):
        STATE.current_sample = done
        STATE.total_samples = total
        STATE.current_fold = fold

    if enable_dashboard:
        live_ctx = Live(build_layout(), console=console, refresh_per_second=4, screen=True)
    else:
        live_ctx = None

    def _run_one(name, cls, path, symbol, tf):
        STATE.current_label = f"{name} | {symbol} | {tf}"
        STATE.current_sample = 0
        STATE.current_fold = 0
        try:
            df = normalize_mt5_df(pd.read_csv(path))
            if 20000 and len(df) > 20000:
                df = df.tail(20000).copy()
        except Exception as e:
            STATE.errors.append(f"{name} {symbol} {tf} load: {e}")
            return None
        try:
            r = walk_forward_one(
                strategy_name=name,
                strategy_cls=cls,
                df=df,
                symbol=symbol,
                timeframe=tf,
                use_spread=use_spread,
                slippage=slippage,
                point_size_fallback=point_size_fallback,
                symbol_spec=specs.get(symbol),
                mm_cfg=mm_cfg,
                samples=samples,
                topk=topk,
                seed=seed,
                progress_cb=_on_sample,
            )
        except Exception as e:
            STATE.errors.append(f"{name} {symbol} {tf} sim: {e}")
            return None
        return r

    def _after(r):
        results.append(r)
        if "error" not in r:
            STATE.completed.append(r)
            STATE.add_event("run_done",
                            f"{r['strategy']} {r['symbol']} {r['timeframe']}  "
                            f"OOS PnL {r['oos_total_pnl']:+.0f}  "
                            f"Calmar {r['oos_calmar']:.2f}" if r['oos_calmar'] is not None
                            else f"{r['strategy']} {r['symbol']} {r['timeframe']}  no edge")
        else:
            STATE.add_event("error", f"{r['strategy']} {r['symbol']} {r['timeframe']}: {r['error']}")

    if enable_dashboard:
        with live_ctx as live:
            for idx, (name, cls, path, symbol, tf) in enumerate(work, 1):
                if STATE.stopped:
                    break
                r = _run_one(name, cls, path, symbol, tf)
                if r is not None:
                    _after(r)
                STATE.runs_done = idx
                live.update(build_layout())
    else:
        for idx, (name, cls, path, symbol, tf) in enumerate(work, 1):
            if STATE.stopped:
                break
            r = _run_one(name, cls, path, symbol, tf)
            if r is not None:
                _after(r)
            STATE.runs_done = idx
            if idx % 5 == 0 or idx == len(work):
                console.print(f"[dim]{idx}/{len(work)} runs done[/]")

    # persist
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"walkforward_v3_{ts}.json").write_text(
        json.dumps(results, indent=2, default=str)
    )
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
    pd.DataFrame(rows).to_csv(out_dir / f"walkforward_v3_{ts}.csv", index=False)

    console.rule("[bold]Walk-forward complete[/bold]")
    console.print(make_summary_table(results))
    console.print(f"\n[green]Wrote[/green] {out_dir}/walkforward_v3_{ts}.csv")
    console.print(f"[green]Wrote[/green] {out_dir}/walkforward_v3_{ts}.json")
    return results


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
    ap.add_argument("--samples", type=int, default=50)
    ap.add_argument("--topk", type=int, default=5)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--no-dashboard", action="store_true")
    args = ap.parse_args()

    def _sigint(signum, frame):
        STATE.stopped = True
        console.print("\n[yellow]⏹ Ctrl+C — finishing current fold then stopping…[/]")

    signal.signal(signal.SIGINT, _sigint)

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

    # filter work to focus on survivors
    work = [
        (name, cls, path, symbol, tf)
        for name, cls in strategies.items()
        for path, symbol, tf in files
    ]

    run(
        work=work,
        specs=specs,
        mm_cfg=mm_cfg,
        use_spread=use_spread,
        slippage=args.slippage,
        point_size_fallback=args.point_size,
        samples=args.samples,
        topk=args.topk,
        seed=args.seed,
        out_dir=args.out,
        config_path=args.config,
        enable_dashboard=not args.no_dashboard,
    )


if __name__ == "__main__":
    main()
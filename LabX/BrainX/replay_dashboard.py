"""
Replay Dashboard — Rich TUI for backtests.

Shows:
  • Overall batch progress (files done / total)
  • Current file progress bar
  • Live account equity + peak + drawdown
  • Open positions with unrealized PnL and R-multiple
  • Realized trade log (last N closed trades)
  • Signals / orders / SL-move counters
  • Rolling equity sparkline

Reads:
  run/events.jsonl           (all pipeline events)
  run/positions.json         (Hermes state)
  run/replay_status.json     (written by replay runner)
"""
from __future__ import annotations
import sys
import json
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Deque, Dict, List, Optional

from rich.align import Align
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.progress_bar import ProgressBar
from rich.table import Table
from rich.text import Text

RUN_DIR = Path("./run")
EVENT_FILE = RUN_DIR / "events.jsonl"
POSITIONS_FILE = RUN_DIR / "positions.json"
REPLAY_STATUS_FILE = RUN_DIR / "replay_status.json"
TRADES_FILE = RUN_DIR / "trades.jsonl"     # written by replay for closed trades

MAX_EVENTS = 500
MAX_TRADES = 20
MAX_SIGNALS = 12
EQUITY_POINTS = 240


# ==================================================================
# state
# ==================================================================
@dataclass
class Trade:
    ticket: int
    symbol: str
    side: str
    lots: float
    entry: float
    exit: float
    opened_at: float
    closed_at: float
    pnl: float
    reason: str


@dataclass
class DashboardState:
    # overall
    files_total: int = 0
    files_done: int = 0
    current_file: str = ""
    current_file_index: int = 0
    bars_total: int = 0
    bars_done: int = 0
    # timing
    started_at: float = 0.0
    current_file_started_at: float = 0.0
    # account
    equity: float = 10_000.0
    starting_equity: float = 10_000.0
    peak_equity: float = 10_000.0
    max_drawdown: float = 0.0
    max_drawdown_pct: float = 0.0
    # activity
    signals: int = 0
    rejects: int = 0
    skips: int = 0
    orders_ok: int = 0
    orders_err: int = 0
    opens: int = 0
    closes: int = 0
    sl_moves: int = 0
    partials: int = 0
    # live
    open_positions: List[dict] = field(default_factory=list)
    trades: Deque[Trade] = field(default_factory=lambda: deque(maxlen=MAX_TRADES))
    signals_log: Deque[dict] = field(default_factory=lambda: deque(maxlen=MAX_SIGNALS))
    equity_curve: Deque[float] = field(default_factory=lambda: deque(maxlen=EQUITY_POINTS))
    last_tick_price: float = 0.0
    last_tick_symbol: str = ""
    # per-symbol aggregates
    per_symbol_pnl: Dict[str, float] = field(default_factory=dict)
    per_symbol_trades: Dict[str, int] = field(default_factory=dict)
    per_symbol_wins: Dict[str, int] = field(default_factory=dict)


# ==================================================================
# readers
# ==================================================================
class Tailer:
    def __init__(self, path: Path):
        self.path = path
        self.offset = path.stat().st_size if path.exists() else 0

    def read_new(self) -> List[dict]:
        if not self.path.exists():
            return []
        out = []
        try:
            with self.path.open("r") as f:
                f.seek(self.offset)
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        out.append(json.loads(line))
                    except Exception:
                        continue
                self.offset = f.tell()
        except Exception:
            pass
        return out


def load_replay_status(state: DashboardState):
    if not REPLAY_STATUS_FILE.exists():
        return
    try:
        snap = json.loads(REPLAY_STATUS_FILE.read_text())
    except Exception:
        return
    state.files_total = snap.get("files_total", state.files_total)
    state.files_done = snap.get("files_done", state.files_done)
    state.current_file = snap.get("current_file", state.current_file)
    state.current_file_index = snap.get("current_file_index", state.current_file_index)
    state.bars_total = snap.get("bars_total", state.bars_total)
    state.bars_done = snap.get("bars_done", state.bars_done)
    state.started_at = snap.get("started_at", state.started_at)
    state.current_file_started_at = snap.get("current_file_started_at",
                                             state.current_file_started_at)
    if "starting_equity" in snap:
        state.starting_equity = snap["starting_equity"]


def load_positions(state: DashboardState):
    if not POSITIONS_FILE.exists():
        return
    try:
        snap = json.loads(POSITIONS_FILE.read_text())
    except Exception:
        return
    state.equity = snap.get("equity", state.equity)
    state.open_positions = snap.get("open_positions", [])

    # update peak/drawdown
    if state.equity > state.peak_equity:
        state.peak_equity = state.equity
    dd = state.peak_equity - state.equity
    if dd > state.max_drawdown:
        state.max_drawdown = dd
        if state.peak_equity > 0:
            state.max_drawdown_pct = dd / state.peak_equity * 100

    # push into equity curve (throttled)
    if not state.equity_curve or abs(state.equity_curve[-1] - state.equity) > 1e-6:
        state.equity_curve.append(state.equity)


# ==================================================================
# event handler
# ==================================================================
def apply_event(state: DashboardState, rec: dict):
    kind = rec.get("kind")
    pl = rec.get("payload", {})

    if kind == "tick":
        state.last_tick_price = pl.get("last", 0.0)
        state.last_tick_symbol = pl.get("symbol", "")
    elif kind == "signal":
        state.signals += 1
        state.signals_log.appendleft(pl)
    elif kind == "reject":
        state.rejects += 1
    elif kind == "skip":
        state.skips += 1
    elif kind == "order_result":
        if pl.get("ok"):
            state.orders_ok += 1
        else:
            state.orders_err += 1
    elif kind == "position_open_intent":
        state.opens += 1
    elif kind == "position_close_intent":
        state.closes += 1
    elif kind == "sl_move_intent":
        state.sl_moves += 1
    elif kind == "partial_close_intent":
        state.partials += 1
    elif kind == "backtest_trade_closed":
        # written by replay engine
        try:
            t = Trade(
                ticket=int(pl.get("ticket", 0)),
                symbol=pl.get("symbol", "?"),
                side=pl.get("side", "?"),
                lots=float(pl.get("lots", 0)),
                entry=float(pl.get("entry", 0)),
                exit=float(pl.get("exit", 0)),
                opened_at=float(pl.get("opened_at", 0)),
                closed_at=float(pl.get("closed_at", time.time())),
                pnl=float(pl.get("pnl", 0)),
                reason=pl.get("reason", ""),
            )
            state.trades.appendleft(t)
            state.per_symbol_pnl[t.symbol] = \
                state.per_symbol_pnl.get(t.symbol, 0.0) + t.pnl
            state.per_symbol_trades[t.symbol] = \
                state.per_symbol_trades.get(t.symbol, 0) + 1
            if t.pnl > 0:
                state.per_symbol_wins[t.symbol] = \
                    state.per_symbol_wins.get(t.symbol, 0) + 1
        except Exception:
            pass


# ==================================================================
# panels
# ==================================================================
def _fmt_money(v: float) -> str:
    return f"{v:+,.2f}"


def _fmt_pct(v: float) -> str:
    return f"{v:+.2f}%"


def header_panel(s: DashboardState) -> Panel:
    elapsed = time.time() - s.started_at if s.started_at else 0
    pnl = s.equity - s.starting_equity
    pnl_pct = pnl / s.starting_equity * 100 if s.starting_equity else 0
    pnl_col = "green" if pnl >= 0 else "red"
    dd_col = "red" if s.max_drawdown_pct > 5 else "yellow"

    grid = Table.grid(expand=True, padding=(0, 2))
    grid.add_column(justify="left", ratio=1)
    grid.add_column(justify="right", ratio=1)
    grid.add_column(justify="right", ratio=1)
    grid.add_column(justify="right", ratio=1)
    grid.add_column(justify="right", ratio=1)

    grid.add_row(
        f"[bold cyan]BreakX Replay[/]",
        f"equity [bold]{s.equity:,.2f}[/]",
        f"pnl [{pnl_col}][bold]{_fmt_money(pnl)}[/][/] ([{pnl_col}]{_fmt_pct(pnl_pct)}[/])",
        f"peak {s.peak_equity:,.2f}",
        f"max DD [{dd_col}]-{s.max_drawdown:,.2f} (-{s.max_drawdown_pct:.2f}%)[/]",
    )
    grid.add_row(
        f"[dim]elapsed {_fmt_duration(elapsed)}[/]",
        f"[dim]signals {s.signals} · orders {s.orders_ok}[/]",
        f"[dim]opens {s.opens} · closes {s.closes}[/]",
        f"[dim]sl_moves {s.sl_moves} · partials {s.partials}[/]",
        f"[dim]rejects {s.rejects} · skips {s.skips}[/]",
    )
    return Panel(grid, border_style="cyan", padding=(0, 1))


def _fmt_duration(secs: float) -> str:
    secs = int(max(0, secs))
    h, r = divmod(secs, 3600)
    m, s = divmod(r, 60)
    if h: return f"{h}h{m:02d}m{s:02d}s"
    if m: return f"{m}m{s:02d}s"
    return f"{s}s"


def progress_panel(s: DashboardState) -> Panel:
    # overall
    overall_pct = (s.files_done / s.files_total * 100) if s.files_total else 0
    overall_bar = ProgressBar(total=100, completed=overall_pct,
                              width=60, pulse=False)

    # current file
    cur_pct = (s.bars_done / s.bars_total * 100) if s.bars_total else 0
    cur_bar = ProgressBar(total=100, completed=cur_pct, width=60)

    # ETA
    now = time.time()
    eta_str = "—"
    if s.bars_done > 0 and s.bars_total > 0 and s.current_file_started_at > 0:
        elapsed = now - s.current_file_started_at
        rate = s.bars_done / elapsed if elapsed > 0 else 0
        remaining = s.bars_total - s.bars_done
        if rate > 0:
            eta = remaining / rate
            eta_str = _fmt_duration(eta)

    grid = Table.grid(expand=True, padding=(0, 1))
    grid.add_column(justify="left", ratio=1)

    grid.add_row(Text.from_markup(
        f"[bold]Files[/]  {s.files_done}/{s.files_total}  "
        f"[cyan]{overall_pct:5.1f}%[/]"
    ))
    grid.add_row(overall_bar)
    grid.add_row(Text(""))
    grid.add_row(Text.from_markup(
        f"[bold]Current[/] [yellow]{s.current_file}[/]"
        if s.current_file else "[dim]waiting…[/]"
    ))
    grid.add_row(Text.from_markup(
        f"[bold]Bars[/]  {s.bars_done:,} / {s.bars_total:,}  "
        f"[cyan]{cur_pct:5.1f}%[/]   ETA [yellow]{eta_str}[/]"
    ))
    grid.add_row(cur_bar)

    return Panel(grid, title="Progress", border_style="blue", padding=(0, 1))


def positions_panel(s: DashboardState) -> Panel:
    t = Table(expand=True, header_style="bold yellow", padding=(0, 1))
    t.add_column("Ticket", justify="right", width=8)
    t.add_column("Symbol", width=18)
    t.add_column("Side", width=5)
    t.add_column("Lots", justify="right", width=7)
    t.add_column("Entry", justify="right", width=10)
    t.add_column("Last", justify="right", width=10)
    t.add_column("SL", justify="right", width=10)
    t.add_column("TP", justify="right", width=10)
    t.add_column("PnL", justify="right", width=10)
    t.add_column("R", justify="right", width=6)

    for p in s.open_positions:
        side = p.get("side", "?")
        col = "green" if side == "buy" else "red"
        entry = p.get("entry", 0.0)
        last = s.last_tick_price if p.get("symbol") == s.last_tick_symbol \
            else entry
        lots = p.get("lots", 0.0)
        side_mult = 1 if side == "buy" else -1
        unrealized = (last - entry) * side_mult * lots
        pnl_col = "green" if unrealized >= 0 else "red"

        # compute R-multiple
        sl = p.get("stop")
        r_val = p.get("r_multiple", 0.0)
        if sl is None or abs(entry - sl) < 1e-9:
            r_txt = "—"
        else:
            r_txt = f"{r_val:+.2f}"

        t.add_row(
            str(p.get("ticket") or "—"),
            p.get("symbol", "?"),
            f"[{col}]{side.upper()}[/]",
            f"{lots:.3f}",
            f"{entry:.5f}",
            f"{last:.5f}",
            f"{p.get('stop'):.5f}" if p.get("stop") else "—",
            f"{p.get('take_profit'):.5f}" if p.get("take_profit") else "—",
            f"[{pnl_col}]{unrealized:+.2f}[/]",
            r_txt,
        )

    if not s.open_positions:
        t.add_row(*["[dim]—[/]"] * 10)

    title = f"Open Positions ({len(s.open_positions)})"
    return Panel(t, title=title, border_style="yellow", padding=(0, 1))


def trades_panel(s: DashboardState) -> Panel:
    t = Table(expand=True, header_style="bold magenta", padding=(0, 1))
    t.add_column("Time", width=8)
    t.add_column("Symbol", width=16)
    t.add_column("Side", width=5)
    t.add_column("Lots", justify="right", width=7)
    t.add_column("Entry", justify="right", width=10)
    t.add_column("Exit", justify="right", width=10)
    t.add_column("PnL", justify="right", width=10)
    t.add_column("Reason", width=14)

    for tr in list(s.trades)[:12]:
        col = "green" if tr.pnl >= 0 else "red"
        t.add_row(
            time.strftime("%H:%M:%S", time.localtime(tr.closed_at)),
            tr.symbol[:16],
            tr.side.upper(),
            f"{tr.lots:.3f}",
            f"{tr.entry:.5f}",
            f"{tr.exit:.5f}",
            f"[{col}]{tr.pnl:+.2f}[/]",
            tr.reason[:14],
        )

    if not s.trades:
        t.add_row(*["[dim]—[/]"] * 8)

    return Panel(t, title=f"Closed Trades ({len(s.trades)})",
                 border_style="magenta", padding=(0, 1))


def equity_panel(s: DashboardState) -> Panel:
    """ASCII sparkline of equity curve + drawdown band."""
    if not s.equity_curve or len(s.equity_curve) < 2:
        return Panel(Align.center("[dim]no equity data yet[/]"),
                     title="Equity", border_style="green", padding=(0, 1))

    vals = list(s.equity_curve)
    lo, hi = min(vals), max(vals)
    span = max(hi - lo, 1e-9)

    height = 6
    width = 60
    # downsample
    step = max(1, len(vals) // width)
    samples = vals[::step][-width:]

    # build rows
    rows = []
    for row in range(height - 1, -1, -1):
        line = []
        for v in samples:
            norm = (v - lo) / span  # 0..1
            level = int(norm * (height - 1))
            line.append("█" if level >= row else " ")
        rows.append("".join(line))

    curve = "\n".join(rows)

    # overlay current vs start
    delta = vals[-1] - s.starting_equity
    col = "green" if delta >= 0 else "red"
    info = (
        f"start {s.starting_equity:,.2f}  →  now {vals[-1]:,.2f}  "
        f"[{col}]({_fmt_money(delta)}, {_fmt_pct(delta / s.starting_equity * 100)})[/]  "
        f"[dim]range [{lo:,.2f} .. {hi:,.2f}][/]"
    )
    return Panel(Group(Text(curve, style="green"), Text(""), Text.from_markup(info)),
                 title="Equity Curve", border_style="green", padding=(0, 1))


def signals_panel(s: DashboardState) -> Panel:
    t = Table(expand=True, header_style="bold green", padding=(0, 1))
    t.add_column("Time", width=8)
    t.add_column("Symbol", width=18)
    t.add_column("Side", width=5)
    t.add_column("Str", width=3, justify="right")
    t.add_column("Price", justify="right", width=10)
    t.add_column("Conf", justify="right", width=5)
    t.add_column("Z", justify="right", width=6)

    for sig in list(s.signals_log)[:10]:
        col = "green" if sig.get("side") == "buy" else "red"
        t.add_row(
            time.strftime("%H:%M:%S", time.localtime(sig.get("ts", 0))),
            sig.get("symbol", "?")[:18],
            f"[{col}]{sig.get('side', '?').upper()}[/]",
            str(sig.get("strength", "?")),
            f"{sig.get('price', 0):.5f}",
            f"{sig.get('confidence', 0):.2f}",
            str(sig.get("meta", {}).get("z", "?")),
        )

    if not s.signals_log:
        t.add_row(*["[dim]—[/]"] * 7)

    return Panel(t, title="Recent Signals", border_style="green",
                 padding=(0, 1))


def per_symbol_panel(s: DashboardState) -> Panel:
    t = Table(expand=True, header_style="bold cyan", padding=(0, 1))
    t.add_column("Symbol", width=20)
    t.add_column("Trades", justify="right", width=8)
    t.add_column("Wins", justify="right", width=8)
    t.add_column("Win%", justify="right", width=8)
    t.add_column("PnL", justify="right", width=12)

    # sort by pnl descending
    items = sorted(s.per_symbol_pnl.items(), key=lambda kv: -kv[1])
    for sym, pnl in items[:10]:
        trades = s.per_symbol_trades.get(sym, 0)
        wins = s.per_symbol_wins.get(sym, 0)
        win_pct = (wins / trades * 100) if trades else 0
        col = "green" if pnl >= 0 else "red"
        t.add_row(sym[:20], str(trades), str(wins),
                  f"{win_pct:.1f}%", f"[{col}]{pnl:+.2f}[/]")

    if not items:
        t.add_row(*["[dim]—[/]"] * 5)

    return Panel(t, title="Per-Symbol PnL", border_style="cyan",
                 padding=(0, 1))


# ==================================================================
# layout
# ==================================================================
def build_layout() -> Layout:
    root = Layout()
    root.split_column(
        Layout(name="header", size=4),
        Layout(name="progress", size=9),
        Layout(name="mid", ratio=3),
        Layout(name="bottom", ratio=2),
    )
    root["mid"].split_row(
        Layout(name="positions", ratio=2),
        Layout(name="signals", ratio=1),
    )
    root["bottom"].split_row(
        Layout(name="trades", ratio=2),
        Layout(name="side", ratio=1),
    )
    root["side"].split_column(
        Layout(name="equity", ratio=2),
        Layout(name="per_symbol", ratio=2),
    )
    return root


def render(s: DashboardState, root: Layout):
    root["header"].update(header_panel(s))
    root["progress"].update(progress_panel(s))
    root["positions"].update(positions_panel(s))
    root["signals"].update(signals_panel(s))
    root["trades"].update(trades_panel(s))
    root["equity"].update(equity_panel(s))
    root["per_symbol"].update(per_symbol_panel(s))


# ==================================================================
# runner
# ==================================================================
def run_dashboard(refresh_hz: int = 8, stop_flag=None):
    """
    Blocking dashboard loop with safe shutdown.
    """
    console = Console()
    state = DashboardState()
    tailer = Tailer(EVENT_FILE)
    root = build_layout()

    try:
        with Live(root, console=console, refresh_per_second=refresh_hz,
                  screen=True, transient=False) as live:
            while True:
                try:
                    for rec in tailer.read_new():
                        apply_event(state, rec)
                    load_replay_status(state)
                    load_positions(state)
                    render(state, root)
                    live.update(root)
                except Exception:
                    # never crash the dashboard on bad data
                    pass

                if stop_flag and stop_flag():
                    time.sleep(1.5)
                    break
                time.sleep(0.1)
    except KeyboardInterrupt:
        # user pressed Ctrl+C — exit silently
        pass
    finally:
        # force terminal restore in case Rich got confused
        try:
            console.show_cursor(True)
        except Exception:
            pass
        try:
            sys.stdout.flush()
        except Exception:
            pass

if __name__ == "__main__":
    run_dashboard()
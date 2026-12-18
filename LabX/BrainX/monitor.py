"""
Monitor — Rich live dashboard (multi-symbol).
"""
from __future__ import annotations

import json
import time
from collections import deque
from pathlib import Path
from typing import Deque, List

from rich.console import Console
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table

from config_loader import load_config

RUN_DIR = Path("./run")
EVENT_FILE = RUN_DIR / "events.jsonl"
POSITIONS_FILE = RUN_DIR / "positions.json"


class State:
    def __init__(self):
        self.events: Deque[dict] = deque(maxlen=500)
        self.signals: Deque[dict] = deque(maxlen=20)
        self.orders: Deque[dict] = deque(maxlen=18)
        self.actions: Deque[dict] = deque(maxlen=18)
        self.ticks: dict = {}
        self.positions: List[dict] = []
        self.equity = 10_000.0
        self.daily_pnl = 0.0
        self.brainx_alive = False
        self.hermes_alive = False
        self.streamer_alive = False
        self.streamer_mode = "?"
        self.last_ts = 0.0


def apply_event(s: State, rec: dict):
    s.events.append(rec)
    kind = rec.get("kind"); pl = rec.get("payload", {})
    s.last_ts = rec.get("ts", time.time())

    if kind == "streamer_start":
        s.streamer_alive = True; s.streamer_mode = pl.get("mode", "?")
    elif kind == "streamer_stop":
        s.streamer_alive = False
    elif kind == "brainx_start":
        s.brainx_alive = True
    elif kind == "brainx_stop":
        s.brainx_alive = False
    elif kind == "hermes_start":
        s.hermes_alive = True
    elif kind == "hermes_stop":
        s.hermes_alive = False

    if kind == "tick":
        s.ticks[pl.get("symbol", "?")] = pl
    elif kind == "signal":
        s.signals.appendleft(pl)
    elif kind == "order_result":
        s.orders.appendleft(pl)
    elif kind in ("position_open_intent", "position_close_intent",
                  "sl_move_intent", "partial_close_intent",
                  "scale_out_intent", "reject", "skip"):
        s.actions.appendleft({"kind": kind, **pl})


def load_positions(s: State):
    if not POSITIONS_FILE.exists():
        return
    try:
        snap = json.loads(POSITIONS_FILE.read_text())
        s.equity = snap.get("equity", s.equity)
        s.daily_pnl = snap.get("daily_pnl", s.daily_pnl)
        s.positions = snap.get("open_positions", [])
    except Exception:
        pass


class Tailer:
    def __init__(self, path: Path):
        self.path = path
        self.offset = path.stat().st_size if path.exists() else 0

    def read_new(self):
        if not self.path.exists():
            return []
        out = []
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
        return out


# ---------------- panels ----------------
def header(s: State) -> Panel:
    dot = lambda b: "[green]●[/]" if b else "[red]●[/]"
    pnl_color = "green" if s.daily_pnl >= 0 else "red"
    txt = (f"streamer {dot(s.streamer_alive)} ({s.streamer_mode})   "
           f"brainx {dot(s.brainx_alive)}   "
           f"hermes {dot(s.hermes_alive)}    "
           f"equity [bold]{s.equity:,.2f}[/]   "
           f"daily PnL [{pnl_color}]{s.daily_pnl:+,.2f}[/]")
    return Panel(txt, title="BreakX Stack", border_style="cyan")


def ticks_panel(s: State) -> Panel:
    t = Table(expand=True, header_style="bold magenta")
    for col in ["Symbol", "Bid", "Ask", "Last", "Spread"]:
        t.add_column(col, justify="right" if col != "Symbol" else "left")
    for sym, tk in sorted(s.ticks.items()):
        t.add_row(sym, f"{tk.get('bid', 0):.5f}", f"{tk.get('ask', 0):.5f}",
                  f"{tk.get('last', 0):.5f}",
                  f"{(tk.get('ask', 0) - tk.get('bid', 0)):.5f}")
    return Panel(t, title="Live Ticks", border_style="blue")


def signals_panel(s: State) -> Panel:
    t = Table(expand=True, header_style="bold green")
    for col in ["Time", "Symbol", "Side", "Str", "Price", "Conf", "Z"]:
        t.add_column(col, justify="right" if col not in ("Time", "Symbol", "Side") else "left")
    for sig in list(s.signals)[:8]:
        col = "green" if sig.get("side") == "buy" else "red"
        t.add_row(time.strftime("%H:%M:%S", time.localtime(sig.get("ts", 0))),
                  sig.get("symbol", "?"),
                  f"[{col}]{sig.get('side', '?').upper()}[/]",
                  str(sig.get("strength", "?")),
                  f"{sig.get('price', 0):.5f}",
                  f"{sig.get('confidence', 0):.2f}",
                  str(sig.get("meta", {}).get("z", "?")))
    return Panel(t, title="Signals", border_style="green")


def positions_panel(s: State) -> Panel:
    t = Table(expand=True, header_style="bold yellow")
    for col in ["ID", "Ticket", "Symbol", "Side", "Lots", "Entry", "SL", "TP", "R"]:
        t.add_column(col, justify="right" if col not in ("ID", "Symbol", "Side") else "left")
    for p in s.positions:
        col = "green" if p.get("side") == "buy" else "red"
        sl = p.get("stop"); tp = p.get("take_profit")
        t.add_row(str(p.get("id", ""))[:6], str(p.get("ticket") or "-"),
                  p.get("symbol", "?"),
                  f"[{col}]{p.get('side', '?').upper()}[/]",
                  f"{p.get('lots', 0):.4f}", f"{p.get('entry', 0):.5f}",
                  f"{sl:.5f}" if sl else "-", f"{tp:.5f}" if tp else "-",
                  f"{p.get('r_multiple', 0):+.2f}")
    return Panel(t, title=f"Positions ({len(s.positions)})", border_style="yellow")


def orders_panel(s: State) -> Panel:
    t = Table(expand=True, show_header=False)
    t.add_column("t", width=8); t.add_column("event", width=22); t.add_column("detail")
    for rec in list(s.orders)[:10]:
        status = "[green]OK[/]" if rec.get("ok") else "[red]ERR[/]"
        detail = (f"{rec.get('symbol', '?')} {rec.get('side', '?')} "
                  f"{rec.get('lots', 0)} -> ticket={rec.get('ticket')} "
                  f"{rec.get('error') or ''}")
        t.add_row(time.strftime("%H:%M:%S", time.localtime(rec.get("ts", 0))),
                  f"{status} {rec.get('action', '?')}", detail)
    return Panel(t, title="Order Results", border_style="magenta")


def actions_panel(s: State) -> Panel:
    t = Table(expand=True, show_header=False)
    t.add_column("t", width=8); t.add_column("action", width=22); t.add_column("detail")
    for rec in list(s.actions)[:12]:
        kind = rec.get("kind", "?")
        color = {"position_open_intent": "green", "position_close_intent": "red",
                 "sl_move_intent": "yellow", "partial_close_intent": "cyan",
                 "scale_out_intent": "magenta", "reject": "red",
                 "skip": "bright_black"}.get(kind, "white")
        detail = (f"{rec.get('symbol', '?')} {rec.get('reason', '')} "
                  f"{rec.get('new_stop') or ''}")
        t.add_row(time.strftime("%H:%M:%S", time.localtime(rec.get("ts", 0))),
                  f"[{color}]{kind}[/]", detail)
    return Panel(t, title="Manager Actions", border_style="cyan")


def build_layout() -> Layout:
    root = Layout()
    root.split_column(Layout(name="header", size=3),
                      Layout(name="body", ratio=1),
                      Layout(name="footer", size=14))
    root["body"].split_row(Layout(name="left", ratio=1),
                           Layout(name="right", ratio=1))
    root["left"].split_column(Layout(name="ticks", size=12),
                              Layout(name="signals", ratio=1))
    root["right"].split_column(Layout(name="positions", ratio=2),
                               Layout(name="orders", ratio=1))
    return root


def render(s: State, root: Layout):
    root["header"].update(header(s))
    root["ticks"].update(ticks_panel(s))
    root["signals"].update(signals_panel(s))
    root["positions"].update(positions_panel(s))
    root["orders"].update(orders_panel(s))
    root["footer"].update(actions_panel(s))


def run_monitor():
    app = load_config()
    console = Console()
    state = State()
    tailer = Tailer(EVENT_FILE)
    root = build_layout()
    with Live(root, console=console,
              refresh_per_second=app.runtime.monitor_refresh_hz, screen=True):
        while True:
            for rec in tailer.read_new():
                apply_event(state, rec)
            load_positions(state)
            render(state, root)
            time.sleep(0.1)


if __name__ == "__main__":
    run_monitor()
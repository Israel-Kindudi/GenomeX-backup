"""
terminal_dashboard.py — Futuristic Textual trading terminal (prototype).

Reads the bridge server's REST API + the log file.
Demonstrates reactive widgets, dynamic tabs, sparklines, and per-client drill-down.

Run:
    cd production
    python terminal_dashboard.py
    python terminal_dashboard.py --server http://localhost:8765
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import time
from collections import Counter, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import httpx

from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.align import Align
from rich import box as rbox

from textual.app import App, ComposeResult
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.widgets import (
    Header, Footer, Static, TabbedContent, TabPane, DataTable, Label
)
from textual.reactive import reactive
from textual.binding import Binding
from textual.screen import Screen


# ============================================================
# CONFIG
# ============================================================
DEFAULT_SERVER = "http://localhost:8765"
LOG_DIR = Path(__file__).resolve().parent / "bridge_logs"
FEED_SIZE = 1000
SPARK_WIDTH = 60
POLL_INTERVAL = 0.75


# ============================================================
# DATA MODEL
# ============================================================
class FeedEntry:
    __slots__ = ("ts", "event", "session", "data", "timestamp")

    def __init__(self, ts: str, event: str, session: str, data: dict):
        self.ts = ts
        self.event = event
        self.session = session
        self.data = data
        try:
            self.timestamp = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except Exception:
            self.timestamp = datetime.now(timezone.utc)

    def render(self) -> Text:
        txt = Text()
        txt.append(f"{self.ts[-8:]}  ", style="dim white")
        txt.append(f"{self.session:<6}  ", style="dim cyan")

        kind = self.event
        d = self.data
        if kind.startswith("send_signal"):
            txt.append("SIG  ", style="bold bright_yellow")
            txt.append(f"{d.get('action','?'):<4} {d.get('symbol','?'):<16} "
                       f"risk={d.get('risk_pct',0):.2f}%  "
                       f"tier={d.get('tier','?')}", style="bright_yellow")
        elif kind.startswith("send_close"):
            txt.append("CLS  ", style="bold bright_red")
            txt.append(f"sig={d.get('signal_id','?')} ({d.get('reason','?')})",
                       style="bright_red")
        elif kind.startswith("send_sl_move"):
            txt.append("SL   ", style="bold cyan")
            txt.append(f"sig={d.get('signal_id','?')} → {d.get('new_sl',0)}",
                       style="cyan")
        elif kind.startswith("recv_ack"):
            status = d.get("status", "?")
            color = "bright_green" if status == "filled" else "bright_red"
            txt.append("ACK  ", style=f"bold {color}")
            txt.append(f"{status:<8} {d.get('id','?')}", style=color)
        elif kind.startswith("connect"):
            txt.append("CON  ", style="bold bright_cyan")
            txt.append("client connected", style="bright_cyan")
        elif kind.startswith("disconnect"):
            txt.append("DIS  ", style="bold red")
            txt.append("client disconnected", style="red")
        else:
            txt.append(f"{kind[:16]:<16}", style="white")
        return txt

    def short(self) -> str:
        """One-liner for the ticker."""
        kind = self.event
        d = self.data
        if kind.startswith("send_signal"):
            return (f"{self.session} SIG {d.get('action','?')} "
                    f"{d.get('symbol','?')}")
        if kind.startswith("send_close"):
            return f"{self.session} CLS {d.get('signal_id','?')}"
        if kind.startswith("send_sl_move"):
            return f"{self.session} SL→{d.get('new_sl',0)}"
        if kind.startswith("recv_ack"):
            return f"{self.session} ACK {d.get('status','?')}"
        return f"{self.session} {kind[:10]}"


class DataSource:
    def __init__(self, server_url: str):
        self.server_url = server_url
        self.reachable = False
        self.error: Optional[str] = None
        self.mode = "?"
        self.bus_qsize = 0
        self.clients: list[dict] = []
        self.tiers: list[dict] = []
        self.feed: deque[FeedEntry] = deque(maxlen=FEED_SIZE)
        self._log_offset = 0
        self._log_day: Optional[str] = None
        self.on_update = None
        self.signal_history: deque[float] = deque(maxlen=SPARK_WIDTH)

    async def run(self):
        async with httpx.AsyncClient() as client:
            while True:
                try:
                    await self._poll(client)
                except Exception as e:
                    self.reachable = False
                    self.error = str(e)
                try:
                    self._read_logs()
                    self._sample_signals()
                except Exception:
                    pass
                if self.on_update:
                    try:
                        self.on_update()
                    except Exception:
                        pass
                await asyncio.sleep(POLL_INTERVAL)

    async def _poll(self, client: httpx.AsyncClient):
        r = await client.get(f"{self.server_url}/health", timeout=1.5)
        r.raise_for_status()
        health = r.json()

        r2 = await client.get(f"{self.server_url}/clients", timeout=1.5)
        r2.raise_for_status()
        clients = r2.json()

        r3 = await client.get(f"{self.server_url}/tiers", timeout=1.5)
        r3.raise_for_status()
        tiers = r3.json()

        self.reachable = True
        self.error = None
        self.mode = health.get("mode", "?")
        self.bus_qsize = health.get("bus_qsize", 0)
        self.clients = clients.get("clients", [])
        self.tiers = tiers.get("tiers", [])

    def _read_logs(self):
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        path = LOG_DIR / f"events_{day}.jsonl"
        if not path.exists():
            return
        if self._log_day != day:
            self._log_day = day
            self._log_offset = 0

        size = path.stat().st_size
        if size < self._log_offset:
            self._log_offset = 0
        if size == self._log_offset:
            return

        with path.open("r", encoding="utf-8") as f:
            f.seek(self._log_offset)
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ev = row.get("event", "")
                if ev.startswith(("send_signal", "send_close", "send_sl_move",
                                  "recv_ack", "connect", "disconnect")):
                    self.feed.append(FeedEntry(
                        ts=row.get("ts", ""),
                        event=ev,
                        session=(row.get("session_id") or "?")[-4:],
                        data=row.get("data", {}) or {},
                    ))
            self._log_offset = f.tell()

    def _sample_signals(self):
        """Count signals per sample window → sparkline."""
        now = time.time()
        window = 5.0  # seconds
        recent = sum(1 for e in self.feed
                     if e.event.startswith("send_signal")
                     and (now - e.timestamp.timestamp()) < window)
        self.signal_history.append(float(recent))

    def client_by_session(self, sess: str) -> Optional[dict]:
        for c in self.clients:
            if (c.get("session_id") or "")[-4:] == sess:
                return c
        return None


# ============================================================
# HELPERS
# ============================================================
SPARK_CHARS = "▁▂▃▄▅▆▇█"


def sparkline(values: list[float], width: int = SPARK_WIDTH) -> str:
    if not values:
        return "·" * width
    v = list(values)[-width:]
    if len(v) < width:
        v = [0.0] * (width - len(v)) + v
    mx = max(v) or 1.0
    out = []
    for x in v:
        if x <= 0:
            out.append("·")
        else:
            idx = min(len(SPARK_CHARS) - 1, int(x / mx * (len(SPARK_CHARS) - 1)))
            out.append(SPARK_CHARS[idx])
    return "".join(out)


class _Stacked:
    """Render multiple renderables stacked vertically inside a Panel."""
    def __init__(self, *items):
        self.items = items

    def __rich_console__(self, console, options):
        for item in self.items:
            if isinstance(item, Text):
                yield item
            else:
                yield from console.render(item, options)
            yield Text("\n")


# ============================================================
# WIDGETS
# ============================================================
class AnimatedHeader(Static):
    reachable = reactive(False)
    mode = reactive("?")
    bus_qsize = reactive(0)
    client_count = reactive(0)
    error = reactive("")
    ticker = reactive("")
    signal_spark = reactive("")
    uptime_s = reactive(0)

    def on_mount(self):
        self.set_interval(1.0, self._tick)

    def _tick(self):
        self.uptime_s = self.uptime_s + 1

    def render(self) -> Panel:
        # Row 1: title
        title = Text("◆ GENX TERMINAL ◆", style="bold bright_magenta", justify="center")

        # Row 2: status line
        if self.reachable:
            status = Text(justify="center")
            status.append("● ONLINE  ", style="bold bright_green")
            status.append(f"mode={self.mode}  ", style="dim white")
            status.append(f"bus_q={self.bus_qsize}  ", style="dim white")
            status.append(f"clients={self.client_count}  ", style="cyan bold")
            status.append(f"up={self.uptime_s}s  ", style="dim white")
            status.append(datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                          style="dim cyan")
        else:
            status = Text(justify="center")
            status.append("● OFFLINE  ", style="bold bright_red")
            if self.error:
                status.append(self.error[:80], style="dim red")

        # Row 3: sparkline of recent signal rate
        spark = Text(justify="center")
        spark.append("signals/5s  ", style="dim white")
        spark.append(self.signal_spark or "·" * SPARK_WIDTH, style="bright_yellow")

        # Row 4: ticker — most recent feed entry
        tick = Text(justify="center")
        tick.append("▶  ", style="bright_cyan")
        tick.append(self.ticker or "waiting for events…", style="bright_cyan")

        return Panel(
            Align.center(_Stacked(title, status, spark, tick)),
            border_style="bright_magenta",
            box=rbox.DOUBLE,
        )


class OverviewPanel(Static):
    clients = reactive([])
    tiers = reactive([])
    feed = reactive([])
    bus_qsize = reactive(0)

    def render(self) -> Panel:
        signals = sum(1 for e in self.feed if e.event.startswith("send_signal"))
        fills = sum(1 for e in self.feed
                    if e.event.startswith("recv_ack")
                    and e.data.get("status") == "filled")
        rejects = sum(1 for e in self.feed
                      if e.event.startswith("recv_ack")
                      and e.data.get("status") in ("rejected", "error"))
        closes = sum(1 for e in self.feed if e.event.startswith("send_close"))
        sl_moves = sum(1 for e in self.feed if e.event.startswith("send_sl_move"))

        total_ack = fills + rejects
        ack_rate = (fills / total_ack * 100) if total_ack else 0.0
        ack_color = ("bright_green" if ack_rate >= 95
                     else "yellow" if ack_rate >= 80 else "bright_red")

        aum = sum(c.get("equity", 0.0) or 0.0 for c in self.clients)
        positions = sum(c.get("positions", 0) for c in self.clients)

        tier_counts = Counter(c.get("tier", "?") for c in self.clients
                              if c.get("username"))
        tier_str = "  ".join(f"{t}: {n}" for t, n in sorted(tier_counts.items())) or "—"

        table = Table.grid(expand=True, padding=(0, 2))
        table.add_column(style="dim white")
        table.add_column(style="bold white", justify="right")
        table.add_column(style="dim white")
        table.add_column(style="bold white", justify="right")

        table.add_row("Clients", f"[cyan]{len(self.clients)}[/]",
                      "Total AUM", f"[bright_green]${aum:,.0f}[/]")
        table.add_row("Signals", f"[yellow]{signals}[/]",
                      "Open Positions", f"{positions}")
        table.add_row("Fills", f"[bright_green]{fills}[/]",
                      "Rejects", f"[bright_red]{rejects}[/]")
        table.add_row("Closes", f"[bright_red]{closes}[/]",
                      "SL Moves", f"[cyan]{sl_moves}[/]")
        table.add_row("ACK rate", f"[{ack_color}]{ack_rate:.1f}%[/]",
                      "Bus queue", f"{self.bus_qsize}")

        tier_line = Text()
        tier_line.append("Tier distribution: ", style="dim white")
        tier_line.append(tier_str, style="magenta")

        return Panel(
            _Stacked(table, tier_line),
            title="[bold]📊 Aggregate[/]",
            border_style="bright_blue", box=rbox.ROUNDED,
        )


class ClientsTable(Static):
    clients = reactive([])
    selected_session = reactive("")

    def render(self) -> Panel:
        table = Table(box=rbox.SIMPLE_HEAVY, expand=True,
                      header_style="bold bright_white on grey23")
        table.add_column("User", style="bold white")
        table.add_column("Tier", style="bright_magenta")
        table.add_column("Sess", style="dim cyan")
        table.add_column("Equity", justify="right")
        table.add_column("Pos", justify="right")
        table.add_column("Cap", justify="right")
        table.add_column("Status", justify="center")

        if not self.clients:
            table.add_row("[dim]no clients[/]", "", "", "", "", "", "")
        else:
            for c in sorted(self.clients,
                            key=lambda x: (x.get("tier", ""),
                                           -(x.get("equity") or 0))):
                user = c.get("username") or "[dim]unauthed[/]"
                tier = c.get("tier", "—")
                sess = (c.get("session_id") or "?")[-4:]
                eq = c.get("equity") or 0.0
                pos = c.get("positions", 0)
                cap = c.get("cap", 0)
                reason = c.get("reason", "")
                avail = c.get("available", False)

                eq_color = "bright_green" if eq > 0 else "dim white"
                pos_color = "bright_green" if pos < cap else "yellow"

                if avail:
                    status = "[bright_green]● live[/]"
                elif reason.startswith("margin_paused"):
                    status = f"[yellow]⏸ {reason.split('_')[-1]}[/]"
                elif reason == "equity_too_small":
                    status = "[bright_red]⛔ small[/]"
                elif reason.startswith("at_cap"):
                    status = "[yellow]■ cap[/]"
                elif reason == "not_authenticated":
                    status = "[dim]auth…[/]"
                else:
                    status = f"[dim]{reason[:10]}[/]"

                sess_mark = "▸ " if sess == self.selected_session else "  "

                table.add_row(f"{sess_mark}{user}", tier, sess,
                              f"[{eq_color}]{eq:,.2f}[/]",
                              f"[{pos_color}]{pos}[/]",
                              str(cap), status)

        return Panel(table, title="[bold]👥 Clients[/]",
                     border_style="bright_cyan", box=rbox.ROUNDED)


class TiersTable(Static):
    tiers = reactive([])

    def render(self) -> Panel:
        table = Table(box=rbox.SIMPLE_HEAVY, expand=True,
                      header_style="bold bright_white on grey23")
        table.add_column("Tier", style="bright_magenta")
        table.add_column("Range", justify="right")
        table.add_column("Engine", justify="right")
        table.add_column("Cap", justify="right")
        table.add_column("Symbols", justify="right")
        table.add_column("Clients", justify="right")

        if not self.tiers:
            table.add_row("[dim]no tiers[/]", "", "", "", "", "")
        else:
            for t in self.tiers:
                name = t.get("tier", "?")
                lo = t.get("min_equity", 0)
                hi = t.get("max_equity", 0)
                hi_str = f"{hi:,.0f}" if hi else "∞"
                rng = f"{lo:,.0f}–{hi_str}"
                bal = t.get("engine_balance", 0.0)
                cap = t.get("max_positions", 7)
                nsym = len(t.get("symbols", []))
                ncl = t.get("clients", 0)
                cl_color = "bright_green" if ncl > 0 else "dim white"
                table.add_row(
                    name, rng,
                    f"[bright_green]{bal:,.0f}[/]",
                    str(cap), str(nsym),
                    f"[{cl_color}]{ncl}[/]",
                )

        return Panel(table, title="[bold]🏷  Tiers[/]",
                     border_style="bright_yellow", box=rbox.ROUNDED)


class FeedView(VerticalScroll):
    feed = reactive([])
    filter_session = reactive("")

    def compose(self) -> ComposeResult:
        yield Static("[dim]waiting…[/]", id="feed-content")

    def watch_feed(self, entries):
        self._render_content()

    def watch_filter_session(self, _):
        self._render_content()

    def _render_content(self):
        text = Text()
        items = list(self.feed)
        if self.filter_session:
            items = [e for e in items if e.session == self.filter_session]
        for entry in reversed(items[-80:]):
            text.append_text(entry.render())
            text.append("\n")
        if not items:
            text.append("[dim]no events yet[/]", style="dim white")
        try:
            self.query_one("#feed-content", Static).update(text)
        except Exception:
            pass


class ClientDetail(Static):
    client = reactive(None)
    feed = reactive([])

    def render(self) -> Panel:
        if not self.client:
            return Panel("[dim]select a client[/]",
                         title="[bold]🔍 Client Detail[/]",
                         border_style="bright_cyan", box=rbox.ROUNDED)

        c = self.client
        sess = (c.get("session_id") or "?")[-4:]
        user = c.get("username") or "—"

        txt = Text()
        txt.append("User:        ", style="dim white")
        txt.append(f"{user}\n", style="bold white")
        txt.append("Tier:        ", style="dim white")
        txt.append(f"{c.get('tier','—')}\n", style="magenta")
        txt.append("Session:     ", style="dim white")
        txt.append(f"{sess}\n", style="cyan")
        txt.append("Plan:        ", style="dim white")
        txt.append(f"{c.get('plan','—')}\n", style="yellow")
        txt.append("Equity:      ", style="dim white")
        txt.append(f"{c.get('equity',0):,.2f} {c.get('currency','')}\n", "bright_green")
        txt.append("Balance:     ", style="dim white")
        txt.append(f"{c.get('balance',0):,.2f}\n", "white")
        txt.append("Positions:   ", style="dim white")
        txt.append(f"{c.get('positions',0)} / {c.get('cap',0)}\n", "white")
        txt.append("Status:      ", style="dim white")
        txt.append(f"{c.get('reason','—')}\n", "dim cyan")

        # Recent events for this session
        relevant = [e for e in self.feed if e.session == sess][-8:]
        txt.append("\nRecent events:\n", style="bold dim white")
        for e in reversed(relevant):
            txt.append("  ")
            txt.append_text(e.render())
            txt.append("\n")

        return Panel(txt, title=f"[bold]🔍 {user} [{sess}][/]",
                     border_style="bright_cyan", box=rbox.ROUNDED)


class SparklinePanel(Static):
    signal_spark = reactive("")
    clients_spark = reactive("")

    def render(self) -> Panel:
        txt = Text()
        txt.append("signals/5s   ", style="dim white")
        txt.append(self.signal_spark or "·" * SPARK_WIDTH, style="bright_yellow")
        txt.append("\n")
        txt.append("clients      ", style="dim white")
        txt.append(self.clients_spark or "·" * SPARK_WIDTH, style="bright_cyan")
        return Panel(txt, title="[bold]📈 Trends[/]",
                     border_style="bright_blue", box=rbox.ROUNDED)


# ============================================================
# APP
# ============================================================
class TerminalApp(App):
    CSS = """
    Screen { background: $surface; }

    #header { height: 7; }

    #overview-row { height: 12; }
    #overview-left { width: 65%; }
    #overview-right { width: 35%; }

    #main-row { height: 1fr; }
    #main-left { width: 55%; }
    #main-right { width: 45%; }

    #clients-table { height: 1fr; }
    #tiers-table { height: 1fr; }
    #feed-view { height: 1fr; }
    #client-detail { height: 1fr; }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("r", "refresh", "Refresh"),
        Binding("f", "focus_feed", "Feed"),
        Binding("c", "clear_filter", "Clear"),
        Binding("ctrl+p", "command_palette", "Cmd"),
        Binding("1", "tab('overview')", "Overview"),
        Binding("2", "tab('clients')", "Clients"),
        Binding("3", "tab('tiers')", "Tiers"),
        Binding("4", "tab('feed')", "Feed"),
    ]

    def __init__(self, server_url: str):
        super().__init__()
        self.server_url = server_url
        self.data = DataSource(server_url)
        self.data.on_update = self._on_update
        self._task: Optional[asyncio.Task] = None
        self._clients_history: deque[float] = deque(maxlen=SPARK_WIDTH)

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield AnimatedHeader(id="header")

        with TabbedContent(initial="overview", id="tabs"):
            with TabPane("Overview", id="overview"):
                with Horizontal(id="overview-row"):
                    with Vertical(id="overview-left"):
                        yield OverviewPanel(id="overview-panel")
                    with Vertical(id="overview-right"):
                        yield SparklinePanel(id="spark-panel")
                with Horizontal(id="main-row"):
                    with Vertical(id="main-left"):
                        yield ClientsTable(id="clients-table")
                    with Vertical(id="main-right"):
                        yield TiersTable(id="tiers-table")
            with TabPane("Clients", id="clients"):
                with Horizontal(id="main-row"):
                    with Vertical(id="main-left"):
                        yield ClientsTable(id="clients-full")
                    with Vertical(id="main-right"):
                        yield ClientDetail(id="client-detail")
            with TabPane("Tiers", id="tiers"):
                yield TiersTable(id="tiers-full")
            with TabPane("Feed", id="feed"):
                yield FeedView(id="feed-view")

        yield Footer()

    async def on_mount(self):
        self._task = asyncio.create_task(self.data.run())
        self._push()

    def _on_update(self):
        try:
            self.call_from_thread(self._push)
        except Exception:
            self._push()

    def _push(self):
        hdr = self.query_one(AnimatedHeader)
        hdr.reachable = self.data.reachable
        hdr.mode = self.data.mode
        hdr.bus_qsize = self.data.bus_qsize
        hdr.client_count = len(self.data.clients)
        hdr.error = self.data.error or ""
        hdr.signal_spark = sparkline(list(self.data.signal_history))

        # Ticker: latest feed entry
        if self.data.feed:
            hdr.ticker = list(self.data.feed)[-1].short()

        # Client count history for sparkline
        self._clients_history.append(float(len(self.data.clients)))

        for wid in self.query(OverviewPanel):
            wid.clients = list(self.data.clients)
            wid.tiers = list(self.data.tiers)
            wid.feed = list(self.data.feed)
            wid.bus_qsize = self.data.bus_qsize

        for wid in self.query(ClientsTable):
            wid.clients = list(self.data.clients)

        for wid in self.query(TiersTable):
            wid.tiers = list(self.data.tiers)

        for wid in self.query(FeedView):
            wid.feed = list(self.data.feed)

        for wid in self.query(SparklinePanel):
            wid.signal_spark = sparkline(list(self.data.signal_history))
            wid.clients_spark = sparkline(list(self._clients_history))

        # Client detail: keep it in sync with the selected session
        sel = ""
        for wid in self.query(ClientsTable):
            if wid.selected_session:
                sel = wid.selected_session
                break
        for wid in self.query(ClientDetail):
            c = self.data.client_by_session(sel) if sel else None
            wid.client = c
            wid.feed = list(self.data.feed)

    # ---------------- actions ----------------
    def action_refresh(self):
        self._push()
        self.notify("Refreshed")

    def action_focus_feed(self):
        try:
            tabs = self.query_one("#tabs", TabbedContent)
            tabs.active = "feed"
        except Exception:
            pass

    def action_clear_filter(self):
        for wid in self.query(FeedView):
            wid.filter_session = ""

    def action_tab(self, tab_id: str):
        try:
            tabs = self.query_one("#tabs", TabbedContent)
            tabs.active = tab_id
        except Exception:
            pass

    # ---------------- table clicks ----------------
    def on_data_table_row_selected(self, event: DataTable.RowSelected):
        # Rows are only selectable in the Clients tab
        try:
            row_key = event.row_key.value if event.row_key else None
        except Exception:
            row_key = None

        if row_key:
            # row_key is "  alice" or "▸ alice"
            name = row_key.strip().lstrip("▸").strip()
            # Find session by username match
            for c in self.data.clients:
                if c.get("username") == name:
                    sess = (c.get("session_id") or "?")[-4:]
                    for wid in self.query(ClientsTable):
                        wid.selected_session = sess
                    for wid in self.query(FeedView):
                        wid.filter_session = sess
                    self._push()
                    break

    async def on_unmount(self):
        if self._task:
            self._task.cancel()


# ============================================================
# MAIN
# ============================================================
def parse_args():
    p = argparse.ArgumentParser(description="GenX Terminal Dashboard (futuristic)")
    p.add_argument("--server", default=DEFAULT_SERVER)
    return p.parse_args()


def main():
    args = parse_args()
    app = TerminalApp(args.server)
    app.run()


if __name__ == "__main__":
    main()
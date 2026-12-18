"""
admin_dashboard.py — GenX Admin Dashboard (Textual TUI).

Reads the bridge server's REST API and the log file.
Never touches MT5, the bus, or clients — pure observability.

Run:
    cd production
    python admin_dashboard.py
    python admin_dashboard.py --server http://localhost:8765
"""

from __future__ import annotations

import argparse
import asyncio
import json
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


# ============================================================
# CONFIG
# ============================================================
DEFAULT_SERVER = "http://localhost:8765"
LOG_DIR = Path(__file__).resolve().parent / "bridge_logs"
FEED_SIZE = 500
POLL_INTERVAL = 1.0


# ============================================================
# DATA MODEL
# ============================================================
class FeedEntry:
    __slots__ = ("ts", "event", "session", "data")

    def __init__(self, ts: str, event: str, session: str, data: dict):
        self.ts = ts
        self.event = event
        self.session = session
        self.data = data

    def render(self) -> Text:
        txt = Text()
        txt.append(f"{self.ts[-8:]}  ", style="dim white")
        txt.append(f"{self.session:<6}  ", style="dim cyan")

        kind = self.event
        d = self.data
        if kind.startswith("send_signal"):
            txt.append("SIG  ", style="bold bright_yellow")
            txt.append(f"{d.get('action','?'):<4} {d.get('symbol','?'):<14} "
                       f"risk={d.get('risk_pct',0):.2f}% "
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
        else:
            txt.append(f"{kind[:16]:<16}", style="white")
        return txt


class DataSource:
    def __init__(self, server_url: str):
        self.server_url = server_url
        self.reachable = False
        self.error: Optional[str] = None
        self.mode = "?"
        self.bus_qsize = 0
        self.tiers_configured: list[str] = []
        self.clients_by_tier: dict[str, int] = {}
        self.clients: list[dict] = []
        self.tiers: list[dict] = []
        self.feed: deque[FeedEntry] = deque(maxlen=FEED_SIZE)
        self._log_offset = 0
        self._log_day: Optional[str] = None
        self.on_update = None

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
        self.tiers_configured = health.get("tiers", [])
        self.clients_by_tier = health.get("clients_by_tier", {})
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
                if ev.startswith(("send_signal", "send_close",
                                  "send_sl_move", "recv_ack")):
                    self.feed.append(FeedEntry(
                        ts=row.get("ts", ""),
                        event=ev,
                        session=(row.get("session_id") or "?")[-4:],
                        data=row.get("data", {}) or {},
                    ))
            self._log_offset = f.tell()


# ============================================================
# WIDGETS
# ============================================================
class StatusHeader(Static):
    reachable = reactive(False)
    mode = reactive("?")
    bus_qsize = reactive(0)
    client_count = reactive(0)
    error = reactive("")

    def render(self) -> Panel:
        if self.reachable:
            line = Text()
            line.append("● ONLINE  ", style="bold bright_green")
            line.append(f"mode={self.mode}  ", style="dim white")
            line.append(f"bus_q={self.bus_qsize}  ", style="dim white")
            line.append(f"clients={self.client_count}  ", style="cyan bold")
            line.append(datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                        style="dim cyan")
        else:
            line = Text()
            line.append("● OFFLINE  ", style="bold bright_red")
            if self.error:
                line.append(self.error[:70], style="dim red")

        title = Text("◆ GENX ADMIN CONTROL ◆", style="bold bright_magenta",
                     justify="center")

        return Panel(
            Align.center(_StackedText(title, line)),
            border_style="bright_magenta", box=rbox.DOUBLE,
        )


class _StackedText:
    """Tiny helper so Panel accepts multi-line centered content."""
    def __init__(self, *texts):
        self.texts = texts

    def __rich_console__(self, console, options):
        for t in self.texts:
            yield t
            yield Text("\n")


class ClientsTable(Static):
    clients = reactive([])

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
            for c in sorted(self.clients, key=lambda x: (x.get("tier", ""),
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

                table.add_row(user, tier, sess,
                              f"[{eq_color}]{eq:,.2f}[/]",
                              f"[{pos_color}]{pos}[/]",
                              str(cap), status)

        return Panel(table, title="[bold]👥 Connected Clients[/]",
                     border_style="bright_cyan", box=rbox.ROUNDED)


class TiersTable(Static):
    tiers = reactive([])

    def render(self) -> Panel:
        table = Table(box=rbox.SIMPLE_HEAVY, expand=True,
                      header_style="bold bright_white on grey23")
        table.add_column("Tier", style="bright_magenta")
        table.add_column("Min Equity", justify="right")
        table.add_column("Max Equity", justify="right")
        table.add_column("Engine Bal", justify="right")
        table.add_column("Cap", justify="right")
        table.add_column("Symbols", justify="right")
        table.add_column("Clients", justify="right")

        if not self.tiers:
            table.add_row("[dim]no tiers configured[/]", "", "", "",
                          "", "", "")
        else:
            for t in self.tiers:
                name = t.get("tier", "?")
                lo = t.get("min_equity", 0)
                hi = t.get("max_equity", 0)
                hi_str = f"{hi:,.0f}" if hi else "∞"
                bal = t.get("engine_balance", 0.0)
                cap = t.get("max_positions", 7)
                nsym = len(t.get("symbols", []))
                ncl = t.get("clients", 0)
                cl_color = "bright_green" if ncl > 0 else "dim white"

                table.add_row(
                    name,
                    f"{lo:,.0f}",
                    hi_str,
                    f"[bright_green]{bal:,.0f}[/]",
                    str(cap),
                    str(nsym),
                    f"[{cl_color}]{ncl}[/]",
                )

        return Panel(table, title="[bold]🏷  Tiers[/]",
                     border_style="bright_yellow", box=rbox.ROUNDED)


class FeedView(VerticalScroll):
    feed = reactive([])

    def compose(self) -> ComposeResult:
        yield Static("[dim]waiting…[/]", id="feed-content")

    def watch_feed(self, entries):
        text = Text()
        for entry in reversed(list(entries)[-80:]):
            text.append_text(entry.render())
            text.append("\n")
        try:
            self.query_one("#feed-content", Static).update(text)
        except Exception:
            pass


class MetricsView(Static):
    clients = reactive([])
    feed = reactive([])
    tiers = reactive([])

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

        # Per-tier client counts
        tier_counts = Counter(c.get("tier", "?") for c in self.clients
                              if c.get("username"))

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
                      "Bus queue", f"{self._bus_qsize()}")

        # Tiers footer
        tier_str = "  ".join(f"{t}:{n}" for t, n in sorted(tier_counts.items()))
        tier_line = Text()
        tier_line.append("Tier distribution: ", style="dim white")
        tier_line.append(tier_str or "—", style="magenta")

        return Panel(
            _StackedText(table, tier_line),
            title="[bold]📊 Aggregate Metrics[/]",
            border_style="bright_blue", box=rbox.ROUNDED,
        )

    def _bus_qsize(self):
        return "—"


class AlertsView(Static):
    clients = reactive([])
    reachable = reactive(True)

    def render(self) -> Panel:
        txt = Text()
        alerts = []

        if not self.reachable:
            alerts.append(("bright_red", "Server unreachable"))

        for c in self.clients:
            reason = c.get("reason", "")
            user = c.get("username") or "?"
            tier = c.get("tier", "?")
            if reason == "equity_too_small":
                alerts.append(("bright_red", f"{user} [{tier}]: equity too small"))
            elif reason.startswith("margin_paused"):
                secs = reason.replace("margin_paused_", "").replace("s", "")
                alerts.append(("yellow", f"{user} [{tier}]: margin pause {secs}"))

        if not alerts:
            txt.append("No alerts.", style="dim white")
        else:
            for color, msg in alerts:
                txt.append("● ", style=color)
                txt.append(msg + "\n", style=color)

        return Panel(txt, title="[bold]⚠ Alerts[/]",
                     border_style="bright_red", box=rbox.ROUNDED)


# ============================================================
# APP
# ============================================================
class AdminApp(App):
    CSS = """
    Screen { background: $surface; }

    #status-header { height: 5; }

    #body { height: 1fr; }
    #left-col { width: 60%; }
    #right-col { width: 40%; }

    #clients-table { height: 2fr; }
    #tiers-table { height: 1fr; }
    #metrics-view { height: 1fr; }
    #feed-view { height: 1fr; }
    #alerts-view { height: 1fr; }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("r", "refresh", "Refresh"),
        Binding("1", "tab('overview')", "Overview"),
        Binding("2", "tab('clients')", "Clients"),
        Binding("3", "tab('tiers')", "Tiers"),
        Binding("4", "tab('feed')", "Feed"),
        Binding("5", "tab('metrics')", "Metrics"),
    ]

    def __init__(self, server_url: str):
        super().__init__()
        self.server_url = server_url
        self.data = DataSource(server_url)
        self.data.on_update = self._on_update
        self._task: Optional[asyncio.Task] = None

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield StatusHeader(id="status-header")
        with TabbedContent(initial="overview", id="tabs"):
            with TabPane("Overview", id="overview"):
                with Horizontal(id="body"):
                    with Vertical(id="left-col"):
                        yield ClientsTable(id="clients-table")
                        yield MetricsView(id="metrics-view")
                    with Vertical(id="right-col"):
                        yield AlertsView(id="alerts-view")
                        yield TiersTable(id="tiers-table")
            with TabPane("Clients", id="clients"):
                yield ClientsTable(id="clients-full")
            with TabPane("Tiers", id="tiers"):
                yield TiersTable(id="tiers-full")
            with TabPane("Feed", id="feed"):
                yield FeedView(id="feed-view")
            with TabPane("Metrics", id="metrics"):
                yield MetricsView(id="metrics-full")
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
        hdr = self.query_one(StatusHeader)
        hdr.reachable = self.data.reachable
        hdr.mode = self.data.mode
        hdr.bus_qsize = self.data.bus_qsize
        hdr.client_count = len(self.data.clients)
        hdr.error = self.data.error or ""

        for wid in self.query(ClientsTable):
            wid.clients = list(self.data.clients)
        for wid in self.query(TiersTable):
            wid.tiers = list(self.data.tiers)
        for wid in self.query(MetricsView):
            wid.clients = list(self.data.clients)
            wid.feed = list(self.data.feed)
            wid.tiers = list(self.data.tiers)
        for wid in self.query(AlertsView):
            wid.clients = list(self.data.clients)
            wid.reachable = self.data.reachable
        for wid in self.query(FeedView):
            wid.feed = list(self.data.feed)

    def action_refresh(self):
        self._push()
        self.notify("Refreshed")

    def action_tab(self, tab_id: str):
        try:
            tabs = self.query_one("#tabs", TabbedContent)
            tabs.active = tab_id
        except Exception:
            pass

    async def on_unmount(self):
        if self._task:
            self._task.cancel()


# ============================================================
# MAIN
# ============================================================
def parse_args():
    p = argparse.ArgumentParser(description="GenX Admin Dashboard")
    p.add_argument("--server", default=DEFAULT_SERVER)
    return p.parse_args()


def main():
    args = parse_args()
    app = AdminApp(args.server)
    app.run()


if __name__ == "__main__":
    main()
"""
admin_dashboard.py — GenX Admin Dashboard.

Reads the bridge server's REST API and log files, displays a live Rich
terminal dashboard. Never touches MT5 or the bus directly.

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
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.align import Align
from rich import box


console = Console()


# ============================================================
# CONFIG
# ============================================================
DEFAULT_SERVER = "http://localhost:8765"
REFRESH_HZ = 2              # dashboard repaint rate
HTTP_TIMEOUT = 2.0
FEED_SIZE = 12              # how many recent log events to show
LOG_DIR = Path(__file__).resolve().parent / "bridge_logs"


# ============================================================
# STATE
# ============================================================
class DashboardState:
    def __init__(self):
        self.start_time = datetime.now(timezone.utc)
        self.last_refresh: Optional[datetime] = None
        self.server_reachable = False
        self.server_error: Optional[str] = None
        self.mode = "?"
        self.bus_qsize = 0

        self.clients: list[dict] = []
        self.feed: deque[dict] = deque(maxlen=FEED_SIZE)

        # Metrics
        self.signals_total = 0
        self.fills_total = 0
        self.rejects_total = 0
        self.close_total = 0
        self.sl_moves_total = 0
        self.ack_latencies: deque[float] = deque(maxlen=100)

        # Log file tracking
        self._log_offset = 0
        self._log_day: Optional[str] = None

    def ack_rate(self) -> float:
        total = self.fills_total + self.rejects_total
        if total == 0:
            return 0.0
        return (self.fills_total / total) * 100.0

    def avg_latency_ms(self) -> Optional[float]:
        if not self.ack_latencies:
            return None
        return sum(self.ack_latencies) / len(self.ack_latencies)

    def total_aum(self) -> float:
        return sum(c.get("equity", 0.0) for c in self.clients)

    def total_positions(self) -> int:
        return sum(c.get("positions", 0) for c in self.clients)


STATE = DashboardState()


def log(msg: str, tag: str = "ADMIN"):
    ts = datetime.now().strftime("%H:%M:%S")
    console.print(f"[{ts}] [{tag}] {msg}")


# ============================================================
# HTTP CLIENT
# ============================================================
async def fetch_server_state(client: httpx.AsyncClient, server_url: str):
    """Poll /health and /clients on the bridge server."""
    try:
        r = await client.get(f"{server_url}/health", timeout=HTTP_TIMEOUT)
        r.raise_for_status()
        health = r.json()

        r2 = await client.get(f"{server_url}/clients", timeout=HTTP_TIMEOUT)
        r2.raise_for_status()
        clients_payload = r2.json()

        STATE.server_reachable = True
        STATE.server_error = None
        STATE.mode = health.get("mode", "?")
        STATE.bus_qsize = health.get("bus_qsize", 0)
        STATE.clients = clients_payload.get("clients", [])
        STATE.last_refresh = datetime.now(timezone.utc)

    except Exception as e:
        STATE.server_reachable = False
        STATE.server_error = str(e)


# ============================================================
# LOG FILE READER
# ============================================================
def _read_log_incremental():
    """Read new lines from today's JSONL log, update feed + counters."""
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    path = LOG_DIR / f"events_{day}.jsonl"

    if not path.exists():
        return

    if STATE._log_day != day:
        STATE._log_day = day
        STATE._log_offset = 0

    try:
        size = path.stat().st_size
        if size < STATE._log_offset:
            # File rotated/truncated
            STATE._log_offset = 0

        if size == STATE._log_offset:
            return

        with path.open("r", encoding="utf-8") as f:
            f.seek(STATE._log_offset)
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    _process_log_row(row)
                except json.JSONDecodeError:
                    continue
            STATE._log_offset = f.tell()

    except Exception as e:
        console.print(f"[yellow]log read error: {e}[/]")


def _process_log_row(row: dict):
    ev = row.get("event", "")
    data = row.get("data", {}) or {}

    if ev.startswith("recv_ack"):
        status = (data.get("status") or "").lower()
        if status == "filled":
            STATE.fills_total += 1
        elif status in ("rejected", "error"):
            STATE.rejects_total += 1

    elif ev.startswith("send_signal"):
        STATE.signals_total += 1

    elif ev.startswith("send_close"):
        STATE.close_total += 1

    elif ev.startswith("send_sl_move"):
        STATE.sl_moves_total += 1

    # Add to feed for a subset of interesting events
    if ev.startswith("send_signal") or ev.startswith("send_close") \
       or ev.startswith("send_sl_move") or ev.startswith("recv_ack"):
        session_short = (row.get("session_id") or "?")[-4:]
        STATE.feed.append({
            "ts": row.get("ts", "")[:19].replace("T", " "),
            "event": ev,
            "session": session_short,
            "data": data,
        })


# ============================================================
# PANEL BUILDERS
# ============================================================
def build_header() -> Panel:
    now = datetime.now(timezone.utc).strftime("%H:%M:%S")
    uptime = str(datetime.now(timezone.utc) - STATE.start_time).split(".")[0]

    title = Text("◆ GENX ADMIN CONTROL ◆", style="bold bright_magenta", justify="center")

    if STATE.server_reachable:
        status = Text()
        status.append("● SERVER ONLINE  ", style="bright_green")
        status.append(f"mode={STATE.mode}  ", style="dim white")
        status.append(f"bus_q={STATE.bus_qsize}  ", style="dim white")
        status.append(f"uptime={uptime}  ", style="dim white")
        status.append(f"{now}", style="dim cyan")
    else:
        status = Text()
        status.append("● SERVER OFFLINE  ", style="bold bright_red")
        if STATE.server_error:
            status.append(f"({STATE.server_error})", style="dim red")

    return Panel(
        Align.center(Group(title, status)),
        border_style="bright_magenta",
        box=box.DOUBLE,
    )


def build_clients_panel() -> Panel:
    table = Table(
        box=box.SIMPLE_HEAVY,
        expand=True,
        header_style="bold bright_white on grey23",
    )
    table.add_column("User", style="bold white")
    table.add_column("Session", style="dim cyan", width=8)
    table.add_column("Equity", justify="right")
    table.add_column("Pos", justify="right")
    table.add_column("Cap", justify="right")
    table.add_column("Status", justify="center")

    if not STATE.clients:
        table.add_row("[dim]no clients connected[/]", "", "", "", "", "")
        return Panel(table, title="[bold]👥 Connected Clients[/]",
                     border_style="bright_cyan", box=box.ROUNDED)

    for c in sorted(STATE.clients, key=lambda x: -(x.get("equity") or 0)):
        user = c.get("username") or "[dim]unauthed[/]"
        session = (c.get("session_id") or "?")[-4:]
        equity = c.get("equity", 0.0) or 0.0
        positions = c.get("positions", 0)
        cap = c.get("cap", 0)
        available = c.get("available", False)
        reason = c.get("reason", "")

        eq_color = "bright_green" if equity > 0 else "dim white"
        pos_color = "bright_green" if positions < cap else "yellow"

        if available:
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
            status = f"[dim]{reason}[/]"

        table.add_row(
            user,
            session,
            f"[{eq_color}]{equity:,.2f}[/]",
            f"[{pos_color}]{positions}[/]",
            str(cap),
            status,
        )

    return Panel(table, title="[bold]👥 Connected Clients[/]",
                 border_style="bright_cyan", box=box.ROUNDED)


def build_feed_panel() -> Panel:
    txt = Text()
    if not STATE.feed:
        txt.append("[dim]Waiting for events…[/]", style="dim white")
    else:
        for ev in reversed(STATE.feed):
            ts = ev["ts"][-8:]
            kind = ev["event"]
            session = ev["session"]
            data = ev["data"]

            if kind.startswith("send_signal"):
                color = "bright_yellow"
                tag = "SIG "
                detail = (f"{data.get('action', '?')} {data.get('symbol', '?')} "
                          f"risk={data.get('risk_pct', 0):.2f}%")
            elif kind.startswith("send_close"):
                color = "bright_red"
                tag = "CLS "
                detail = f"sig={data.get('signal_id', '?')} ({data.get('reason', '?')})"
            elif kind.startswith("send_sl_move"):
                color = "cyan"
                tag = "SL  "
                detail = f"sig={data.get('signal_id', '?')} → {data.get('new_sl', 0)}"
            elif kind.startswith("recv_ack"):
                status = data.get("status", "?")
                color = "bright_green" if status == "filled" else "bright_red"
                tag = "ACK "
                detail = f"{status} {data.get('id', '?')} ({data.get('reason') or 'ok'})"
            else:
                color = "white"
                tag = kind[:3].upper()
                detail = ""

            txt.append(f"{ts}  ", style="dim white")
            txt.append(f"{session}  ", style="dim cyan")
            txt.append(f"{tag} ", style=f"bold {color}")
            txt.append(f"{detail}\n", style=color)

    return Panel(txt, title="[bold]📡 Live Feed[/]",
                 border_style="bright_yellow", box=box.ROUNDED)


def build_metrics_panel() -> Panel:
    table = Table.grid(expand=True, padding=(0, 2))
    table.add_column(style="dim white")
    table.add_column(style="bold white", justify="right")
    table.add_column(style="dim white")
    table.add_column(style="bold white", justify="right")

    ack_rate = STATE.ack_rate()
    ack_color = "bright_green" if ack_rate >= 95 else ("yellow" if ack_rate >= 80 else "bright_red")

    lat = STATE.avg_latency_ms()
    lat_str = f"{lat:.0f}ms" if lat is not None else "—"
    lat_color = ("bright_green" if lat and lat < 500
                 else "yellow" if lat and lat < 1500
                 else "bright_red")

    table.add_row("Clients", f"[cyan]{len(STATE.clients)}[/]",
                  "Total AUM", f"[bright_green]${STATE.total_aum():,.0f}[/]")
    table.add_row("Signals", f"[yellow]{STATE.signals_total}[/]",
                  "Open Positions", f"{STATE.total_positions()}")
    table.add_row("Fills", f"[bright_green]{STATE.fills_total}[/]",
                  "Rejects", f"[bright_red]{STATE.rejects_total}[/]")
    table.add_row("Closes", f"[bright_red]{STATE.close_total}[/]",
                  "SL Moves", f"[cyan]{STATE.sl_moves_total}[/]")
    table.add_row("ACK rate", f"[{ack_color}]{ack_rate:.1f}%[/]",
                  "Avg ACK", f"[{lat_color}]{lat_str}[/]")

    return Panel(table, title="[bold]📊 Aggregate Metrics[/]",
                 border_style="bright_blue", box=box.ROUNDED)


def build_alerts_panel() -> Panel:
    txt = Text()
    alerts = []

    if not STATE.server_reachable:
        alerts.append(("bright_red", "Server unreachable"))

    for c in STATE.clients:
        reason = c.get("reason", "")
        user = c.get("username") or "?"
        if reason == "equity_too_small":
            alerts.append(("bright_red", f"{user}: equity too small"))
        elif reason.startswith("margin_paused"):
            secs = reason.replace("margin_paused_", "").replace("s", "")
            alerts.append(("yellow", f"{user}: margin pause {secs}s"))

    if not alerts:
        txt.append("No alerts.", style="dim white")
    else:
        for color, msg in alerts:
            txt.append("● ", style=color)
            txt.append(msg + "\n", style=color)

    return Panel(txt, title="[bold]⚠ Alerts[/]",
                 border_style="bright_red", box=box.ROUNDED)


def build_layout() -> Layout:
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="body", ratio=1),
        Layout(name="footer", size=3),
    )
    layout["body"].split_row(
        Layout(name="left", ratio=2),
        Layout(name="right", ratio=3),
    )
    layout["left"].split_column(
        Layout(name="clients", ratio=3),
        Layout(name="metrics", ratio=2),
    )
    layout["right"].split_column(
        Layout(name="feed", ratio=3),
        Layout(name="alerts", ratio=1),
    )

    layout["header"].update(build_header())
    layout["left"]["clients"].update(build_clients_panel())
    layout["left"]["metrics"].update(build_metrics_panel())
    layout["right"]["feed"].update(build_feed_panel())
    layout["right"]["alerts"].update(build_alerts_panel())

    footer = Panel(
        Align.center(Text("Press Ctrl+C to stop", style="dim white")),
        border_style="grey50", box=box.ROUNDED,
    )
    layout["footer"].update(footer)
    return layout


# ============================================================
# MAIN LOOP
# ============================================================
async def run_dashboard(server_url: str):
    async with httpx.AsyncClient() as client:
        with Live(build_layout(), console=console,
                  refresh_per_second=REFRESH_HZ, screen=True) as live:
            try:
                while True:
                    await fetch_server_state(client, server_url)
                    _read_log_incremental()
                    live.update(build_layout())
                    await asyncio.sleep(1.0 / REFRESH_HZ)
            except (KeyboardInterrupt, asyncio.CancelledError):
                pass

    console.print("\n[bold magenta]✔ Admin dashboard stopped.[/]")


def parse_args():
    p = argparse.ArgumentParser(description="GenX Admin Dashboard")
    p.add_argument("--server", default=DEFAULT_SERVER,
                   help=f"Bridge server URL (default: {DEFAULT_SERVER})")
    return p.parse_args()


def main():
    args = parse_args()
    console.print(f"[bold bright_magenta]◆ GenX Admin Dashboard[/]")
    console.print(f"[dim]Server:[/] {args.server}")
    console.print(f"[dim]Logs:[/]   {LOG_DIR}")
    time.sleep(0.5)
    try:
        asyncio.run(run_dashboard(args.server))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
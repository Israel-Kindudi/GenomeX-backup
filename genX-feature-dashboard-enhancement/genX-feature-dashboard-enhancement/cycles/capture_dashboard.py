import json
import os
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from rich.console import Console, Group
from rich.table import Table
from rich.panel import Panel
from rich.layout import Layout
from rich.live import Live
from rich.text import Text
from rich.align import Align
from rich import box

# ================= CONFIG =================
FEATURES_FILE = "mm_ml_features.jsonl"
REFRESH_PER_SECOND = 2
TAIL_LINES = 8
MAX_EVENTS_KEPT = 5000
# ==========================================

console = Console()

STATE = {
    "start_time": datetime.now(),
    "events": [],
    "file_offset": 0,
    "file_size": 0,
    "last_read": None,
    "error": None,
}


def read_new_events():
    path = Path(FEATURES_FILE)
    if not path.exists():
        STATE["error"] = f"Waiting for {FEATURES_FILE} ..."
        return
    STATE["error"] = None

    size = path.stat().st_size
    STATE["file_size"] = size

    if size < STATE["file_offset"]:
        STATE["file_offset"] = 0
        STATE["events"] = []

    if size == STATE["file_offset"]:
        return

    try:
        with path.open("r", encoding="utf-8") as f:
            f.seek(STATE["file_offset"])
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    STATE["events"].append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            STATE["file_offset"] = f.tell()
        STATE["last_read"] = datetime.now()

        if len(STATE["events"]) > MAX_EVENTS_KEPT:
            STATE["events"] = STATE["events"][-MAX_EVENTS_KEPT:]
    except Exception as e:
        STATE["error"] = f"Read error: {e}"


def events_by_type():
    return Counter(e.get("event", "unknown") for e in STATE["events"])


def ml_summary():
    ev = STATE["events"]
    entries = [e for e in ev if e.get("event") == "entry"]
    exits = [e for e in ev if e.get("event") == "exit"]
    reverses = [e for e in ev if e.get("event") == "reverse"]
    sl_moves = [e for e in ev if e.get("event") == "sl_move"]

    wins = sum(1 for e in exits if e.get("profit", 0) >= 0)
    losses = len(exits) - wins
    wr = (wins / len(exits) * 100) if exits else 0.0

    total_pnl = sum(e.get("profit", 0) for e in exits)
    avg_win = (sum(e["profit"] for e in exits if e.get("profit", 0) >= 0) / wins) if wins else 0.0
    avg_loss = (sum(e["profit"] for e in exits if e.get("profit", 0) < 0) / losses) if losses else 0.0

    captured = [e.get("outcome", {}).get("captured_pct_of_tp", 0) for e in exits]
    captured = [c for c in captured if c]
    avg_captured = sum(captured) / len(captured) if captured else 0.0

    durations = [e.get("duration_seconds", 0) for e in exits]
    durations = [d for d in durations if d]
    avg_duration = sum(durations) / len(durations) if durations else 0.0

    return {
        "entries": len(entries),
        "exits": len(exits),
        "reverses": len(reverses),
        "sl_moves": len(sl_moves),
        "wins": wins,
        "losses": losses,
        "win_rate": wr,
        "total_pnl": total_pnl,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "avg_captured_pct_tp": avg_captured,
        "avg_duration_s": avg_duration,
    }


def feature_coverage():
    entries = [e for e in STATE["events"] if e.get("event") == "entry"]
    if not entries:
        return {}

    keys = set()
    for e in entries:
        for k in e.get("market", {}).keys():
            keys.add(k)

    total = len(entries)
    coverage = {}
    for k in sorted(keys):
        present = sum(1 for e in entries if k in e.get("market", {}))
        coverage[k] = present / total * 100
    return coverage


def per_symbol_stats():
    by_sym = defaultdict(lambda: {"trades": 0, "wins": 0, "pnl": 0.0})
    for e in STATE["events"]:
        if e.get("event") != "exit":
            continue
        sym = e.get("symbol", "?")
        pnl = e.get("profit", 0)
        by_sym[sym]["trades"] += 1
        if pnl >= 0:
            by_sym[sym]["wins"] += 1
        by_sym[sym]["pnl"] += pnl
    return dict(by_sym)


def close_reason_breakdown():
    c = Counter()
    for e in STATE["events"]:
        if e.get("event") == "exit":
            c[e.get("close_reason", "unknown")] += 1
    return c


def reverse_stats():
    revs = [e for e in STATE["events"] if e.get("event") == "reverse"]
    if not revs:
        return {}
    losses = [r.get("original_loss_pct_of_target", 0) for r in revs]
    return {
        "count": len(revs),
        "avg_trigger_pct": sum(losses) / len(losses) if losses else 0.0,
        "min_trigger_pct": min(losses) if losses else 0.0,
        "max_trigger_pct": max(losses) if losses else 0.0,
    }


def sl_move_stats():
    moves = [e for e in STATE["events"] if e.get("event") == "sl_move"]
    if not moves:
        return {}
    be = sum(1 for m in moves if "BE" in (m.get("reason") or ""))
    lock = sum(1 for m in moves if "Lock" in (m.get("reason") or ""))
    progress = [m.get("progress_pct_of_tp", 0) for m in moves]
    avg_progress = sum(progress) / len(progress) if progress else 0.0
    return {
        "total": len(moves),
        "be_moves": be,
        "lock_moves": lock,
        "avg_progress_pct": avg_progress,
    }


def build_header():
    now = datetime.now().strftime("%H:%M:%S")
    elapsed = str(datetime.now() - STATE["start_time"]).split(".")[0]
    title = Text("◆ ML DATA CAPTURE MONITOR ◆", style="bold bright_magenta", justify="center")

    size_kb = STATE["file_size"] / 1024.0
    sub = Text(
        f"File: {FEATURES_FILE}   •   Size: {size_kb:,.1f} KB   •   "
        f"Events: {len(STATE['events'])}   •   Uptime: {elapsed}   •   {now}",
        style="dim white", justify="center",
    )
    return Panel(Align.center(Group(title, sub)),
                 border_style="bright_magenta", box=box.DOUBLE)


def build_summary_panel():
    s = ml_summary()
    wr_color = "bright_green" if s["win_rate"] >= 60 else (
        "yellow" if s["win_rate"] >= 45 else "bright_red")
    pnl_color = "bright_green" if s["total_pnl"] >= 0 else "bright_red"

    table = Table.grid(expand=True, padding=(0, 2))
    table.add_column(style="dim white", justify="left")
    table.add_column(style="bold white", justify="right")
    table.add_column(style="dim white", justify="left")
    table.add_column(style="bold white", justify="right")

    table.add_row("Entries captured", f"[cyan]{s['entries']}[/]",
                  "Exits captured", f"[cyan]{s['exits']}[/]")
    table.add_row("Reversals", f"[bright_magenta]{s['reverses']}[/]",
                  "SL moves", f"[cyan]{s['sl_moves']}[/]")
    table.add_row("Wins", f"[bright_green]{s['wins']}[/]",
                  "Losses", f"[bright_red]{s['losses']}[/]")
    table.add_row("Win rate", f"[{wr_color}]{s['win_rate']:.1f}%[/]",
                  "Net PnL", f"[{pnl_color}]{s['total_pnl']:+,.2f}[/]")
    table.add_row("Avg win", f"[bright_green]{s['avg_win']:+,.2f}[/]",
                  "Avg loss", f"[bright_red]{s['avg_loss']:+,.2f}[/]")
    table.add_row("Avg % of TP captured", f"[cyan]{s['avg_captured_pct_tp']:.1f}%[/]",
                  "Avg duration",
                  f"[cyan]{str(timedelta(seconds=int(s['avg_duration_s'])))}[/]")

    return Panel(table, title="[bold]📊 Capture Summary[/]",
                 border_style="bright_cyan", box=box.ROUNDED)


def build_events_breakdown_panel():
    c = events_by_type()
    table = Table.grid(expand=True, padding=(0, 2))
    table.add_column(style="dim white", justify="left")
    table.add_column(style="bold white", justify="right")

    for evt in ["entry", "exit", "reverse", "sl_move"]:
        color = {
            "entry": "cyan",
            "exit": "bright_green",
            "reverse": "bright_magenta",
            "sl_move": "bright_yellow",
        }.get(evt, "white")
        table.add_row(evt, f"[{color}]{c.get(evt, 0)}[/]")

    other = sum(v for k, v in c.items() if k not in ("entry", "exit", "reverse", "sl_move"))
    if other:
        table.add_row("other", f"[dim]{other}[/]")

    return Panel(table, title="[bold]🧩 Event Types[/]",
                 border_style="bright_blue", box=box.ROUNDED)


def build_close_reasons_panel():
    c = close_reason_breakdown()
    if not c:
        return Panel("[dim]No exits yet.[/]", title="[bold]🚪 Close Reasons[/]",
                     border_style="bright_red", box=box.ROUNDED)

    total = sum(c.values())
    table = Table.grid(expand=True, padding=(0, 2))
    table.add_column(style="dim white")
    table.add_column(style="bold white", justify="right")
    table.add_column(style="dim cyan", justify="right")

    color_map = {
        "target_hit": "bright_green",
        "reverse_triggered": "bright_magenta",
        "sl_hit": "bright_red",
        "tp_hit": "bright_green",
        "manual": "yellow",
        "unknown": "dim",
    }

    for reason, count in c.most_common():
        color = color_map.get(reason, "white")
        pct = count / total * 100
        table.add_row(reason, f"[{color}]{count}[/]", f"{pct:.0f}%")

    return Panel(table, title="[bold]🚪 Close Reasons[/]",
                 border_style="bright_red", box=box.ROUNDED)


def build_per_symbol_panel():
    stats = per_symbol_stats()
    if not stats:
        return Panel("[dim]No closed trades yet.[/]", title="[bold]💱 Per Symbol[/]",
                     border_style="bright_yellow", box=box.ROUNDED)

    table = Table(box=box.SIMPLE_HEAVY, expand=True, padding=(0, 1),
                  header_style="bold bright_white on grey23")
    table.add_column("Symbol", style="bold white")
    table.add_column("Trades", justify="right")
    table.add_column("Wins", justify="right")
    table.add_column("WR", justify="right")
    table.add_column("Net PnL", justify="right")

    for sym, st in sorted(stats.items(), key=lambda x: -x[1]["trades"]):
        trades = st["trades"]
        wr = (st["wins"] / trades * 100) if trades else 0
        wr_color = "bright_green" if wr >= 60 else ("yellow" if wr >= 45 else "bright_red")
        pnl_color = "bright_green" if st["pnl"] >= 0 else "bright_red"
        table.add_row(
            sym,
            str(trades),
            str(st["wins"]),
            f"[{wr_color}]{wr:.0f}%[/]",
            f"[{pnl_color}]{st['pnl']:+,.2f}[/]",
        )

    return Panel(table, title="[bold]💱 Per Symbol[/]",
                 border_style="bright_yellow", box=box.ROUNDED)


def build_reverse_panel():
    r = reverse_stats()
    if not r:
        return Panel("[dim]No reversals captured yet.[/]",
                     title="[bold]⟲ Reverse Analytics[/]",
                     border_style="bright_magenta", box=box.ROUNDED)

    table = Table.grid(expand=True, padding=(0, 2))
    table.add_column(style="dim white")
    table.add_column(style="bold white", justify="right")
    table.add_row("Count", f"[bright_magenta]{r['count']}[/]")
    table.add_row("Avg trigger %", f"-{r['avg_trigger_pct']:.2f}%")
    table.add_row("Min trigger %", f"-{r['min_trigger_pct']:.2f}%")
    table.add_row("Max trigger %", f"-{r['max_trigger_pct']:.2f}%")
    return Panel(table, title="[bold]⟲ Reverse Analytics[/]",
                 border_style="bright_magenta", box=box.ROUNDED)


def build_sl_move_panel():
    s = sl_move_stats()
    if not s:
        return Panel("[dim]No SL moves captured yet.[/]",
                     title="[bold]🛡 SL Move Analytics[/]",
                     border_style="bright_yellow", box=box.ROUNDED)

    table = Table.grid(expand=True, padding=(0, 2))
    table.add_column(style="dim white")
    table.add_column(style="bold white", justify="right")
    table.add_row("Total moves", f"[bright_yellow]{s['total']}[/]")
    table.add_row("Breakeven", f"[cyan]{s['be_moves']}[/]")
    table.add_row("Profit-lock", f"[bright_green]{s['lock_moves']}[/]")
    table.add_row("Avg progress %", f"{s['avg_progress_pct']:.1f}%")
    return Panel(table, title="[bold]🛡 SL Move Analytics[/]",
                 border_style="bright_yellow", box=box.ROUNDED)


def build_coverage_panel():
    cov = feature_coverage()
    if not cov:
        return Panel("[dim]No entry snapshots yet.[/]",
                     title="[bold]🧬 Feature Coverage[/]",
                     border_style="bright_cyan", box=box.ROUNDED)

    groups = defaultdict(lambda: {"total": 0, "present": 0})
    for feature, pct in cov.items():
        if feature.startswith("m1_"):
            prefix = "m1"
        elif feature.startswith("m5_"):
            prefix = "m5"
        elif feature.startswith("m15_"):
            prefix = "m15"
        elif feature.startswith("h1_"):
            prefix = "h1"
        elif feature.startswith("h4_"):
            prefix = "h4"
        elif feature.startswith("d1_"):
            prefix = "d1"
        elif feature.startswith("session_"):
            prefix = "session"
        elif feature.startswith("dist_"):
            prefix = "distance"
        else:
            prefix = "core"
        groups[prefix]["total"] += 1
        groups[prefix]["present"] += pct

    table = Table.grid(expand=True, padding=(0, 2))
    table.add_column(style="dim white")
    table.add_column(style="bold white", justify="right")
    table.add_column(style="dim cyan", justify="right")

    for prefix, g in sorted(groups.items()):
        avg = g["present"] / g["total"] if g["total"] else 0
        color = "bright_green" if avg >= 99 else ("yellow" if avg >= 80 else "bright_red")
        table.add_row(prefix, f"[{color}]{avg:.0f}%[/]", f"{g['total']} feats")

    return Panel(table, title="[bold]🧬 Feature Coverage[/]",
                 border_style="bright_cyan", box=box.ROUNDED)


def build_events_feed():
    lines = STATE["events"][-TAIL_LINES:]
    if not lines:
        return Panel("[dim]Waiting for events...[/]",
                     title="[bold]📡 Live Feed[/]",
                     border_style="bright_green", box=box.ROUNDED)

    txt = Text()
    for e in lines:
        evt = e.get("event", "?")
        ts = (e.get("timestamp", "") or "")[:19].replace("T", " ")
        sym = e.get("symbol", "")
        ticket = e.get("ticket", "")

        if evt == "entry":
            color = "cyan"
            tag = "▶ ENTRY"
            detail = f"{e.get('side','')} {e.get('volume','')} @ {e.get('entry_price','')}"
        elif evt == "exit":
            pnl = e.get("profit", 0)
            color = "bright_green" if pnl >= 0 else "bright_red"
            tag = "■ EXIT "
            detail = f"PnL {pnl:+.2f} ({e.get('close_reason','')})"
        elif evt == "reverse":
            color = "bright_magenta"
            tag = "⟲ REV "
            detail = (f"from {e.get('original_side','')} → "
                      f"{e.get('reverse_side','')} @ {e.get('reverse_entry','')}")
        elif evt == "sl_move":
            color = "bright_yellow"
            tag = "🛡 SL  "
            detail = (f"→ {e.get('new_sl','')}  "
                      f"({e.get('reason','')} @ {e.get('progress_pct_of_tp',0):.1f}%)")
        else:
            color = "white"
            tag = f"? {evt.upper()[:6]}"
            detail = ""

        txt.append(f"{ts}  ", style="dim white")
        txt.append(f"{tag}  ", style=f"bold {color}")
        txt.append(f"#{ticket} {sym}  ", style="bold white")
        txt.append(f"{detail}\n", style=color)

    return Panel(txt, title="[bold]📡 Live Feed[/]",
                 border_style="bright_green", box=box.ROUNDED)


def build_footer():
    if STATE["error"]:
        txt = Text(STATE["error"], style="bold yellow", justify="center")
        return Panel(Align.center(txt), border_style="yellow", box=box.ROUNDED)
    txt = Text("Reads mm_ml_features.jsonl live.  Press Ctrl+C to stop.", style="dim white")
    return Panel(Align.center(txt), border_style="grey50", box=box.ROUNDED)


def build_layout():
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="body", ratio=1),
        Layout(name="footer", size=3),
    )
    layout["body"].split_row(
        Layout(name="left", ratio=1),
        Layout(name="right", ratio=2),
    )
    layout["left"].split_column(
        Layout(name="summary", ratio=3),
        Layout(name="events", ratio=2),
        Layout(name="reasons", ratio=2),
        Layout(name="coverage", ratio=3),
    )
    layout["right"].split_column(
        Layout(name="feed", ratio=3),
        Layout(name="bottom", ratio=2),
    )
    layout["right"]["bottom"].split_row(
        Layout(name="symbols", ratio=2),
        Layout(name="revlock", ratio=1),
    )
    layout["right"]["bottom"]["revlock"].split_column(
        Layout(name="reverse"),
        Layout(name="slmove"),
    )

    layout["header"].update(build_header())
    layout["left"]["summary"].update(build_summary_panel())
    layout["left"]["events"].update(build_events_breakdown_panel())
    layout["left"]["reasons"].update(build_close_reasons_panel())
    layout["left"]["coverage"].update(build_coverage_panel())
    layout["right"]["feed"].update(build_events_feed())
    layout["right"]["bottom"]["symbols"].update(build_per_symbol_panel())
    layout["right"]["bottom"]["revlock"]["reverse"].update(build_reverse_panel())
    layout["right"]["bottom"]["revlock"]["slmove"].update(build_sl_move_panel())
    layout["footer"].update(build_footer())
    return layout


def main():
    global FEATURES_FILE
    if len(sys.argv) > 1:
        FEATURES_FILE = sys.argv[1]

    console.print("[bold bright_magenta]◆ ML Data Capture Monitor[/]")
    console.print(f"[dim]Watching:[/] {Path(FEATURES_FILE).resolve()}")
    time.sleep(0.6)

    with Live(build_layout(), console=console,
              refresh_per_second=REFRESH_PER_SECOND, screen=True) as live:
        try:
            while True:
                read_new_events()
                live.update(build_layout())
                time.sleep(1.0 / REFRESH_PER_SECOND)
        except KeyboardInterrupt:
            pass

    console.print("\n[bold bright_magenta]✔ Capture monitor stopped.[/]")


if __name__ == "__main__":
    main()
#!/usr/bin/env python
"""
Reconcile trade counts across all sources:
  - live_results/session_*/trades.json
  - live_results/session_*/events.jsonl (trade_open events)
  - live_results/session_*/performance.json (trade counts)
  - research_data/trades.jsonl (source=live)
  - research_data/archive/trades_backtest_legacy.jsonl (any source=live there?)

Reports:
  - Total unique tickets per source
  - Overlaps and gaps (tickets in one source but not another)
  - Duplicate tickets within a source
  - The set of tickets in session files but missing from trades.jsonl
  - The set of tickets in trades.jsonl but not in any session
"""

import os
import sys
import json
import glob
from collections import defaultdict, Counter

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich import box

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

console = Console()

LIVE_DIR = "live_results"
TRADES_JSONL = "research_data/trades.jsonl"
ARCHIVE_BACKTEST = "research_data/archive/trades_backtest_legacy.jsonl"
ARCHIVE_BACKUP_PREFIX = "research_data/archive/trades_legacy_backup_"


def iter_sessions():
    if not os.path.exists(LIVE_DIR):
        return
    for name in sorted(os.listdir(LIVE_DIR)):
        path = os.path.join(LIVE_DIR, name)
        if os.path.isdir(path) and name.startswith("session_"):
            yield name, path


def load_session_trades(session_dir):
    f = os.path.join(session_dir, "trades.json")
    if not os.path.exists(f):
        return []
    try:
        with open(f, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def load_session_open_events(session_dir):
    f = os.path.join(session_dir, "events.jsonl")
    if not os.path.exists(f):
        return []
    events = []
    with open(f, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except Exception:
                continue
            if e.get("type") == "trade_open":
                events.append(e)
    return events


def load_session_perf(session_dir):
    f = os.path.join(session_dir, "performance.json")
    if not os.path.exists(f):
        return None
    try:
        with open(f, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def load_jsonl_tickets(path, only_source=None):
    tickets = []
    if not os.path.exists(path):
        return tickets
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                t = json.loads(line)
            except Exception:
                continue
            if only_source and t.get("source") != only_source:
                continue
            tickets.append(t.get("ticket"))
    return tickets


def main():
    console.print()
    console.rule("[bold cyan]🔍 LIVE TRADE RECONCILIATION[/bold cyan]")

    # ------------------------------------------------------------------------
    # Collect from sessions
    # ------------------------------------------------------------------------
    session_rows = []
    all_session_tickets = set()
    all_event_tickets = set()
    tickets_from_trades_json = defaultdict(list)  # ticket → [session names]
    tickets_from_events = defaultdict(list)
    sessions_with_no_files = []

    for name, path in iter_sessions():
        trades = load_session_trades(path)
        events = load_session_open_events(path)
        perf = load_session_perf(path)

        trade_tickets = [t.get("ticket") for t in trades if t.get("ticket") is not None]
        event_tickets = [e.get("data", {}).get("ticket") for e in events
                         if e.get("data", {}).get("ticket") is not None]

        perf_total = None
        if isinstance(perf, dict):
            perf_total = sum(v.get("trades", 0) for v in perf.values() if isinstance(v, dict))

        for tk in trade_tickets:
            all_session_tickets.add(tk)
            tickets_from_trades_json[tk].append(name)
        for tk in event_tickets:
            all_event_tickets.add(tk)
            tickets_from_events[tk].append(name)

        if not trades and not events and not perf:
            sessions_with_no_files.append(name)
            continue

        session_rows.append({
            "session": name,
            "trades.json": len(trade_tickets),
            "unique in trades.json": len(set(trade_tickets)),
            "events (trade_open)": len(event_tickets),
            "unique in events": len(set(event_tickets)),
            "perf.json total": perf_total if perf_total is not None else "-",
        })

    # ------------------------------------------------------------------------
    # Collect from trades.jsonl and archives
    # ------------------------------------------------------------------------
    jsonl_live = load_jsonl_tickets(TRADES_JSONL, only_source=None)
    jsonl_live_set = set(jsonl_live)

    archived_bt = load_jsonl_tickets(ARCHIVE_BACKTEST)
    archived_bt_set = set(archived_bt)

    # Any live trades accidentally archived?
    archived_live_in_bt = load_jsonl_tickets(ARCHIVE_BACKTEST, only_source="live")
    archived_live_in_bt_set = set(archived_live_in_bt)

    # Legacy backups (from before our migration)
    legacy_backups = glob.glob(f"{ARCHIVE_BACKUP_PREFIX}*.jsonl")
    legacy_live_tickets = set()
    for lb in legacy_backups:
        legacy_live_tickets.update(load_jsonl_tickets(lb, only_source="live"))

    # ------------------------------------------------------------------------
    # Render session table
    # ------------------------------------------------------------------------
    console.print()
    if session_rows:
        t = Table(title=f"📁 Sessions ({len(session_rows)})", box=box.ROUNDED)
        t.add_column("Session", style="cyan")
        t.add_column("trades.json", justify="right")
        t.add_column("unique", justify="right")
        t.add_column("events", justify="right")
        t.add_column("unique", justify="right")
        t.add_column("perf.json", justify="right")
        for r in session_rows[-30:]:
            t.add_row(
                r["session"],
                str(r["trades.json"]),
                str(r["unique in trades.json"]),
                str(r["events (trade_open)"]),
                str(r["unique in events"]),
                str(r["perf.json total"]),
            )
        console.print(t)
        if len(session_rows) > 30:
            console.print(f"[dim](showing last 30 of {len(session_rows)})[/dim]")

    # ------------------------------------------------------------------------
    # Reconciliation summary
    # ------------------------------------------------------------------------
    console.print()
    summary = Table(title="📊 Reconciliation", box=box.ROUNDED)
    summary.add_column("Source", style="cyan")
    summary.add_column("Unique tickets", justify="right", style="bold")
    summary.add_row(
        f"Session trades.json (all sessions)",
        f"{len(all_session_tickets):,}",
    )
    summary.add_row(
        f"Session events (trade_open)",
        f"{len(all_event_tickets):,}",
    )
    summary.add_row(
        f"research_data/trades.jsonl (any source)",
        f"{len(jsonl_live_set):,}",
    )
    summary.add_row(
        f"  ...of which source=live",
        f"{len(load_jsonl_tickets(TRADES_JSONL, only_source='live')):,}",
    )
    summary.add_row(
        f"Archived backtest (live accidentally archived?)",
        f"{len(archived_live_in_bt_set):,}",
    )
    summary.add_row(
        f"Legacy backups (source=live)",
        f"{len(legacy_live_tickets):,}",
    )
    console.print(summary)

    # ------------------------------------------------------------------------
    # Set differences
    # ------------------------------------------------------------------------
    in_sessions_not_jsonl = all_session_tickets - jsonl_live_set
    in_jsonl_not_sessions = jsonl_live_set - all_session_tickets
    in_events_not_jsonl = all_event_tickets - jsonl_live_set
    in_events_not_sessions = all_event_tickets - all_session_tickets
    in_jsonl_not_events = jsonl_live_set - all_event_tickets

    console.print()
    diff = Table(title="🔀 Set Differences", box=box.ROUNDED)
    diff.add_column("Comparison", style="cyan")
    diff.add_column("Count", justify="right", style="bold")
    diff.add_row("In sessions but NOT in trades.jsonl", f"{len(in_sessions_not_jsonl):,}")
    diff.add_row("In trades.jsonl but NOT in any session", f"{len(in_jsonl_not_sessions):,}")
    diff.add_row("In events but NOT in trades.jsonl", f"{len(in_events_not_jsonl):,}")
    diff.add_row("In events but NOT in session trades.json", f"{len(in_events_not_sessions):,}")
    diff.add_row("In trades.jsonl but NOT in any event", f"{len(in_jsonl_not_events):,}")
    console.print(diff)

    # ------------------------------------------------------------------------
    # Duplicates
    # ------------------------------------------------------------------------
    dup_tickets_session = {tk: sessions for tk, sessions in tickets_from_trades_json.items()
                            if len(sessions) > 1}
    dup_tickets_jsonl = Counter(jsonl_live)
    dup_jsonl = {tk: c for tk, c in dup_tickets_jsonl.items() if c > 1}

    console.print()
    dup = Table(title="👥 Duplicates", box=box.ROUNDED)
    dup.add_column("Source", style="cyan")
    dup.add_column("Count", justify="right", style="bold")
    dup.add_row("Tickets in >1 session", f"{len(dup_tickets_session):,}")
    dup.add_row("Tickets duplicated in trades.jsonl", f"{len(dup_jsonl):,}")
    console.print(dup)

    if dup_jsonl:
        console.print("\n[bold]Top duplicated tickets in trades.jsonl:[/bold]")
        for tk, c in sorted(dup_jsonl.items(), key=lambda x: -x[1])[:10]:
            console.print(f"  {tk}  ×{c}")

    # ------------------------------------------------------------------------
    # Orphan sessions
    # ------------------------------------------------------------------------
    if sessions_with_no_files:
        console.print()
        console.print(Panel.fit(
            f"[yellow]⚠️ {len(sessions_with_no_files)} session folders have no trades.json, "
            f"no events.jsonl, and no performance.json.[/yellow]\n"
            f"[dim]First few: {sessions_with_no_files[:10]}[/dim]",
            border_style="yellow",
        ))

    # ------------------------------------------------------------------------
    # Summary verdict
    # ------------------------------------------------------------------------
    console.print()
    if not in_sessions_not_jsonl and not in_jsonl_not_sessions:
        console.print(Panel.fit(
            "[green]✅ Perfect reconciliation: session files and trades.jsonl agree.[/green]",
            border_style="green",
        ))
    else:
        console.print(Panel.fit(
            f"[yellow]⚠️ Drift detected:[/yellow]\n"
            f"  [red]{len(in_sessions_not_jsonl):,}[/red] tickets in sessions but missing from trades.jsonl\n"
            f"  [red]{len(in_jsonl_not_sessions):,}[/red] tickets in trades.jsonl but missing from sessions\n"
            f"[dim]These may be legit (open positions, stale recovery) or bugs. Investigate.[/dim]",
            border_style="yellow",
        ))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
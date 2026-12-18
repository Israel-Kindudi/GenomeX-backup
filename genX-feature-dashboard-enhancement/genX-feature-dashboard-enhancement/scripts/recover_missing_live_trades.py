#!/usr/bin/env python
"""
Recover live trades that were opened by the engine but never made it to
research_data/trades.jsonl.

Sources (in order of preference per ticket):
  1. research_data/trades.jsonl           — already exists, skip
  2. live_results/session_*/trades.json   — full record with exit info
  3. live_results/session_*/events.jsonl  — pair trade_open + trade_close
  4. MT5 history (optional)               — ground truth if connected

All recovered trades are tagged with `recovered_from` so we can tell which
source produced them, and `recovered_at` timestamp.

Idempotent: re-running skips tickets already in trades.jsonl.
Backup: writes trades.jsonl.pre_recovery_<timestamp> before touching anything.

Usage:
  python scripts/recover_missing_live_trades.py --dry-run    # preview only
  python scripts/recover_missing_live_trades.py              # apply
  python scripts/recover_missing_live_trades.py --skip-mt5   # don't query MT5
"""

import os
import sys
import json
import glob
import shutil
import argparse
from datetime import datetime
from collections import defaultdict

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, MofNCompleteColumn
from rich import box

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

console = Console()

LIVE_DIR = "live_results"
TRADES_JSONL = "research_data/trades.jsonl"
ARCHIVE_DIR = "research_data/archive"


# ============================================================================
# LOADING
# ============================================================================
def load_trades_jsonl(path=TRADES_JSONL):
    """Return (list_of_trades, set_of_existing_tickets)."""
    trades = []
    tickets = set()
    if not os.path.exists(path):
        return trades, tickets
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                t = json.loads(line)
            except json.JSONDecodeError:
                continue
            trades.append(t)
            tk = t.get("ticket")
            if tk is not None:
                tickets.add(tk)
    return trades, tickets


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


def load_session_events(session_dir):
    """Return (opens_by_ticket, closes_by_ticket)."""
    f = os.path.join(session_dir, "events.jsonl")
    opens = {}
    closes = {}
    if not os.path.exists(f):
        return opens, closes
    with open(f, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except Exception:
                continue
            t = e.get("type")
            d = e.get("data") or {}
            tk = d.get("ticket")
            if tk is None:
                continue
            if t == "trade_open":
                # Keep first open event per ticket (retries would duplicate)
                if tk not in opens:
                    opens[tk] = {"data": d, "timestamp": e.get("timestamp")}
            elif t == "trade_close":
                # Keep last close event per ticket (in case of retries)
                closes[tk] = {"data": d, "timestamp": e.get("timestamp")}
    return opens, closes


# ============================================================================
# MT5 LOOKUP (optional)
# ============================================================================
def try_mt5_lookup(tickets):
    """
    Return {ticket: {exit_price, pnl, close_time, entry_price}} for tickets
    found in MT5 history. Empty dict if MT5 unavailable.
    """
    try:
        import MetaTrader5 as mt5
    except ImportError:
        return {}

    if not mt5.initialize():
        return {}

    result = {}
    try:
        # Query positions history — larger window than default
        from datetime import timedelta
        now = datetime.now()
        start = now - timedelta(days=120)
        deals = mt5.history_deals_get(start, now)
        if deals is None:
            return {}
        # Group deals by position ticket
        by_position = defaultdict(list)
        for d in deals:
            by_position[d.position_id].append(d)
        for tk in tickets:
            if tk in by_position:
                group = by_position[tk]
                # entry = first deal, exit = last deal
                entry = group[0]
                exit_ = group[-1]
                result[tk] = {
                    "entry_price": entry.price,
                    "exit_price": exit_.price,
                    "pnl": sum(d.profit for d in group),
                    "close_time": datetime.fromtimestamp(exit_.time).isoformat(),
                    "entry_time": datetime.fromtimestamp(entry.time).isoformat(),
                }
    except Exception as e:
        console.print(f"[yellow]⚠️ MT5 lookup failed: {e}[/yellow]")
    finally:
        mt5.shutdown()
    return result


# ============================================================================
# RECONSTRUCTION
# ============================================================================
def reconstruct_from_trades_json(session_name, trade, recovered_from="session_trades_json"):
    """Use the session's own trades.json record as-is."""
    if trade.get("ticket") is None:
        return None
    t = dict(trade)
    t["source"] = "live"
    t["session_id"] = t.get("session_id") or session_name
    t["recovered_from"] = recovered_from
    t["recovered_at"] = datetime.now().isoformat()
    return t


def reconstruct_from_events(session_name, ticket, open_evt, close_evt, mt5_info=None):
    """
    Build a trade record from paired open/close events.
    If close_evt is missing, mark as stale (open position, outcome unknown).
    mt5_info (optional) provides ground-truth fill data.
    """
    if not open_evt:
        return None

    open_d = open_evt["data"]
    close_d = (close_evt or {}).get("data", {})

    trade = {
        "ticket": ticket,
        "strategy": open_d.get("strategy"),
        "symbol": open_d.get("symbol"),
        "action": open_d.get("action"),
        "entry_price": open_d.get("entry_price"),
        "lot": open_d.get("lot"),
        "sl": open_d.get("sl"),
        "tp": open_d.get("tp"),
        "regime": open_d.get("regime", "UNKNOWN"),
        "session": open_d.get("session", "UNKNOWN"),
        "entry_time": open_evt.get("timestamp"),
        "source": "live",
        "session_id": session_name,
        "recovered_from": "events_jsonl",
        "recovered_at": datetime.now().isoformat(),
    }

    if close_evt:
        trade["exit_price"] = close_d.get("exit_price")
        trade["exit_time"] = close_evt.get("timestamp")
        trade["pnl"] = close_d.get("pnl")
        trade["status"] = "closed"
        trade["close_reason"] = close_d.get("reason", "recovered")
    else:
        # No close event — position was still open when session ended
        trade["exit_price"] = None
        trade["exit_time"] = None
        trade["pnl"] = None
        trade["status"] = "stale"
        trade["close_reason"] = "no_close_event"

    # Overlay MT5 ground truth if available (most reliable)
    if mt5_info:
        if mt5_info.get("entry_price") is not None:
            trade["entry_price"] = mt5_info["entry_price"]
        if mt5_info.get("exit_price") is not None:
            trade["exit_price"] = mt5_info["exit_price"]
        if mt5_info.get("pnl") is not None:
            trade["pnl"] = mt5_info["pnl"]
        if mt5_info.get("close_time") is not None:
            trade["exit_time"] = mt5_info["close_time"]
            trade["status"] = "closed"
        trade["recovered_from"] = "events_jsonl+mt5"

    return trade


# ============================================================================
# MAIN
# ============================================================================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                    help="Preview without writing")
    ap.add_argument("--skip-mt5", action="store_true",
                    help="Do not query MT5 history")
    ap.add_argument("--out", default=TRADES_JSONL,
                    help="Output path (default: research_data/trades.jsonl)")
    args = ap.parse_args()

    console.print()
    console.rule("[bold cyan]🔧 LIVE TRADE RECOVERY[/bold cyan]")

    # ---- Load existing ----
    existing, existing_tickets = load_trades_jsonl(args.out)
    console.print(f"[cyan]Existing tickets in {args.out}:[/cyan] {len(existing_tickets):,}")

    # ---- Scan sessions ----
    session_dirs = list(iter_sessions())
    console.print(f"[cyan]Scanning {len(session_dirs)} session folders…[/cyan]")

    # Collect all candidates by ticket (last write wins per source)
    from_session_json = {}   # ticket → trade dict
    opens_by_ticket = {}     # ticket → (session_name, open_event)
    closes_by_ticket = {}    # ticket → close_event

    for session_name, session_path in session_dirs:
        # Source A: session trades.json
        for t in load_session_trades(session_path):
            tk = t.get("ticket")
            if tk is None:
                continue
            # Prefer the version with more fields (trades.json usually more complete)
            if tk not in from_session_json or (
                len(t) > len(from_session_json[tk])
            ):
                from_session_json[tk] = reconstruct_from_trades_json(session_name, t)

        # Source B: events.jsonl
        opens, closes = load_session_events(session_path)
        for tk, evt in opens.items():
            if tk not in opens_by_ticket:
                opens_by_ticket[tk] = (session_name, evt)
        for tk, evt in closes.items():
            closes_by_ticket[tk] = evt

    console.print(
        f"  [dim]From session trades.json:[/dim] {len(from_session_json):,} tickets\n"
        f"  [dim]From events (open):[/dim]     {len(opens_by_ticket):,} tickets\n"
        f"  [dim]From events (close):[/dim]    {len(closes_by_ticket):,} tickets"
    )

    # ---- Determine missing tickets ----
    all_candidates = set(from_session_json) | set(opens_by_ticket)
    missing = sorted(t for t in all_candidates if t not in existing_tickets)
    console.print(f"\n[bold]Missing from {args.out}:[/bold] {len(missing):,}")

    if not missing:
        console.print(Panel.fit("[green]✅ Nothing to recover.[/green]", border_style="green"))
        return 0

    # ---- Optional MT5 enrichment ----
    mt5_info = {}
    if not args.skip_mt5:
        console.print("\n[dim]Querying MT5 history for missing tickets…[/dim]")
        mt5_info = try_mt5_lookup(missing)
        console.print(f"  [dim]MT5 returned data for[/dim] {len(mt5_info):,} tickets")

    # ---- Build recovered trades ----
    recovered = []
    stats = {"from_session_json": 0, "from_events_with_close": 0,
             "from_events_stale": 0, "unrecoverable": 0}

    with Progress(
        SpinnerColumn(),
        TextColumn("[cyan]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Reconstructing…", total=len(missing))

        for tk in missing:
            trade = None

            # Prefer full session trades.json record
            if tk in from_session_json:
                trade = from_session_json[tk]
                # Enrich with MT5 if available and this trade lacks exit data
                if mt5_info.get(tk) and (trade.get("pnl") is None or trade.get("exit_price") is None):
                    m = mt5_info[tk]
                    if m.get("exit_price") is not None:
                        trade["exit_price"] = m["exit_price"]
                    if m.get("pnl") is not None:
                        trade["pnl"] = m["pnl"]
                    if m.get("close_time") is not None:
                        trade["exit_time"] = m["close_time"]
                        trade["status"] = "closed"
                    trade["recovered_from"] = trade.get("recovered_from", "session") + "+mt5"
                stats["from_session_json"] += 1

            # Fallback: reconstruct from events
            elif tk in opens_by_ticket:
                session_name, open_evt = opens_by_ticket[tk]
                close_evt = closes_by_ticket.get(tk)
                trade = reconstruct_from_events(
                    session_name, tk, open_evt, close_evt,
                    mt5_info=mt5_info.get(tk),
                )
                if trade is None:
                    stats["unrecoverable"] += 1
                    progress.advance(task)
                    continue
                if close_evt:
                    stats["from_events_with_close"] += 1
                else:
                    stats["from_events_stale"] += 1

            else:
                stats["unrecoverable"] += 1
                progress.advance(task)
                continue

            recovered.append(trade)
            progress.advance(task)

    # ---- Report ----
    console.print()
    summary = Table(title="📊 Recovery Summary", box=box.ROUNDED)
    summary.add_column("Source", style="cyan")
    summary.add_column("Count", justify="right", style="bold")
    summary.add_row("From session trades.json", f"{stats['from_session_json']:,}")
    summary.add_row("From events (open+close)", f"{stats['from_events_with_close']:,}")
    summary.add_row("From events (open only — stale)", f"{stats['from_events_stale']:,}")
    summary.add_row("Unrecoverable", f"{stats['unrecoverable']:,}")
    summary.add_row("TOTAL to add", f"[bold green]{len(recovered):,}[/bold green]")
    console.print(summary)

    if recovered:
        preview = Table(title="🔍 Sample of recovered trades", box=box.ROUNDED)
        preview.add_column("Ticket")
        preview.add_column("Strategy")
        preview.add_column("Symbol")
        preview.add_column("Status")
        preview.add_column("PnL", justify="right")
        preview.add_column("Recovered from")
        for t in recovered[:10]:
            preview.add_row(
                str(t.get("ticket")),
                str(t.get("strategy", ""))[:30],
                str(t.get("symbol", ""))[:15],
                str(t.get("status", "")),
                f"{t.get('pnl') if t.get('pnl') is not None else '—'}",
                str(t.get("recovered_from", "")),
            )
        console.print(preview)

    if args.dry_run:
        console.print()
        console.print(Panel.fit(
            "[yellow]DRY RUN — no changes written.[/yellow]\n"
            f"[dim]Would add {len(recovered):,} trades to {args.out}.[/dim]",
            border_style="yellow",
        ))
        return 0

    # ---- Write ----
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = os.path.join(ARCHIVE_DIR, f"trades_pre_recovery_{ts}.jsonl")
    shutil.copy2(args.out, backup_path)
    console.print(f"\n[dim]Backup:[/dim] {backup_path}")

    # Append recovered trades atomically
    tmp_path = args.out + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        # Preserve existing content exactly
        for t in existing:
            f.write(json.dumps(t, default=str) + "\n")
        # Append recovered
        for t in recovered:
            f.write(json.dumps(t, default=str) + "\n")
    os.replace(tmp_path, args.out)

    console.print(Panel.fit(
        f"[green]✅ Recovered {len(recovered):,} trades.[/green]\n"
        f"[dim]New total: {len(existing) + len(recovered):,} lines[/dim]",
        border_style="green",
    ))

    # ---- Post-write verification ----
    console.print()
    console.rule("[bold]Post-recovery verification[/bold]")
    _, new_tickets = load_trades_jsonl(args.out)
    console.print(f"  Tickets in {args.out}: {len(new_tickets):,}")
    console.print(f"  Net change: +{len(new_tickets) - len(existing_tickets):,}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
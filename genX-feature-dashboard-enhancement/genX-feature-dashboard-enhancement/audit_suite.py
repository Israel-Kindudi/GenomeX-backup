#!/usr/bin/env python
"""
GenX Audit Suite – single-file tool for Level 0 + Level 1 integrity checks.
With live Rich progress dashboard and O(1) indexed lookups.

Usage:
    python audit_suite.py verify-live       # L0-1: live vs backtest match
    python audit_suite.py add-costs         # L0-2: patch execution costs
    python audit_suite.py reconcile-stale   # L0-3: recover stale trades from MT5
    python audit_suite.py sync              # L1-1: full sync to research DB
    python audit_suite.py check-quality     # L1-2/3: verify DB quality
    python audit_suite.py version           # L1-4: version the dataset
    python audit_suite.py run-all           # Everything, in order
"""

import os
import sys
import json
import glob
import argparse
import hashlib
import uuid
import shutil
import time
from datetime import datetime, timedelta
from collections import deque, defaultdict
from pathlib import Path

import pandas as pd
import numpy as np
from rich.console import Console, Group
from rich.table import Table
from rich.panel import Panel
from rich.live import Live
from rich.layout import Layout
from rich.text import Text
from rich.align import Align
from rich import box


# ============================================================================
# CONFIGURATION
# ============================================================================
DEFAULT_GENX_ROOT = r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement"
OUTPUT_DIR_NAME = "audit_outputs"


# ============================================================================
# LIVE DASHBOARD
# ============================================================================
class AuditDashboard:
    """Real-time dashboard for the audit suite."""

    def __init__(self, title="Audit Suite"):
        self.title = title
        self.started_at = time.time()
        self.current_stage = "Initializing…"
        self.stage_index = 0
        self.total_stages = 0
        self.logs = deque(maxlen=14)
        self.counters = {}
        self.stage_times = {}
        self._start_time = time.time()
        self._frame = 0
        self._live = None
        self._last_refresh = 0.0

    # ------------------------------------------------------------------
    # API
    # ------------------------------------------------------------------
    def set_title(self, title):
        self.title = title
        self.refresh()

    def start_stage(self, name, index=0, total=1):
        self.current_stage = name
        self.stage_index = index
        self.total_stages = total
        self._start_time = time.time()
        self.log(f"[cyan]▶ {name}[/cyan]")
        self.refresh(force=True)

    def finish_stage(self, name):
        elapsed = time.time() - self._start_time
        self.stage_times[name] = elapsed
        self.log(f"[green]✓ {name}[/green] [dim]({elapsed:.2f}s)[/dim]")
        self.refresh(force=True)

    def fail_stage(self, name, error):
        elapsed = time.time() - self._start_time
        self.stage_times[name] = elapsed
        self.log(f"[red]✗ {name}: {error}[/red]")
        self.refresh(force=True)

    def set_counter(self, key, value):
        self.counters[key] = value

    def inc_counter(self, key, delta=1):
        self.counters[key] = self.counters.get(key, 0) + delta

    def log(self, message):
        elapsed = time.time() - self.started_at
        self.logs.append((elapsed, message))
        self.refresh()

    def refresh(self, force=False):
        """Throttle refreshes to 5 per second unless forced."""
        now = time.time()
        if not force and (now - self._last_refresh) < 0.2:
            return
        self._last_refresh = now
        if self._live is not None:
            try:
                self._live.update(self.render())
            except Exception:
                pass

    # ------------------------------------------------------------------
    # RENDER
    # ------------------------------------------------------------------
    def _header(self):
        self._frame += 1
        spinner = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[self._frame % 10]
        title = Text(f"{spinner}  🛡️  GENX AUDIT SUITE", style="bold cyan")
        subtitle = Text(self.title, style="dim")
        return Panel(
            Align.center(Group(title, subtitle)),
            box=box.DOUBLE, border_style="cyan", height=4,
        )

    def _progress(self):
        if self.total_stages > 0:
            pct = self.stage_index / self.total_stages
            width = 50
            filled = int(width * pct)
            bar = "█" * filled + "░" * (width - filled)
            text = Text()
            text.append(f"[{bar}] ", style="green")
            text.append(f"{self.stage_index}/{self.total_stages} ", style="bold white")
            text.append(f"({pct * 100:.0f}%)  ", style="dim")
            text.append(f"Elapsed: {time.time() - self.started_at:.1f}s", style="dim")
        else:
            text = Text(f"Elapsed: {time.time() - self.started_at:.1f}s", style="dim")
        return Panel(Align.center(text), box=box.SIMPLE, border_style="green", height=3)

    def _current_stage(self):
        return Panel(
            Align.center(Text(f"▶ {self.current_stage}", style="bold yellow")),
            box=box.SIMPLE, border_style="yellow", height=3,
        )

    def _counters(self):
        if not self.counters:
            return Panel(Text("[dim]No counters yet[/dim]", justify="center"),
                         title="📊 Counters", border_style="dim")
        t = Table(box=box.SIMPLE, show_header=False, padding=(0, 2))
        t.add_column("Metric", style="cyan")
        t.add_column("Value", justify="right", style="green")
        for k, v in self.counters.items():
            if isinstance(v, float):
                t.add_row(k, f"{v:,.2f}")
            elif isinstance(v, int):
                t.add_row(k, f"{v:,}")
            else:
                t.add_row(k, str(v))
        return Panel(t, title="📊 Counters", border_style="blue")

    def _stage_times(self):
        if not self.stage_times:
            return Panel(Text("[dim]No timings yet[/dim]", justify="center"),
                         title="⏱️ Timings", border_style="dim")
        t = Table(box=box.SIMPLE, show_header=False, padding=(0, 2))
        t.add_column("Stage", style="cyan")
        t.add_column("Time", justify="right", style="yellow")
        for k, v in sorted(self.stage_times.items(), key=lambda x: -x[1]):
            t.add_row(k[:30], f"{v:.2f}s")
        return Panel(t, title="⏱️ Timings", border_style="magenta")

    def _log_panel(self):
        t = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
        t.add_column("Log")
        if not self.logs:
            t.add_row("[dim]Waiting…[/dim]")
        else:
            for elapsed, msg in list(self.logs)[-12:]:
                t.add_row(f"[dim]{elapsed:6.1f}s[/dim]  {msg}")
        return Panel(t, title="📣 Live Log", border_style="magenta")

    def render(self):
        layout = Layout()
        layout.split(
            Layout(name="header", size=4),
            Layout(name="progress", size=3),
            Layout(name="stage", size=3),
            Layout(name="body"),
            Layout(name="log", size=15),
        )
        layout["body"].split_row(
            Layout(name="counters", ratio=1),
            Layout(name="timings", ratio=1),
        )
        layout["header"].update(self._header())
        layout["progress"].update(self._progress())
        layout["stage"].update(self._current_stage())
        layout["body"]["counters"].update(self._counters())
        layout["body"]["timings"].update(self._stage_times())
        layout["log"].update(self._log_panel())
        return layout


class DashboardLive:
    """Context manager to run the dashboard live."""

    def __init__(self, dashboard):
        self.dashboard = dashboard
        self.live = None

    def __enter__(self):
        self.live = Live(
            self.dashboard.render(),
            refresh_per_second=5,
            screen=False,
            transient=False,
            console=Console(),
        )
        self.live.start()
        self.dashboard._live = self.live
        time.sleep(0.2)
        return self.dashboard

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.live:
            try:
                time.sleep(0.4)
                self.live.stop()
            except Exception:
                pass
        self.dashboard._live = None


# ============================================================================
# HELPERS
# ============================================================================
def resolve_root(args):
    root = args.genx_root or DEFAULT_GENX_ROOT
    root = os.path.abspath(root)
    if not os.path.isdir(root):
        print(f"❌ GenX root not found: {root}")
        sys.exit(1)
    return root


def output_dir(root):
    d = os.path.join(root, OUTPUT_DIR_NAME)
    os.makedirs(d, exist_ok=True)
    return d


def timestamp():
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def fingerprint(trade):
    key = (
        f"{trade.get('strategy','')}|"
        f"{trade.get('symbol','')}|"
        f"{trade.get('entry_time','')}|"
        f"{trade.get('entry_price','')}|"
        f"{trade.get('action','')}"
    )
    return hashlib.md5(key.encode()).hexdigest()


def clean_value(v):
    if hasattr(v, 'item'):
        return v.item()
    if isinstance(v, float) and pd.isna(v):
        return None
    return v


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        json.dump(data, f, indent=2, default=str)


def _parse_backtest_filename(fname):
    basename = os.path.basename(fname).replace("_trades.csv", "")
    parts = basename.rsplit("_", 1)
    stem = parts[0] if len(parts) == 2 else basename
    tf_part = stem.rsplit("_", 1)
    strategy_symbol = tf_part[0] if len(tf_part) == 2 else stem
    parts2 = strategy_symbol.rsplit("_", 1)
    strategy = parts2[0] if len(parts2) == 2 else strategy_symbol
    symbol = parts2[1] if len(parts2) == 2 else ""
    return strategy, symbol


# ============================================================================
# L0-1 – VERIFY LIVE VS BACKTEST (OPTIMIZED)
# ============================================================================
def _load_backtest_trades(root, dash=None, sample=None):
    """Load backtest trades using vectorized pandas operations."""
    files = glob.glob(os.path.join(root, "backtest_reports", "*_trades.csv"))
    if not files:
        return pd.DataFrame()

    if dash:
        dash.log(f"[dim]Found {len(files)} backtest trade files[/dim]")

    frames = []
    for i, f in enumerate(files):
        try:
            # Read only needed columns for speed
            df = pd.read_csv(f)
            strategy, symbol = _parse_backtest_filename(f)

            # Build a normalized DataFrame for this file (vectorized)
            entry_col = 'entry_date' if 'entry_date' in df.columns else None
            dir_col = 'Direction' if 'Direction' in df.columns else ('type' if 'type' in df.columns else None)
            price_col = 'Entry Price' if 'Entry Price' in df.columns else ('entry_price' if 'entry_price' in df.columns else None)

            if not entry_col or not dir_col or not price_col:
                continue

            sub = pd.DataFrame({
                'source': 'backtest',
                'strategy': strategy,
                'symbol': symbol,
                'action': df[dir_col].astype(str),
                'entry_time': pd.to_datetime(df[entry_col], errors='coerce'),
                'entry_price': pd.to_numeric(df[price_col], errors='coerce'),
            }).dropna(subset=['entry_time'])

            frames.append(sub)

            if dash:
                dash.inc_counter("backtest trades", len(sub))
                if i % 25 == 0 and i > 0:
                    dash.log(f"[dim]  … loaded {i}/{len(files)} backtest files[/dim]")
        except Exception as e:
            if dash:
                dash.log(f"[yellow]⚠️ skipped {os.path.basename(f)}: {e}[/yellow]")

    if not frames:
        return pd.DataFrame()

    bt = pd.concat(frames, ignore_index=True)

    if sample and len(bt) > sample:
        bt = bt.sample(n=sample, random_state=42)
        if dash:
            dash.log(f"[yellow]Sampled {len(bt):,} backtest trades[/yellow]")

    if dash:
        dash.log(f"[green]✓ Loaded {len(bt):,} backtest trades[/green]")

    return bt


def _load_live_trades(root, dash=None):
    """Load all closed live trades from sessions."""
    sessions = glob.glob(os.path.join(root, "live_results", "session_*", "trades.json"))
    if dash:
        dash.log(f"[dim]Found {len(sessions)} live sessions[/dim]")

    trades = []
    for s in sessions:
        try:
            with open(s) as f:
                sess = json.load(f)
        except:
            continue
        for t in sess:
            if t.get('status') != 'closed':
                continue
            trades.append({
                'source': 'live',
                'strategy': t.get('strategy', ''),
                'symbol': t.get('symbol', ''),
                'action': t.get('action', ''),
                'entry_time': pd.to_datetime(t.get('entry_time'), errors='coerce'),
                'entry_price': float(t.get('entry_price', 0) or 0),
                'ticket': t.get('ticket'),
            })

    if not trades:
        return pd.DataFrame()

    df = pd.DataFrame(trades).dropna(subset=['entry_time'])
    if dash:
        dash.inc_counter("live trades", len(df))
        dash.log(f"[green]✓ Loaded {len(df):,} live trades[/green]")
    return df


def cmd_verify_live(args, dash=None):
    root = resolve_root(args)
    out = output_dir(root)

    if dash:
        dash.start_stage("L0-1  Live vs Backtest", 1, 6)

    # ------------------------------------------------------------------
    # 1. Load backtest trades
    # ------------------------------------------------------------------
    if dash:
        dash.log("[cyan]Loading backtest trades…[/cyan]")
    bt = _load_backtest_trades(root, dash, sample=getattr(args, 'sample', None))

    # ------------------------------------------------------------------
    # 2. Load live trades
    # ------------------------------------------------------------------
    if dash:
        dash.log("[cyan]Loading live trades…[/cyan]")
    lv = _load_live_trades(root, dash)

    if bt.empty or lv.empty:
        if dash:
            dash.fail_stage("L0-1", "not enough data")
        return 1

    if dash:
        dash.set_counter("backtest total", len(bt))
        dash.set_counter("live total", len(lv))

    # ------------------------------------------------------------------
    # 3. Build index — one pass over backtest
    # ------------------------------------------------------------------
    if dash:
        dash.log("[cyan]Building index…[/cyan]")
    t0 = time.time()

    index = defaultdict(list)
    for row in bt.itertuples(index=False):
        key = (row.strategy, row.symbol, row.action)
        index[key].append((row.entry_time, row.entry_price))

    # Sort each bucket by time
    for k in index:
        index[k].sort(key=lambda x: x[0])

    if dash:
        dash.log(f"[green]✓ Index built in {time.time() - t0:.2f}s "
                 f"({len(index):,} buckets)[/green]")

    # ------------------------------------------------------------------
    # 4. Compare with O(1) lookups
    # ------------------------------------------------------------------
    tolerance_s = args.time_tolerance
    results = []
    total = len(lv)

    if dash:
        dash.log(f"[cyan]Comparing {total:,} live trades…[/cyan]")

    for i, row in enumerate(lv.itertuples(index=False)):
        l_time = row.entry_time
        l_price = row.entry_price
        key = (row.strategy, row.symbol, row.action)
        bucket = index.get(key)

        if not bucket:
            results.append({
                'ticket': getattr(row, 'ticket', None),
                'strategy': row.strategy,
                'symbol': row.symbol,
                'match': 'none',
                'time_delta_s': None,
                'price_delta_pct': None,
            })
        else:
            # Binary search for closest time
            times = [t for t, _ in bucket]
            lo, hi = 0, len(times) - 1
            best_idx = 0
            best_delta = abs((times[0] - l_time).total_seconds())
            while lo <= hi:
                mid = (lo + hi) // 2
                delta = (times[mid] - l_time).total_seconds()
                if abs(delta) < best_delta:
                    best_delta = abs(delta)
                    best_idx = mid
                if delta < 0:
                    lo = mid + 1
                else:
                    hi = mid - 1
                if best_delta < 1:
                    break

            best_time, best_price = bucket[best_idx]
            td = (best_time - l_time).total_seconds()

            if abs(td) > tolerance_s:
                results.append({
                    'ticket': getattr(row, 'ticket', None),
                    'strategy': row.strategy,
                    'symbol': row.symbol,
                    'match': 'out_of_window',
                    'time_delta_s': td,
                    'price_delta_pct': None,
                })
            else:
                dp = None
                if best_price and l_price:
                    dp = abs(best_price - l_price) / best_price * 100
                results.append({
                    'ticket': getattr(row, 'ticket', None),
                    'strategy': row.strategy,
                    'symbol': row.symbol,
                    'match': 'match',
                    'time_delta_s': td,
                    'price_delta_pct': dp,
                })

        # Update dashboard every 100 trades
        if dash and i % 100 == 0:
            dash.set_counter("compared", i + 1)
            dash.set_counter("progress %", f"{(i + 1) / total * 100:.0f}")
            dash.refresh()

    # ------------------------------------------------------------------
    # 5. Summarize
    # ------------------------------------------------------------------
    df = pd.DataFrame(results)
    matches = (df['match'] == 'match').sum()
    missing = (df['match'] == 'none').sum()
    out_win = (df['match'] == 'out_of_window').sum()
    total = len(df)
    match_rate = matches / total * 100 if total else 0

    if dash:
        dash.set_counter("matched", matches)
        dash.set_counter("missing", missing)
        dash.set_counter("out of window", out_win)
        dash.set_counter("match rate %", f"{match_rate:.1f}")
        dash.log(f"[{'green' if match_rate > 95 else 'yellow'}]"
                 f"Match rate: {match_rate:.1f}%[/]")

    save_json(os.path.join(out, f"verify_live_{timestamp()}.json"),
              {'summary': {'total': total, 'matches': matches,
                           'missing': missing, 'out_of_window': out_win,
                           'match_rate_pct': match_rate},
               'results': results})

    if dash:
        dash.finish_stage("L0-1")
    return 0 if match_rate > 95 else 2


# ============================================================================
# L0-2 – ADD EXECUTION COSTS
# ============================================================================
def cmd_add_costs(args, dash=None):
    root = resolve_root(args)
    out = output_dir(root)

    if dash:
        dash.start_stage("L0-2  Execution Costs", 2, 6)
        dash.log("[cyan]Loading research DB…[/cyan]")

    db = os.path.join(root, "research_data", "trades.jsonl")
    if not os.path.exists(db):
        if dash:
            dash.fail_stage("L0-2", "no trades.jsonl")
        return 1

    trades = []
    with open(db) as f:
        for line in f:
            try:
                trades.append(json.loads(line))
            except:
                continue

    if dash:
        dash.set_counter("records loaded", len(trades))
        dash.log(f"[dim]Loaded {len(trades):,} trades[/dim]")
        dash.log(f"[cyan]Applying cost model: spread={args.spread_pips}, "
                 f"commission={args.commission_per_lot}, slip={args.slippage_pips}[/cyan]")

    total_cost = 0.0
    total_gross = 0.0
    enriched = []

    for i, t in enumerate(trades):
        if t.get('pnl') is None:
            enriched.append(t)
            continue

        lot = t.get('lot') or 0.01
        entry = t.get('entry_price') or 0

        if entry > 1000:
            spread_cost = entry * (args.spread_pips / 100000.0) * lot
            slip_cost = entry * (args.slippage_pips / 100000.0) * lot
        else:
            spread_cost = args.spread_pips * 0.0001 * lot * 100000
            slip_cost = args.slippage_pips * 0.0001 * lot * 100000

        commission_cost = args.commission_per_lot * lot * 2
        cost = spread_cost + slip_cost + commission_cost

        t['cost_estimate'] = round(cost, 4)
        t['pnl_net'] = round(t['pnl'] - cost, 4)
        total_cost += cost
        total_gross += t['pnl']
        enriched.append(t)

        if dash and i % 500 == 0:
            dash.set_counter("processed", i)
            dash.refresh()

    out_db = os.path.join(out, f"trades_with_costs_{timestamp()}.jsonl")
    with open(out_db, 'w') as f:
        for t in enriched:
            json.dump(t, f, default=str)
            f.write('\n')

    if dash:
        dash.set_counter("gross PnL", total_gross)
        dash.set_counter("total cost", total_cost)
        dash.set_counter("net PnL", total_gross - total_cost)
        dash.log(f"[cyan]Gross: ${total_gross:,.2f}[/cyan]")
        dash.log(f"[cyan]Costs: ${total_cost:,.2f}[/cyan]")
        dash.log(f"[{'green' if total_gross - total_cost > 0 else 'red'}]"
                 f"Net: ${total_gross - total_cost:,.2f}[/]")
        dash.finish_stage("L0-2")
    return 0


# ============================================================================
# L0-3 – RECONCILE STALE
# ============================================================================
def cmd_reconcile_stale(args, dash=None):
    root = resolve_root(args)

    if dash:
        dash.start_stage("L0-3  Reconcile Stale", 3, 6)
        dash.log("[cyan]Connecting to MT5…[/cyan]")

    try:
        import MetaTrader5 as mt5
    except ImportError:
        if dash:
            dash.fail_stage("L0-3", "MetaTrader5 not available")
        return 1

    if not mt5.initialize():
        if dash:
            dash.fail_stage("L0-3", "MT5 init failed")
        return 1

    sessions = glob.glob(os.path.join(root, "live_results", "session_*"))
    if dash:
        dash.log(f"[dim]Found {len(sessions)} sessions[/dim]")

    total_fixed = 0
    total_stale = 0

    for s in sessions:
        tf = os.path.join(s, "trades.json")
        if not os.path.exists(tf):
            continue
        try:
            with open(tf) as f:
                trades = json.load(f)
        except:
            continue

        fixed = 0
        stale = 0
        for tr in trades:
            if tr.get('status') != 'stale':
                continue
            ticket = tr.get('ticket')
            if not ticket:
                stale += 1
                continue
            deals = mt5.history_deals_get(position=ticket)
            if deals and len(deals) > 0:
                d = deals[-1]
                tr['exit_price'] = d.price
                tr['pnl'] = d.profit
                tr['exit_time'] = datetime.fromtimestamp(d.time).isoformat()
                tr['close_reason'] = 'reconciled from MT5'
                tr['status'] = 'closed'
                fixed += 1
            else:
                stale += 1

        if fixed or stale:
            with open(tf, 'w') as f:
                json.dump(trades, f, indent=2, default=str)
        total_fixed += fixed
        total_stale += stale
        if dash:
            dash.inc_counter("recovered", fixed)
            dash.inc_counter("still stale", stale)
            dash.log(f"[dim]{os.path.basename(s)}: +{fixed} fixed, {stale} stale[/dim]")

    mt5.shutdown()

    if dash:
        dash.set_counter("total recovered", total_fixed)
        dash.set_counter("total still stale", total_stale)
        dash.log(f"[green]✅ Recovered: {total_fixed}[/green]")
        dash.log(f"[red]❌ Still stale: {total_stale}[/red]")
        dash.finish_stage("L0-3")
    return 0


# ============================================================================
# L1-1 – SYNC
# ============================================================================
def _collect_all_trades(root, dash=None):
    trades = []

    files = glob.glob(os.path.join(root, "backtest_reports", "*_trades.csv"))
    if dash:
        dash.log(f"[dim]Loading {len(files)} backtest files…[/dim]")

    for i, f in enumerate(files):
        try:
            df = pd.read_csv(f)
            strategy, symbol = _parse_backtest_filename(f)
            for _, row in df.iterrows():
                trade = {
                    'ticket': f"BT_{uuid.uuid4().hex[:12]}",
                    'strategy': strategy,
                    'symbol': symbol,
                    'source': 'backtest',
                    'status': 'closed',
                    'action': str(row.get('Direction', row.get('type', ''))),
                    'entry_price': clean_value(row.get('Entry Price', row.get('entry_price'))),
                    'exit_price': clean_value(row.get('Exit Price', row.get('exit_price'))),
                    'pnl': clean_value(row.get('PnL', row.get('pnl'))),
                    'entry_time': str(row.get('entry_date', '')),
                    'exit_time': str(row.get('exit_date', '')),
                    'lot': clean_value(row.get('Volume', row.get('volume', 0.01))),
                }
                trade['fingerprint'] = fingerprint(trade)
                trades.append(trade)
            if dash:
                dash.inc_counter("backtest records", len(df))
                if i % 25 == 0 and i > 0:
                    dash.log(f"[dim]  … {i}/{len(files)} backtest files[/dim]")
        except Exception:
            pass

    sessions = glob.glob(os.path.join(root, "live_results", "session_*", "trades.json"))
    if dash:
        dash.log(f"[dim]Loading {len(sessions)} live sessions…[/dim]")

    for s in sessions:
        try:
            with open(s) as f:
                sess = json.load(f)
        except:
            continue
        for tr in sess:
            if tr.get('status') != 'closed':
                continue
            tr = dict(tr)
            tr['source'] = 'live'
            tr['fingerprint'] = fingerprint(tr)
            trades.append(tr)
            if dash:
                dash.inc_counter("live records", 1)
    return trades


def cmd_sync(args, dash=None):
    root = resolve_root(args)

    if dash:
        dash.start_stage("L1-1  Full Sync", 4, 6)
        dash.log("[cyan]Collecting all trades…[/cyan]")

    trades = _collect_all_trades(root, dash)

    if dash:
        dash.set_counter("raw trades", len(trades))
        dash.log(f"[dim]Deduplicating {len(trades):,} trades…[/dim]")

    seen = set()
    unique = []
    for t in trades:
        fp = t.get('fingerprint')
        if not fp or fp in seen:
            continue
        seen.add(fp)
        unique.append(t)

    if dash:
        dash.set_counter("unique trades", len(unique))
        dash.inc_counter("duplicates removed", len(trades) - len(unique))

    cleaned = []
    bad_time = 0
    for t in unique:
        try:
            entry = pd.to_datetime(t.get('entry_time'), errors='coerce')
            exit_ = pd.to_datetime(t.get('exit_time'), errors='coerce')
            if pd.isna(entry):
                cleaned.append(t)
                continue
            if exit_ is not pd.NaT and exit_ < entry:
                t['exit_time'] = None
                bad_time += 1
            t['entry_time'] = str(entry)
            t['exit_time'] = str(exit_) if exit_ is not pd.NaT else None
            cleaned.append(t)
        except:
            cleaned.append(t)

    if dash:
        dash.set_counter("time violations fixed", bad_time)
        dash.log(f"[dim]Writing {len(cleaned):,} records…[/dim]")

    research_dir = os.path.join(root, "research_data")
    os.makedirs(research_dir, exist_ok=True)
    versioned = os.path.join(research_dir, f"trades_{timestamp()}.jsonl")
    latest = os.path.join(research_dir, "trades.jsonl")

    for path in [versioned, latest]:
        with open(path, 'w') as f:
            for t in cleaned:
                json.dump(t, f, default=str)
                f.write('\n')

    with open(os.path.join(research_dir, "latest.txt"), 'w') as f:
        f.write(versioned)

    if dash:
        dash.set_counter("written", len(cleaned))
        dash.log(f"[green]💾 Versioned: {os.path.basename(versioned)}[/green]")
        dash.log(f"[green]💾 Latest: trades.jsonl[/green]")
        dash.finish_stage("L1-1")
    return 0


# ============================================================================
# L1-2 / L1-3 – CHECK QUALITY
# ============================================================================
def cmd_check_quality(args, dash=None):
    root = resolve_root(args)
    out = output_dir(root)

    if dash:
        dash.start_stage("L1-2/3  Data Quality", 5, 6)
        dash.log("[cyan]Reading research DB…[/cyan]")

    db = os.path.join(root, "research_data", "trades.jsonl")
    if not os.path.exists(db):
        if dash:
            dash.fail_stage("L1-2/3", "no DB")
        return 1

    trades = []
    with open(db) as f:
        for line in f:
            try:
                trades.append(json.loads(line))
            except:
                continue

    df = pd.DataFrame(trades)
    if dash:
        dash.set_counter("total records", len(df))
        dash.log(f"[dim]Loaded {len(df):,} records[/dim]")

    fp_dupes = df['fingerprint'].duplicated().sum() if 'fingerprint' in df.columns else 0
    t_dupes = df['ticket'].duplicated().sum() if 'ticket' in df.columns else 0
    df['entry_time'] = pd.to_datetime(df['entry_time'], errors='coerce')
    df['exit_time'] = pd.to_datetime(df['exit_time'], errors='coerce')
    bad_order = ((df['exit_time'].notna()) & (df['exit_time'] < df['entry_time'])).sum()
    future = (df['entry_time'] > pd.Timestamp.now()).sum()

    if dash:
        dash.set_counter("duplicate fingerprints", int(fp_dupes))
        dash.set_counter("duplicate tickets", int(t_dupes))
        dash.set_counter("exit before entry", int(bad_order))
        dash.set_counter("future timestamps", int(future))
        dash.set_counter("with PnL", int(df['pnl'].notna().sum()))
        dash.set_counter("without PnL", int(df['pnl'].isna().sum()))
        dash.set_counter("total PnL", float(df['pnl'].sum()))
        dash.set_counter("symbols", df['symbol'].nunique())
        dash.set_counter("strategies", df['strategy'].nunique())

        for k, v in [
            ("duplicate fingerprints", fp_dupes),
            ("duplicate tickets", t_dupes),
            ("exit before entry", bad_order),
            ("future timestamps", future),
        ]:
            if v == 0:
                dash.log(f"[green]✓ {k}: 0[/green]")
            else:
                dash.log(f"[red]✗ {k}: {v}[/red]")

    save_json(os.path.join(out, f"quality_report_{timestamp()}.json"), {
        'duplicate_fingerprints': int(fp_dupes),
        'duplicate_tickets': int(t_dupes),
        'bad_time_order': int(bad_order),
        'future_timestamps': int(future),
        'with_pnl': int(df['pnl'].notna().sum()),
        'total': len(df),
    })

    ok = (fp_dupes == 0 and t_dupes == 0 and bad_order == 0 and future == 0)
    if dash:
        dash.log(f"[{'green' if ok else 'red'}]{'✅ PASS' if ok else '❌ FAIL'}[/]")
        dash.finish_stage("L1-2/3")
    return 0 if ok else 2


# ============================================================================
# L1-4 – VERSION
# ============================================================================
def cmd_version(args, dash=None):
    root = resolve_root(args)
    out = output_dir(root)

    if dash:
        dash.start_stage("L1-4  Version Dataset", 6, 6)
        dash.log("[cyan]Snapshotting DB…[/cyan]")

    db = os.path.join(root, "research_data", "trades.jsonl")
    if not os.path.exists(db):
        if dash:
            dash.fail_stage("L1-4", "no DB")
        return 1

    versioned = os.path.join(root, "research_data", f"trades_{timestamp()}.jsonl")
    shutil.copy2(db, versioned)

    meta = {
        'versioned_at': datetime.now().isoformat(),
        'source': db,
        'destination': versioned,
        'size_bytes': os.path.getsize(versioned),
        'lines': sum(1 for _ in open(versioned)),
    }
    save_json(os.path.join(out, f"version_meta_{timestamp()}.json"), meta)

    if dash:
        dash.set_counter("size bytes", meta['size_bytes'])
        dash.set_counter("lines", meta['lines'])
        dash.log(f"[green]💾 {os.path.basename(versioned)}[/green]")
        dash.finish_stage("L1-4")
    return 0


# ============================================================================
# RUN-ALL
# ============================================================================
def cmd_run_all(args, dash=None):
    if dash:
        dash.set_title("FULL SPRINT – Level 0 + Level 1")
        dash.log("[cyan]Starting full audit sprint[/cyan]")

    steps = [
        ("L0-1", cmd_verify_live),
        ("L0-2", cmd_add_costs),
        ("L0-3", cmd_reconcile_stale),
        ("L1-1", cmd_sync),
        ("L1-2/3", cmd_check_quality),
        ("L1-4", cmd_version),
    ]
    results = []

    for code, fn in steps:
        try:
            rc = fn(args, dash)
            results.append((code, rc))
        except Exception as e:
            if dash:
                dash.fail_stage(code, str(e))
            results.append((code, 99))

    return results


# ============================================================================
# MAIN
# ============================================================================
def build_parser():
    p = argparse.ArgumentParser(prog="audit_suite", description="GenX Audit Suite")
    p.add_argument("--genx-root", default=DEFAULT_GENX_ROOT)
    p.add_argument("--no-dashboard", action="store_true",
                   help="Disable live dashboard; print plain output")

    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("verify-live")
    s.add_argument("--time-tolerance", type=int, default=300)
    s.add_argument("--sample", type=int, default=None,
                   help="Sample N backtest trades (for speed)")
    s.set_defaults(func=cmd_verify_live)

    s = sub.add_parser("add-costs")
    s.add_argument("--spread-pips", type=float, default=1.0)
    s.add_argument("--commission-per-lot", type=float, default=5.0)
    s.add_argument("--slippage-pips", type=float, default=0.5)
    s.set_defaults(func=cmd_add_costs)

    s = sub.add_parser("reconcile-stale")
    s.set_defaults(func=cmd_reconcile_stale)

    s = sub.add_parser("sync")
    s.set_defaults(func=cmd_sync)

    s = sub.add_parser("check-quality")
    s.set_defaults(func=cmd_check_quality)

    s = sub.add_parser("version")
    s.set_defaults(func=cmd_version)

    s = sub.add_parser("run-all")
    s.add_argument("--spread-pips", type=float, default=1.0)
    s.add_argument("--commission-per-lot", type=float, default=5.0)
    s.add_argument("--slippage-pips", type=float, default=0.5)
    s.add_argument("--time-tolerance", type=int, default=300)
    s.add_argument("--sample", type=int, default=None)
    s.set_defaults(func=cmd_run_all)

    return p


def main():
    parser = build_parser()
    args = parser.parse_args()

    if args.no_dashboard:
        rc = args.func(args, None)
        if isinstance(rc, list):
            print("\nFinal summary:")
            for code, r in rc:
                status = "PASS" if r == 0 else ("SKIP" if r == 1 else ("WARN" if r == 2 else "FAIL"))
                print(f"  {code}: {status}")
        sys.exit(0 if not isinstance(rc, list) or all(r == 0 for _, r in rc) else 1)

    # Dashboard mode
    dash = AuditDashboard()
    dash.set_title(args.command)

    with DashboardLive(dash) as d:
        rc = args.func(args, d)
        time.sleep(0.8)

    if isinstance(rc, list):
        console = Console()
        console.print()
        console.rule("[bold cyan]SPRINT SUMMARY[/bold cyan]")
        t = Table(box=box.DOUBLE)
        t.add_column("Step", style="cyan")
        t.add_column("Result", justify="center")
        for code, r in rc:
            if r == 0:
                t.add_row(code, "[green]✅ PASS[/green]")
            elif r == 1:
                t.add_row(code, "[yellow]⚠️ SKIPPED[/yellow]")
            elif r == 2:
                t.add_row(code, "[yellow]⚠️ BELOW TARGET[/yellow]")
            else:
                t.add_row(code, "[red]❌ FAIL[/red]")
        console.print(t)
        sys.exit(0 if all(r == 0 for _, r in rc) else 1)
    else:
        sys.exit(rc or 0)


if __name__ == "__main__":
    main()
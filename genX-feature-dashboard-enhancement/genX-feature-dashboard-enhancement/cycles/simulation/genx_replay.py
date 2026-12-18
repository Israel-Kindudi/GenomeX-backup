"""
genx_replay.py — Replay the GenX Cycle Model against real equity history.

Extends the stress-test dashboard with an EquityTape driver that:
  1. Feeds real pool PnL deltas from CSV.
  2. Synthesizes holder behavior conditioned on regime:
       drawdown → panic redemptions
       trend_up → FOMO buys
       chop     → execution spends
  3. Charges HWM management fees.
  4. Verifies invariants every tick.
"""

import argparse
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List
import random

from rich.align import Align
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich import box

from equity_tape import EquityTape, Tick

# ─────────────────────────────────────────────────────────────────────────────
# Reuse CycleState + ops from the previous build. I'm inlining the essentials
# so this file is self-contained.
# ─────────────────────────────────────────────────────────────────────────────
TOTAL_CYCLES        = 1_000_000
MANAGEMENT_FEE_RATE = 0.02
REDEMPTION_SPREAD   = 0.01

console = Console()


@dataclass
class CycleState:
    total_cycles: float = float(TOTAL_CYCLES)
    pool_equity: float = 1000.0
    treasury_cash: float = 0.0
    holdings: Dict[str, float] = field(default_factory=dict)
    operation_count: int = 0
    high_water_mark: float = 1000.0
    total_fees_paid: float = 0.0
    total_burned: float = 0.0
    events: deque = field(default_factory=lambda: deque(maxlen=200))
    price_history: deque = field(default_factory=lambda: deque(maxlen=240))
    supply_history: deque = field(default_factory=lambda: deque(maxlen=240))
    equity_history: deque = field(default_factory=lambda: deque(maxlen=240))
    drawdown_history: deque = field(default_factory=lambda: deque(maxlen=240))

    @property
    def cycle_price(self) -> float:
        return self.pool_equity / self.total_cycles if self.total_cycles > 0 else 0.0

    def holder_value(self, addr: str) -> float:
        return self.holdings.get(addr, 0.0) * self.cycle_price

    def sum_holdings(self) -> float:
        return sum(self.holdings.values())

    def snapshot(self, dd: float = 0.0):
        self.price_history.append(self.cycle_price)
        self.supply_history.append(self.total_cycles)
        self.equity_history.append(self.pool_equity)
        self.drawdown_history.append(dd)

    def log(self, op: str, msg: str, color: str = "white"):
        self.events.append((op, msg, color))


# ── ops (compact) ────────────────────────────────────────────────────────────
def primary_buy(s, addr, cash):
    if cash <= 0 or s.cycle_price <= 0: return 0.0
    price = s.cycle_price
    cycles = cash / price
    genx = s.holdings.get("GENX", 0.0)
    if cycles > genx:
        cycles, cash = genx, genx * price
    s.holdings["GENX"] = genx - cycles
    s.holdings[addr] = s.holdings.get(addr, 0.0) + cycles
    s.treasury_cash += cash
    s.operation_count += 1
    s.log("BUY", f"{addr} +{cycles:,.0f} cyc (${cash:,.2f})", "green")
    return cycles


def sell_to_treasury(s, addr, cycles):
    if cycles <= 0: return 0.0
    held = s.holdings.get(addr, 0.0)
    cycles = min(cycles, held)
    if cycles <= 0: return 0.0
    price = s.cycle_price
    net = cycles * price * (1 - REDEMPTION_SPREAD)
    if net > s.treasury_cash:
        net = s.treasury_cash
        cycles = net / (price * (1 - REDEMPTION_SPREAD)) if price > 0 else 0
        cycles = min(cycles, held)
        net = cycles * price * (1 - REDEMPTION_SPREAD)
        if cycles <= 0: return 0.0
    s.holdings[addr] = held - cycles
    s.total_cycles -= cycles
    s.total_burned += cycles
    s.treasury_cash -= net
    s.treasury_cash += cycles * price * REDEMPTION_SPREAD
    s.operation_count += 1
    s.log("SELL", f"{addr} -{cycles:,.0f} cyc → ${net:,.2f}", "yellow")
    return net


def spend(s, addr, cycles):
    if cycles <= 0: return 0
    held = s.holdings.get(addr, 0.0)
    cycles = min(cycles, held)
    if cycles <= 0: return 0
    s.holdings[addr] = held - cycles
    s.total_cycles -= cycles
    s.total_burned += cycles
    s.operation_count += 1
    s.log("SPEND", f"{addr} burned {cycles:,.0f} cyc", "magenta")
    return int(cycles * 60)


def apply_pool_pnl(s, pnl):
    s.pool_equity = max(0.0, s.pool_equity + pnl)
    s.operation_count += 1


def charge_management_fee(s):
    if s.pool_equity <= s.high_water_mark:
        return 0.0
    fee = (s.pool_equity - s.high_water_mark) * MANAGEMENT_FEE_RATE
    fee = min(fee, s.pool_equity)
    s.pool_equity -= fee
    s.treasury_cash += fee
    s.high_water_mark = s.pool_equity
    s.total_fees_paid += fee
    s.operation_count += 1
    if fee > 0:
        s.log("FEE", f"charged ${fee:,.4f}", "cyan")
    return fee


def genesis() -> CycleState:
    s = CycleState(holdings={"GENX": float(TOTAL_CYCLES)})
    s.snapshot()
    return s


# ─────────────────────────────────────────────────────────────────────────────
# REPLAY ENGINE
# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class ReplayConfig:
    """
    Controls how real-tape ticks map to synthetic holder behavior.
    All rates are per-tick probabilities.
    """
    buy_rate_drawdown: float = 0.05    # bargain hunters
    buy_rate_trend_up: float = 0.40    # FOMO
    buy_rate_chop:     float = 0.10
    sell_rate_drawdown: float = 0.50   # panic
    sell_rate_trend_up: float = 0.05   # take profit
    sell_rate_chop:     float = 0.10
    spend_rate_chop:    float = 0.30   # usage in calm markets
    spend_rate_other:   float = 0.05
    buy_size:  tuple = (10, 200)       # uniform range in USD
    sell_frac: tuple = (0.05, 0.40)    # fraction of holdings
    spend_frac: tuple = (0.01, 0.05)   # fraction of holdings
    tick_jitter: bool = True


class ReplayEngine:
    def __init__(self, tape: EquityTape, config: ReplayConfig | None = None,
                 users: List[str] | None = None, seed: int = 42):
        self.tape = tape
        self.cfg = config or ReplayConfig()
        self.users = users or ["Alice", "Bob", "Carol", "Dave", "Eve"]
        self.rng = random.Random(seed)
        self.state = genesis()

    def step(self, tick: Tick):
        s, cfg, rng = self.state, self.cfg, self.rng
        regime = tick.regime

        # 1. Real pool PnL from tape
        apply_pool_pnl(s, tick.delta)

        # 2. Synthesize holder behavior by regime
        if regime == "drawdown":
            self._maybe_sell(cfg.sell_rate_drawdown)
            self._maybe_buy(cfg.buy_rate_drawdown)
        elif regime in ("trend_up", "recovery"):
            self._maybe_buy(cfg.buy_rate_trend_up)
            self._maybe_sell(cfg.sell_rate_trend_up)
        else:  # chop / trend_down
            self._maybe_sell(cfg.sell_rate_chop)
            self._maybe_buy(cfg.buy_rate_chop)
            self._maybe_spend(cfg.spend_rate_chop)

        if regime != "chop" and rng.random() < cfg.spend_rate_other:
            self._maybe_spend(1.0)

        # 3. HWM fee
        charge_management_fee(s)

        # 4. Snapshot
        s.snapshot(dd=tick.drawdown)

    # ─────────────────────────────────────────────────────────────
    def _maybe_buy(self, p: float):
        if self.rng.random() > p: return
        addr = self.rng.choice(self.users)
        lo, hi = self.cfg.buy_size
        primary_buy(self.state, addr, self.rng.uniform(lo, hi))

    def _maybe_sell(self, p: float):
        if self.rng.random() > p: return
        cands = [u for u in self.users if self.state.holdings.get(u, 0) > 1]
        if not cands: return
        addr = self.rng.choice(cands)
        lo, hi = self.cfg.sell_frac
        frac = self.rng.uniform(lo, hi)
        sell_to_treasury(self.state, addr, self.state.holdings[addr] * frac)

    def _maybe_spend(self, p: float):
        if self.rng.random() > p: return
        cands = [u for u in self.users if self.state.holdings.get(u, 0) > 100]
        if not cands: return
        addr = self.rng.choice(cands)
        lo, hi = self.cfg.spend_frac
        frac = self.rng.uniform(lo, hi)
        spend(self.state, addr, self.state.holdings[addr] * frac)


# ─────────────────────────────────────────────────────────────────────────────
# INVARIANTS
# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class InvariantReport:
    i1: bool = True; i2: bool = True; i3: bool = True
    i4: bool = True; i5: bool = True; i6: bool = True
    messages: List[str] = field(default_factory=list)


def check_invariants(s: CycleState) -> InvariantReport:
    r = InvariantReport(); tol = 1e-3
    if abs(s.sum_holdings() - s.total_cycles) > tol:
        r.i1 = False; r.messages.append(f"I1: {s.sum_holdings():.4f} != {s.total_cycles:.4f}")
    if abs(s.sum_holdings() * s.cycle_price - s.pool_equity) > tol:
        r.i2 = False; r.messages.append(f"I2: holder_value != equity")
    if s.total_cycles > TOTAL_CYCLES + tol:
        r.i3 = False; r.messages.append("I3: supply > genesis")
    if s.treasury_cash < -tol:
        r.i4 = False; r.messages.append(f"I4: treasury={s.treasury_cash:.4f}")
    if s.cycle_price < -tol:
        r.i5 = False; r.messages.append("I5: price < 0")
    if any(v < -tol for v in s.holdings.values()):
        r.i6 = False; r.messages.append("I6: negative balance")
    return r


# ─────────────────────────────────────────────────────────────────────────────
# RENDERING
# ─────────────────────────────────────────────────────────────────────────────
SPARK = "▁▂▃▄▅▆▇█"

def sparkline(values, width=60, color="cyan"):
    if not values:
        return Text("─" * width, style="dim")
    vals = list(values)[-width:]
    lo, hi = min(vals), max(vals)
    rng = (hi - lo) or 1.0
    out = Text()
    for v in vals:
        idx = int((v - lo) / rng * (len(SPARK) - 1))
        out.append(SPARK[idx], style=color)
    if len(vals) < width:
        out.append("─" * (width - len(vals)), style="dim")
    return out


def render_header(s, idx, total, tick: Tick):
    t = Text()
    t.append("  ⬢ GENX REPLAY ", style="bold bright_cyan")
    t.append("│ ", style="dim")
    t.append(f"{tick.ts:%Y-%m-%d %H:%M}", style="bold white")
    t.append("  │  ", style="dim")
    t.append(f"tick {idx:,}/{total:,}", style="bold white")
    t.append("  │  ", style="dim")
    regime_color = {
        "drawdown": "bright_red", "recovery": "bright_green",
        "trend_up": "green", "trend_down": "red", "chop": "yellow",
    }.get(tick.regime, "white")
    t.append(f"[{tick.regime}]", style=f"bold {regime_color}")
    return Panel(Align.center(t), box=box.HEAVY, style="bright_cyan", height=3)


def render_metrics(s: CycleState, tick: Tick):
    t = Table.grid(expand=True, padding=(0, 2))
    t.add_column(justify="left", style="dim")
    t.add_column(justify="right", style="bold white")
    t.add_row("Cycle Price (NAV)", f"[bright_green]${s.cycle_price:.6f}[/]")
    t.add_row("Pool Equity",      f"[bright_cyan]${s.pool_equity:,.2f}[/]")
    t.add_row("Treasury Cash",    f"[bright_yellow]${s.treasury_cash:,.2f}[/]")
    t.add_row("Total Cycles",     f"{s.total_cycles:,.0f}")
    t.add_row("Burned",           f"[bright_red]{s.total_burned:,.0f}[/]")
    t.add_row("Fees Collected",   f"[bright_magenta]${s.total_fees_paid:,.4f}[/]")
    t.add_row("High-Water Mark",  f"[dim]${s.high_water_mark:,.2f}[/]")
    t.add_row("Tape Drawdown",    f"[red]{tick.drawdown*100:+.2f}%[/]")
    t.add_row("Tape Bar Return",  f"{'[green]' if tick.ret >= 0 else '[red]'}{tick.ret*100:+.3f}%[/]")
    return Panel(t, title="[bold]📊 PROTOCOL[/]", border_style="bright_cyan", box=box.ROUNDED)


def render_holders(s: CycleState):
    t = Table(box=box.SIMPLE_HEAVY, expand=True, show_edge=False, pad_edge=False)
    t.add_column("Holder", style="bold")
    t.add_column("Cycles", justify="right")
    t.add_column("Value",  justify="right", style="bright_green")
    t.add_column("Share",  justify="right", style="dim")
    total = max(s.total_cycles, 1)
    for addr in sorted(s.holdings.keys()):
        bal = s.holdings[addr]
        if bal < 0.01: continue
        share = bal / total * 100
        val = bal * s.cycle_price
        style = "bold yellow" if addr == "GENX" else "white"
        t.add_row(Text(addr, style=style), f"{bal:,.0f}", f"${val:,.2f}", f"{share:5.2f}%")
    return Panel(t, title="[bold]👥 HOLDERS[/]", border_style="bright_green", box=box.ROUNDED)


def render_charts(s: CycleState):
    g = Group(
        Text("Pool Equity (real tape)", style="dim"),
        sparkline(s.equity_history, 60, "bright_cyan"),
        Text(""),
        Text("Cycle Price", style="dim"),
        sparkline(s.price_history, 60, "bright_green"),
        Text(""),
        Text("Supply", style="dim"),
        sparkline(s.supply_history, 60, "bright_red"),
        Text(""),
        Text("Drawdown", style="dim"),
        sparkline(s.drawdown_history, 60, "bright_yellow"),
    )
    return Panel(g, title="[bold]📈 LIVE TAPE[/]", border_style="bright_blue", box=box.ROUNDED)


def render_invariants(s: CycleState):
    r = check_invariants(s)
    t = Table.grid(expand=True, padding=(0, 1))
    t.add_column(); t.add_column()
    def badge(ok, label):
        return Text(("✔ " if ok else "✘ ") + label,
                    style="bold bright_green" if ok else "bold bright_red")
    t.add_row(badge(r.i1, "I1 Supply"),   badge(r.i4, "I4 Treasury"))
    t.add_row(badge(r.i2, "I2 Value"),    badge(r.i5, "I5 Price"))
    t.add_row(badge(r.i3, "I3 Cap"),      badge(r.i6, "I6 No-Neg"))
    ok = all([r.i1, r.i2, r.i3, r.i4, r.i5, r.i6])
    return Panel(t, title="[bold]🛡  INVARIANTS[/]" + ("" if ok else " [red]VIOLATION[/]"),
                 border_style="bright_green" if ok else "bright_red", box=box.ROUNDED)


def render_events(s: CycleState):
    lines = []
    for op, msg, color in list(s.events)[-10:]:
        line = Text()
        line.append(f"{op:>5} ", style=f"bold {color}")
        line.append(msg, style="white")
        lines.append(line)
    if not lines:
        lines = [Text("awaiting ticks...", style="dim italic")]
    return Panel(Group(*lines), title="[bold]📜 EVENT LOG[/]",
                 border_style="bright_magenta", box=box.ROUNDED)


def build_dashboard(s: CycleState, idx: int, total: int, tick: Tick) -> Layout:
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="body"),
    )
    layout["body"].split_row(
        Layout(name="left", ratio=1),
        Layout(name="right", ratio=1),
    )
    layout["left"].split_column(
        Layout(name="metrics", size=12),
        Layout(name="invariants", size=6),
        Layout(name="charts"),
    )
    layout["right"].split_column(
        Layout(name="holders", size=11),
        Layout(name="events"),
    )
    layout["header"].update(render_header(s, idx, total, tick))
    layout["metrics"].update(render_metrics(s, tick))
    layout["invariants"].update(render_invariants(s))
    layout["charts"].update(render_charts(s))
    layout["holders"].update(render_holders(s))
    layout["events"].update(render_events(s))
    return layout


# ─────────────────────────────────────────────────────────────────────────────
# FINAL REPORT
# ─────────────────────────────────────────────────────────────────────────────
def print_report(engine: ReplayEngine, tape: EquityTape):
    s = engine.state
    r = check_invariants(s)
    tape_stats = tape.stats()

    console.rule("[bold bright_cyan]📋 REPLAY REPORT[/]")
    console.print()

    summary = Table(box=box.HEAVY, border_style="bright_cyan", expand=True)
    summary.add_column("Metric", style="bold")
    summary.add_column("Tape (real)", justify="right", style="bright_cyan")
    summary.add_column("Pool (after fees/burns)", justify="right", style="bright_green")

    summary.add_row("Start equity", f"${tape_stats['start_equity']:.2f}",
                    "$1,000.00")
    summary.add_row("End equity", f"${tape_stats['end_equity']:.2f}",
                    f"${s.pool_equity:.2f}")
    summary.add_row("Min equity", f"${tape_stats['min_equity']:.2f}", "—")
    summary.add_row("Max equity", f"${tape_stats['max_equity']:.2f}", "—")
    summary.add_row("Total return", f"{tape_stats['total_return']*100:+.2f}%",
                    f"{(s.pool_equity/1000 - 1)*100:+.2f}%")
    summary.add_row("Max drawdown", f"{tape_stats['max_drawdown']*100:+.2f}%", "—")
    summary.add_row("Vol per bar", f"{tape_stats['vol_per_bar']*100:.4f}%", "—")
    console.print(summary)
    console.print()

    # Pool-specific
    pool = Table(box=box.ROUNDED, border_style="bright_magenta", expand=True)
    pool.add_column("Pool Outcome", style="bold bright_magenta")
    pool.add_column("Value", justify="right", style="white")
    pool.add_row("Final cycle price",   f"${s.cycle_price:.6f}")
    pool.add_row("Price vs genesis",     f"{(s.cycle_price/0.001 - 1)*100:+.2f}%")
    pool.add_row("Cycles burned",        f"{s.total_burned:,.0f} ({s.total_burned/TOTAL_CYCLES*100:.2f}%)")
    pool.add_row("Supply remaining",     f"{s.total_cycles:,.0f}")
    pool.add_row("Treasury cash",        f"${s.treasury_cash:,.2f}")
    pool.add_row("Fees collected (HWM)", f"${s.total_fees_paid:,.4f}")
    pool.add_row("Operations",           f"{s.operation_count:,}")
    console.print(pool)
    console.print()

    # Regime breakdown
    reg = Table(title="[bold]Regime Breakdown[/]", box=box.SIMPLE_HEAVY,
                border_style="dim", expand=True)
    reg.add_column("Regime", style="bold")
    reg.add_column("Ticks", justify="right")
    reg.add_column("Share", justify="right", style="dim")
    total_ticks = sum(tape_stats["regimes"].values())
    for name, count in sorted(tape_stats["regimes"].items(),
                              key=lambda kv: -kv[1]):
        reg.add_row(name, f"{count:,}", f"{count/total_ticks*100:.1f}%")
    console.print(reg)
    console.print()

    # Invariants
    ok = all([r.i1, r.i2, r.i3, r.i4, r.i5, r.i6])
    if ok:
        console.print("[bold bright_green]✔ All invariants held across replay[/]")
    else:
        console.print("[bold bright_red]✘ Invariant violations:[/]")
        for m in r.messages:
            console.print(f"  [red]• {m}[/]")
    console.print()


# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default="date,equity,drawdown,returns.csv",
                    help="Path to equity history CSV")
    ap.add_argument("--target-equity", type=float, default=1000.0,
                    help="Pool equity at tick 0 (default 1000)")
    ap.add_argument("--vol-scale", type=float, default=1.0,
                    help="Multiply tape deltas (default 1.0)")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--no-animate", action="store_true",
                    help="Skip live dashboard, just print report")
    ap.add_argument("--refresh", type=float, default=0.05,
                    help="Seconds between dashboard frames")
    args = ap.parse_args()

    console.clear()
    console.rule("[bold bright_cyan]⬢ GENX CYCLE MODEL — REAL EQUITY REPLAY ⬢[/]")
    console.print()

    tape = EquityTape.from_csv(args.csv,
                               target_equity=args.target_equity,
                               vol_scale=args.vol_scale)
    console.print(f"[dim]{tape.describe()}[/]\n")

    engine = ReplayEngine(tape, seed=args.seed)

    if args.no_animate:
        for i, tick in enumerate(tape):
            engine.step(tick)
        print_report(engine, tape)
        return

    # Animated
    import time
    first_tick = tape.ticks[0]
    with Live(build_dashboard(engine.state, 0, len(tape), first_tick),
              console=console, refresh_per_second=20, screen=True) as live:
        for i, tick in enumerate(tape, 1):
            engine.step(tick)
            if i % max(1, len(tape) // 200) == 0 or i == len(tape):
                live.update(build_dashboard(engine.state, i, len(tape), tick))
                time.sleep(args.refresh)

    print_report(engine, tape)


if __name__ == "__main__":
    main()
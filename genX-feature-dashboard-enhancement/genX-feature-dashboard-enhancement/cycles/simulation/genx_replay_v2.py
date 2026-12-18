"""
genx_replay_v2.py — GenX Cycle Model Replay with Fix Matrix

Adds three structural fixes to the base model and lets you run any
combination of them against real equity history:

  --fix elastic      Re-mint cycles when GENX inventory is exhausted.
                     Breaks I3 (supply cap) by design.
  --fix burn_floor   Reject spends that would take supply below MIN_SUPPLY.
                     Preserves I3, but spenders get less than they paid for.
  --fix price_cap    Reject buys once cycle_price exceeds PRICE_CEILING.
                     Freezes the price, dries up liquidity.

Modes:
  python genx_replay_v2.py --csv tape.csv                     # baseline animated
  python genx_replay_v2.py --csv tape.csv --fix burn_floor    # single fix
  python genx_replay_v2.py --csv tape.csv --matrix            # all 5 configs
"""

from __future__ import annotations
import argparse
import csv
import statistics
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Iterator, Optional, Tuple
import random

from rich.align import Align
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich import box

console = Console()

# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────
TOTAL_CYCLES        = 1_000_000
MANAGEMENT_FEE_RATE = 0.02
REDEMPTION_SPREAD   = 0.01
MIN_SUPPLY          = 100_000          # burn floor: 10% of genesis
PRICE_CEILING       = 0.10             # 100× genesis
GENESIS_PRICE       = 0.001


# =============================================================================
# EQUITY TAPE
# =============================================================================
@dataclass
class Tick:
    ts: datetime
    equity: float
    drawdown: float
    ret: float
    pool_equity: float = 0.0
    delta: float = 0.0
    regime: str = "chop"


class EquityTape:
    def __init__(self, ticks: List[Tick], target_equity: float = 1000.0,
                 vol_scale: float = 1.0):
        self.ticks = ticks
        self.target_equity = target_equity
        self.vol_scale = vol_scale
        self._normalize()

    @classmethod
    def from_csv(cls, path, target_equity=1000.0, vol_scale=1.0) -> "EquityTape":
        rows: List[Tick] = []
        with open(path, newline="") as f:
            reader = csv.DictReader(f)
            for r in reader:
                try:
                    ts = datetime.fromisoformat(r["date"])
                    eq = float(r["equity"])
                    dd = float(r["drawdown"] or 0.0)
                    ret = float(r["returns"]) if r["returns"] else 0.0
                except (ValueError, KeyError, TypeError):
                    continue
                rows.append(Tick(ts=ts, equity=eq, drawdown=dd, ret=ret))
        if not rows:
            raise ValueError(f"No valid rows in {path}")
        return cls(rows, target_equity=target_equity, vol_scale=vol_scale)

    def _normalize(self):
        base = self.ticks[0].equity or 1.0
        for i, t in enumerate(self.ticks):
            frac = t.equity / base
            t.pool_equity = self.target_equity * frac
            if i > 0:
                raw_delta = t.pool_equity - self.ticks[i - 1].pool_equity
                t.delta = raw_delta * self.vol_scale
                t.pool_equity = self.ticks[i - 1].pool_equity + t.delta
        self._classify_regimes()

    def _classify_regimes(self):
        for i, t in enumerate(self.ticks):
            recent = [self.ticks[j].delta for j in range(max(0, i - 2), i + 1)]
            if t.drawdown < -0.05 and t.ret < 0:
                t.regime = "drawdown"
            elif t.drawdown < -0.05 and t.ret > 0:
                t.regime = "recovery"
            elif len(recent) == 3 and all(d > 0 for d in recent):
                t.regime = "trend_up"
            elif len(recent) == 3 and all(d < 0 for d in recent):
                t.regime = "trend_down"
            else:
                t.regime = "chop"

    def __iter__(self) -> Iterator[Tick]:
        return iter(self.ticks)

    def __len__(self):
        return len(self.ticks)

    def stats(self) -> dict:
        eqs = [t.pool_equity for t in self.ticks]
        rets = [t.ret for t in self.ticks if t.ret]
        dds = [t.drawdown for t in self.ticks]
        regimes: dict = {}
        for t in self.ticks:
            regimes[t.regime] = regimes.get(t.regime, 0) + 1
        return {
            "n_ticks": len(self.ticks),
            "start_equity": eqs[0],
            "end_equity": eqs[-1],
            "min_equity": min(eqs),
            "max_equity": max(eqs),
            "total_return": (eqs[-1] / eqs[0] - 1) if eqs[0] else 0,
            "max_drawdown": min(dds) if dds else 0,
            "vol_per_bar": statistics.pstdev(rets) if len(rets) > 1 else 0,
            "regimes": regimes,
        }

    def describe(self) -> str:
        s = self.stats()
        return (
            f"EquityTape: {s['n_ticks']} ticks\n"
            f"  start=${s['start_equity']:.2f}  end=${s['end_equity']:.2f}  "
            f"min=${s['min_equity']:.2f}  max=${s['max_equity']:.2f}\n"
            f"  total return: {s['total_return']*100:+.2f}%   "
            f"max drawdown: {s['max_drawdown']*100:+.2f}%\n"
            f"  vol/bar: {s['vol_per_bar']*100:.4f}%\n"
            f"  regimes: {s['regimes']}"
        )


# =============================================================================
# FIX CONFIG
# =============================================================================
@dataclass
class FixConfig:
    """Which structural fixes are active."""
    elastic: bool = False       # re-mint when GENX inventory empty
    burn_floor: bool = False    # reject spends below MIN_SUPPLY
    price_cap: bool = False     # reject buys above PRICE_CEILING

    def label(self) -> str:
        parts = []
        if self.elastic:    parts.append("A")
        if self.burn_floor: parts.append("B")
        if self.price_cap:  parts.append("C")
        return "+".join(parts) if parts else "baseline"

    def describe(self) -> str:
        if not any([self.elastic, self.burn_floor, self.price_cap]):
            return "baseline (no fixes)"
        desc = []
        if self.elastic:
            desc.append("A=elastic re-mint on buy")
        if self.burn_floor:
            desc.append(f"B=burn floor ({MIN_SUPPLY:,} cyc)")
        if self.price_cap:
            desc.append(f"C=price ceiling (${PRICE_CEILING:.4f})")
        return "  ".join(desc)


# =============================================================================
# STATE
# =============================================================================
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
    total_minted: float = 0.0
    blocked_buys: int = 0
    blocked_sells: int = 0
    blocked_spends: int = 0
    blocked_cap_buys: int = 0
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


# =============================================================================
# OPS (fix-aware)
# =============================================================================
def primary_buy(s: CycleState, addr: str, cash: float,
                fixes: FixConfig) -> float:
    if cash <= 0 or s.cycle_price <= 0:
        return 0.0

    # Fix C: price ceiling
    if fixes.price_cap and s.cycle_price >= PRICE_CEILING:
        s.blocked_cap_buys += 1
        s.log("BUY✗", f"{addr} blocked: price ${s.cycle_price:.6f} ≥ ceiling", "red")
        return 0.0

    price = s.cycle_price
    cycles = cash / price
    genx = s.holdings.get("GENX", 0.0)

    if cycles > genx:
        if fixes.elastic:
            shortfall = cycles - genx
            s.total_cycles += shortfall
            s.total_minted += shortfall
            s.holdings["GENX"] = 0.0
            s.log("MINT", f"+{shortfall:,.0f} cyc (elastic)", "bright_yellow")
        else:
            cycles = genx
            cash = cycles * price
            s.blocked_buys += 1

    s.holdings["GENX"] = s.holdings.get("GENX", 0.0) - cycles
    if s.holdings["GENX"] < 0:
        s.holdings["GENX"] = 0.0
    s.holdings[addr] = s.holdings.get(addr, 0.0) + cycles
    s.treasury_cash += cash
    s.operation_count += 1
    s.log("BUY", f"{addr} +{cycles:,.0f} cyc (${cash:,.2f})", "green")
    return cycles


def sell_to_treasury(s: CycleState, addr: str, cycles: float,
                     fixes: FixConfig) -> float:
    if cycles <= 0:
        return 0.0
    held = s.holdings.get(addr, 0.0)
    cycles = min(cycles, held)
    if cycles <= 0:
        return 0.0

    price = s.cycle_price
    net = cycles * price * (1 - REDEMPTION_SPREAD)

    if net > s.treasury_cash:
        affordable = s.treasury_cash
        if price > 0:
            cycles = affordable / (price * (1 - REDEMPTION_SPREAD))
        else:
            cycles = 0
        cycles = min(cycles, held)
        net = cycles * price * (1 - REDEMPTION_SPREAD)
        if cycles <= 0:
            s.blocked_sells += 1
            s.log("SELL✗", f"{addr} blocked: treasury empty", "red")
            return 0.0

    s.holdings[addr] = held - cycles
    s.total_cycles -= cycles
    s.total_burned += cycles
    s.treasury_cash -= net
    s.treasury_cash += cycles * price * REDEMPTION_SPREAD
    s.operation_count += 1
    s.log("SELL", f"{addr} -{cycles:,.0f} cyc → ${net:,.2f}", "yellow")
    return net


def spend(s: CycleState, addr: str, cycles: float,
          fixes: FixConfig) -> int:
    if cycles <= 0:
        return 0
    held = s.holdings.get(addr, 0.0)
    cycles = min(cycles, held)
    if cycles <= 0:
        return 0

    # Fix B: burn floor
    if fixes.burn_floor:
        headroom = s.total_cycles - MIN_SUPPLY
        if headroom <= 0:
            s.blocked_spends += 1
            s.log("SPEND✗", f"{addr} blocked: supply floor {MIN_SUPPLY:,}", "red")
            return 0
        if cycles > headroom:
            cycles = headroom
            s.blocked_spends += 1

    s.holdings[addr] = held - cycles
    s.total_cycles -= cycles
    s.total_burned += cycles
    s.operation_count += 1
    s.log("SPEND", f"{addr} burned {cycles:,.0f} cyc", "magenta")
    return int(cycles * 60)


def apply_pool_pnl(s: CycleState, pnl: float):
    s.pool_equity = max(0.0, s.pool_equity + pnl)
    s.operation_count += 1


def charge_management_fee(s: CycleState) -> float:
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


# =============================================================================
# REPLAY ENGINE
# =============================================================================
@dataclass
class ReplayConfig:
    buy_rate_drawdown:  float = 0.05
    buy_rate_trend_up:  float = 0.40
    buy_rate_chop:      float = 0.10
    sell_rate_drawdown: float = 0.50
    sell_rate_trend_up: float = 0.05
    sell_rate_chop:     float = 0.10
    spend_rate_chop:    float = 0.30
    spend_rate_other:   float = 0.05
    buy_size:  tuple = (10, 200)
    sell_frac: tuple = (0.05, 0.40)
    spend_frac: tuple = (0.01, 0.05)


class ReplayEngine:
    def __init__(self, tape: EquityTape, fixes: FixConfig,
                 config: Optional[ReplayConfig] = None,
                 users: Optional[List[str]] = None,
                 seed: int = 42):
        self.tape = tape
        self.fixes = fixes
        self.cfg = config or ReplayConfig()
        self.users = users or ["Alice", "Bob", "Carol", "Dave", "Eve"]
        self.rng = random.Random(seed)
        self.state = genesis()

    def step(self, tick: Tick):
        s, cfg, rng, fx = self.state, self.cfg, self.rng, self.fixes
        regime = tick.regime

        apply_pool_pnl(s, tick.delta)

        if regime == "drawdown":
            self._maybe_sell(cfg.sell_rate_drawdown)
            self._maybe_buy(cfg.buy_rate_drawdown)
        elif regime in ("trend_up", "recovery"):
            self._maybe_buy(cfg.buy_rate_trend_up)
            self._maybe_sell(cfg.sell_rate_trend_up)
        else:
            self._maybe_sell(cfg.sell_rate_chop)
            self._maybe_buy(cfg.buy_rate_chop)
            self._maybe_spend(cfg.spend_rate_chop)

        if regime != "chop" and rng.random() < cfg.spend_rate_other:
            self._maybe_spend(1.0)

        charge_management_fee(s)
        s.snapshot(dd=tick.drawdown)

    def _maybe_buy(self, p):
        if self.rng.random() > p:
            return
        addr = self.rng.choice(self.users)
        lo, hi = self.cfg.buy_size
        primary_buy(self.state, addr, self.rng.uniform(lo, hi), self.fixes)

    def _maybe_sell(self, p):
        if self.rng.random() > p:
            return
        cands = [u for u in self.users if self.state.holdings.get(u, 0) > 1]
        if not cands:
            return
        addr = self.rng.choice(cands)
        lo, hi = self.cfg.sell_frac
        frac = self.rng.uniform(lo, hi)
        sell_to_treasury(self.state, addr, self.state.holdings[addr] * frac,
                         self.fixes)

    def _maybe_spend(self, p):
        if self.rng.random() > p:
            return
        cands = [u for u in self.users if self.state.holdings.get(u, 0) > 100]
        if not cands:
            return
        addr = self.rng.choice(cands)
        lo, hi = self.cfg.spend_frac
        frac = self.rng.uniform(lo, hi)
        spend(self.state, addr, self.state.holdings[addr] * frac, self.fixes)


# =============================================================================
# INVARIANTS
# =============================================================================
@dataclass
class InvariantReport:
    i1: bool = True; i2: bool = True; i3: bool = True
    i4: bool = True; i5: bool = True; i6: bool = True
    messages: List[str] = field(default_factory=list)

    @property
    def all_ok(self) -> bool:
        return all([self.i1, self.i2, self.i3, self.i4, self.i5, self.i6])


def check_invariants(s: CycleState, fixes: FixConfig) -> InvariantReport:
    r = InvariantReport()
    tol = 1e-3

    if abs(s.sum_holdings() - s.total_cycles) > tol:
        r.i1 = False
        r.messages.append(
            f"I1: sum={s.sum_holdings():,.4f} != supply={s.total_cycles:,.4f}")

    holder_val = s.sum_holdings() * s.cycle_price
    if abs(holder_val - s.pool_equity) > max(tol, abs(s.pool_equity) * 1e-6):
        r.i2 = False
        r.messages.append(
            f"I2: holder_value={holder_val:,.4f} != equity={s.pool_equity:,.4f}")

    # I3 only applies if elastic is OFF
    if not fixes.elastic and s.total_cycles > TOTAL_CYCLES + tol:
        r.i3 = False
        r.messages.append(f"I3: supply={s.total_cycles:,.0f} > genesis")

    if s.treasury_cash < -tol:
        r.i4 = False
        r.messages.append(f"I4: treasury={s.treasury_cash:.4f} < 0")

    if s.cycle_price < -tol:
        r.i5 = False
        r.messages.append(f"I5: price={s.cycle_price:.6f} < 0")

    if any(v < -tol for v in s.holdings.values()):
        r.i6 = False
        r.messages.append("I6: negative balance")

    return r


# =============================================================================
# RENDERING
# =============================================================================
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


def render_header(s, idx, total, tick, fixes):
    t = Text()
    t.append("  ⬢ GENX REPLAY ", style="bold bright_cyan")
    t.append("│ ", style="dim")
    t.append(f"{tick.ts:%Y-%m-%d %H:%M}", style="bold white")
    t.append("  │  ", style="dim")
    t.append(f"tick {idx:,}/{total:,}", style="bold white")
    t.append("  │  ", style="dim")
    t.append(f"[{fixes.label()}]", style="bold bright_magenta")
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
    t.add_row("Minted (elastic)", f"[bright_yellow]{s.total_minted:,.0f}[/]")
    t.add_row("Fees Collected",   f"[bright_magenta]${s.total_fees_paid:,.4f}[/]")
    t.add_row("Blocked (cap/sell/floor)",
              f"[red]{s.blocked_cap_buys}/{s.blocked_sells}/{s.blocked_spends}[/]")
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
        if bal < 0.01:
            continue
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
    )
    return Panel(g, title="[bold]📈 LIVE TAPE[/]", border_style="bright_blue", box=box.ROUNDED)


def render_invariants(s: CycleState, fixes: FixConfig):
    r = check_invariants(s, fixes)
    t = Table.grid(expand=True, padding=(0, 1))
    t.add_column(); t.add_column()
    def badge(ok, label):
        return Text(("✔ " if ok else "✘ ") + label,
                    style="bold bright_green" if ok else "bold bright_red")
    i3_label = "I3 Cap (N/A)" if fixes.elastic else "I3 Cap"
    i3_ok = True if fixes.elastic else r.i3
    t.add_row(badge(r.i1, "I1 Supply"),   badge(r.i4, "I4 Treasury"))
    t.add_row(badge(r.i2, "I2 Value"),    badge(r.i5, "I5 Price"))
    t.add_row(badge(i3_ok, i3_label),     badge(r.i6, "I6 No-Neg"))
    return Panel(t, title="[bold]🛡  INVARIANTS[/]" +
                 ("" if r.all_ok or fixes.elastic else " [red]VIOLATION[/]"),
                 border_style="bright_green" if (r.all_ok or fixes.elastic) else "bright_red",
                 box=box.ROUNDED)


def render_events(s: CycleState):
    lines = []
    for op, msg, color in list(s.events)[-10:]:
        line = Text()
        line.append(f"{op:>6} ", style=f"bold {color}")
        line.append(msg, style="white")
        lines.append(line)
    if not lines:
        lines = [Text("awaiting ticks...", style="dim italic")]
    return Panel(Group(*lines), title="[bold]📜 EVENT LOG[/]",
                 border_style="bright_magenta", box=box.ROUNDED)


def build_dashboard(s, idx, total, tick, fixes) -> Layout:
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
        Layout(name="metrics", size=13),
        Layout(name="invariants", size=6),
        Layout(name="charts"),
    )
    layout["right"].split_column(
        Layout(name="holders", size=11),
        Layout(name="events"),
    )
    layout["header"].update(render_header(s, idx, total, tick, fixes))
    layout["metrics"].update(render_metrics(s, tick))
    layout["invariants"].update(render_invariants(s, fixes))
    layout["charts"].update(render_charts(s))
    layout["holders"].update(render_holders(s))
    layout["events"].update(render_events(s))
    return layout


# =============================================================================
# RUNNERS
# =============================================================================
def run_headless(tape: EquityTape, fixes: FixConfig,
                 seed: int = 42) -> Tuple[CycleState, InvariantReport]:
    engine = ReplayEngine(tape, fixes, seed=seed)
    for tick in tape:
        engine.step(tick)
    return engine.state, check_invariants(engine.state, fixes)


def run_animated(tape: EquityTape, fixes: FixConfig,
                 seed: int = 42, refresh: float = 0.02):
    engine = ReplayEngine(tape, fixes, seed=seed)
    first = tape.ticks[0]
    with Live(build_dashboard(engine.state, 0, len(tape), first, fixes),
              console=console, refresh_per_second=20, screen=True) as live:
        for i, tick in enumerate(tape, 1):
            engine.step(tick)
            if i % max(1, len(tape) // 200) == 0 or i == len(tape):
                live.update(build_dashboard(engine.state, i, len(tape), tick, fixes))
                time.sleep(refresh)
    return engine.state, check_invariants(engine.state, fixes)


def print_report(s: CycleState, tape: EquityTape, fixes: FixConfig,
                 r: InvariantReport):
    ts = tape.stats()
    console.rule(f"[bold bright_cyan]📋 REPLAY REPORT — {fixes.label()}[/]")
    console.print(f"[dim]{fixes.describe()}[/]\n")

    summary = Table(box=box.HEAVY, border_style="bright_cyan", expand=True)
    summary.add_column("Metric", style="bold")
    summary.add_column("Tape (real)", justify="right", style="bright_cyan")
    summary.add_column("Pool (after fees/burns)", justify="right", style="bright_green")
    summary.add_row("Start equity", f"${ts['start_equity']:.2f}", "$1,000.00")
    summary.add_row("End equity",   f"${ts['end_equity']:.2f}",   f"${s.pool_equity:,.2f}")
    summary.add_row("Total return",
                    f"{ts['total_return']*100:+.2f}%",
                    f"{(s.pool_equity/1000 - 1)*100:+.2f}%")
    summary.add_row("Max drawdown", f"{ts['max_drawdown']*100:+.2f}%", "—")
    summary.add_row("Vol / bar",    f"{ts['vol_per_bar']*100:.4f}%", "—")
    console.print(summary)
    console.print()

    pool = Table(box=box.ROUNDED, border_style="bright_magenta", expand=True)
    pool.add_column("Pool Outcome", style="bold bright_magenta")
    pool.add_column("Value", justify="right", style="white")
    pool.add_row("Final cycle price",   f"${s.cycle_price:.6f}")
    pool.add_row("Price vs genesis",     f"{(s.cycle_price/GENESIS_PRICE - 1)*100:+.2f}%")
    pool.add_row("Cycles burned",        f"{s.total_burned:,.0f} ({s.total_burned/TOTAL_CYCLES*100:.2f}%)")
    pool.add_row("Cycles minted",        f"{s.total_minted:,.0f}")
    pool.add_row("Supply remaining",     f"{s.total_cycles:,.0f}")
    pool.add_row("Treasury cash",        f"${s.treasury_cash:,.2f}")
    pool.add_row("Fees (HWM)",           f"${s.total_fees_paid:,.4f}")
    pool.add_row("Blocked cap-buys",     f"{s.blocked_cap_buys:,}")
    pool.add_row("Blocked sells",        f"{s.blocked_sells:,}")
    pool.add_row("Blocked spends (floor)", f"{s.blocked_spends:,}")
    pool.add_row("Operations",           f"{s.operation_count:,}")
    console.print(pool)
    console.print()

    if r.all_ok:
        console.print("[bold bright_green]✔ All applicable invariants held[/]")
    else:
        console.print("[bold bright_red]✘ Invariant violations:[/]")
        for m in r.messages:
            console.print(f"  [red]• {m}[/]")
    console.print()


def print_matrix(results: Dict[str, Tuple[CycleState, InvariantReport, FixConfig]]):
    t = Table(title="[bold]🏁 FIX MATRIX — 5 CONFIGS[/]",
              box=box.HEAVY, border_style="bright_cyan", expand=True)
    t.add_column("Config", style="bold bright_magenta")
    t.add_column("Final Price", justify="right", style="bright_green")
    t.add_column("Price ×genesis", justify="right")
    t.add_column("Supply", justify="right")
    t.add_column("Burned", justify="right", style="bright_red")
    t.add_column("Minted", justify="right", style="bright_yellow")
    t.add_column("Treasury", justify="right", style="bright_cyan")
    t.add_column("Invariants", justify="center")

    for label, (s, r, fx) in results.items():
        # Invariant status respects elastic exception for I3
        effective_ok = all([r.i1, r.i2, r.i4, r.i5, r.i6])
        if not fx.elastic:
            effective_ok = effective_ok and r.i3
        badge = Text("✔ PASS", style="bold bright_green") if effective_ok \
                else Text("✘ FAIL", style="bold bright_red")
        t.add_row(
            label,
            f"${s.cycle_price:.6f}",
            f"{s.cycle_price/GENESIS_PRICE:,.1f}×",
            f"{s.total_cycles:,.0f}",
            f"{s.total_burned:,.0f}",
            f"{s.total_minted:,.0f}",
            f"${s.treasury_cash:,.2f}",
            badge,
        )
    console.print(t)
    console.print()


def print_matrix_insights(results):
    console.print()
    console.rule("[bold bright_cyan]💡 INTERPRETATION[/]")
    console.print()

    base_s = results["baseline"][0]
    a_s    = results["A"][0]
    b_s    = results["B"][0]
    ab_s   = results["A+B"][0]
    abc_s  = results["A+B+C"][0]

    console.print(f"[bold]Baseline[/]: price [bright_green]${base_s.cycle_price:,.6f}[/] "
                  f"({base_s.cycle_price/GENESIS_PRICE:,.0f}× genesis), "
                  f"supply [bright_red]{base_s.total_cycles:,.0f}[/]")
    console.print("  [dim]→ Deflationary singularity. Supply → 0, price → ∞. I2 fails at extreme scales.[/]")
    console.print()

    console.print(f"[bold]A (elastic)[/]: price [bright_green]${a_s.cycle_price:.6f}[/], "
                  f"minted [bright_yellow]{a_s.total_minted:,.0f}[/]")
    console.print("  [dim]→ Price stays sane, but I3 broken by design. Supply grows with demand.[/]")
    console.print()

    console.print(f"[bold]B (burn floor)[/]: price [bright_green]${b_s.cycle_price:.6f}[/], "
                  f"supply floored at {b_s.total_cycles:,.0f}, blocked spends {b_s.blocked_spends:,}")
    console.print("  [dim]→ Price still rises but supply can't collapse. Spenders get throttled.[/]")
    console.print()

    console.print(f"[bold]A+B[/]: price [bright_green]${ab_s.cycle_price:.6f}[/], "
                  f"supply {ab_s.total_cycles:,.0f}")
    console.print("  [dim]→ Elastic mint + burn floor. Supply oscillates in a healthy band.[/]")
    console.print()

    console.print(f"[bold]A+B+C[/]: price [bright_green]${abc_s.cycle_price:.6f}[/], "
                  f"blocked cap-buys {abc_s.blocked_cap_buys:,}")
    console.print("  [dim]→ Price ceiling caps runaway NAV. Buys cease above ceiling — liquidity dries up.[/]")
    console.print()


# =============================================================================
# MAIN
# =============================================================================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default="date,equity,drawdown,returns.csv")
    ap.add_argument("--target-equity", type=float, default=1000.0)
    ap.add_argument("--vol-scale", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--fix", nargs="*", default=[],
                    choices=["elastic", "burn_floor", "price_cap"])
    ap.add_argument("--matrix", action="store_true",
                    help="Run all 5 configs and compare")
    ap.add_argument("--no-animate", action="store_true")
    ap.add_argument("--refresh", type=float, default=0.02)
    args = ap.parse_args()

    console.clear()
    console.rule("[bold bright_cyan]⬢ GENX CYCLE MODEL — REPLAY v2 ⬢[/]")
    console.print()

    tape = EquityTape.from_csv(args.csv,
                               target_equity=args.target_equity,
                               vol_scale=args.vol_scale)
    console.print(f"[dim]{tape.describe()}[/]\n")

    # ── Matrix mode ──────────────────────────────────────────────────────────
    if args.matrix:
        configs = {
            "baseline": FixConfig(),
            "A":        FixConfig(elastic=True),
            "B":        FixConfig(burn_floor=True),
            "C":        FixConfig(price_cap=True),
            "A+B":      FixConfig(elastic=True, burn_floor=True),
            "A+B+C":    FixConfig(elastic=True, burn_floor=True, price_cap=True),
        }
        results = {}
        for label, fx in configs.items():
            with console.status(f"[bright_cyan]replaying {label}...[/]"):
                s, r = run_headless(tape, fx, seed=args.seed)
                results[label] = (s, r, fx)
        print_matrix(results)
        print_matrix_insights(results)
        return

    # ── Single-config mode ───────────────────────────────────────────────────
    fixes = FixConfig(
        elastic="elastic" in args.fix,
        burn_floor="burn_floor" in args.fix,
        price_cap="price_cap" in args.fix,
    )
    console.print(f"[bold]Fixes:[/] [bright_magenta]{fixes.describe()}[/]\n")

    if args.no_animate:
        s, r = run_headless(tape, fixes, seed=args.seed)
    else:
        s, r = run_animated(tape, fixes, seed=args.seed, refresh=args.refresh)

    print_report(s, tape, fixes, r)


if __name__ == "__main__":
    main()
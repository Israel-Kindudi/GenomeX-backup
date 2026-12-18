"""
genx_replay_v3.py — GenX Cycle Model with cash/position split,
target cash ratio, active rebalancing, and dual fees.

Design doc: see README_v3.md / conversation.
"""

from __future__ import annotations
import argparse
import random
import statistics
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple, Callable
import math

from rich.align import Align
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich import box

from equity_tape import EquityTape, Tick

console = Console()

# ════════════════════════════════════════════════════════════════════════════
# PARAMETERS
# ════════════════════════════════════════════════════════════════════════════
TOTAL_CYCLES            = 1_000_000
GENESIS_EQUITY          = 1_000.0
GENESIS_PRICE           = GENESIS_EQUITY / TOTAL_CYCLES   # 0.001

TARGET_CASH_RATIO       = 0.20
REBALANCE_BAND          = 0.05
REBALANCE_COST          = 0.0005       # 5 bps
MANAGEMENT_FEE_RATE     = 0.02
PERFORMANCE_FEE_RATE    = 0.20
REDEMPTION_SPREAD       = 0.01
SESSION_LENGTH_TICKS    = 288
RISK_FREE_RATE_ANNUAL   = 0.0

MIN_SUPPLY              = 100_000
MAX_SUPPLY_MULT         = 10
MAX_SUPPLY              = MAX_SUPPLY_MULT * TOTAL_CYCLES
PRICE_CEILING           = 0.10


# ════════════════════════════════════════════════════════════════════════════
# FIX CONFIG
# ════════════════════════════════════════════════════════════════════════════
@dataclass
class FixConfig:
    elastic: bool = False
    burn_floor: bool = False
    price_cap: bool = False

    def label(self) -> str:
        parts = []
        if self.elastic:    parts.append("A")
        if self.burn_floor: parts.append("B")
        if self.price_cap:  parts.append("C")
        return "+".join(parts) if parts else "base"


# ════════════════════════════════════════════════════════════════════════════
# STATE
# ════════════════════════════════════════════════════════════════════════════
@dataclass
class CycleState:
    total_cycles: float = float(TOTAL_CYCLES)
    holdings: Dict[str, float] = field(default_factory=dict)

    pool_cash: float = GENESIS_EQUITY
    pool_positions: float = 0.0
    treasury_cash: float = 0.0

    high_water_mark: float = GENESIS_EQUITY
    total_mgmt_fees: float = 0.0
    total_perf_fees: float = 0.0
    total_spreads: float = 0.0
    total_rebalance_costs: float = 0.0
    rebalance_count: int = 0

    total_burned: float = 0.0
    total_minted: float = 0.0
    blocked_buys: int = 0
    blocked_sells: int = 0
    blocked_spends: int = 0
    blocked_cap_buys: int = 0

    operation_count: int = 0

    price_history: deque = field(default_factory=lambda: deque(maxlen=300))
    supply_history: deque = field(default_factory=lambda: deque(maxlen=300))
    cash_ratio_history: deque = field(default_factory=lambda: deque(maxlen=300))
    equity_history: deque = field(default_factory=lambda: deque(maxlen=300))
    events: deque = field(default_factory=lambda: deque(maxlen=200))

    # ── Derived ──────────────────────────────────────────────────────────
    @property
    def pool_equity(self) -> float:
        return self.pool_cash + self.pool_positions

    @property
    def cycle_price(self) -> float:
        if self.total_cycles <= 0:
            return 0.0
        return self.pool_equity / self.total_cycles

    @property
    def cash_ratio(self) -> float:
        eq = self.pool_equity
        if eq <= 0:
            return 0.0
        return self.pool_cash / eq

    def holder_value(self, addr: str) -> float:
        return self.holdings.get(addr, 0.0) * self.cycle_price

    def sum_holdings(self) -> float:
        return sum(self.holdings.values())

    def snapshot(self):
        self.price_history.append(self.cycle_price)
        self.supply_history.append(self.total_cycles)
        self.cash_ratio_history.append(self.cash_ratio)
        self.equity_history.append(self.pool_equity)

    def log(self, op: str, msg: str, color: str = "white"):
        self.events.append((op, msg, color))


def genesis() -> CycleState:
    s = CycleState(holdings={"GENX": float(TOTAL_CYCLES)})
    s.snapshot()
    return s


# ════════════════════════════════════════════════════════════════════════════
# OPERATIONS
# ════════════════════════════════════════════════════════════════════════════
def apply_market_pnl(s: CycleState, tape_return: float):
    """Tape return applies only to invested capital."""
    if s.pool_positions <= 0:
        return
    pnl = s.pool_positions * tape_return
    s.pool_positions += pnl
    if s.pool_positions < 0:
        s.pool_positions = 0.0


def primary_buy(s: CycleState, addr: str, cash: float,
                fixes: FixConfig) -> float:
    if cash <= 0 or s.cycle_price <= 0:
        return 0.0

    if fixes.price_cap and s.cycle_price >= PRICE_CEILING:
        s.blocked_cap_buys += 1
        s.log("BUY✗", f"{addr} blocked: price ceiling", "red")
        return 0.0

    price = s.cycle_price
    cycles = cash / price
    genx = s.holdings.get("GENX", 0.0)

    if cycles > genx:
        if fixes.elastic:
            shortfall = cycles - genx
            if s.total_cycles + shortfall > MAX_SUPPLY:
                shortfall = max(0.0, MAX_SUPPLY - s.total_cycles)
                cycles = genx + shortfall
                cash = cycles * price
                s.log("BUY✗", f"{addr} capped at MAX_SUPPLY", "red")
            s.total_cycles += shortfall
            s.total_minted += shortfall
            s.holdings["GENX"] = 0.0
        else:
            cycles = genx
            cash = cycles * price
            s.blocked_buys += 1

    s.holdings["GENX"] = max(0.0, s.holdings.get("GENX", 0.0) - cycles)
    s.holdings[addr] = s.holdings.get(addr, 0.0) + cycles
    s.pool_cash += cash
    s.operation_count += 1
    s.log("BUY", f"{addr} +{cycles:,.0f} cyc (${cash:,.2f})", "green")
    return cycles


def sell_to_pool(s: CycleState, addr: str, cycles: float) -> float:
    """Holder redeems at NAV − spread. Cash drawn from pool_cash."""
    if cycles <= 0:
        return 0.0
    held = s.holdings.get(addr, 0.0)
    cycles = min(cycles, held)
    if cycles <= 0:
        return 0.0

    price = s.cycle_price
    gross = cycles * price
    spread = gross * REDEMPTION_SPREAD
    net = gross - spread

    if net > s.pool_cash:
        affordable = s.pool_cash
        cycles = affordable / (price * (1 - REDEMPTION_SPREAD)) if price > 0 else 0
        cycles = min(cycles, held)
        gross = cycles * price
        spread = gross * REDEMPTION_SPREAD
        net = gross - spread
        if cycles <= 0:
            s.blocked_sells += 1
            s.log("SELL✗", f"{addr} blocked: pool_cash=${s.pool_cash:.2f}", "red")
            return 0.0
        s.log("SELL", f"{addr} partial (cash-limited)", "yellow")

    s.holdings[addr] = held - cycles
    s.total_cycles -= cycles
    s.total_burned += cycles
    s.pool_cash -= net
    s.treasury_cash += spread
    s.total_spreads += spread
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

    if fixes.burn_floor:
        headroom = s.total_cycles - MIN_SUPPLY
        if headroom <= 0:
            s.blocked_spends += 1
            s.log("SPEND✗", f"{addr} blocked: floor", "red")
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


def rebalance(s: CycleState,
              tau: float = TARGET_CASH_RATIO,
              band: float = REBALANCE_BAND,
              cost_bps: float = REBALANCE_COST) -> float:
    """
    If cash_ratio is outside [tau−band, tau+band], trade toward tau.
    Returns cost paid.
    """
    if s.pool_equity <= 0:
        return 0.0

    ratio = s.cash_ratio
    if abs(ratio - tau) <= band:
        return 0.0

    target_cash = tau * s.pool_equity
    delta = target_cash - s.pool_cash

    trade_size = abs(delta)
    if trade_size < 1e-6:
        return 0.0

    cost = trade_size * cost_bps

    if delta > 0:
        # Need more cash → sell positions
        sell_amount = min(delta, s.pool_positions)
        if sell_amount <= 0:
            return 0.0
        cost = sell_amount * cost_bps
        s.pool_positions -= sell_amount
        s.pool_cash += sell_amount - cost
        # If cost > sell_amount (impossible at realistic bps) guard
        if s.pool_cash < 0:
            s.pool_positions += s.pool_cash  # absorb
            s.pool_cash = 0.0
        action = "SELL"
    else:
        # Too much cash → deploy
        deploy = min(-delta, s.pool_cash)
        if deploy <= 0:
            return 0.0
        cost = deploy * cost_bps
        s.pool_cash -= deploy + cost
        s.pool_positions += deploy
        if s.pool_cash < 0:
            s.pool_positions += s.pool_cash
            s.pool_cash = 0.0
        action = "BUY "

    s.total_rebalance_costs += cost
    s.rebalance_count += 1
    s.operation_count += 1
    s.log("REBAL", f"{action} ${trade_size:,.2f} → cost ${cost:,.4f}",
          "bright_blue")
    return cost


def charge_management_fee(s: CycleState) -> float:
    if s.pool_equity <= s.high_water_mark:
        return 0.0
    fee = (s.pool_equity - s.high_water_mark) * MANAGEMENT_FEE_RATE
    fee = min(fee, s.pool_cash)
    if fee <= 0:
        return 0.0
    s.pool_cash -= fee
    s.treasury_cash += fee
    s.high_water_mark = s.pool_equity
    s.total_mgmt_fees += fee
    s.operation_count += 1
    s.log("MGMT", f"fee ${fee:,.4f}", "cyan")
    return fee


def charge_performance_fee(s: CycleState) -> float:
    if s.pool_equity <= s.high_water_mark:
        return 0.0
    fee = (s.pool_equity - s.high_water_mark) * PERFORMANCE_FEE_RATE
    fee = min(fee, s.pool_cash)
    if fee <= 0:
        return 0.0
    s.pool_cash -= fee
    s.treasury_cash += fee
    s.high_water_mark = s.pool_equity
    s.total_perf_fees += fee
    s.operation_count += 1
    s.log("PERF", f"fee ${fee:,.4f}", "bright_magenta")
    return fee


# ════════════════════════════════════════════════════════════════════════════
# INVARIANTS
# ════════════════════════════════════════════════════════════════════════════
@dataclass
class InvariantReport:
    i1: bool = True; i2: bool = True; i3: bool = True
    i4: bool = True; i5: bool = True; i6: bool = True
    i7: bool = True; i8: bool = True; i9: bool = True
    messages: List[str] = field(default_factory=list)

    @property
    def hard_ok(self) -> bool:
        return all([self.i1, self.i2, self.i3, self.i4,
                    self.i5, self.i6, self.i7, self.i8])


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
            f"I2: holder={holder_val:,.4f} != equity={s.pool_equity:,.4f}")

    if not fixes.elastic and s.total_cycles > TOTAL_CYCLES + tol:
        r.i3 = False
        r.messages.append(f"I3: supply {s.total_cycles:,.0f} > genesis")

    if s.treasury_cash < -tol:
        r.i4 = False
        r.messages.append(f"I4: treasury={s.treasury_cash:.4f} < 0")

    if s.cycle_price < -tol:
        r.i5 = False
        r.messages.append(f"I5: price={s.cycle_price:.6f} < 0")

    if any(v < -tol for v in s.holdings.values()):
        r.i6 = False
        r.messages.append("I6: negative balance")

    if s.pool_cash < -tol:
        r.i7 = False
        r.messages.append(f"I7: pool_cash={s.pool_cash:.4f} < 0")

    if s.pool_positions < -tol:
        r.i8 = False
        r.messages.append(f"I8: pool_positions={s.pool_positions:.4f} < 0")

    cr = s.cash_ratio
    if cr < -tol or cr > 1 + tol:
        r.i9 = False
        r.messages.append(f"I9: cash_ratio={cr:.4f} out of [0,1]")

    return r


# ════════════════════════════════════════════════════════════════════════════
# HOLDER BEHAVIOR
# ════════════════════════════════════════════════════════════════════════════
@dataclass
class BehaviorConfig:
    buy_drawdown:  float = 0.05
    buy_trend_up:  float = 0.40
    buy_chop:      float = 0.10
    sell_drawdown: float = 0.50
    sell_trend_up: float = 0.05
    sell_chop:     float = 0.10
    spend_chop:    float = 0.30
    spend_other:   float = 0.05
    buy_size:      Tuple[float, float] = (10, 200)
    sell_frac:     Tuple[float, float] = (0.05, 0.40)
    spend_frac:    Tuple[float, float] = (0.01, 0.05)


# ════════════════════════════════════════════════════════════════════════════
# ENGINE
# ════════════════════════════════════════════════════════════════════════════
class ReplayEngine:
    def __init__(self, tape: EquityTape, fixes: FixConfig,
                 tau: float = TARGET_CASH_RATIO,
                 band: float = REBALANCE_BAND,
                 rebalance_cost: float = REBALANCE_COST,
                 session_length: int = SESSION_LENGTH_TICKS,
                 behavior: Optional[BehaviorConfig] = None,
                 users: Optional[List[str]] = None,
                 seed: int = 42):
        self.tape = tape
        self.fixes = fixes
        self.tau = tau
        self.band = band
        self.rebalance_cost = rebalance_cost
        self.session_length = session_length
        self.cfg = behavior or BehaviorConfig()
        self.users = users or ["Alice", "Bob", "Carol", "Dave", "Eve"]
        self.rng = random.Random(seed)
        self.state = genesis()
        self.tick_index = 0
        self.cash_ratio_in_band = 0

    # ── Main step ────────────────────────────────────────────────────────
    def step(self, tick: Tick):
        s = self.state
        self.tick_index += 1

        # 1. Market PnL on invested capital
        apply_market_pnl(s, tick.ret)

        # 2. Holder behavior
        self._holder_actions(tick.regime)

        # 3. Rebalance toward target cash ratio
        cr_before = s.cash_ratio
        rebalance(s, self.tau, self.band, self.rebalance_cost)
        cr_after = s.cash_ratio
        if abs(cr_before - self.tau) <= self.band:
            self.cash_ratio_in_band += 1

        # 4. Management fee every tick
        charge_management_fee(s)

        # 5. Performance fee at session end
        if self.session_length > 0 and self.tick_index % self.session_length == 0:
            charge_performance_fee(s)

        # 6. Snapshot
        s.snapshot()

    # ── Holder actions by regime ─────────────────────────────────────────
    def _holder_actions(self, regime: str):
        cfg, rng = self.cfg, self.rng
        if regime == "drawdown":
            self._maybe_sell(cfg.sell_drawdown)
            self._maybe_buy(cfg.buy_drawdown)
            if rng.random() < cfg.spend_other:
                self._maybe_spend(1.0)
        elif regime in ("trend_up", "recovery"):
            self._maybe_buy(cfg.buy_trend_up)
            self._maybe_sell(cfg.sell_trend_up)
            if rng.random() < cfg.spend_other:
                self._maybe_spend(1.0)
        elif regime == "trend_down":
            self._maybe_sell(cfg.sell_chop)
            self._maybe_buy(cfg.buy_chop)
            if rng.random() < cfg.spend_other:
                self._maybe_spend(1.0)
        else:  # chop
            self._maybe_buy(cfg.buy_chop)
            self._maybe_sell(cfg.sell_chop)
            self._maybe_spend(cfg.spend_chop)

    def _maybe_buy(self, p: float):
        if self.rng.random() > p:
            return
        addr = self.rng.choice(self.users)
        lo, hi = self.cfg.buy_size
        primary_buy(self.state, addr, self.rng.uniform(lo, hi), self.fixes)

    def _maybe_sell(self, p: float):
        if self.rng.random() > p:
            return
        cands = [u for u in self.users if self.state.holdings.get(u, 0) > 1]
        if not cands:
            return
        addr = self.rng.choice(cands)
        lo, hi = self.cfg.sell_frac
        frac = self.rng.uniform(lo, hi)
        sell_to_pool(self.state, addr, self.state.holdings[addr] * frac)

    def _maybe_spend(self, p: float):
        if self.rng.random() > p:
            return
        cands = [u for u in self.users if self.state.holdings.get(u, 0) > 100]
        if not cands:
            return
        addr = self.rng.choice(cands)
        lo, hi = self.cfg.spend_frac
        frac = self.rng.uniform(lo, hi)
        spend(self.state, addr, self.state.holdings[addr] * frac, self.fixes)


# ════════════════════════════════════════════════════════════════════════════
# RENDER
# ════════════════════════════════════════════════════════════════════════════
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


def cash_ratio_color(ratio: float, tau: float, band: float) -> str:
    d = abs(ratio - tau)
    if d <= band:
        return "bright_green"
    if d <= 2 * band:
        return "bright_yellow"
    return "bright_red"


def render_header(state, idx, total, tick, fixes, tau):
    t = Text()
    t.append("  ⬢ GENX v3 ", style="bold bright_cyan")
    t.append("│ ", style="dim")
    t.append(f"{tick.ts:%Y-%m-%d %H:%M}", style="bold white")
    t.append("  │  ", style="dim")
    t.append(f"tick {idx:,}/{total:,}", style="bold white")
    t.append("  │  ", style="dim")
    t.append(f"[{fixes.label()}]", style="bold bright_magenta")
    t.append("  │  ", style="dim")
    rc = {
        "drawdown": "bright_red", "recovery": "bright_green",
        "trend_up": "green", "trend_down": "red", "chop": "yellow",
    }.get(tick.regime, "white")
    t.append(f"[{tick.regime}]", style=f"bold {rc}")
    return Panel(Align.center(t), box=box.HEAVY, style="bright_cyan", height=3)


def render_pool_panel(s: CycleState, tau: float, band: float):
    cr = s.cash_ratio
    cr_color = cash_ratio_color(cr, tau, band)
    t = Table.grid(expand=True, padding=(0, 2))
    t.add_column(justify="left", style="dim")
    t.add_column(justify="right", style="bold white")
    t.add_row("Cycle Price",  f"[bright_green]${s.cycle_price:.6f}[/]")
    t.add_row("Pool Equity",  f"[bright_cyan]${s.pool_equity:,.2f}[/]")
    t.add_row("Pool Cash",    f"[{cr_color}]${s.pool_cash:,.2f}[/]  "
                              f"({cr*100:.1f}%)")
    t.add_row("Positions",    f"${s.pool_positions:,.2f}  "
                              f"({(1-cr)*100:.1f}%)")
    t.add_row("Target",       f"{tau*100:.1f}% ± {band*100:.1f}%")
    t.add_row("Treasury",     f"[bright_yellow]${s.treasury_cash:,.2f}[/]")
    t.add_row("Supply",       f"{s.total_cycles:,.0f}")
    return Panel(t, title="[bold]💧 POOL LIQUIDITY[/]",
                 border_style="bright_cyan", box=box.ROUNDED)


def render_fees_panel(s: CycleState):
    t = Table.grid(expand=True, padding=(0, 2))
    t.add_column(justify="left", style="dim")
    t.add_column(justify="right", style="bold white")
    t.add_row("Mgmt Fees",      f"[cyan]${s.total_mgmt_fees:,.4f}[/]")
    t.add_row("Perf Fees",      f"[bright_magenta]${s.total_perf_fees:,.4f}[/]")
    t.add_row("Spreads",        f"[yellow]${s.total_spreads:,.4f}[/]")
    t.add_row("Rebal Costs",    f"[bright_blue]${s.total_rebalance_costs:,.4f}[/]")
    t.add_row("Rebal Count",    f"{s.rebalance_count:,}")
    t.add_row("Burned",         f"[bright_red]{s.total_burned:,.0f}[/]")
    t.add_row("Minted",         f"[bright_yellow]{s.total_minted:,.0f}[/]")
    t.add_row("Blocked (b/s/c)",
              f"[red]{s.blocked_buys}/{s.blocked_sells}/{s.blocked_cap_buys}[/]")
    return Panel(t, title="[bold]💰 FEES & FLOWS[/]",
                 border_style="bright_magenta", box=box.ROUNDED)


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
        t.add_row(Text(addr, style=style), f"{bal:,.0f}",
                  f"${val:,.2f}", f"{share:5.2f}%")
    return Panel(t, title="[bold]👥 HOLDERS[/]",
                 border_style="bright_green", box=box.ROUNDED)


def render_charts(s: CycleState, tau: float, band: float):
    lo, hi = tau - band, tau + band
    g = Group(
        Text("Pool Equity", style="dim"),
        sparkline(s.equity_history, 60, "bright_cyan"),
        Text(""),
        Text(f"Cash Ratio (target {tau*100:.0f}% ± {band*100:.0f}%)", style="dim"),
        sparkline(s.cash_ratio_history, 60, "bright_yellow"),
        Text(""),
        Text("Cycle Price", style="dim"),
        sparkline(s.price_history, 60, "bright_green"),
        Text(""),
        Text("Supply", style="dim"),
        sparkline(s.supply_history, 60, "bright_red"),
    )
    return Panel(g, title="[bold]📈 LIVE[/]",
                 border_style="bright_blue", box=box.ROUNDED)


def render_invariants(s: CycleState, fixes: FixConfig):
    r = check_invariants(s, fixes)
    t = Table.grid(expand=True, padding=(0, 1))
    t.add_column(); t.add_column(); t.add_column()
    def badge(ok, label):
        return Text(("✔ " if ok else "✘ ") + label,
                    style="bold bright_green" if ok else "bold bright_red")
    i3_ok = True if fixes.elastic else r.i3
    t.add_row(badge(r.i1, "I1"), badge(r.i4, "I4"), badge(r.i7, "I7 cash"))
    t.add_row(badge(r.i2, "I2"), badge(r.i5, "I5"), badge(r.i8, "I8 pos"))
    t.add_row(badge(i3_ok, "I3"), badge(r.i6, "I6"), badge(r.i9, "I9 ratio"))
    return Panel(t,
                 title="[bold]🛡  INVARIANTS[/]" +
                       ("" if r.hard_ok else " [red]VIOLATION[/]"),
                 border_style="bright_green" if r.hard_ok else "bright_red",
                 box=box.ROUNDED)


def render_events(s: CycleState):
    lines = []
    for op, msg, color in list(s.events)[-8:]:
        line = Text()
        line.append(f"{op:>6} ", style=f"bold {color}")
        line.append(msg, style="white")
        lines.append(line)
    if not lines:
        lines = [Text("awaiting ticks...", style="dim italic")]
    return Panel(Group(*lines), title="[bold]📜 EVENTS[/]",
                 border_style="bright_magenta", box=box.ROUNDED)


def build_dashboard(s, idx, total, tick, fixes, tau, band):
    layout = Layout()
    layout.split_column(Layout(name="header", size=3), Layout(name="body"))
    layout["body"].split_row(Layout(name="left", ratio=1), Layout(name="right", ratio=1))
    layout["left"].split_column(
        Layout(name="pool", size=10),
        Layout(name="fees", size=11),
        Layout(name="invariants", size=6),
    )
    layout["right"].split_column(
        Layout(name="holders", size=10),
        Layout(name="charts"),
        Layout(name="events", size=12),
    )
    layout["header"].update(render_header(s, idx, total, tick, fixes, tau))
    layout["pool"].update(render_pool_panel(s, tau, band))
    layout["fees"].update(render_fees_panel(s))
    layout["invariants"].update(render_invariants(s, fixes))
    layout["holders"].update(render_holders(s))
    layout["charts"].update(render_charts(s, tau, band))
    layout["events"].update(render_events(s))
    return layout


# ════════════════════════════════════════════════════════════════════════════
# RUNNERS
# ════════════════════════════════════════════════════════════════════════════
def run_headless(tape, fixes, tau, band, rebalance_cost, session_length,
                 seed=42) -> Tuple[CycleState, InvariantReport, ReplayEngine]:
    engine = ReplayEngine(tape, fixes, tau=tau, band=band,
                          rebalance_cost=rebalance_cost,
                          session_length=session_length, seed=seed)
    for tick in tape:
        engine.step(tick)
    r = check_invariants(engine.state, fixes)
    return engine.state, r, engine


def run_animated(tape, fixes, tau, band, rebalance_cost, session_length,
                 seed=42, refresh=0.02):
    engine = ReplayEngine(tape, fixes, tau=tau, band=band,
                          rebalance_cost=rebalance_cost,
                          session_length=session_length, seed=seed)
    first = tape.ticks[0]
    with Live(build_dashboard(engine.state, 0, len(tape), first, fixes, tau, band),
              console=console, refresh_per_second=20, screen=True) as live:
        for i, tick in enumerate(tape, 1):
            engine.step(tick)
            if i % max(1, len(tape) // 200) == 0 or i == len(tape):
                live.update(build_dashboard(engine.state, i, len(tape),
                                            tick, fixes, tau, band))
                time.sleep(refresh)
    r = check_invariants(engine.state, fixes)
    return engine.state, r, engine


# ════════════════════════════════════════════════════════════════════════════
# REPORTS
# ════════════════════════════════════════════════════════════════════════════
def print_report(s: CycleState, tape: EquityTape, fixes: FixConfig,
                 r: InvariantReport, engine: ReplayEngine,
                 tau: float, band: float):
    ts = tape.stats()
    console.rule(f"[bold bright_cyan]📋 v3 REPORT — {fixes.label()} "
                 f"│ τ={tau*100:.0f}% band=±{band*100:.0f}%[/]")
    console.print()

    summary = Table(box=box.HEAVY, border_style="bright_cyan", expand=True)
    summary.add_column("Metric", style="bold")
    summary.add_column("Tape", justify="right", style="bright_cyan")
    summary.add_column("Pool (net)", justify="right", style="bright_green")
    summary.add_row("Start equity", f"${ts['start_equity']:,.2f}", f"${GENESIS_EQUITY:,.2f}")
    summary.add_row("End equity",   f"${ts['end_equity']:,.2f}",   f"${s.pool_equity:,.2f}")
    summary.add_row("Total return",
                    f"{ts['total_return']*100:+.2f}%",
                    f"{(s.pool_equity/GENESIS_EQUITY - 1)*100:+.2f}%")
    summary.add_row("Max DD",  f"{ts['max_drawdown']*100:+.2f}%", "—")
    summary.add_row("Vol/bar", f"{ts['vol_per_bar']*100:.4f}%",   "—")
    console.print(summary)
    console.print()

    pool = Table(box=box.ROUNDED, border_style="bright_magenta", expand=True)
    pool.add_column("Outcome", style="bold bright_magenta")
    pool.add_column("Value", justify="right", style="white")
    pool.add_row("Final cycle price", f"${s.cycle_price:.6f}")
    pool.add_row("Price ×genesis",     f"{s.cycle_price/GENESIS_PRICE:,.2f}×")
    pool.add_row("Pool cash",          f"${s.pool_cash:,.2f}")
    pool.add_row("Pool positions",     f"${s.pool_positions:,.2f}")
    pool.add_row("Cash ratio (final)", f"{s.cash_ratio*100:.2f}%")
    pool.add_row("In-band % of ticks",
                 f"{engine.cash_ratio_in_band / max(1, engine.tick_index) * 100:.1f}%")
    pool.add_row("Supply",             f"{s.total_cycles:,.0f}")
    pool.add_row("Burned / Minted",
                 f"{s.total_burned:,.0f} / {s.total_minted:,.0f}")
    pool.add_row("Rebalance count",    f"{s.rebalance_count:,}")
    pool.add_row("Rebalance cost",     f"${s.total_rebalance_costs:,.4f} "
                                       f"({s.total_rebalance_costs/max(1,s.pool_equity)*100:.2f}% of equity)")
    pool.add_row("Mgmt fees (HWM)",    f"${s.total_mgmt_fees:,.4f}")
    pool.add_row("Perf fees (20%)",    f"${s.total_perf_fees:,.4f}")
    pool.add_row("Spreads earned",     f"${s.total_spreads:,.4f}")
    pool.add_row("Treasury (total)",   f"${s.treasury_cash:,.2f}")
    pool.add_row("Blocked (buy/sell/cap)",
                 f"{s.blocked_buys} / {s.blocked_sells} / {s.blocked_cap_buys}")
    pool.add_row("Blocked spends",     f"{s.blocked_spends}")
    console.print(pool)
    console.print()

    if r.hard_ok:
        console.print("[bold bright_green]✔ All hard invariants held (I1–I8)[/]")
        if not r.i9:
            console.print("[bright_yellow]⚠  I9 (cash_ratio range) soft violation[/]")
    else:
        console.print("[bold bright_red]✘ Invariant violations:[/]")
        for m in r.messages:
            console.print(f"  [red]• {m}[/]")
    console.print()


# ════════════════════════════════════════════════════════════════════════════
# MAIN
# ════════════════════════════════════════════════════════════════════════════
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default="date,equity,drawdown,returns.csv")
    ap.add_argument("--target-equity", type=float, default=GENESIS_EQUITY)
    ap.add_argument("--vol-scale", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--fix", nargs="*", default=[],
                    choices=["elastic", "burn_floor", "price_cap"])
    ap.add_argument("--tau", type=float, default=TARGET_CASH_RATIO)
    ap.add_argument("--band", type=float, default=REBALANCE_BAND)
    ap.add_argument("--rebalance-cost", type=float, default=REBALANCE_COST)
    ap.add_argument("--session-length", type=int, default=SESSION_LENGTH_TICKS)
    ap.add_argument("--no-animate", action="store_true")
    ap.add_argument("--refresh", type=float, default=0.02)
    args = ap.parse_args()

    console.clear()
    console.rule("[bold bright_cyan]⬢ GENX CYCLE MODEL — v3 ⬢[/]")
    console.print()

    tape = EquityTape.from_csv(args.csv,
                               target_equity=args.target_equity,
                               vol_scale=args.vol_scale)
    console.print(f"[dim]{tape.describe()}[/]\n")

    fixes = FixConfig(
        elastic="elastic" in args.fix,
        burn_floor="burn_floor" in args.fix,
        price_cap="price_cap" in args.fix,
    )
    console.print(f"[bold]Fixes:[/] [bright_magenta]{fixes.label()}[/]  "
                  f"τ=[bright_cyan]{args.tau*100:.0f}%[/]  "
                  f"band=[bright_cyan]±{args.band*100:.0f}%[/]  "
                  f"cost=[bright_cyan]{args.rebalance_cost*10000:.1f}bps[/]  "
                  f"session=[bright_cyan]{args.session_length}[/]\n")

    if args.no_animate:
        s, r, engine = run_headless(tape, fixes, args.tau, args.band,
                                    args.rebalance_cost, args.session_length,
                                    seed=args.seed)
    else:
        s, r, engine = run_animated(tape, fixes, args.tau, args.band,
                                    args.rebalance_cost, args.session_length,
                                    seed=args.seed, refresh=args.refresh)

    print_report(s, tape, fixes, r, engine, args.tau, args.band)


if __name__ == "__main__":
    main()
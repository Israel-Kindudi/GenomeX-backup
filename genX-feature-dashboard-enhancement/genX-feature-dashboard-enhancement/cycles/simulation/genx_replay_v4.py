"""
genx_replay_v4.py — GenX Cycle Model v4: v3.1 + redemption discipline.
Self-contained. Run with:
    python genx_replay_v4.py --csv ... --fix elastic burn_floor \
        --lockup-ticks 288 --session-cap 0.10
"""

from __future__ import annotations
import argparse
import random
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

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
GENESIS_PRICE           = GENESIS_EQUITY / TOTAL_CYCLES

TARGET_CASH_RATIO       = 0.20
REBALANCE_BAND          = 0.05
REBALANCE_COST          = 0.0005
MANAGEMENT_FEE_RATE     = 0.02
PERFORMANCE_FEE_RATE    = 0.20
REDEMPTION_SPREAD       = 0.01
SESSION_LENGTH_TICKS    = 288

MIN_SUPPLY              = 100_000
MAX_SUPPLY              = 10 * TOTAL_CYCLES
PRICE_CEILING           = 0.10

LOCKUP_TICKS            = 288
SESSION_REDEMPTION_CAP  = 0.10


# ════════════════════════════════════════════════════════════════════════════
# CONFIG DATACLASSES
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
    session_hwm: float = GENESIS_EQUITY
    session_start_equity: float = GENESIS_EQUITY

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

    # v4: vesting + redemption discipline
    vesting: Dict[str, deque] = field(default_factory=dict)
    redemption_used_this_session: float = 0.0
    session_buys_this_window: float = 0.0
    session_sells_this_window: float = 0.0
    session_perf_charged: float = 0.0
    blocked_locked_sells: int = 0
    blocked_capped_sells: int = 0

    # Redemption audit
    total_redemption_gross: float = 0.0
    total_redemption_net: float = 0.0
    redemption_count: int = 0

    operation_count: int = 0

    price_history: deque = field(default_factory=lambda: deque(maxlen=300))
    supply_history: deque = field(default_factory=lambda: deque(maxlen=300))
    cash_ratio_history: deque = field(default_factory=lambda: deque(maxlen=300))
    equity_history: deque = field(default_factory=lambda: deque(maxlen=300))
    events: deque = field(default_factory=lambda: deque(maxlen=200))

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
    s.vesting["GENX"] = deque([(float(TOTAL_CYCLES), 0)])
    s.snapshot()
    return s


# ════════════════════════════════════════════════════════════════════════════
# VESTING HELPERS
# ════════════════════════════════════════════════════════════════════════════
def sellable_cycles(s: CycleState, addr: str, current_tick: int) -> float:
    dq = s.vesting.get(addr)
    if not dq:
        return s.holdings.get(addr, 0.0)
    return sum(c for c, unlock in dq if unlock <= current_tick)


def consume_vesting(s: CycleState, addr: str, cycles: float):
    dq = s.vesting.get(addr)
    if not dq:
        return
    remaining = cycles
    new_dq = deque()
    for c, unlock in dq:
        if remaining <= 0:
            new_dq.append((c, unlock))
            continue
        take = min(c, remaining)
        remaining -= take
        if c > take:
            new_dq.append((c - take, unlock))
    s.vesting[addr] = new_dq


# ════════════════════════════════════════════════════════════════════════════
# OPERATIONS
# ════════════════════════════════════════════════════════════════════════════
def apply_market_pnl(s: CycleState, tape_return: float):
    if s.pool_positions <= 0:
        return
    pnl = s.pool_positions * tape_return
    s.pool_positions += pnl
    if s.pool_positions < 0:
        s.pool_positions = 0.0


def primary_buy(s: CycleState, addr: str, cash: float,
                fixes: FixConfig, current_tick: int) -> float:
    if cash <= 0 or s.cycle_price <= 0:
        return 0.0

    if fixes.price_cap and s.cycle_price >= PRICE_CEILING:
        s.blocked_cap_buys += 1
        s.log("BUY✗", f"{addr} blocked: ceiling ${s.cycle_price:.4f}", "red")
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

    if cycles > 0 and addr != "GENX":
        s.vesting.setdefault(addr, deque()).append(
            (cycles, current_tick + LOCKUP_TICKS)
        )
    s.session_buys_this_window += cash
    s.operation_count += 1
    s.log("BUY", f"{addr} +{cycles:,.0f} cyc (${cash:,.2f})", "green")
    return cycles


def sell_to_pool(s: CycleState, addr: str, cycles: float,
                 fixes: FixConfig, current_tick: int) -> float:
    if cycles <= 0:
        return 0.0
    held = s.holdings.get(addr, 0.0)
    cycles = min(cycles, held)
    if cycles <= 0:
        return 0.0

    # Lock-up
    sellable = sellable_cycles(s, addr, current_tick)
    if cycles > sellable:
        if sellable <= 0:
            s.blocked_locked_sells += 1
            s.log("SELL✗", f"{addr} all locked", "red")
            return 0.0
        cycles = sellable
        s.blocked_locked_sells += 1

    # Burn floor
    if fixes.burn_floor:
        headroom = s.total_cycles - MIN_SUPPLY
        if headroom <= 0:
            s.blocked_sells += 1
            s.log("SELL✗", f"{addr} blocked: supply floor", "red")
            return 0.0
        if cycles > headroom:
            cycles = headroom
            s.blocked_sells += 1

    price = s.cycle_price
    gross = cycles * price
    spread = gross * REDEMPTION_SPREAD
    net = gross - spread

    # Session redemption cap
    if SESSION_REDEMPTION_CAP > 0:
        cap_total = SESSION_REDEMPTION_CAP * s.pool_equity
        cap_remaining = max(0.0, cap_total - s.redemption_used_this_session)
        if cap_remaining <= 0:
            s.blocked_capped_sells += 1
            s.log("SELL✗", f"{addr} blocked: session cap", "red")
            return 0.0
        if net > cap_remaining:
            affordable = cap_remaining
            cycles = affordable / (price * (1 - REDEMPTION_SPREAD)) if price > 0 else 0
            cycles = min(cycles, held)
            gross = cycles * price
            spread = gross * REDEMPTION_SPREAD
            net = gross - spread
            s.blocked_capped_sells += 1
            if cycles <= 0:
                return 0.0

    # Cash solvency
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

    consume_vesting(s, addr, cycles)
    s.redemption_used_this_session += net
    s.session_sells_this_window += net

    s.total_redemption_gross += gross
    s.total_redemption_net += net
    s.redemption_count += 1

    s.operation_count += 1
    s.log("SELL", f"{addr} -{cycles:,.0f} cyc → ${net:,.2f}", "yellow")
    return net


def spend(s: CycleState, addr: str, cycles: float,
          fixes: FixConfig, current_tick: int) -> int:
    if cycles <= 0:
        return 0
    held = s.holdings.get(addr, 0.0)
    cycles = min(cycles, held)
    if cycles <= 0:
        return 0

    sellable = sellable_cycles(s, addr, current_tick)
    if cycles > sellable:
        if sellable <= 0:
            s.blocked_locked_sells += 1
            s.log("SPEND✗", f"{addr} all locked", "red")
            return 0
        cycles = sellable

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
    consume_vesting(s, addr, cycles)
    s.operation_count += 1
    s.log("SPEND", f"{addr} burned {cycles:,.0f} cyc", "magenta")
    return int(cycles * 60)


def rebalance(s: CycleState,
              tau: float = TARGET_CASH_RATIO,
              band: float = REBALANCE_BAND,
              cost_bps: float = REBALANCE_COST) -> float:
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

    if delta > 0:
        sell_amount = min(delta, s.pool_positions)
        if sell_amount <= 0:
            return 0.0
        cost = sell_amount * cost_bps
        s.pool_positions -= sell_amount
        s.pool_cash += sell_amount - cost
        if s.pool_cash < 0:
            s.pool_positions += s.pool_cash
            s.pool_cash = 0.0
        action = "SELL"
    else:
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
    if s.pool_equity <= s.session_hwm:
        s.session_hwm = s.pool_equity
        return 0.0
    gain = s.pool_equity - s.session_hwm
    fee = gain * PERFORMANCE_FEE_RATE
    fee = min(fee, s.pool_cash)
    if fee <= 0:
        s.session_hwm = s.pool_equity
        return 0.0
    s.pool_cash -= fee
    s.treasury_cash += fee
    s.total_perf_fees += fee
    s.session_hwm = s.pool_equity
    s.operation_count += 1
    s.log("PERF", f"session fee ${fee:,.4f}", "bright_magenta")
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
        r.messages.append(f"I1: {s.sum_holdings():.4f} != {s.total_cycles:.4f}")
    holder_val = s.sum_holdings() * s.cycle_price
    if abs(holder_val - s.pool_equity) > max(tol, abs(s.pool_equity) * 1e-6):
        r.i2 = False
        r.messages.append(f"I2: {holder_val:.4f} != {s.pool_equity:.4f}")
    if not fixes.elastic and s.total_cycles > TOTAL_CYCLES + tol:
        r.i3 = False
        r.messages.append(f"I3: supply {s.total_cycles:,.0f} > genesis")
    if s.treasury_cash < -tol:
        r.i4 = False
        r.messages.append(f"I4: treasury={s.treasury_cash:.4f}")
    if s.cycle_price < -tol:
        r.i5 = False
        r.messages.append(f"I5: price={s.cycle_price:.6f}")
    if any(v < -tol for v in s.holdings.values()):
        r.i6 = False
        r.messages.append("I6: negative balance")
    if s.pool_cash < -tol:
        r.i7 = False
        r.messages.append(f"I7: pool_cash={s.pool_cash:.4f}")
    if s.pool_positions < -tol:
        r.i8 = False
        r.messages.append(f"I8: pool_positions={s.pool_positions:.4f}")
    cr = s.cash_ratio
    if cr < -tol or cr > 1 + tol:
        r.i9 = False
        r.messages.append(f"I9: cash_ratio={cr:.4f}")
    return r


# ════════════════════════════════════════════════════════════════════════════
# ENGINE
# ════════════════════════════════════════════════════════════════════════════
class ReplayEngine:
    def __init__(self, tape: EquityTape, fixes: FixConfig,
                 tau: float = TARGET_CASH_RATIO,
                 band: float = REBALANCE_BAND,
                 rebalance_cost: float = REBALANCE_COST,
                 session_length: int = SESSION_LENGTH_TICKS,
                 lockup_ticks: int = LOCKUP_TICKS,
                 session_cap: float = SESSION_REDEMPTION_CAP,
                 behavior: Optional[BehaviorConfig] = None,
                 users: Optional[List[str]] = None,
                 seed: int = 42):
        self.tape = tape
        self.fixes = fixes
        self.tau = tau
        self.band = band
        self.rebalance_cost = rebalance_cost
        self.session_length = session_length
        self.lockup_ticks = lockup_ticks
        self.session_cap = session_cap
        self.cfg = behavior or BehaviorConfig()
        self.users = users or ["Alice", "Bob", "Carol", "Dave", "Eve"]
        self.rng = random.Random(seed)
        self.state = genesis()
        self.tick_index = 0
        self.cash_ratio_in_band = 0

    def step(self, tick: Tick):
        s = self.state
        self.tick_index += 1

        is_session_end = (self.session_length > 0 and
                          self.tick_index % self.session_length == 0)
        is_session_start = (self.session_length > 0 and
                            (self.tick_index - 1) % self.session_length == 0)

        if is_session_start:
            s.session_hwm = s.pool_equity
            s.session_start_equity = s.pool_equity
            s.redemption_used_this_session = 0.0
            s.session_buys_this_window = 0.0
            s.session_sells_this_window = 0.0
            s.session_perf_charged = 0.0

        apply_market_pnl(s, tick.ret)
        self._holder_actions(tick.regime)

        cr_before = s.cash_ratio
        rebalance(s, self.tau, self.band, self.rebalance_cost)
        if abs(cr_before - self.tau) <= self.band:
            self.cash_ratio_in_band += 1

        charge_management_fee(s)

        if is_session_end:
            s.session_perf_charged = charge_performance_fee(s)

        s.snapshot()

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
        else:
            self._maybe_buy(cfg.buy_chop)
            self._maybe_sell(cfg.sell_chop)
            self._maybe_spend(cfg.spend_chop)

    def _maybe_buy(self, p: float):
        if self.rng.random() > p:
            return
        addr = self.rng.choice(self.users)
        lo, hi = self.cfg.buy_size
        primary_buy(self.state, addr, self.rng.uniform(lo, hi),
                    self.fixes, self.tick_index)

    def _maybe_sell(self, p: float):
        if self.rng.random() > p:
            return
        cands = [u for u in self.users if self.state.holdings.get(u, 0) > 1]
        if not cands:
            return
        addr = self.rng.choice(cands)
        lo, hi = self.cfg.sell_frac
        frac = self.rng.uniform(lo, hi)
        sell_to_pool(self.state, addr, self.state.holdings[addr] * frac,
                     self.fixes, self.tick_index)

    def _maybe_spend(self, p: float):
        if self.rng.random() > p:
            return
        cands = [u for u in self.users if self.state.holdings.get(u, 0) > 100]
        if not cands:
            return
        addr = self.rng.choice(cands)
        lo, hi = self.cfg.spend_frac
        frac = self.rng.uniform(lo, hi)
        spend(self.state, addr, self.state.holdings[addr] * frac,
              self.fixes, self.tick_index)


# ════════════════════════════════════════════════════════════════════════════
# RENDER HELPERS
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


def cash_ratio_color(ratio, tau, band):
    d = abs(ratio - tau)
    if d <= band:
        return "bright_green"
    if d <= 2 * band:
        return "bright_yellow"
    return "bright_red"


# ════════════════════════════════════════════════════════════════════════════
# RUNNERS
# ════════════════════════════════════════════════════════════════════════════
def run_headless(tape, fixes, tau, band, rebalance_cost, session_length,
                 lockup_ticks=LOCKUP_TICKS,
                 session_cap=SESSION_REDEMPTION_CAP,
                 seed=42):
    engine = ReplayEngine(tape, fixes, tau=tau, band=band,
                          rebalance_cost=rebalance_cost,
                          session_length=session_length,
                          lockup_ticks=lockup_ticks,
                          session_cap=session_cap,
                          seed=seed)
    for tick in tape:
        engine.step(tick)
    return engine.state, check_invariants(engine.state, fixes), engine


def print_report(s, tape, fixes, r, engine, tau, band,
                 lockup_ticks, session_cap):
    ts = tape.stats()
    console.rule(f"[bold bright_cyan]📋 v4 — {fixes.label()} │ "
                 f"τ={tau*100:.0f}% ±{band*100:.0f}% │ "
                 f"lock={lockup_ticks} cap={session_cap*100:.0f}%[/]")
    console.print()

    summary = Table(box=box.HEAVY, border_style="bright_cyan", expand=True)
    summary.add_column("Metric", style="bold")
    summary.add_column("Tape", justify="right", style="bright_cyan")
    summary.add_column("Pool", justify="right", style="bright_green")
    summary.add_row("Start", f"${ts['start_equity']:,.2f}", f"${GENESIS_EQUITY:,.2f}")
    summary.add_row("End",   f"${ts['end_equity']:,.2f}",   f"${s.pool_equity:,.2f}")
    summary.add_row("Return", f"{ts['total_return']*100:+.2f}%",
                    f"{(s.pool_equity/GENESIS_EQUITY - 1)*100:+.2f}%")
    summary.add_row("Max DD", f"{ts['max_drawdown']*100:+.2f}%", "—")
    console.print(summary)
    console.print()

    pool = Table(box=box.ROUNDED, border_style="bright_magenta", expand=True)
    pool.add_column("Outcome", style="bold bright_magenta")
    pool.add_column("Value", justify="right", style="white")
    pool.add_row("Final cycle price",  f"${s.cycle_price:.6f}")
    pool.add_row("Pool cash",          f"${s.pool_cash:,.2f}")
    pool.add_row("Pool positions",     f"${s.pool_positions:,.2f}")
    pool.add_row("Cash ratio",         f"{s.cash_ratio*100:.2f}%")
    pool.add_row("In-band %",          f"{engine.cash_ratio_in_band/max(1,engine.tick_index)*100:.1f}%")
    pool.add_row("Supply",             f"{s.total_cycles:,.0f}")
    pool.add_row("Burned / Minted",    f"{s.total_burned:,.0f} / {s.total_minted:,.0f}")
    pool.add_row("Rebalances",         f"{s.rebalance_count:,}")
    pool.add_row("Rebal cost",         f"${s.total_rebalance_costs:,.4f}")
    pool.add_row("Mgmt fees",          f"${s.total_mgmt_fees:,.4f}")
    pool.add_row("Perf fees",          f"${s.total_perf_fees:,.4f}")
    pool.add_row("Spreads",            f"${s.total_spreads:,.4f}")
    pool.add_row("Redemption gross",   f"${s.total_redemption_gross:,.2f}")
    pool.add_row("Redemption count",   f"{s.redemption_count:,}")
    pool.add_row("Locked sells ✗",     f"{s.blocked_locked_sells:,}")
    pool.add_row("Cap sells ✗",        f"{s.blocked_capped_sells:,}")
    pool.add_row("Treasury total",     f"${s.treasury_cash:,.2f}")
    console.print(pool)
    console.print()

    if r.hard_ok:
        console.print("[bold bright_green]✔ All hard invariants held[/]")
    else:
        console.print("[bold bright_red]✘ Violations:[/]")
        for m in r.messages:
            console.print(f"  [red]• {m}[/]")
    console.print()


# ════════════════════════════════════════════════════════════════════════════
# MAIN
# ════════════════════════════════════════════════════════════════════════════
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--target-equity", type=float, default=GENESIS_EQUITY)
    ap.add_argument("--vol-scale", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--fix", nargs="*", default=[],
                    choices=["elastic", "burn_floor", "price_cap"])
    ap.add_argument("--tau", type=float, default=TARGET_CASH_RATIO)
    ap.add_argument("--band", type=float, default=REBALANCE_BAND)
    ap.add_argument("--rebalance-cost", type=float, default=REBALANCE_COST)
    ap.add_argument("--session-length", type=int, default=SESSION_LENGTH_TICKS)
    ap.add_argument("--lockup-ticks", type=int, default=LOCKUP_TICKS)
    ap.add_argument("--session-cap", type=float, default=SESSION_REDEMPTION_CAP)
    args = ap.parse_args()

    console.rule("[bold bright_cyan]⬢ GENX v4 ⬢[/]")
    tape = EquityTape.from_csv(args.csv, target_equity=args.target_equity,
                               vol_scale=args.vol_scale)
    console.print(f"[dim]{tape.describe()}[/]\n")

    fixes = FixConfig(elastic="elastic" in args.fix,
                      burn_floor="burn_floor" in args.fix,
                      price_cap="price_cap" in args.fix)
    console.print(f"[bold]Fixes:[/] [bright_magenta]{fixes.label()}[/]  "
                  f"τ={args.tau*100:.0f}%  band=±{args.band*100:.0f}%  "
                  f"lock={args.lockup_ticks}  cap={args.session_cap*100:.0f}%\n")

    s, r, engine = run_headless(tape, fixes, args.tau, args.band,
                                args.rebalance_cost, args.session_length,
                                args.lockup_ticks, args.session_cap,
                                seed=args.seed)
    print_report(s, tape, fixes, r, engine, args.tau, args.band,
                 args.lockup_ticks, args.session_cap)


if __name__ == "__main__":
    main()
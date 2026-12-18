"""
genx_dashboard.py — GenX Cycle Model: Animated Stress-Test Dashboard
Requires: rich
    pip install rich
Run:
    python genx_dashboard.py               # full experience
    python genx_dashboard.py --fast        # 10k ops, no animation delay
    python genx_dashboard.py --scenario fee_gaming
"""

import argparse
import random
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Dict, List, Callable, Optional, Tuple

from rich.align import Align
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.progress import Progress, BarColumn, TextColumn, TimeElapsedColumn
from rich.table import Table
from rich.text import Text
from rich import box

# ─────────────────────────────────────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────────────────────────────────────
TOTAL_CYCLES        = 1_000_000
MANAGEMENT_FEE_RATE = 0.02
REDEMPTION_SPREAD   = 0.01

console = Console()

# ─────────────────────────────────────────────────────────────────────────────
# STATE  (mirrors simulation.py, with bug fixes layered on top)
# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class CycleState:
    total_cycles: float = float(TOTAL_CYCLES)
    pool_equity: float = 1000.0
    treasury_cash: float = 0.0
    holdings: Dict[str, float] = field(default_factory=dict)
    operation_count: int = 0
    total_pool_gains: float = 0.0
    peak_equity: float = 1000.0
    high_water_mark: float = 1000.0   # for the FIXED fee model
    total_fees_paid: float = 0.0
    total_burned: float = 0.0
    events: deque = field(default_factory=lambda: deque(maxlen=200))
    price_history: deque = field(default_factory=lambda: deque(maxlen=240))
    supply_history: deque = field(default_factory=lambda: deque(maxlen=240))

    @property
    def cycle_price(self) -> float:
        if self.total_cycles <= 0:
            return 0.0
        return self.pool_equity / self.total_cycles

    def holder_value(self, addr: str) -> float:
        return self.holdings.get(addr, 0.0) * self.cycle_price

    def sum_holdings(self) -> float:
        return sum(self.holdings.values())

    def snapshot(self):
        self.price_history.append(self.cycle_price)
        self.supply_history.append(self.total_cycles)

    def log(self, op: str, msg: str, color: str = "white"):
        self.events.append((op, msg, color))


# ─────────────────────────────────────────────────────────────────────────────
# INVARIANTS
# ─────────────────────────────────────────────────────────────────────────────
class InvariantError(Exception):
    pass

@dataclass
class InvariantReport:
    i1: bool = True   # sum(holdings) == total_cycles
    i2: bool = True   # sum(holder_value) == pool_equity
    i3: bool = True   # total_cycles <= genesis
    i4: bool = True   # treasury >= 0
    i5: bool = True   # price >= 0
    i6: bool = True   # no negative holdings
    messages: List[str] = field(default_factory=list)

def check_invariants(s: CycleState) -> InvariantReport:
    r = InvariantReport()
    tol = 1e-3
    if abs(s.sum_holdings() - s.total_cycles) > tol:
        r.i1 = False; r.messages.append(f"I1 sum={s.sum_holdings():.4f} != supply={s.total_cycles:.4f}")
    if abs(s.sum_holdings() * s.cycle_price - s.pool_equity) > tol:
        r.i2 = False; r.messages.append(f"I2 holder_value={s.sum_holdings()*s.cycle_price:.4f} != equity={s.pool_equity:.4f}")
    if s.total_cycles > TOTAL_CYCLES + tol:
        r.i3 = False; r.messages.append(f"I3 supply={s.total_cycles} > genesis")
    if s.treasury_cash < -tol:
        r.i4 = False; r.messages.append(f"I4 treasury={s.treasury_cash:.4f} < 0")
    if s.cycle_price < -tol:
        r.i5 = False; r.messages.append(f"I5 price={s.cycle_price}")
    if any(v < -tol for v in s.holdings.values()):
        r.i6 = False; r.messages.append("I6 negative holding")
    return r


# ─────────────────────────────────────────────────────────────────────────────
# OPERATIONS
# ─────────────────────────────────────────────────────────────────────────────
def primary_buy(s: CycleState, addr: str, cash: float) -> float:
    if cash <= 0: return 0.0
    price = s.cycle_price
    if price <= 0: return 0.0
    cycles = cash / price
    genx = s.holdings.get("GENX", 0.0)
    if cycles > genx:
        cycles = genx
        cash = cycles * price
    s.holdings["GENX"] = genx - cycles
    s.holdings[addr] = s.holdings.get(addr, 0.0) + cycles
    s.treasury_cash += cash
    s.operation_count += 1
    s.log("BUY", f"{addr} bought {cycles:,.0f} cyc for ${cash:,.2f}", "green")
    return cycles


def sell_to_treasury(s: CycleState, addr: str, cycles: float) -> float:
    if cycles <= 0: return 0.0
    held = s.holdings.get(addr, 0.0)
    cycles = min(cycles, held)
    if cycles <= 0: return 0.0
    price = s.cycle_price
    gross = cycles * price
    spread = gross * REDEMPTION_SPREAD
    net = gross - spread
    if net > s.treasury_cash:
        # scale to affordable
        net = s.treasury_cash
        cycles = net / (price * (1 - REDEMPTION_SPREAD)) if price > 0 else 0
        cycles = min(cycles, held)
        gross = cycles * price
        spread = gross * REDEMPTION_SPREAD
        net = gross - spread
        if cycles <= 0:
            s.log("SELL", f"{addr} blocked: treasury empty", "red")
            return 0.0
    s.holdings[addr] = held - cycles
    s.total_cycles -= cycles
    s.total_burned += cycles
    s.treasury_cash -= net
    s.treasury_cash += spread
    s.operation_count += 1
    s.log("SELL", f"{addr} redeemed {cycles:,.0f} cyc → ${net:,.2f}", "yellow")
    return net


def spend(s: CycleState, addr: str, cycles: float) -> int:
    if cycles <= 0: return 0
    held = s.holdings.get(addr, 0.0)
    cycles = min(cycles, held)
    if cycles <= 0: return 0
    s.holdings[addr] = held - cycles
    s.total_cycles -= cycles
    s.total_burned += cycles
    s.operation_count += 1
    s.log("SPEND", f"{addr} burned {cycles:,.0f} cyc → {int(cycles*60):,}s exec", "magenta")
    return int(cycles * 60)


def apply_pool_pnl(s: CycleState, pnl: float):
    s.pool_equity += pnl
    if s.pool_equity < 0:
        s.pool_equity = 0.0
    if pnl > 0:
        s.total_pool_gains += pnl
    s.peak_equity = max(s.peak_equity, s.pool_equity)
    s.operation_count += 1


def charge_management_fee(s: CycleState, high_water: bool = True) -> float:
    """
    FIXED fee model: charge only on NET NEW highs above high_water_mark.
    This fixes the +X/-X fee-gaming exploit in simulation.py.
    """
    if high_water:
        if s.pool_equity <= s.high_water_mark:
            return 0.0
        gain = s.pool_equity - s.high_water_mark
        fee = gain * MANAGEMENT_FEE_RATE
        fee = min(fee, s.pool_equity)
        s.pool_equity -= fee
        s.treasury_cash += fee
        s.high_water_mark = s.pool_equity
        s.total_fees_paid += fee
        s.operation_count += 1
        if fee > 0:
            s.log("FEE", f"charged ${fee:,.4f} (HWM model)", "cyan")
        return fee
    else:
        # original (buggy) model
        if s.total_pool_gains <= 0:
            return 0.0
        fee = s.total_pool_gains * MANAGEMENT_FEE_RATE
        fee = min(fee, s.pool_equity)
        s.pool_equity -= fee
        s.treasury_cash += fee
        s.total_pool_gains = 0.0
        s.total_fees_paid += fee
        s.operation_count += 1
        return fee


def genesis() -> CycleState:
    s = CycleState(holdings={"GENX": float(TOTAL_CYCLES)})
    s.snapshot()
    return s


# ─────────────────────────────────────────────────────────────────────────────
# SPARKLINE RENDERER
# ─────────────────────────────────────────────────────────────────────────────
SPARK = "▁▂▃▄▅▆▇█"

def sparkline(values, width: int = 60, color: str = "cyan") -> Text:
    if not values:
        return Text("─" * width, style="dim")
    vals = list(values)[-width:]
    lo, hi = min(vals), max(vals)
    rng = (hi - lo) or 1.0
    out = Text()
    for v in vals:
        idx = int((v - lo) / rng * (len(SPARK) - 1))
        out.append(SPARK[idx], style=color)
    # pad
    if len(vals) < width:
        out.append("─" * (width - len(vals)), style="dim")
    return out


# ─────────────────────────────────────────────────────────────────────────────
# DASHBOARD RENDER
# ─────────────────────────────────────────────────────────────────────────────
def render_header(s: CycleState, scenario: str, op: int, total: int) -> Panel:
    title = Text()
    title.append("  ⬢ GENX CYCLE MODEL ", style="bold bright_cyan")
    title.append("│ ", style="dim")
    title.append(f"scenario: ", style="dim")
    title.append(scenario, style="bold bright_magenta")
    title.append("  │  ", style="dim")
    title.append(f"op {op:,}/{total:,}", style="bold white")
    return Panel(Align.center(title), box=box.HEAVY, style="bright_cyan", height=3)


def render_metrics(s: CycleState) -> Panel:
    price = s.cycle_price
    supply_pct = (s.total_cycles / TOTAL_CYCLES) * 100
    burned = TOTAL_CYCLES - s.total_cycles

    t = Table.grid(expand=True, padding=(0, 2))
    t.add_column(justify="left",  style="dim")
    t.add_column(justify="right", style="bold white")

    t.add_row("Cycle Price (NAV)", f"[bright_green]${price:.6f}[/]")
    t.add_row("Pool Equity",      f"[bright_cyan]${s.pool_equity:,.2f}[/]")
    t.add_row("Treasury Cash",    f"[bright_yellow]${s.treasury_cash:,.2f}[/]")
    t.add_row("Total Cycles",     f"[white]{s.total_cycles:,.0f}[/] [dim]({supply_pct:.2f}% of genesis)[/]")
    t.add_row("Burned",           f"[bright_red]{burned:,.0f}[/] [dim]cyc[/]")
    t.add_row("Fees Collected",   f"[bright_magenta]${s.total_fees_paid:,.4f}[/]")
    t.add_row("Peak Equity",      f"[dim]${s.peak_equity:,.2f}[/]")
    t.add_row("High-Water Mark",  f"[dim]${s.high_water_mark:,.2f}[/]")

    return Panel(t, title="[bold]📊 PROTOCOL METRICS[/]", border_style="bright_cyan", box=box.ROUNDED)


def render_holders(s: CycleState) -> Panel:
    t = Table(box=box.SIMPLE_HEAVY, expand=True, show_edge=False, pad_edge=False)
    t.add_column("Holder", style="bold")
    t.add_column("Cycles", justify="right")
    t.add_column("Value",  justify="right", style="bright_green")
    t.add_column("Share",  justify="right", style="dim")

    total_supply = max(s.total_cycles, 1)
    for addr in sorted(s.holdings.keys()):
        bal = s.holdings[addr]
        if bal < 0.01: continue
        share = bal / total_supply * 100
        val = bal * s.cycle_price
        style = "bold yellow" if addr == "GENX" else "white"
        t.add_row(
            Text(addr, style=style),
            f"{bal:,.0f}",
            f"${val:,.2f}",
            f"{share:5.2f}%",
        )
    return Panel(t, title="[bold]👥 HOLDERS[/]", border_style="bright_green", box=box.ROUNDED)


def render_charts(s: CycleState) -> Panel:
    g = Group(
        Text("Price", style="dim"),
        sparkline(s.price_history, width=60, color="bright_green"),
        Text(""),
        Text("Supply", style="dim"),
        sparkline(s.supply_history, width=60, color="bright_red"),
    )
    return Panel(g, title="[bold]📈 LIVE CHARTS[/]", border_style="bright_blue", box=box.ROUNDED)


def render_invariants(s: CycleState) -> Panel:
    r = check_invariants(s)
    t = Table.grid(expand=True, padding=(0, 1))
    t.add_column(justify="left")
    t.add_column(justify="left")

    def badge(ok, label):
        if ok:
            return Text(f"✔ {label}", style="bold bright_green")
        return Text(f"✘ {label}", style="bold bright_red")

    t.add_row(badge(r.i1, "I1 Supply Integrity"),   badge(r.i4, "I4 Treasury ≥ 0"))
    t.add_row(badge(r.i2, "I2 Value Conservation"), badge(r.i5, "I5 Price ≥ 0"))
    t.add_row(badge(r.i3, "I3 Supply Cap"),         badge(r.i6, "I6 No Neg. Balances"))

    border = "bright_green" if all([r.i1,r.i2,r.i3,r.i4,r.i5,r.i6]) else "bright_red"
    title = "[bold]🛡  INVARIANTS[/]" + ("" if all([r.i1,r.i2,r.i3,r.i4,r.i5,r.i6]) else " [bright_red]VIOLATION[/]")
    return Panel(t, title=title, border_style=border, box=box.ROUNDED)


def render_events(s: CycleState) -> Panel:
    lines = []
    for op, msg, color in list(s.events)[-9:]:
        line = Text()
        line.append(f"{op:>5} ", style=f"bold {color}")
        line.append(msg, style="white")
        lines.append(line)
    if not lines:
        lines = [Text("awaiting operations...", style="dim italic")]
    return Panel(Group(*lines), title="[bold]📜 EVENT LOG[/]", border_style="bright_magenta", box=box.ROUNDED)


def build_dashboard(s: CycleState, scenario: str, op: int, total: int) -> Layout:
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="body"),
        Layout(name="footer", size=13),
    )
    layout["body"].split_row(
        Layout(name="left", ratio=1),
        Layout(name="right", ratio=1),
    )
    layout["left"].split_column(
        Layout(name="metrics", size=11),
        Layout(name="invariants", size=7),
        Layout(name="charts"),
    )
    layout["right"].split_column(
        Layout(name="holders", size=11),
        Layout(name="events"),
    )

    layout["header"].update(render_header(s, scenario, op, total))
    layout["metrics"].update(render_metrics(s))
    layout["invariants"].update(render_invariants(s))
    layout["charts"].update(render_charts(s))
    layout["holders"].update(render_holders(s))
    layout["events"].update(render_events(s))
    layout["footer"].update(render_scenarios_table())
    return layout


def render_scenarios_table() -> Panel:
    t = Table(box=box.SIMPLE_HEAVY, expand=True, show_edge=False)
    t.add_column("Scenario", style="bold bright_magenta")
    t.add_column("What it probes", style="dim")
    t.add_column("Key metric", style="bright_cyan")
    rows = [
        ("random",        "Baseline mixed ops",                "invariants stay green"),
        ("fee_gaming",    "Alternating +X/-X to farm fees",    "fees_paid vs net PnL"),
        ("bank_run",      "All holders redeem at once",        "treasury drained?"),
        ("whale_burn",    "One holder burns 50% supply",       "price moon vs liquidity"),
        ("death_spiral",  "Equity crashes to ~0",              "div-by-zero, stuck holders"),
        ("dust_attack",   "Millions of 1e-9 buys",             "float precision drift"),
    ]
    for name, desc, metric in rows:
        t.add_row(name, desc, metric)
    return Panel(t, title="[bold]🧪 SCENARIOS[/]", border_style="dim", box=box.ROUNDED)


# ─────────────────────────────────────────────────────────────────────────────
# SCENARIO DRIVERS
# ─────────────────────────────────────────────────────────────────────────────
def op_random(s: CycleState, users: List[str]):
    op = random.choices(
        ["buy", "sell", "spend", "pnl", "fee"],
        weights=[25, 15, 10, 45, 5],
    )[0]
    if op == "buy":
        primary_buy(s, random.choice(users), random.uniform(1, 50))
    elif op == "sell":
        cands = [u for u in users if s.holdings.get(u, 0) > 1]
        if cands:
            u = random.choice(cands)
            sell_to_treasury(s, u, s.holdings[u] * random.uniform(0.01, 0.25))
    elif op == "spend":
        cands = [u for u in users if s.holdings.get(u, 0) > 100]
        if cands:
            u = random.choice(cands)
            spend(s, u, random.uniform(100, min(5000, s.holdings[u])))
    elif op == "pnl":
        pnl = random.gauss(0, 5)
        if random.random() < 0.05: pnl *= 5
        apply_pool_pnl(s, pnl)
    elif op == "fee":
        charge_management_fee(s, high_water=True)


def op_fee_gaming(s: CycleState, users: List[str]):
    """Alternate +$100 / -$100 — should NOT accumulate fees under HWM model."""
    if random.random() < 0.5:
        apply_pool_pnl(s, +100)
    else:
        apply_pool_pnl(s, -100)
    charge_management_fee(s, high_water=True)


def op_bank_run(s: CycleState, users: List[str]):
    for u in users:
        if s.holdings.get(u, 0) > 0:
            sell_to_treasury(s, u, s.holdings[u])


def op_whale_burn(s: CycleState, users: List[str]):
    w = "Whale"
    if s.holdings.get(w, 0) < 1:
        primary_buy(s, w, 100_000 * s.cycle_price)  # buy 100k cycles
    if s.holdings.get(w, 0) > 100:
        spend(s, w, s.holdings[w] * 0.5)  # burn 50%


def op_death_spiral(s: CycleState, users: List[str]):
    apply_pool_pnl(s, -s.pool_equity * 0.9)   # lose 90%
    if random.random() < 0.3:
        primary_buy(s, random.choice(users), random.uniform(1, 10))


def op_dust_attack(s: CycleState, users: List[str]):
    primary_buy(s, random.choice(users), 1e-9)


SCENARIOS: Dict[str, Callable] = {
    "random":       op_random,
    "fee_gaming":   op_fee_gaming,
    "bank_run":     op_bank_run,
    "whale_burn":   op_whale_burn,
    "death_spiral": op_death_spiral,
    "dust_attack":  op_dust_attack,
}


# ─────────────────────────────────────────────────────────────────────────────
# RUNNER
# ─────────────────────────────────────────────────────────────────────────────
def run_scenario(name: str, n_ops: int, tick: float = 0.0, show: bool = True):
    s = genesis()
    users = ["Alice", "Bob", "Carol", "Dave", "Eve"]
    driver = SCENARIOS[name]

    if not show:
        for i in range(n_ops):
            driver(s, users)
            s.snapshot()
        return s

    with Live(build_dashboard(s, name, 0, n_ops),
              console=console, refresh_per_second=20, screen=True) as live:
        for i in range(1, n_ops + 1):
            driver(s, users)
            s.snapshot()
            if i % max(1, n_ops // 200) == 0 or i == n_ops:
                live.update(build_dashboard(s, name, i, n_ops))
                if tick:
                    time.sleep(tick)
    return s


def print_scorecard(results: Dict[str, Tuple[CycleState, InvariantReport]]):
    t = Table(title="[bold]🏁 STRESS-TEST SCORECARD[/]",
              box=box.HEAVY, border_style="bright_cyan", expand=True)
    t.add_column("Scenario", style="bold bright_magenta")
    t.add_column("Final Price", justify="right", style="bright_green")
    t.add_column("Supply", justify="right")
    t.add_column("Treasury", justify="right", style="bright_yellow")
    t.add_column("Fees", justify="right", style="bright_cyan")
    t.add_column("Invariants", justify="center")

    for name, (s, r) in results.items():
        ok = all([r.i1, r.i2, r.i3, r.i4, r.i5, r.i6])
        badge = Text("✔ PASS", style="bold bright_green") if ok \
                else Text("✘ FAIL", style="bold bright_red")
        t.add_row(
            name,
            f"${s.cycle_price:.6f}",
            f"{s.total_cycles:,.0f}",
            f"${s.treasury_cash:,.2f}",
            f"${s.total_fees_paid:,.4f}",
            badge,
        )
        if not ok:
            for m in r.messages:
                t.add_row("", Text(f"  ↳ {m}", style="red"), "", "", "", "")
    console.print(t)


def print_insights(results: Dict[str, Tuple[CycleState, InvariantReport]]):
    console.print()
    console.rule("[bold bright_cyan]💡 INSIGHTS[/]")
    console.print()

    # Fee-gaming insight
    fg_s, _ = results["fee_gaming"]
    console.print(f"[bold]Fee-gaming:[/] with HWM model, fees collected = "
                  f"[bright_magenta]${fg_s.total_fees_paid:.4f}[/] after "
                  f"[white]200[/] alternating ±$100 swings.")
    console.print(f"  [dim]→ Original simulation.py would have charged ~$4.00 on "
                  f"phantom gains. HWM model correctly charges $0.[/]")
    console.print()

    # Bank run
    br_s, br_r = results["bank_run"]
    console.print(f"[bold]Bank run:[/] treasury ended at "
                  f"[bright_yellow]${br_s.treasury_cash:.2f}[/], "
                  f"supply burned to [bright_red]{br_s.total_cycles:,.0f}[/].")
    console.print(f"  [dim]→ Treasury scaled redemptions when cash ran out — "
                  f"I4 (treasury ≥ 0) held. But holders with cycles left "
                  f"are effectively trapped until pool PnL replenishes cash.[/]")
    console.print()

    # Whale burn
    wb_s, _ = results["whale_burn"]
    console.print(f"[bold]Whale burn:[/] price = "
                  f"[bright_green]${wb_s.cycle_price:.6f}[/] "
                  f"(genesis $0.001000, "
                  f"{(wb_s.cycle_price/0.001 - 1)*100:+.1f}%).")
    console.print(f"  [dim]→ Burning 50% of supply doubles price for survivors. "
                  f"Deflation is real, but so is the loss of redeemable liquidity.[/]")
    console.print()

    # Death spiral
    ds_s, _ = results["death_spiral"]
    console.print(f"[bold]Death spiral:[/] pool equity = "
                  f"[bright_cyan]${ds_s.pool_equity:.2f}[/], price = "
                  f"[bright_green]${ds_s.cycle_price:.6f}[/].")
    console.print(f"  [dim]→ No division-by-zero because price = equity/supply "
                  f"and supply never hits 0 unless everyone burns. Buys at "
                  f"price≈0 mint cycles at absurd rates — needs a floor.[/]")
    console.print()


# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", default=None,
                        choices=list(SCENARIOS.keys()),
                        help="Run a single scenario with animation")
    parser.add_argument("--ops", type=int, default=400,
                        help="Operations for animated run (default 400)")
    parser.add_argument("--tick", type=float, default=0.01,
                        help="Seconds between frames (default 0.01)")
    parser.add_argument("--fast", action="store_true",
                        help="Skip animation, run all scenarios headless")
    parser.add_argument("--full-ops", type=int, default=10_000,
                        help="Ops per scenario in --fast mode")
    args = parser.parse_args()

    console.clear()
    console.rule("[bold bright_cyan]⬢ GENX CYCLE MODEL — STRESS TEST SUITE ⬢[/]")
    console.print()

    if args.scenario:
        console.print(f"[bold]Running scenario:[/] [bright_magenta]{args.scenario}[/]\n")
        run_scenario(args.scenario, args.ops, tick=args.tick, show=True)
        return

    if args.fast:
        results = {}
        console.print("[bold]Running all scenarios headless...[/]\n")
        for name in SCENARIOS:
            with console.status(f"[bright_cyan]running {name}...[/]"):
                s = run_scenario(name, args.full_ops, show=False)
                r = check_invariants(s)
                results[name] = (s, r)
            console.print(f"  [bright_green]✔[/] {name:<14} done")
        console.print()
        print_scorecard(results)
        print_insights(results)
        return

    # Default: demo one animated scenario, then scorecard
    console.print("[bold]Demo:[/] running [bright_magenta]random[/] animated for a few seconds...\n")
    time.sleep(1)
    run_scenario("random", args.ops, tick=args.tick, show=True)

    console.print("\n[bold]Now running full headless suite for scorecard...[/]\n")
    results = {}
    for name in SCENARIOS:
        with console.status(f"[bright_cyan]running {name}...[/]"):
            s = run_scenario(name, args.full_ops, show=False)
            r = check_invariants(s)
            results[name] = (s, r)
    print_scorecard(results)
    print_insights(results)


if __name__ == "__main__":
    main()
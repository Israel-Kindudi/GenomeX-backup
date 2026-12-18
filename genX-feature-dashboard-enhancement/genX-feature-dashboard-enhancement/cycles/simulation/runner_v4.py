"""
run_all_v4.py — Run the full GenX v4 experiment matrix in one take.

Sweeps:
  1. Fix configurations:      base, A, B, C, A+B, A+B+C
  2. Target cash ratio τ:     5%, 10%, 20%, 30%, 40%
  3. Rebalance band:          ±1%, ±3%, ±5%, ±10%, ±15%
  4. Lock-up periods:         0, 50, 100, 288 ticks
  5. Redemption gates:        0%, 2%, 5%, 10% per session
  6. Vol stress:              ×0.5, ×1, ×2, ×3, ×5

Each config runs headless, invariants are checked, and results
are aggregated into a single Rich table.

Usage:
    python run_all_v4.py --csv tape.csv
    python run_all_v4.py --csv tape.csv --only fix_sweep
    python run_all_v4.py --csv tape.csv --quick       # fewer configs
    python run_all_v4.py --csv tape.csv --save results.json
"""

from __future__ import annotations
import argparse
import itertools
import json
import sys
import time
from dataclasses import dataclass, asdict, field
from typing import Dict, List, Optional, Tuple, Callable

from rich.console import Console
from rich.progress import Progress, SpinnerColumn, BarColumn, \
    TextColumn, TimeElapsedColumn, TimeRemainingColumn
from rich.table import Table
from rich.panel import Panel
from rich.text import Text
from rich import box

# Import the v4 engine
from equity_tape import EquityTape
from genx_replay_v4 import (
    ReplayEngine, FixConfig, CycleState, InvariantReport,
    check_invariants, run_headless,
    GENESIS_EQUITY, GENESIS_PRICE, TOTAL_CYCLES,
    TARGET_CASH_RATIO, REBALANCE_BAND, REBALANCE_COST,
    SESSION_LENGTH_TICKS, MIN_SUPPLY,
)

console = Console()


# ════════════════════════════════════════════════════════════════════════════
# RESULT RECORD
# ════════════════════════════════════════════════════════════════════════════
@dataclass
class Result:
    label: str
    fixes: str
    tau: float
    band: float
    rebalance_cost: float
    lockup: int
    gate: float
    vol_scale: float
    session_length: int

    # Final state
    final_equity: float = 0.0
    final_price: float = 0.0
    final_supply: float = 0.0
    final_cash: float = 0.0
    final_positions: float = 0.0
    final_cash_ratio: float = 0.0
    final_treasury: float = 0.0

    # Fee / flow totals
    mgmt_fees: float = 0.0
    perf_fees: float = 0.0
    spreads: float = 0.0
    rebal_cost: float = 0.0
    rebal_count: int = 0
    burned: float = 0.0
    minted: float = 0.0

    # Blocked ops
    blocked_buys: int = 0
    blocked_cap_buys: int = 0
    blocked_sells_lockup: int = 0
    blocked_sells_gate: int = 0
    blocked_sells_cash: int = 0
    blocked_spends: int = 0

    # Quality
    in_band_pct: float = 0.0
    invariants_ok: bool = True
    invariant_msgs: List[str] = field(default_factory=list)
    runtime_s: float = 0.0

    # Derived
    @property
    def return_pct(self) -> float:
        return (self.final_equity / GENESIS_EQUITY - 1) * 100

    @property
    def price_multiple(self) -> float:
        return self.final_price / GENESIS_PRICE if GENESIS_PRICE else 0

    @property
    def fees_total(self) -> float:
        return self.mgmt_fees + self.perf_fees + self.spreads

    @property
    def fee_drag_pct(self) -> float:
        """Fees as % of gross-equity-equivalent (approx)."""
        gross = self.final_equity + self.fees_total + self.rebal_cost
        if gross <= 0:
            return 0.0
        return self.fees_total / gross * 100


# ════════════════════════════════════════════════════════════════════════════
# RUNNER
# ════════════════════════════════════════════════════════════════════════════
def run_one(tape: EquityTape, label: str,
            fixes: FixConfig,
            tau: float = TARGET_CASH_RATIO,
            band: float = REBALANCE_BAND,
            rebalance_cost: float = REBALANCE_COST,
            lockup: int = 0,
            gate: float = 0.0,
            vol_scale: float = 1.0,
            session_length: int = SESSION_LENGTH_TICKS,
            seed: int = 42) -> Result:
    """Run a single config and return a Result."""
    # Apply vol_scale by re-deriving tape from raw data
    if abs(vol_scale - 1.0) > 1e-9:
        # Build a scaled tape (fresh instance)
        scaled = EquityTape(
            [type(t)(**{**t.__dict__}) for t in tape.ticks],
            target_equity=tape.target_equity,
            vol_scale=vol_scale,
        )
    else:
        scaled = tape

    t0 = time.time()
    state, inv_rep, engine = run_headless(
        scaled, fixes,
        tau=tau, band=band, rebalance_cost=rebalance_cost,
        session_length=session_length,
        lockup_ticks=lockup, redemption_gate=gate,
        seed=seed,
    )
    dt = time.time() - t0

    in_band = engine.cash_ratio_in_band / max(1, engine.tick_index) * 100

    r = Result(
        label=label,
        fixes=fixes.label(),
        tau=tau, band=band, rebalance_cost=rebalance_cost,
        lockup=lockup, gate=gate,
        vol_scale=vol_scale, session_length=session_length,
        final_equity=state.pool_equity,
        final_price=state.cycle_price,
        final_supply=state.total_cycles,
        final_cash=state.pool_cash,
        final_positions=state.pool_positions,
        final_cash_ratio=state.cash_ratio,
        final_treasury=state.treasury_cash,
        mgmt_fees=state.total_mgmt_fees,
        perf_fees=state.total_perf_fees,
        spreads=state.total_spreads,
        rebal_cost=state.total_rebalance_costs,
        rebal_count=state.rebalance_count,
        burned=state.total_burned,
        minted=state.total_minted,
        blocked_buys=state.blocked_buys,
        blocked_cap_buys=state.blocked_cap_buys,
        blocked_sells_lockup=state.blocked_sells_lockup,
        blocked_sells_gate=state.blocked_sells_gate,
        blocked_sells_cash=state.blocked_sells_cash,
        blocked_spends=state.blocked_spends,
        in_band_pct=in_band,
        invariants_ok=inv_rep.hard_ok,
        invariant_msgs=list(inv_rep.messages),
        runtime_s=dt,
    )
    return r


# ════════════════════════════════════════════════════════════════════════════
# SWEEPS
# ════════════════════════════════════════════════════════════════════════════
def sweep_fixes(tape, quick=False) -> List[Tuple[str, dict]]:
    configs = [
        ("base",   FixConfig()),
        ("A",      FixConfig(elastic=True)),
        ("B",      FixConfig(burn_floor=True)),
        ("C",      FixConfig(price_cap=True)),
        ("A+B",    FixConfig(elastic=True, burn_floor=True)),
        ("A+B+C",  FixConfig(elastic=True, burn_floor=True, price_cap=True)),
    ]
    if quick:
        configs = [c for c in configs if c[0] in ("base", "A+B")]
    return [(f"fix={name}", {"fixes": cfg}) for name, cfg in configs]


def sweep_tau(tape, quick=False) -> List[Tuple[str, dict]]:
    taus = [0.05, 0.10, 0.20, 0.30, 0.40]
    if quick:
        taus = [0.10, 0.20, 0.40]
    return [
        (f"τ={t*100:.0f}%", {"fixes": FixConfig(elastic=True, burn_floor=True),
                              "tau": t})
        for t in taus
    ]


def sweep_band(tape, quick=False) -> List[Tuple[str, dict]]:
    bands = [0.01, 0.03, 0.05, 0.10, 0.15]
    if quick:
        bands = [0.02, 0.05, 0.10]
    return [
        (f"band=±{b*100:.0f}%",
         {"fixes": FixConfig(elastic=True, burn_floor=True), "band": b})
        for b in bands
    ]


def sweep_lockup(tape, quick=False) -> List[Tuple[str, dict]]:
    lockups = [0, 50, 100, 288]
    if quick:
        lockups = [0, 100]
    return [
        (f"lockup={lk}",
         {"fixes": FixConfig(elastic=True, burn_floor=True), "lockup": lk})
        for lk in lockups
    ]


def sweep_gate(tape, quick=False) -> List[Tuple[str, dict]]:
    gates = [0.0, 0.02, 0.05, 0.10]
    if quick:
        gates = [0.0, 0.05]
    return [
        (f"gate={g*100:.0f}%",
         {"fixes": FixConfig(elastic=True, burn_floor=True), "gate": g})
        for g in gates
    ]


def sweep_vol(tape, quick=False) -> List[Tuple[str, dict]]:
    vols = [0.5, 1.0, 2.0, 3.0, 5.0]
    if quick:
        vols = [1.0, 3.0]
    return [
        (f"vol×{v}",
         {"fixes": FixConfig(elastic=True, burn_floor=True), "vol_scale": v})
        for v in vols
    ]


def sweep_combined(tape) -> List[Tuple[str, dict]]:
    """The interesting A+B combinations with lockup + gate."""
    cfgs = []
    for lockup, gate in itertools.product([0, 100, 288], [0.0, 0.05]):
        label = f"A+B lockup={lockup} gate={gate*100:.0f}%"
        cfgs.append((label, {
            "fixes": FixConfig(elastic=True, burn_floor=True),
            "lockup": lockup,
            "gate": gate,
        }))
    return cfgs


SWEEPS: Dict[str, Callable] = {
    "fix_sweep":     sweep_fixes,
    "tau_sweep":     sweep_tau,
    "band_sweep":    sweep_band,
    "lockup_sweep":  sweep_lockup,
    "gate_sweep":    sweep_gate,
    "vol_sweep":     sweep_vol,
    "combined":      sweep_combined,
}


# ════════════════════════════════════════════════════════════════════════════
# REPORTING
# ════════════════════════════════════════════════════════════════════════════
def print_results_table(results: List[Result], title: str):
    t = Table(title=f"[bold]{title}[/]", box=box.HEAVY,
              border_style="bright_cyan", expand=True)
    t.add_column("Config", style="bold bright_magenta")
    t.add_column("Return%", justify="right", style="bright_green")
    t.add_column("Price×", justify="right")
    t.add_column("Equity", justify="right", style="bright_cyan")
    t.add_column("Supply", justify="right")
    t.add_column("In-band%", justify="right", style="yellow")
    t.add_column("Fees", justify="right", style="bright_magenta")
    t.add_column("Rebal$", justify="right", style="bright_blue")
    t.add_column("Blocked(s/l/g)", justify="right", style="red")
    t.add_column("Inv", justify="center")

    for r in results:
        inv = Text("✔", style="bright_green") if r.invariants_ok \
              else Text("✘", style="bright_red")
        blocked = f"{r.blocked_sells_cash}/{r.blocked_sells_lockup}/{r.blocked_sells_gate}"
        t.add_row(
            r.label,
            f"{r.return_pct:+.1f}%",
            f"{r.price_multiple:.2f}×",
            f"${r.final_equity:,.0f}",
            f"{r.final_supply:,.0f}",
            f"{r.in_band_pct:.1f}%",
            f"${r.fees_total:,.0f}",
            f"${r.rebal_cost:,.2f}",
            blocked,
            inv,
        )
    console.print(t)
    console.print()


def print_rankings(results: List[Result]):
    """Print best-of rankings per metric."""
    console.rule("[bold bright_cyan]🏆 RANKINGS[/]")
    console.print()

    valid = [r for r in results if r.invariants_ok]
    if not valid:
        console.print("[red]No valid runs to rank.[/]")
        return

    def top(key, n=5, reverse=True):
        return sorted(valid, key=key, reverse=reverse)[:n]

    panels = []

    # Best return
    t = Table(box=box.SIMPLE, show_header=False)
    t.add_column(style="dim"); t.add_column(style="bold bright_green")
    for r in top(lambda x: x.return_pct):
        t.add_row(r.label, f"{r.return_pct:+.1f}%")
    panels.append(Panel(t, title="[bold]Top Return[/]", border_style="bright_green"))

    # Best price multiple
    t = Table(box=box.SIMPLE, show_header=False)
    t.add_column(style="dim"); t.add_column(style="bold bright_cyan")
    for r in top(lambda x: x.price_multiple):
        t.add_row(r.label, f"{r.price_multiple:.2f}×")
    panels.append(Panel(t, title="[bold]Top Price×[/]", border_style="bright_cyan"))

    # Best in-band
    t = Table(box=box.SIMPLE, show_header=False)
    t.add_column(style="dim"); t.add_column(style="bold yellow")
    for r in top(lambda x: x.in_band_pct):
        t.add_row(r.label, f"{r.in_band_pct:.1f}%")
    panels.append(Panel(t, title="[bold]Best In-band[/]", border_style="yellow"))

    # Lowest rebal cost
    t = Table(box=box.SIMPLE, show_header=False)
    t.add_column(style="dim"); t.add_column(style="bold bright_blue")
    for r in top(lambda x: x.rebal_cost, reverse=False):
        t.add_row(r.label, f"${r.rebal_cost:,.2f}")
    panels.append(Panel(t, title="[bold]Lowest Rebal Cost[/]", border_style="bright_blue"))

    # Fewest blocked
    t = Table(box=box.SIMPLE, show_header=False)
    t.add_column(style="dim"); t.add_column(style="bold red")
    for r in top(lambda x: (x.blocked_sells_cash +
                             x.blocked_sells_lockup +
                             x.blocked_sells_gate), reverse=False):
        b = r.blocked_sells_cash + r.blocked_sells_lockup + r.blocked_sells_gate
        t.add_row(r.label, f"{b}")
    panels.append(Panel(t, title="[bold]Fewest Blocked Sells[/]", border_style="red"))

    # Render in rows of 2
    from rich.columns import Columns
    console.print(Columns(panels, equal=True, expand=True))
    console.print()


def print_summary(results: List[Result], sweep_name: str):
    """Print a paragraph-style summary of the sweep."""
    console.rule(f"[bold bright_cyan]📝 SUMMARY — {sweep_name}[/]")
    console.print()

    if not results:
        console.print("[red]No results.[/]")
        return

    ok = [r for r in results if r.invariants_ok]
    fail = [r for r in results if not r.invariants_ok]

    best = max(ok, key=lambda r: r.return_pct) if ok else None
    worst = min(ok, key=lambda r: r.return_pct) if ok else None

    console.print(f"  Runs: [bold]{len(results)}[/]  "
                  f"([bright_green]{len(ok)} pass[/], "
                  f"[bright_red]{len(fail)} fail[/])")
    if best:
        console.print(f"  Best:  [bright_green]{best.label}[/] "
                      f"→ {best.return_pct:+.1f}%  "
                      f"(equity ${best.final_equity:,.0f})")
    if worst:
        console.print(f"  Worst: [bright_red]{worst.label}[/] "
                      f"→ {worst.return_pct:+.1f}%  "
                      f"(equity ${worst.final_equity:,.0f})")

    # Surface any invariant failures
    if fail:
        console.print()
        console.print("[bold bright_red]Invariant failures:[/]")
        for r in fail:
            console.print(f"  [red]{r.label}[/]")
            for msg in r.invariant_msgs:
                console.print(f"    [dim]{msg}[/]")
    console.print()


# ════════════════════════════════════════════════════════════════════════════
# MAIN
# ════════════════════════════════════════════════════════════════════════════
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--target-equity", type=float, default=GENESIS_EQUITY)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--quick", action="store_true",
                    help="Fewer configs per sweep")
    ap.add_argument("--only", nargs="*", default=None,
                    choices=list(SWEEPS.keys()) + ["all"],
                    help="Run only specific sweeps")
    ap.add_argument("--save", default=None,
                    help="Save all results as JSON")
    args = ap.parse_args()

    console.clear()
    console.rule("[bold bright_cyan]⬢ GENX v4 — FULL EXPERIMENT MATRIX ⬢[/]")
    console.print()

    # Load tape once
    tape = EquityTape.from_csv(args.csv, target_equity=args.target_equity)
    console.print(f"[dim]{tape.describe()}[/]\n")

    # Determine which sweeps to run
    if args.only and "all" not in args.only:
        sweep_names = args.only
    else:
        sweep_names = list(SWEEPS.keys())

    all_results: Dict[str, List[Result]] = {}

    for sweep_name in sweep_names:
        console.rule(f"[bold bright_magenta]▶ {sweep_name.upper()}[/]")
        console.print()

        configs = SWEEPS[sweep_name](tape, quick=args.quick)
        results: List[Result] = []

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TextColumn("{task.completed}/{task.total}"),
            TimeElapsedColumn(),
            TimeRemainingColumn(),
            console=console,
        ) as progress:
            task = progress.add_task(f"[cyan]running {sweep_name}", total=len(configs))
            for label, kwargs in configs:
                progress.update(task, description=f"[cyan]{label[:40]}")
                try:
                    r = run_one(tape, label=label, seed=args.seed, **kwargs)
                    results.append(r)
                except Exception as e:
                    console.print(f"[red]  ✘ {label}: {e}[/]")
                progress.advance(task)

        all_results[sweep_name] = results
        print_results_table(results, f"{sweep_name.upper()} — RESULTS")
        print_summary(results, sweep_name)

    # ── Overall rankings across everything
    if len(sweep_names) > 1:
        console.rule("[bold bright_cyan]🌟 OVERALL — BEST OF ALL SWEEPS[/]")
        console.print()
        flat = [r for rs in all_results.values() for r in rs]
        print_rankings(flat)

    # ── Save to JSON
    if args.save:
        payload = {
            name: [asdict(r) for r in rs]
            for name, rs in all_results.items()
        }
        with open(args.save, "w") as f:
            json.dump(payload, f, indent=2, default=str)
        console.print(f"[dim]Results saved to {args.save}[/]\n")

    console.rule("[bold bright_green]✔ ALL SWEEPS COMPLETE[/]")


if __name__ == "__main__":
    main()
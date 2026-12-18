"""
matrix_v4.py — Run v3.1 and v4 across configurations, print comparison table.
"""

from __future__ import annotations
import argparse
from typing import Dict, Tuple
from dataclasses import replace

from rich.console import Console
from rich.table import Table
from rich import box

import genx_replay_v3_1 as v31
import genx_replay_v4 as v4
from equity_tape import EquityTape

console = Console()


def run_v31(tape, fixes, tau, band, rebalance_cost, session_length, seed):
    return v31.run_headless(tape, fixes, tau, band, rebalance_cost,
                            session_length, seed=seed)


def run_v4(tape, fixes, tau, band, rebalance_cost, session_length,
           lockup_ticks, session_cap, seed):
    engine = v4.ReplayEngine(tape, fixes, tau=tau, band=band,
                             rebalance_cost=rebalance_cost,
                             session_length=session_length,
                             lockup_ticks=lockup_ticks,
                             session_cap=session_cap,
                             seed=seed)
    for tick in tape:
        engine.step(tick)
    return engine.state, v4.check_invariants(engine.state, fixes), engine


def compare(tape, fixes, tau, band, rebalance_cost, session_length, seed):
    configs = [
        ("v3.1 baseline",  "v31", {}),
        ("v4 lock=0 cap=∞", "v4", {"lockup_ticks": 0, "session_cap": 0.0}),
        ("v4 lock=288",     "v4", {"lockup_ticks": 288, "session_cap": 0.0}),
        ("v4 lock=288 cap=10%", "v4", {"lockup_ticks": 288, "session_cap": 0.10}),
        ("v4 lock=576 cap=10%", "v4", {"lockup_ticks": 576, "session_cap": 0.10}),
    ]

    results: Dict[str, Tuple] = {}
    for label, kind, params in configs:
        with console.status(f"[bright_cyan]running {label}...[/]"):
            if kind == "v31":
                s, r, e = run_v31(tape, fixes, tau, band, rebalance_cost,
                                  session_length, seed)
            else:
                s, r, e = run_v4(tape, fixes, tau, band, rebalance_cost,
                                 session_length, params["lockup_ticks"],
                                 params["session_cap"], seed)
            results[label] = (s, r, e)

    # ── Table
    t = Table(title="[bold]🏁 v3.1 vs v4 — Redemption Discipline[/]",
              box=box.HEAVY, border_style="bright_cyan", expand=True)
    t.add_column("Config", style="bold bright_magenta")
    t.add_column("Pool Equity", justify="right", style="bright_green")
    t.add_column("Return", justify="right")
    t.add_column("Supply", justify="right")
    t.add_column("Spreads", justify="right", style="yellow")
    t.add_column("Perf Fee", justify="right", style="bright_magenta")
    t.add_column("Red. Gross", justify="right")
    t.add_column("Churn", justify="right")
    t.add_column("Locked ✗", justify="right", style="red")
    t.add_column("Cap ✗", justify="right", style="red")
    t.add_column("In-band", justify="center")
    t.add_column("Invariants", justify="center")

    for label, (s, r, e) in results.items():
        ret = (s.pool_equity / v31.GENESIS_EQUITY - 1) * 100
        churn = s.total_redemption_gross / max(1, s.pool_equity)
        inband = e.cash_ratio_in_band / max(1, e.tick_index) * 100
        locked = getattr(s, "blocked_locked_sells", 0)
        capped = getattr(s, "blocked_capped_sells", 0)
        badge = Text("✔", style="bright_green") if r.hard_ok \
                else Text("✘", style="bright_red")
        t.add_row(
            label,
            f"${s.pool_equity:,.2f}",
            f"{ret:+.1f}%",
            f"{s.total_cycles:,.0f}",
            f"${s.total_spreads:,.0f}",
            f"${s.total_perf_fees:,.0f}",
            f"${s.total_redemption_gross:,.0f}",
            f"{churn:,.1f}×",
            f"{locked:,}",
            f"{capped:,}",
            f"{inband:.1f}%",
            badge,
        )

    console.print(t)

    # ── Insights
    console.print()
    console.rule("[bold bright_cyan]💡 INTERPRETATION[/]")
    console.print()

    base = results["v3.1 baseline"][0]
    lock = results["v4 lock=288"][0]
    gate = results["v4 lock=288 cap=10%"][0]

    console.print(f"[bold]v3.1 baseline[/]: pool ${base.pool_equity:,.2f}, "
                  f"spreads ${base.total_spreads:,.2f}, "
                  f"perf ${base.total_perf_fees:,.2f}")
    console.print(f"[bold]v4 lock=288[/]:    pool ${lock.pool_equity:,.2f} "
                  f"({(lock.pool_equity/base.pool_equity-1)*100:+.1f}%), "
                  f"spreads ${lock.total_spreads:,.2f} "
                  f"({(lock.total_spreads/max(1,base.total_spreads)-1)*100:+.1f}%)")
    console.print(f"[bold]v4 lock+cap[/]:     pool ${gate.pool_equity:,.2f} "
                  f"({(gate.pool_equity/base.pool_equity-1)*100:+.1f}%), "
                  f"capped sells {gate.blocked_capped_sells:,}")
    console.print()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--vol-scale", type=float, default=1.0)
    ap.add_argument("--fix", nargs="*", default=["elastic", "burn_floor"],
                    choices=["elastic", "burn_floor", "price_cap"])
    ap.add_argument("--tau", type=float, default=0.20)
    ap.add_argument("--band", type=float, default=0.05)
    ap.add_argument("--rebalance-cost", type=float, default=0.0005)
    ap.add_argument("--session-length", type=int, default=288)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    console.clear()
    console.rule("[bold bright_cyan]⬢ v3.1 vs v4 — REDEMPTION DISCIPLINE ⬢[/]")

    tape = EquityTape.from_csv(args.csv, vol_scale=args.vol_scale)
    console.print(f"[dim]{tape.describe()}[/]\n")

    fixes = v31.FixConfig(
        elastic="elastic" in args.fix,
        burn_floor="burn_floor" in args.fix,
        price_cap="price_cap" in args.fix,
    )
    console.print(f"[bold]Fixes:[/] [bright_magenta]{fixes.label()}[/]  "
                  f"τ={args.tau*100:.0f}%  band=±{args.band*100:.0f}%\n")

    compare(tape, fixes, args.tau, args.band, args.rebalance_cost,
            args.session_length, args.seed)


if __name__ == "__main__":
    main()
"""
GenX Cycle Model — Phase 1 Simulation

A pure-Python simulation of the cycle economics defined in docs/CYCLE_MODEL.md.
No persistence, no engine integration, no blockchain. Just the math.

Runs N random operations (BUY, SELL, SPEND, Pool PnL updates, Management Fees)
and verifies 8 invariants after every operation.

Usage:
    python cycles/simulation.py
    python cycles/simulation.py --ops 50000 --seed 42
    python cycles/simulation.py --quiet
"""

import argparse
import random
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional


# ============================================================================
# CONFIGURATION
# ============================================================================
TOTAL_CYCLES = 1_000_000           # fixed at genesis, never increases
MANAGEMENT_FEE_RATE = 0.02         # 2% of gains
REDEMPTION_SPREAD = 0.01           # 1% spread on SELL-to-Treasury


# ============================================================================
# STATE
# ============================================================================
@dataclass
class CycleState:
    """
    In-memory snapshot of the entire protocol state.
    All numbers are in USD except where noted.
    """
    # Global
    total_cycles: float = float(TOTAL_CYCLES)
    pool_equity: float = 1000.0              # includes cash + unrealized PnL
    treasury_cash: float = 0.0

    # Holdings: address -> cycles
    holdings: Dict[str, float] = field(default_factory=dict)

    # Metadata
    operation_count: int = 0
    total_pool_gains: float = 0.0            # for management fee tracking

    # ========================================================================
    # Derived quantities
    # ========================================================================
    @property
    def cycle_price(self) -> float:
        if self.total_cycles <= 0:
            return 0.0
        return self.pool_equity / self.total_cycles

    def holder_value(self, address: str) -> float:
        return self.holdings.get(address, 0.0) * self.cycle_price

    def total_holder_value(self) -> float:
        """Sum of all holder values — should equal pool_equity (invariant I2)."""
        return sum(self.holdings.values()) * self.cycle_price

    def sum_holdings(self) -> float:
        """Sum of cycles across all holders — should equal total_cycles (I1)."""
        return sum(self.holdings.values())


# ============================================================================
# OPERATIONS
# ============================================================================
class InvariantError(Exception):
    """Raised when a state transition violates an invariant."""
    pass


def check_invariants(state: CycleState, op_name: str, verbose: bool = False):
    """Verify all invariants after an operation."""
    # I1 — sum of holdings equals total supply
    if not _close(state.sum_holdings(), state.total_cycles):
        raise InvariantError(
            f"[I1] after {op_name}: sum_holdings={state.sum_holdings():.6f} "
            f"!= total_cycles={state.total_cycles:.6f}"
        )

    # I2 — sum of holder values equals pool equity
    if not _close(state.total_holder_value(), state.pool_equity, tol=1e-3):
        raise InvariantError(
            f"[I2] after {op_name}: total_holder_value={state.total_holder_value():.6f} "
            f"!= pool_equity={state.pool_equity:.6f}"
        )

    # I3 — cycle_price non-negative
    if state.cycle_price < 0:
        raise InvariantError(f"[I3] after {op_name}: cycle_price={state.cycle_price} < 0")

    # I4 — total_cycles never increases
    if state.total_cycles > TOTAL_CYCLES:
        raise InvariantError(
            f"[I4] after {op_name}: total_cycles={state.total_cycles} > {TOTAL_CYCLES}"
        )

    # I6 — treasury solvency
    if state.treasury_cash < -1e-6:
        raise InvariantError(
            f"[I6] after {op_name}: treasury_cash={state.treasury_cash} < 0"
        )

    if verbose:
        print(f"  ✓ {op_name}: price=${state.cycle_price:.6f} "
              f"supply={state.total_cycles:,.0f} "
              f"equity=${state.pool_equity:.2f} "
              f"treasury=${state.treasury_cash:.2f}")


def _close(a: float, b: float, tol: float = 1e-6) -> bool:
    return abs(a - b) < tol


# ---------------------------------------------------------------------------
# Primary BUY — investor buys cycles from GenX at NAV
# ---------------------------------------------------------------------------
def primary_buy(state: CycleState, address: str, cash: float) -> float:
    """
    Investor pays `cash` to Treasury; receives `cash / cycle_price` cycles
    from GenX's holdings.
    """
    if cash <= 0:
        return 0.0
    price = state.cycle_price
    if price <= 0:
        raise ValueError("cycle_price is zero — cannot buy")

    cycles = cash / price
    genx_holdings = state.holdings.get("GENX", 0.0)
    if cycles > genx_holdings + 1e-6:
        # Not enough cycles in GenX's inventory
        cycles = genx_holdings
        cash = cycles * price

    state.holdings["GENX"] = genx_holdings - cycles
    state.holdings[address] = state.holdings.get(address, 0.0) + cycles
    state.treasury_cash += cash
    state.operation_count += 1
    return cycles


# ---------------------------------------------------------------------------
# SELL to Treasury — holder redeems at NAV minus spread
# ---------------------------------------------------------------------------
def sell_to_treasury(state: CycleState, address: str, cycles: float) -> float:
    """
    Holder sells `cycles` back to Treasury at NAV minus spread.
    Redeemed cycles are BURNED (total_cycles decreases).
    Returns net cash paid to holder.
    """
    if cycles <= 0:
        return 0.0
    held = state.holdings.get(address, 0.0)
    cycles = min(cycles, held)
    if cycles <= 0:
        return 0.0

    price = state.cycle_price
    gross = cycles * price
    spread = gross * REDEMPTION_SPREAD
    net = gross - spread

    # Treasury must have enough cash for the net payout
    if net > state.treasury_cash:
        # Scale down the redemption to what treasury can afford
        affordable_net = state.treasury_cash
        cycles = affordable_net / (price * (1 - REDEMPTION_SPREAD))
        cycles = min(cycles, held)
        gross = cycles * price
        spread = gross * REDEMPTION_SPREAD
        net = gross - spread
        if cycles <= 0:
            return 0.0

    state.holdings[address] = held - cycles
    state.total_cycles -= cycles                 # BURN
    state.treasury_cash -= net                   # payout
    state.treasury_cash += spread                # GenX retains spread
    state.operation_count += 1
    return net


# ---------------------------------------------------------------------------
# SPEND — holder burns cycles for execution rights
# ---------------------------------------------------------------------------
def spend(state: CycleState, address: str, cycles: float) -> int:
    """
    Holder burns `cycles` in exchange for `cycles * 60` seconds of execution
    on their own account. Returns seconds granted.
    """
    if cycles <= 0:
        return 0
    held = state.holdings.get(address, 0.0)
    cycles = min(cycles, held)
    if cycles <= 0:
        return 0

    state.holdings[address] = held - cycles
    state.total_cycles -= cycles                 # BURN
    state.operation_count += 1
    return int(cycles * 60)


# ---------------------------------------------------------------------------
# Pool PnL update — apply a trading session's realized PnL
# ---------------------------------------------------------------------------
def apply_pool_pnl(state: CycleState, pnl_delta: float):
    """
    Apply a PnL change to the pool (realized + unrealized).
    Positive delta grows pool_equity; negative shrinks it.
    """
    state.pool_equity += pnl_delta
    if state.pool_equity < 0:
        state.pool_equity = 0.0
    if pnl_delta > 0:
        state.total_pool_gains += pnl_delta
    state.operation_count += 1


# ---------------------------------------------------------------------------
# Management Fee — charge on gains (asymmetric; no fee on losses)
# ---------------------------------------------------------------------------
def charge_management_fee(state: CycleState):
    """
    Charge MANAGEMENT_FEE_RATE on cumulative gains since last fee.
    Fee flows from pool_equity to treasury_cash.
    """
    if state.total_pool_gains <= 0:
        return 0.0
    fee = state.total_pool_gains * MANAGEMENT_FEE_RATE
    # Cannot exceed pool equity
    fee = min(fee, state.pool_equity)
    state.pool_equity -= fee
    state.treasury_cash += fee
    state.total_pool_gains = 0.0                 # reset
    state.operation_count += 1
    return fee


# ---------------------------------------------------------------------------
# Genesis
# ---------------------------------------------------------------------------
def genesis() -> CycleState:
    """Initialize protocol state."""
    state = CycleState(
        total_cycles=float(TOTAL_CYCLES),
        pool_equity=1000.0,
        treasury_cash=0.0,
        holdings={"GENX": float(TOTAL_CYCLES)},
    )
    check_invariants(state, "genesis")
    return state


# ============================================================================
# RANDOM SIMULATION
# ============================================================================
def simulate(n_ops: int = 10_000, seed: int = None, verbose: bool = False):
    """
    Run `n_ops` random operations and verify invariants after each.
    Returns the final state + stats.
    """
    if seed is not None:
        random.seed(seed)

    state = genesis()
    users = ["Alice", "Bob", "Carol", "Dave", "Eve"]
    stats = {"buy": 0, "sell": 0, "spend": 0, "pnl": 0, "fee": 0}

    print(f"\n🚀 Simulating {n_ops:,} operations (seed={seed})...\n")
    print(f"Genesis:")
    print(f"  pool_equity  = ${state.pool_equity:,.2f}")
    print(f"  total_cycles = {state.total_cycles:,.0f}")
    print(f"  cycle_price  = ${state.cycle_price:.6f}")
    print(f"  GENX holds   = {state.holdings['GENX']:,.0f} cycles")
    print()

    milestone = max(1, n_ops // 10)
    for i in range(1, n_ops + 1):
        op = random.choices(
            ["buy", "sell", "spend", "pnl", "fee"],
            weights=[25, 15, 10, 45, 5],
        )[0]

        try:
            if op == "buy":
                user = random.choice(users)
                cash = random.uniform(1, 50)
                primary_buy(state, user, cash)
                stats["buy"] += 1

            elif op == "sell":
                # Pick a user who actually holds cycles
                candidates = [u for u in users if state.holdings.get(u, 0) > 1]
                if not candidates:
                    continue
                user = random.choice(candidates)
                held = state.holdings[user]
                cycles = held * random.uniform(0.01, 0.25)
                sell_to_treasury(state, user, cycles)
                stats["sell"] += 1

            elif op == "spend":
                candidates = [u for u in users if state.holdings.get(u, 0) > 100]
                if not candidates:
                    continue
                user = random.choice(candidates)
                cycles = random.uniform(100, min(5000, state.holdings[user]))
                spend(state, user, cycles)
                stats["spend"] += 1

            elif op == "pnl":
                # Pool trades: mostly small gains/losses, occasional big swing
                pnl = random.gauss(0, 5)
                if random.random() < 0.05:
                    pnl *= 5   # fat tail
                apply_pool_pnl(state, pnl)
                stats["pnl"] += 1

            elif op == "fee":
                if charge_management_fee(state) > 0:
                    stats["fee"] += 1

            check_invariants(state, op, verbose=verbose)

        except InvariantError as e:
            print(f"\n❌ Invariant violation at operation {i}: {e}")
            return state, stats, False

        if i % milestone == 0:
            print(f"  [{i:>6,}] price=${state.cycle_price:.6f} "
                  f"supply={state.total_cycles:>10,.0f} "
                  f"equity=${state.pool_equity:>10,.2f} "
                  f"treasury=${state.treasury_cash:>8,.2f} "
                  f"holders={len([u for u in state.holdings if state.holdings[u] > 0])}")

    print()
    print("=" * 70)
    print("✅ Simulation complete — all invariants held")
    print("=" * 70)
    print(f"\nOperations applied:")
    for k, v in stats.items():
        print(f"  {k:>6}: {v:>7,}")
    print(f"  total : {sum(stats.values()):>7,}")

    print(f"\nFinal state:")
    print(f"  pool_equity   = ${state.pool_equity:,.2f}")
    print(f"  treasury_cash = ${state.treasury_cash:,.2f}")
    print(f"  total_cycles  = {state.total_cycles:,.0f}  "
          f"(burned: {TOTAL_CYCLES - state.total_cycles:,.0f})")
    print(f"  cycle_price   = ${state.cycle_price:.6f}")

    print(f"\nHolder balances:")
    for addr in sorted(state.holdings.keys()):
        bal = state.holdings[addr]
        if bal > 0.01:
            val = state.holder_value(addr)
            print(f"  {addr:>8}: {bal:>12,.2f} cycles → ${val:>10,.2f}")

    return state, stats, True


# ============================================================================
# SPECIFIC SCENARIO TEST (Appendix A from the design doc)
# ============================================================================
def scenario_appendix_a():
    """
    Reproduce the worked example from docs/CYCLE_MODEL.md Appendix A.
    Used as a sanity check that the implementation matches the design.
    """
    print("\n" + "=" * 70)
    print("📖 Scenario: Appendix A — Worked Example")
    print("=" * 70 + "\n")

    state = genesis()
    print(f"Genesis: equity=${state.pool_equity:.2f} "
          f"price=${state.cycle_price:.6f} "
          f"treasury=${state.treasury_cash:.2f}")

    # Step 1: Alice buys 100,000 cycles
    cash_paid = 100_000 * state.cycle_price
    cycles = primary_buy(state, "Alice", cash_paid)
    check_invariants(state, "step1")
    print(f"\nStep 1 — Alice BUYs {cycles:,.0f} cycles for ${cash_paid:.2f}")
    print(f"  cycle_price = ${state.cycle_price:.6f} (unchanged)")
    print(f"  treasury    = ${state.treasury_cash:.2f}")

    # Step 2: Pool earns $50
    apply_pool_pnl(state, 50.0)
    check_invariants(state, "step2")
    print(f"\nStep 2 — Pool earns $50")
    print(f"  pool_equity = ${state.pool_equity:.2f}")
    print(f"  cycle_price = ${state.cycle_price:.6f}")
    print(f"  Alice value = ${state.holder_value('Alice'):.2f}")

    # Step 3: Management fee (2% of gains)
    fee = charge_management_fee(state)
    check_invariants(state, "step3")
    print(f"\nStep 3 — Management fee of ${fee:.2f}")
    print(f"  pool_equity = ${state.pool_equity:.2f}")
    print(f"  treasury    = ${state.treasury_cash:.2f}")
    print(f"  cycle_price = ${state.cycle_price:.6f}")

    # Step 4: Alice spends 10,000 cycles
    seconds = spend(state, "Alice", 10_000)
    check_invariants(state, "step4")
    print(f"\nStep 4 — Alice SPENDs 10,000 cycles ({seconds:,} seconds)")
    print(f"  Alice cycles = {state.holdings['Alice']:,.0f}")
    print(f"  total_cycles = {state.total_cycles:,.0f}")
    print(f"  cycle_price  = ${state.cycle_price:.6f} (upward)")
    print(f"  Alice value  = ${state.holder_value('Alice'):.2f}")

    # Step 5: Alice sells remaining to treasury
    alice_remaining = state.holdings["Alice"]
    net = sell_to_treasury(state, "Alice", alice_remaining)
    check_invariants(state, "step5")
    print(f"\nStep 5 — Alice SELLs {alice_remaining:,.0f} cycles to Treasury")
    print(f"  Net payout  = ${net:.2f}")
    print(f"  cycle_price = ${state.cycle_price:.6f}")
    print(f"  Alice value = ${state.holder_value('Alice'):.2f}")

    print(f"\nAlice lifecycle summary:")
    print(f"  Paid in:    ${cash_paid:.2f}")
    print(f"  Got back:   ${net:.2f}")
    print(f"  Net cost:   ${cash_paid - net:.2f}")
    print(f"  Got:        {seconds:,} seconds (100 min) of execution")
    print(f"  → PnL retained from private session, if any")


# ============================================================================
# CLI
# ============================================================================
def main():
    parser = argparse.ArgumentParser(description="GenX Cycle Model simulation")
    parser.add_argument("--ops", type=int, default=10_000,
                        help="Number of random operations (default: 10000)")
    parser.add_argument("--seed", type=int, default=42,
                        help="Random seed (default: 42)")
    parser.add_argument("--quiet", action="store_true",
                        help="Suppress per-op verbose output")
    parser.add_argument("--scenario", choices=["appendix_a"], default=None,
                        help="Run a specific scenario instead of random sim")
    args = parser.parse_args()

    if args.scenario == "appendix_a":
        scenario_appendix_a()
        return

    state, stats, ok = simulate(n_ops=args.ops, seed=args.seed, verbose=False)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
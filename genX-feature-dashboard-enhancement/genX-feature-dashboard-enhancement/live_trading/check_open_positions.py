"""
check_open_positions.py — Verify actual open positions from MT5 against edge matrices.

Sources of truth:
  1. MT5 positions_get() — the ONLY authoritative list of open positions
  2. Edge matrix router — the schedule that should authorize each one

Reads MT5 directly. Does NOT rely on stale events.jsonl or missing open_positions.json.
"""
import sys
import json
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------------------
# PATH SETUP
# ---------------------------------------------------------------------------
PROJECT_ROOT = Path(r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement")
LIVE_TRADING_DIR = PROJECT_ROOT / "live_trading"
MATRIX_DIR = PROJECT_ROOT / "optimized_strategies"
ROTATION_FILE = MATRIX_DIR / "matrix_rotation.json"

for _p in (PROJECT_ROOT, LIVE_TRADING_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------
def main():
    print("=" * 80)
    print("  OPEN POSITIONS DIAGNOSTIC")
    print("=" * 80)
    print()

    # --- 1. Connect to MT5 and get positions
    print("[1/3] Connecting to MT5...")
    try:
        import MetaTrader5 as mt5
    except ImportError:
        print("  ✗ MetaTrader5 not installed")
        return 1

    if not mt5.initialize():
        print(f"  ✗ MT5 init failed: {mt5.last_error()}")
        return 1

    account = mt5.account_info()
    if account is None:
        print("  ✗ No account (open MT5 terminal and log in first)")
        return 1

    print(f"  ✓ Connected: account={account.login} server={account.server} "
          f"balance={account.balance:.2f}")

    # --- 2. Fetch positions
    print()
    print("[2/3] Querying MT5 for open positions...")
    positions = mt5.positions_get()
    if positions is None:
        print("  ⚠ No positions (or query failed)")
        positions = []

    print(f"  Found {len(positions)} open position(s) in MT5")
    print()

    if len(positions) == 0:
        print("  ✓ No open positions — nothing to diagnose")
        mt5.shutdown()
        return 0

    # --- 3. Load edge matrix router
    print("[3/3] Loading edge matrix router...")
    try:
        from edge_matrix_router import EdgeMatrixRouter
    except ImportError as e:
        print(f"  ✗ Cannot import router: {e}")
        mt5.shutdown()
        return 1

    if not ROTATION_FILE.exists():
        print(f"  ✗ Rotation file missing: {ROTATION_FILE}")
        mt5.shutdown()
        return 1

    router = EdgeMatrixRouter(
        rotation_path=str(ROTATION_FILE),
        matrix_dir=str(MATRIX_DIR),
        verbose=True,
    )
    if not router.load():
        print("  ✗ Router failed to load")
        mt5.shutdown()
        return 1

    stats = router.stats()
    print(f"  ✓ Loaded: prob={stats['prob_loaded']} allow={stats['allow_loaded']}")
    print()

    # --- 4. Diagnose each position
    print("=" * 80)
    print("  PER-POSITION VERIFICATION")
    print("=" * 80)

    now = datetime.now()
    day, phases = router._resolve_day_and_phases(now)
    print(f"  Day: {day}  |  Active phases: {phases if phases else 'NONE'}")
    print()

    # Symbol reverse map (MT5 → GenX)
    try:
        from mt5_connection_multi_terminal_v1 import MT5_TO_GENX_MAP
    except ImportError:
        MT5_TO_GENX_MAP = {}

    valid = []
    invalid = []
    unknown = []

    for pos in positions:
        mt5_symbol = pos.symbol
        genx_symbol = MT5_TO_GENX_MAP.get(mt5_symbol, mt5_symbol)
        ticket = pos.ticket
        comment = pos.comment or ""
        direction = "BUY" if pos.type == mt5.ORDER_TYPE_BUY else "SELL"
        lot = pos.volume
        entry_price = pos.price_open
        current_price = pos.price_current
        profit = pos.profit

        # Extract strategy from comment
        # comment format: "GenX" or "SYNTHX_<strategy>"
        strategy = "unknown"
        if comment.startswith("SYNTHX_"):
            strategy = comment[7:].replace("_", " ")
        # MT5 doesn't store full strategy name in comment, so this is best-effort

        print(f"\n[{ticket}] {direction} {lot} {genx_symbol} (MT5: {mt5_symbol})")
        print(f"  Comment:       {comment!r}")
        print(f"  Strategy hint: {strategy}")
        print(f"  Entry:         {entry_price}")
        print(f"  Current:       {current_price}")
        print(f"  P&L:           ${profit:.2f}")

        # We can't definitively know the strategy from MT5 — try router with unknown
        # and multiple regimes to see if ANY combination allows it
        regimes_to_try = [
            "STRONG_TREND_UP", "STRONG_TREND_DOWN",
            "RANGING", "WEAK_TREND", "ANY",
        ]
        sessions_to_try = [
            "LONDON", "NY_OVERLAP", "NY", "ASIAN", "DEAD_ZONE",
        ]

        # If we have a strategy hint, test that first
        strategies_to_try = []
        if strategy != "unknown" and strategy:
            strategies_to_try.append(f"quantX: {strategy}")
            strategies_to_try.append(strategy)
        strategies_to_try.extend([
            "quantX: adx_trend",  # fallback
            strategy or "unknown",
        ])

        found_allow = None
        for strat in strategies_to_try:
            for regime in regimes_to_try:
                for session in sessions_to_try:
                    d = router.decide(strat, genx_symbol, regime, session, now)
                    if d.allowed:
                        found_allow = (strat, regime, session, d)
                        break
                if found_allow:
                    break
            if found_allow:
                break

        if found_allow:
            strat, regime, session, d = found_allow
            print(f"  ✓ MATCHED (best guess):")
            print(f"      strategy={strat}")
            print(f"      regime={regime}")
            print(f"      session={session}")
            print(f"      matrix={d.matrix_name}")
            print(f"      phase={d.day_phase}")
            valid.append(pos)
        else:
            print(f"  ✗ NO MATCHED COMBINATION FOUND")
            print(f"      → Position exists in MT5 but no edge matrix authorizes it")
            print(f"      → This position should NOT be open per current schedule")
            print(f"      → Likely opened when:")
            print(f"        • Matrix files were missing (fallback to BLOCKLIST only)")
            print(f"        • Regime was different at open time")
            print(f"        • Edge router was disabled at open time")
            invalid.append(pos)

    mt5.shutdown()

    # --- 5. Summary
    print()
    print("=" * 80)
    print("  SUMMARY")
    print("=" * 80)
    print(f"  Total positions in MT5: {len(positions)}")
    print(f"  Match an edge matrix:   {len(valid)}")
    print(f"  No matching matrix:     {len(invalid)}")
    print()

    if invalid:
        print("POSITIONS THAT SHOULD NOT BE OPEN:")
        for pos in invalid:
            genx = MT5_TO_GENX_MAP.get(pos.symbol, pos.symbol)
            print(f"  ✗ [{pos.ticket}] {genx} @ {pos.price_open} "
                  f"P&L: ${pos.profit:.2f}")
        print()
        print("RECOMMENDATION:")
        print("  1. Close these positions manually via MT5 terminal")
        print("  2. Restart engine with edge matrices loaded correctly")
        print("  3. Only allow trades that pass edge router decisions")

    if valid:
        print("PROPERLY AUTHORIZED POSITIONS:")
        for pos in valid:
            genx = MT5_TO_GENX_MAP.get(pos.symbol, pos.symbol)
            print(f"  ✓ [{pos.ticket}] {genx} @ {pos.price_open}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
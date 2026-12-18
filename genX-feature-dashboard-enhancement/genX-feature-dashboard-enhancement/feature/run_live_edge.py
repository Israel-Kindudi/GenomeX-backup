#!/usr/bin/env python
"""
run_live.py — CLI for the GenX live engine with auto-detection.

Auto-detects:
- Rotation schedules (rotation_matrices_v2/rotation_schedule.json, etc.)
- quantX strategies (via strategy_loader)
- Regime bridge availability
- Engine type (legacy vs quantX vs auto)

Interactive prompts:
- Rotation schedule selection (if multiple found)
- Matrix role confirmation (primary/secondary)
- Live-mode confirmation

Usage:
    python run_live.py                                    # Interactive
    python run_live.py --demo --cycles 5                  # Quick test
    python run_live.py --rotation-schedule path.json      # Explicit
    python run_live.py --no-rotation --live               # Legacy mode
    python run_live.py --engine quantX --live             # quantX only
"""

import os
import sys
import json
import argparse
import time
from datetime import datetime
from pathlib import Path

_THIS_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _THIS_DIR.parent

for _p in (_PROJECT_ROOT, _THIS_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


# ============================================================================
# ENGINE IMPORT
# ============================================================================
_ENGINE_SOURCE = None
_ENGINE_SUPPORTS_ROTATION = False
_ENGINE_SUPPORTS_MULTI_MATRIX = False
BLOCKLIST = {}

try:
    from live_trading.live_trading_engine_rotated import (
        LiveTradingEngine, BLOCKLIST as _BL,
        RotationSchedule, QUANTX_AVAILABLE,
    )
    _ENGINE_SOURCE = "rotated"
    _ENGINE_SUPPORTS_ROTATION = True
    _ENGINE_SUPPORTS_MULTI_MATRIX = True
    BLOCKLIST = _BL
    print(f"✅ Engine: rotated (multi-matrix) | quantX: {'available' if QUANTX_AVAILABLE else 'unavailable'}")
except Exception as e:
    print(f"⚠️ Rotated engine unavailable: {e}")
    try:
        from live_trading.live_trading_ml_gate_v2 import LiveTradingEngine, BLOCKLIST as _BL
        _ENGINE_SOURCE = "live_ml_gate"
        BLOCKLIST = _BL
        print("✅ Engine: live_ml_gate (no rotation)")
    except Exception as e2:
        print(f"❌ No engine available: {e2}")
        sys.exit(1)


# ============================================================================
# DEFAULT CONFIG
# ============================================================================
DEFAULT_CONFIG = {
    "engine": "auto",
    "symbols": None,
    "strategies": None,
    "demo": True,
    "cycles": 100,
    "interval": 16,
    "risk": 1.0,
    "terminal": None,
    "max_positions": 7,
    "max_per_strategy": 3,
    "use_optimized": False,
    "breakeven_trigger": 0.4,
    "profit_lock_fraction": 0.5,
    "use_regime_detection": True,
    "use_fourrier_gate": False,
    "fourrier_symbols": ["BreakX 1200"],
    "fourrier_buy_threshold": 0.5,
    "fourrier_sell_threshold": 0.5,
    "enable_stacking": False,
    "max_size_multiplier": 1.5,
    "rotation_schedule": None,
    "show_rotation_preview": True,
}


# ============================================================================
# ROTATION DISCOVERY
# ============================================================================
DEFAULT_ROTATION_DIRS = [
    "rotation_matrices_v2",
    "rotation_matrices",
    "configs/rotation",
    "live_trading/rotation_matrices",
]


def discover_rotation_schedules(search_dirs=None):
    search_dirs = search_dirs or DEFAULT_ROTATION_DIRS
    found = []
    for d in search_dirs:
        if not os.path.isdir(d):
            continue
        for pattern in ["rotation_schedule.json", f"**/rotation_schedule.json"]:
            for path in __import__("glob").glob(os.path.join(d, pattern), recursive=True):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        sched = json.load(f)
                except Exception:
                    continue
                matrices = sched.get("matrices", {})
                engines = list(sched.get("routing", {}).keys())
                roles = {}
                for name, info in matrices.items():
                    role = info.get("role", "primary")
                    roles[role] = roles.get(role, 0) + 1
                found.append({
                    "path": os.path.abspath(path),
                    "version": sched.get("version", "unknown"),
                    "generated_at": sched.get("generated_at", "unknown"),
                    "engines": engines,
                    "matrices_count": len(matrices),
                    "roles": roles,
                    "total_cells": sum(m.get("cells", 0) for m in matrices.values()),
                    "total_pnl": sum(m.get("expected_pnl", 0) for m in matrices.values()),
                    "mtime": os.path.getmtime(path),
                })
    seen = set()
    unique = []
    for s in sorted(found, key=lambda x: x["mtime"], reverse=True):
        if s["path"] not in seen:
            seen.add(s["path"])
            unique.append(s)
    return unique


def prompt_rotation_choice(schedules, engine_name):
    compatible = [s for s in schedules
                  if engine_name in s["engines"] or "legacy" in s["engines"]]
    if not compatible:
        print(f"\n⚠️ No compatible schedules for engine '{engine_name}'")
        return None

    print("\n" + "=" * 70)
    print(f"🔁 ROTATION SCHEDULES ({len(compatible)})")
    print("=" * 70)
    for i, s in enumerate(compatible, 1):
        age_h = (datetime.now().timestamp() - s["mtime"]) / 3600
        age_str = f"{age_h:.0f}h ago" if age_h < 48 else f"{age_h/24:.1f}d ago"
        role_str = " | ".join(f"{k}:{v}" for k, v in s["roles"].items())
        print(f"\n  [{i}] {s['path']}")
        print(f"      version={s['version']}  generated={s['generated_at']} ({age_str})")
        print(f"      engines={s['engines']}  matrices={s['matrices_count']}")
        print(f"      roles=({role_str})  cells={s['total_cells']}  pnl=${s['total_pnl']:,.0f}")

    print(f"\n  [{len(compatible)+1}] Skip rotation")
    while True:
        try:
            c = input(f"\nActivate which? [1-{len(compatible)+1}, default=1]: ").strip() or "1"
            idx = int(c) - 1
            if 0 <= idx < len(compatible):
                return compatible[idx]["path"]
            if idx == len(compatible):
                return None
            print(f"Enter 1-{len(compatible)+1}")
        except (ValueError, KeyboardInterrupt, EOFError):
            raise


# ============================================================================
# ARGUMENT PARSER
# ============================================================================
def build_parser():
    p = argparse.ArgumentParser(description="Run the GenX live engine.")
    p.add_argument("-c", "--config", type=str, default=None)
    p.add_argument("--engine", choices=["legacy", "quantX", "auto"], default=None)
    p.add_argument("--rotation-schedule", type=str, default=None)
    p.add_argument("--rotation-dir", type=str, default=None)
    p.add_argument("--no-rotation", action="store_true", default=False)
    p.add_argument("--auto-rotation", action="store_true", default=False)
    p.add_argument("--no-preview", action="store_true", default=False,
                   help="Disable next-rotation preview in console.")
    p.add_argument("--symbols", type=str, default=None)
    p.add_argument("--strategies", type=str, default=None)
    p.add_argument("--demo", action="store_true", default=False)
    p.add_argument("--live", action="store_true", default=False)
    p.add_argument("--cycles", type=int, default=None)
    p.add_argument("--interval", type=int, default=None)
    p.add_argument("--risk", type=float, default=None)
    p.add_argument("--terminal", type=str, default=None)
    p.add_argument("--max-positions", type=int, default=None)
    p.add_argument("--max-per-strategy", type=int, default=None)
    p.add_argument("--use-optimized", action="store_true", default=False)
    p.add_argument("--breakeven", type=float, default=None)
    p.add_argument("--profit-lock", type=float, default=None)
    p.add_argument("--no-regime", action="store_true", default=False)
    p.add_argument("--use-fourrier-gate", action="store_true", default=False)
    p.add_argument("--fourrier-symbols", type=str, default=None)
    p.add_argument("--fourrier-buy-threshold", type=float, default=None)
    p.add_argument("--fourrier-sell-threshold", type=float, default=None)
    p.add_argument("--enable-stacking", action="store_true", default=False)
    p.add_argument("--max-size-multiplier", type=float, default=None)
    return p


# ============================================================================
# MAIN
# ============================================================================
def main():
    args = build_parser().parse_args()

    # Load config
    config_overrides = {}
    if args.config:
        try:
            with open(args.config) as f:
                config_overrides = json.load(f)
            print(f"✅ Loaded config: {args.config}")
        except Exception as e:
            print(f"⚠️ Config load failed: {e}")

    engine_name = (args.engine or config_overrides.get("engine")
                   or DEFAULT_CONFIG["engine"])

    # Rotation resolution
    rotation_path = None
    rotation_reason = ""

    if args.no_rotation:
        rotation_reason = "disabled by --no-rotation"
    elif args.rotation_schedule:
        if os.path.exists(args.rotation_schedule):
            rotation_path = args.rotation_schedule
            rotation_reason = "explicit --rotation-schedule"
        else:
            print(f"❌ Path not found: {args.rotation_schedule}")
            return 1
    elif config_overrides.get("rotation_schedule"):
        cand = config_overrides["rotation_schedule"]
        if os.path.exists(cand):
            rotation_path = cand
            rotation_reason = "from config"
    elif not _ENGINE_SUPPORTS_ROTATION:
        rotation_reason = f"engine {_ENGINE_SOURCE} doesn't support rotation"
    else:
        search = [args.rotation_dir] if args.rotation_dir else None
        schedules = discover_rotation_schedules(search)
        if not schedules:
            rotation_reason = "no schedules found"
            print(f"ℹ️ No rotation schedules in {search or DEFAULT_ROTATION_DIRS}")
        elif args.auto_rotation:
            compatible = [s for s in schedules
                         if engine_name in s["engines"] or "legacy" in s["engines"]]
            if compatible:
                rotation_path = compatible[0]["path"]
                rotation_reason = "auto-selected newest"
                print(f"🔁 Auto-rotation: {rotation_path}")
        else:
            try:
                rotation_path = prompt_rotation_choice(schedules, engine_name)
                rotation_reason = ("user-selected" if rotation_path
                                   else "user-skipped")
            except KeyboardInterrupt:
                print("\nAborted.")
                return 1

    # Merge config (DEFAULT → file → CLI → rotation)
    merged = DEFAULT_CONFIG.copy()
    merged.update(config_overrides)
    if args.symbols:
        merged["symbols"] = [s.strip() for s in args.symbols.split(",") if s.strip()]
    if args.strategies:
        merged["strategies"] = [s.strip() for s in args.strategies.split(",") if s.strip()]
    if args.engine:
        merged["engine"] = args.engine
    if args.live:
        merged["demo"] = False
    elif args.demo:
        merged["demo"] = True
    if args.cycles is not None:
        merged["cycles"] = args.cycles
    if args.interval is not None:
        merged["interval"] = args.interval
    if args.risk is not None:
        merged["risk"] = args.risk
    if args.terminal:
        merged["terminal"] = args.terminal
    if args.max_positions is not None:
        merged["max_positions"] = args.max_positions
    if args.max_per_strategy is not None:
        merged["max_per_strategy"] = args.max_per_strategy
    if args.use_optimized:
        merged["use_optimized"] = True
    if args.breakeven is not None:
        merged["breakeven_trigger"] = args.breakeven
    if args.profit_lock is not None:
        merged["profit_lock_fraction"] = args.profit_lock
    if args.no_regime:
        merged["use_regime_detection"] = False
    if args.use_fourrier_gate:
        merged["use_fourrier_gate"] = True
    if args.fourrier_symbols:
        merged["fourrier_symbols"] = [s.strip() for s in args.fourrier_symbols.split(",") if s.strip()]
    if args.fourrier_buy_threshold is not None:
        merged["fourrier_buy_threshold"] = args.fourrier_buy_threshold
    if args.fourrier_sell_threshold is not None:
        merged["fourrier_sell_threshold"] = args.fourrier_sell_threshold
    if args.enable_stacking:
        merged["enable_stacking"] = True
    if args.max_size_multiplier is not None:
        merged["max_size_multiplier"] = args.max_size_multiplier
    if args.no_preview:
        merged["show_rotation_preview"] = False

    merged["rotation_schedule"] = rotation_path

    # Resolved config display
    print("\n" + "=" * 70)
    print("📋 RESOLVED CONFIG")
    print("=" * 70)
    print(f"   Engine source    : {_ENGINE_SOURCE}")
    print(f"   Engine name      : {merged.get('engine', 'auto')}")
    print(f"   Demo mode        : {merged.get('demo', True)}")
    print(f"   Cycles           : {merged.get('cycles', 100)}")
    print(f"   Interval         : {merged.get('interval', 16)}s")
    print(f"   Risk             : {merged.get('risk', 1.0)}%")
    print(f"   Max positions    : {merged.get('max_positions', 7)}")
    print(f"   Max per strategy : {merged.get('max_per_strategy', 3)}")
    print(f"   Regime detection : {merged.get('use_regime_detection', True)}")
    print(f"   Fourrier gate    : {merged.get('use_fourrier_gate', False)}")
    print(f"   Stacking         : {merged.get('enable_stacking', False)}")
    print(f"   Blocklist entries: {len(BLOCKLIST)}")
    if rotation_path:
        print(f"   🔁 ROTATION      : ENABLED")
        print(f"      Schedule      : {rotation_path}")
        print(f"      Selection     : {rotation_reason}")
        print(f"      Preview       : {'on' if merged.get('show_rotation_preview', True) else 'off'}")
    else:
        print(f"   ⚪ Rotation      : DISABLED ({rotation_reason})")
    print("=" * 70)

    # Live confirmation
    if not merged.get("demo", True):
        print("\n⚠️  LIVE MODE — Type 'CONFIRM' to place real orders: ", end="")
        if input().strip() != "CONFIRM":
            print("Aborted.")
            return 0

    # Build engine
    kwargs = {
        "symbols": merged.get("symbols") or None,
        "strategy_list": merged.get("strategies") or None,
        "demo_mode": merged.get("demo", True),
        "verbose": True,
        "risk_per_trade": merged.get("risk", 1.0),
        "terminal_path": merged.get("terminal") or None,
        "max_total_positions": merged.get("max_positions", 7),
        "max_positions_per_strategy": merged.get("max_per_strategy", 3),
        "use_optimized": merged.get("use_optimized", False),
        "breakeven_trigger": merged.get("breakeven_trigger", 0.4),
        "profit_lock_fraction": merged.get("profit_lock_fraction", 0.5),
        "use_regime_detection": merged.get("use_regime_detection", True),
        "enable_stacking": merged.get("enable_stacking", False),
        "max_size_multiplier": merged.get("max_size_multiplier", 1.5),
        "use_fourrier_gate": merged.get("use_fourrier_gate", False),
        "fourrier_symbols": merged.get("fourrier_symbols", ["BreakX 1200"]),
        "fourrier_buy_threshold": merged.get("fourrier_buy_threshold", 0.5),
        "fourrier_sell_threshold": merged.get("fourrier_sell_threshold", 0.5),
    }

    if _ENGINE_SUPPORTS_ROTATION:
        kwargs["rotation_schedule_path"] = rotation_path
        kwargs["show_rotation_preview"] = merged.get("show_rotation_preview", True)
        kwargs["engine_name"] = merged.get("engine", "auto")

    try:
        engine = LiveTradingEngine(**kwargs)
    except TypeError as e:
        print(f"⚠️ Constructor rejected args: {e}; retrying without rotation params")
        for k in ("rotation_schedule_path", "show_rotation_preview", "engine_name"):
            kwargs.pop(k, None)
        engine = LiveTradingEngine(**kwargs)

    print(f"\n🚀 Starting engine: {merged.get('cycles')} cycles @ {merged.get('interval')}s")
    try:
        engine.run(cycles=merged.get("cycles", 100),
                   bars=500,
                   interval=merged.get("interval", 16))
    except KeyboardInterrupt:
        print("\n⚠️ Interrupted")
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
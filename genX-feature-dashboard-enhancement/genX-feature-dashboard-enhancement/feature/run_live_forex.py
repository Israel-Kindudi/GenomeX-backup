#!/usr/bin/env python
"""
run_live_forex.py — CLI entry point for the GenX forex live engine.

Mirror of run_live_gate.py with market_type="forex" hardwired.

Supports:
- Interactive config (if no --config and no --symbols/--strategies)
- Config file loading (-c / --config) — defaults to utils/forex_config_interactive.json
- CLI overrides for most settings
- Optional Fourrier LabX gate (default off — no forex models exist)
- Optional stacking (default off — no forex probability matrix exists)

Separate session dir from the synthetic engine (live_results/forex_session_*),
so both engines can run in parallel in separate processes.
"""

import os
import sys
import json
import argparse
import time
from pathlib import Path

_THIS_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _THIS_DIR.parent
_QUANTX_ROOT = Path(r"C:\Users\PC\GenomeX\quantX")
for _path in (_PROJECT_ROOT, _THIS_DIR, _QUANTX_ROOT):
    if _path.exists() and str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

_QUANTX_AVAILABLE = False
_QUANTX_STRATEGIES = []
_QUANTX_ERROR = None
try:
    from strategy_loader import list_quantx_strategies as _list_quantx
    _QUANTX_STRATEGIES = _list_quantx()
    _QUANTX_AVAILABLE = True
except Exception as _e:
    _QUANTX_ERROR = str(_e)

# ---- Import the engine (with ML gate + market_type support) ----
try:
    from live_trading.live_regime_detection_v2_1 import (
        LiveTradingEngine, BLOCKLIST, FOREX_BLOCKLIST, STRATEGY_CLASS_MAP,
    )
    _ENGINE_SOURCE = "live_ml_gate_v2"
except Exception as e:
    print(f"❌ live_trading_ml_gate_v2 failed to import: {e}")
    sys.exit(1)

# ---- Import forex config ----
try:
    from config_forex import (
        FOREX_SYMBOLS,
        FOREX_RISK_PER_TRADE,
        FOREX_INITIAL_CAPITAL,
    )
    _FOREX_CONFIG_OK = True
except Exception as e:
    print(f"❌ config_forex.py missing or unreadable: {e}")
    sys.exit(1)


# ============================================================================
# INTERACTIVE CONFIG HELPERS (forex-tailored)
# ============================================================================
DEFAULT_CONFIG_PATH = str(_PROJECT_ROOT / "utils" / "forex_config_interactive.json")

# Curated default strategy list for forex. Reads from a hardcoded set until
# we have forex-specific backtests to drive the selection.
FOREX_STRATEGY_LIST_DEFAULT = [
    "Scalping RSI+VWMA (default)",
    "Scalping DMI+MACD (default)",
    "Scalping BB+MACD+TM (default)",
    "Trend Following ADX (default)",
]

# A reasonable subset of the 14 pairs for the default config. User can
# override with --symbols or by editing the config file.
FOREX_SYMBOLS_DEFAULT = [
    "EURUSD_i", "GBPUSD_i", "USDJPY_i",
    "AUDUSD_i", "USDCAD_i",
    "EURJPY_i", "GBPJPY_i",
]

DEFAULT_CONFIG = {
    "symbols": FOREX_SYMBOLS_DEFAULT,
    "strategies": FOREX_STRATEGY_LIST_DEFAULT,
    "demo": True,
    "cycles": 10000,
    "interval": 12,               # forex cycles are slower than synthetic
    "risk": FOREX_RISK_PER_TRADE,
    "terminal": None,
    "max_positions": 15,           # conservative for forex
    "max_per_strategy": 4,
    "use_optimized": False,       # no forex optimized params yet
    "breakeven_trigger": 0.4,
    "profit_lock_fraction": 0.5,
    "use_regime_detection": True,
    "require_manual_confirm": True,
    # ML gate + stacking — off by default for forex
    "use_fourrier_gate": False,
    "fourrier_symbols": [],
    "fourrier_buy_threshold": 0.5,
    "fourrier_sell_threshold": 0.5,
    "enable_stacking": True,
    "max_size_multiplier": 1.0,
    "enable_edge_router": False,
    "edge_rotation_path": None,
    "edge_matrix_dir": None,
    "market_type": "forex",       # hardwired; kept in config for clarity
}


# ---- Try to use the shared interactive_config helpers if present ----
try:
    from utils.interactive_config import (
        prompt_user as _prompt_user,
    )
    _HAVE_SHARED_PROMPT = True
except Exception:
    _HAVE_SHARED_PROMPT = False


def save_config(config, path=None):
    path = path or DEFAULT_CONFIG_PATH
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as f:
        json.dump(config, f, indent=2)
    print(f"Config saved: {path}")


def load_config(path=None):
    path = path or DEFAULT_CONFIG_PATH
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r") as f:
            return json.load(f)
    except Exception as e:
        print(f"⚠️ Failed to load config {path}: {e}")
        return None


def prompt_user():
    """
    Minimal forex-tailored interactive prompt. The synthetic engine uses
    a richer prompt; this one intentionally stays small so it doesn't
    drag in synthetic-specific questions (Fourrier gate symbols, etc.).
    """
    cfg = DEFAULT_CONFIG.copy()
    print("\n" + "=" * 70)
    print("📋 FOREX CONFIGURATION")
    print("=" * 70)

    # Symbols
    print(f"\nAvailable symbols (default selection: {len(cfg['symbols'])}):")
    print(f"  {FOREX_SYMBOLS}")
    syms = input(
        "Enter comma-separated symbols, or press Enter for default: "
    ).strip()
    if syms:
        cfg["symbols"] = [s.strip() for s in syms.split(",") if s.strip()]

    # Strategies
    print(f"\nAvailable strategies (default selection: {len(cfg['strategies'])}):")
    for s in FOREX_STRATEGY_LIST_DEFAULT:
        print(f"  - {s}")
    strs = input(
        "Enter comma-separated strategies, or press Enter for default: "
    ).strip()
    if strs:
        cfg["strategies"] = [s.strip() for s in strs.split(",") if s.strip()]

    # Demo / live
    mode = input("\nRun in demo mode? (y/n) [default=y]: ").strip().lower()
    cfg["demo"] = mode not in ("n", "no")

    # Cycles
    cyc = input("Number of cycles [default=100]: ").strip()
    if cyc.isdigit():
        cfg["cycles"] = int(cyc)

    # Interval
    itv = input("Seconds between cycles [default=60]: ").strip()
    if itv.isdigit():
        cfg["interval"] = int(itv)

    # Risk
    rk = input(f"Risk per trade % [default={cfg['risk']}]: ").strip()
    try:
        if rk:
            cfg["risk"] = float(rk)
    except ValueError:
        pass

    print("=" * 70)
    return cfg


# ============================================================================
# CONFIG FILE LOADER
# ============================================================================
def load_config_file(path: str) -> dict:
    if not os.path.exists(path):
        print(f"⚠️ Config file not found: {path}")
        return {}


def auto_populate_quantx_strategies(config: dict, load_all: bool = False) -> dict:
    if not _QUANTX_AVAILABLE:
        return config
    existing = config.get("strategies", [])
    if existing and not load_all:
        return config
    if load_all:
        config["strategies"] = list(_QUANTX_STRATEGIES)
        print(f"Auto-populated all {len(_QUANTX_STRATEGIES)} QuantX strategies")
        return config

    safe_subset = [
        "quantX: adx_trend",
        "quantX: donchian_breakout",
        "quantX: ema_ribbon_trend",
        "quantX: macd_histogram_trend",
        "quantX: atr_channel_breakout",
        "quantX: rsi_bollinger_reversion",
        "quantX: vwap_reversion",
        "quantX: zscore_reversion",
        "quantX: hurst_regime_switch",
        "quantX: trend_pullback_continuation",
    ]
    available = set(_QUANTX_STRATEGIES)
    config["strategies"] = [name for name in safe_subset if name in available]
    if not config["strategies"]:
        config["strategies"] = list(_QUANTX_STRATEGIES[:10])
    print(f"Auto-populated {len(config['strategies'])} QuantX strategies")
    return config


def validate_config(config: dict) -> list:
    errors = []
    if not isinstance(config.get("symbols"), list):
        errors.append("symbols must be a list")
    if not isinstance(config.get("strategies"), list):
        errors.append("strategies must be a list")
    risk = config.get("risk", FOREX_RISK_PER_TRADE)
    if not isinstance(risk, (int, float)) or not 0 < risk <= 100:
        errors.append(f"risk must be 0 < risk <= 100, got {risk}")
    for key, minimum in (("cycles", 1), ("interval", 1),
                         ("max_positions", 1), ("max_per_strategy", 1)):
        value = config.get(key)
        if not isinstance(value, int) or value < minimum:
            errors.append(f"{key} must be >= {minimum}, got {value}")
    if (isinstance(config.get("max_positions"), int)
            and isinstance(config.get("max_per_strategy"), int)
            and config["max_per_strategy"] > config["max_positions"]):
        errors.append("max_per_strategy cannot exceed max_positions")
    unknown = [name for name in config.get("strategies", [])
               if name not in STRATEGY_CLASS_MAP]
    if unknown:
        errors.append("unknown strategies: " + ", ".join(unknown))
    return errors


def confirm_live_mode(config: dict, auto_confirm: bool,
                      require_confirm_flag: bool) -> bool:
    if config.get("demo", True):
        return True
    require_confirm = config.get("require_manual_confirm", True)
    if auto_confirm:
        require_confirm = False
    if require_confirm_flag:
        require_confirm = True
    if require_confirm:
        print("\nLIVE FOREX MODE - Type 'CONFIRM' to place real orders: ", end="")
        try:
            return input().strip() == "CONFIRM"
        except (EOFError, KeyboardInterrupt):
            print("\nAborted.")
            return False
    print("\nLIVE FOREX MODE - confirmation skipped; starting in 5 seconds")
    try:
        time.sleep(5)
    except KeyboardInterrupt:
        print("\nAborted.")
        return False
    return True
    try:
        with open(path, "r") as f:
            data = json.load(f)
        print(f"✅ Loaded config: {path}")
        return data if isinstance(data, dict) else {}
    except Exception as e:
        print(f"⚠️ Failed to parse config {path}: {e}")
        return {}


# ============================================================================
# MAIN
# ============================================================================
def main():
    parser = argparse.ArgumentParser(
        description="Run the GenX forex live trading engine "
                    "(market_type=forex, separate from the synthetic engine)."
    )
    parser.add_argument("-c", "--config", type=str, default=None,
                        help=f"Load configuration from JSON "
                             f"(default: {DEFAULT_CONFIG_PATH}).")
    parser.add_argument("--list-quantx", action="store_true",
                        help="List available QuantX strategies and exit.")
    parser.add_argument("--all-quantx", action="store_true",
                        help="Use all discovered QuantX strategies.")
    parser.add_argument("--symbols", type=str, default=None,
                        help="Comma-separated forex symbols (overrides config).")
    parser.add_argument("--strategies", type=str, default=None,
                        help="Comma-separated strategies (overrides config).")
    parser.add_argument("--demo", action="store_true", default=False,
                        help="Run in demo mode (no real orders).")
    parser.add_argument("--live", action="store_true", default=False,
                        help="Run in live mode (real orders).")
    parser.add_argument("--auto-confirm", action="store_true", default=False,
                        help="Skip the live confirmation prompt and wait five seconds.")
    parser.add_argument("--require-confirm", action="store_true", default=False,
                        help="Require typed confirmation for live mode.")
    parser.add_argument("--cycles", type=int, default=None,
                        help="Number of cycles to run.")
    parser.add_argument("--interval", type=int, default=None,
                        help="Seconds between cycles.")
    parser.add_argument("--risk", type=float, default=None,
                        help="Risk per trade (percent).")
    parser.add_argument("--terminal", type=str, default=None,
                        help="Path to MT5 terminal executable.")
    parser.add_argument("--max-positions", type=int, default=None,
                        help="Max total open positions.")
    parser.add_argument("--max-per-strategy", type=int, default=None,
                        help="Max positions per strategy.")
    parser.add_argument("--use-optimized", action="store_true", default=False,
                        help="Use optimized strategy parameters "
                             "(no forex optimized params exist yet).")
    parser.add_argument("--breakeven", type=float, default=None,
                        help="Breakeven trigger (fraction of TP distance).")
    parser.add_argument("--profit-lock", type=float, default=None,
                        help="Profit lock fraction at breakeven.")
    parser.add_argument("--no-regime", action="store_true", default=False,
                        help="Disable regime detection.")
    parser.add_argument("--enable-edge-router", action="store_true", default=False,
                        help="Enable schedule-driven edge-matrix authorization.")
    parser.add_argument("--no-edge", action="store_true", default=False,
                        help="Disable edge-matrix authorization.")
    parser.add_argument("--edge-rotation", default=None,
                        help="Override edge rotation schedule path.")
    parser.add_argument("--edge-matrix-dir", default=None,
                        help="Override edge matrix directory.")

    # ---- Fourrier gate (present but default off for forex) ----
    parser.add_argument("--use-fourrier-gate", action="store_true", default=False,
                        help="Enable Fourrier LabX gate "
                             "(no forex models exist — engine will "
                             "auto-disable if none match).")
    parser.add_argument("--fourrier-symbols", type=str, default=None,
                        help="Comma-separated symbols for Fourrier gate.")
    parser.add_argument("--fourrier-buy-threshold", type=float, default=None,
                        help="Minimum p(regime_up_next_5) to allow BUY.")
    parser.add_argument("--fourrier-sell-threshold", type=float, default=None,
                        help="Maximum p(regime_up_next_5) to allow SELL.")

    # ---- Stacking (present but default off for forex) ----
    parser.add_argument("--enable-stacking", action="store_true", default=False,
                        help="Enable hierarchical size multiplier "
                             "(no forex probability matrix exists yet).")
    parser.add_argument("--max-size-multiplier", type=float, default=None,
                        help="Hard cap on size multiplier.")

    args = parser.parse_args()

    if args.list_quantx:
        print(f"\n=== QuantX strategies ({len(_QUANTX_STRATEGIES)}) ===")
        if _QUANTX_AVAILABLE:
            for name in _QUANTX_STRATEGIES:
                print(f"  {name}")
        else:
            print(f"QuantX unavailable: {_QUANTX_ERROR}")
        return 0

    # ========================================================================
    # 1. Load config file
    # ========================================================================
    config_overrides = {}
    config_path = args.config or DEFAULT_CONFIG_PATH
    if os.path.exists(config_path):
        config_overrides = load_config_file(config_path)
    elif args.config:
        # user passed an explicit --config that doesn't exist — warn, don't fail
        print(f"⚠️ Config file not found: {args.config}")

    # ========================================================================
    # 2. Interactive prompt if no config was provided at all
    # ========================================================================
    config_from_interactive = None
    if (not args.config and not args.symbols and not args.strategies
            and not args.all_quantx):
        print("No configuration provided. Entering interactive forex setup...")
        saved = load_config(DEFAULT_CONFIG_PATH)
        if saved:
            print("\n✅ Found previous forex configuration:")
            for k, v in saved.items():
                print(f"   {k}: {v}")
            use_saved = input(
                "Use this configuration? (y/n) [default=y]: "
            ).strip().lower()
            if use_saved in ("", "y", "yes"):
                config_from_interactive = saved

        if config_from_interactive is None:
            try:
                config_from_interactive = prompt_user()
            except Exception as e:
                print(f"⚠️ Interactive prompt failed: {e}")
                config_from_interactive = DEFAULT_CONFIG.copy()

    # ========================================================================
    # 3. Merge: DEFAULT → config file → interactive → CLI
    # ========================================================================
    merged = DEFAULT_CONFIG.copy()

    if config_overrides:
        merged.update(config_overrides)

    if config_from_interactive:
        merged.update(config_from_interactive)

    # CLI overrides
    if args.symbols:
        merged["symbols"] = [s.strip() for s in args.symbols.split(",") if s.strip()]
    if args.strategies:
        merged["strategies"] = [s.strip() for s in args.strategies.split(",") if s.strip()]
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
    if args.terminal is not None:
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
    if args.enable_edge_router:
        merged["enable_edge_router"] = True
    if args.no_edge:
        merged["enable_edge_router"] = False
    if args.edge_rotation:
        merged["edge_rotation_path"] = args.edge_rotation
    if args.edge_matrix_dir:
        merged["edge_matrix_dir"] = args.edge_matrix_dir

    if args.require_confirm:
        merged["require_manual_confirm"] = True

    merged = auto_populate_quantx_strategies(merged, load_all=args.all_quantx)

    # Hardwired for this entry point — cannot be overridden
    merged["market_type"] = "forex"

    merged["strategies"] = list(dict.fromkeys(merged.get("strategies", [])))
    errors = validate_config(merged)
    if errors:
        print("\nCONFIG ERRORS:")
        for error in errors:
            print(f"  - {error}")
        return 1
    if not merged["strategies"]:
        print("No strategies selected. Use --strategies, --all-quantx, or config.")
        return 1

    config_to_save = merged

    # ========================================================================
    # 4. Save config only if interactive was used
    # ========================================================================
    if config_from_interactive is not None:
        try:
            save_config(config_to_save, DEFAULT_CONFIG_PATH)
        except Exception as e:
            print(f"⚠️ Could not save config: {e}")

    # ========================================================================
    # 5. Print resolved configuration
    # ========================================================================
    print("\n" + "=" * 70)
    print("📋 RESOLVED FOREX CONFIGURATION")
    print("=" * 70)
    print(f"   Engine source:        {_ENGINE_SOURCE}")
    print(f"   QuantX bridge:        {'available (' + str(len(_QUANTX_STRATEGIES)) + ')' if _QUANTX_AVAILABLE else 'unavailable'}")
    print(f"   Market type:          {config_to_save.get('market_type')}")
    print(f"   Symbols:              {config_to_save.get('symbols', [])}")
    print(f"   Strategies:           {config_to_save.get('strategies', [])}")
    print(f"   Demo mode:            {config_to_save.get('demo', True)}")
    print(f"   Cycles:               {config_to_save.get('cycles', 100)}")
    print(f"   Interval:             {config_to_save.get('interval', 60)}s")
    print(f"   Risk per trade:       {config_to_save.get('risk', 1.0)}%")
    print(f"   Max total positions:  {config_to_save.get('max_positions', 5)}")
    print(f"   Max per strategy:     {config_to_save.get('max_per_strategy', 2)}")
    print(f"   Use optimized:        {config_to_save.get('use_optimized', False)}")
    print(f"   Breakeven trigger:    {config_to_save.get('breakeven_trigger', 0.4)}")
    print(f"   Profit lock fraction: {config_to_save.get('profit_lock_fraction', 0.5)}")
    print(f"   Regime detection:     {config_to_save.get('use_regime_detection', True)}")
    print(f"   Forex blocklist:      {len(FOREX_BLOCKLIST)} entries")
    print(f"   Fourrier gate:        {config_to_save.get('use_fourrier_gate', False)} "
          f"(no forex models yet)")
    print(f"   Stacking enabled:     {config_to_save.get('enable_stacking', False)}")
    print(f"   Max size multiplier:  {config_to_save.get('max_size_multiplier', 1.0)}")
    print(f"   Edge router:          {config_to_save.get('enable_edge_router', False)}")
    print(f"   Edge rotation path:   {config_to_save.get('edge_rotation_path') or 'auto'}")
    print(f"   Edge matrix dir:      {config_to_save.get('edge_matrix_dir') or 'auto'}")
    print("=" * 70)

    # ========================================================================
    # 6. Build engine
    # ========================================================================
    symbols = config_to_save.get("symbols") or None
    strategies = config_to_save.get("strategies") or None
    terminal_path = config_to_save.get("terminal") or None

    if not confirm_live_mode(config_to_save, args.auto_confirm,
                             args.require_confirm):
        print("Aborted.")
        return 0

    engine = LiveTradingEngine(
        symbols=symbols,
        strategy_list=strategies,
        demo_mode=config_to_save.get("demo", True),
        verbose=True,
        risk_per_trade=config_to_save.get("risk", FOREX_RISK_PER_TRADE),
        terminal_path=terminal_path,
        max_total_positions=config_to_save.get("max_positions", 5),
        max_positions_per_strategy=config_to_save.get("max_per_strategy", 2),
        use_optimized=config_to_save.get("use_optimized", False),
        breakeven_trigger=config_to_save.get("breakeven_trigger", 0.4),
        profit_lock_fraction=config_to_save.get("profit_lock_fraction", 0.5),
        use_regime_detection=config_to_save.get("use_regime_detection", True),
        use_fourrier_gate=config_to_save.get("use_fourrier_gate", False),
        fourrier_symbols=config_to_save.get("fourrier_symbols", []),
        fourrier_buy_threshold=config_to_save.get("fourrier_buy_threshold", 0.5),
        fourrier_sell_threshold=config_to_save.get("fourrier_sell_threshold", 0.5),
        enable_stacking=config_to_save.get("enable_stacking", False),
        max_size_multiplier=config_to_save.get("max_size_multiplier", 1.0),
        market_type="forex",
        enable_edge_router=config_to_save.get("enable_edge_router", False),
        edge_rotation_path=config_to_save.get("edge_rotation_path"),
        edge_matrix_dir=config_to_save.get("edge_matrix_dir"),
    )

    # ========================================================================
    # 7. Run
    # ========================================================================
    cycles = config_to_save.get("cycles", 100)
    interval = config_to_save.get("interval", 60)
    engine.run(cycles=cycles, bars=500, interval=interval)
    return 0


if __name__ == "__main__":
    main()
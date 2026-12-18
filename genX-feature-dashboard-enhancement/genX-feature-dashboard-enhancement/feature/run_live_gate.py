#!/usr/bin/env python
"""
run_live_gate.py — CLI entry point for the GenX live engine.

Auto-detects quantX availability, forwards edge_* config keys,
and preserves CONFIRM safety.
"""
import os
import sys
import json
import argparse
import time
from pathlib import Path

# ---------------------------------------------------------------------------
# PATHS
# ---------------------------------------------------------------------------
_THIS_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _THIS_DIR.parent
_QUANTX_ROOT = Path(r"C:\Users\PC\GenomeX\quantX")

for _p in (_PROJECT_ROOT, _THIS_DIR, _QUANTX_ROOT):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# ---------------------------------------------------------------------------
# QUANTX DETECTION
# ---------------------------------------------------------------------------
_QUANTX_AVAILABLE = False
_QUANTX_STRATEGIES = []
_QUANTX_ERROR = None

try:
    from strategy_loader import list_quantx_strategies as _list_quantx
    _QUANTX_STRATEGIES = _list_quantx()
    _QUANTX_AVAILABLE = True
except Exception as _e:
    _QUANTX_AVAILABLE = False
    _QUANTX_ERROR = str(_e)

# ---------------------------------------------------------------------------
# ENGINE IMPORT
# ---------------------------------------------------------------------------
_ENGINE_OK = False
_ENGINE_SOURCE = "unknown"
BLOCKLIST = {}

try:
    from live_trading.live_trading_ml_gate_v2 import LiveTradingEngine, BLOCKLIST
    _ENGINE_SOURCE = "live_ml_gate"
    _ENGINE_OK = True
except Exception as _e:
    print(f"⚠ Primary engine import failed ({_e})")
    print("  Trying fallback...")
    try:
        from live_trading.live_regime_detection import LiveTradingEngine
        _ENGINE_SOURCE = "live_regime_detection"
        _ENGINE_OK = True
    except Exception as _e2:
        print(f"✗ Fallback also failed: {_e2}")
        _ENGINE_OK = False

# ---------------------------------------------------------------------------
# REGIME BRIDGE
# ---------------------------------------------------------------------------
_REGIME_BRIDGE_OK = False
try:
    from live_trading.quantx_regime_bridge import RegimeBridge, detect_session
    _REGIME_BRIDGE_OK = True
except Exception:
    RegimeBridge = None
    detect_session = None

# ---------------------------------------------------------------------------
# INTERACTIVE CONFIG
# ---------------------------------------------------------------------------
try:
    from utils.interactive_config import (
        DEFAULT_CONFIG, prompt_user, save_config, load_config,
    )
except Exception:
    DEFAULT_CONFIG_PATH = "utils/live_config_interactive.json"

    DEFAULT_CONFIG = {
        "symbols": ["BreakX 1200"],
        "strategies": [],
        "demo": True,
        "cycles": 100,
        "interval": 16,
        "risk": 1.0,
        "terminal": None,
        "max_positions": 7,
        "max_positions_symbol": 2,
        "max_per_strategy": 3,
        "use_optimized": True,
        "breakeven_trigger": 0.4,
        "profit_lock_fraction": 0.5,
        "use_regime_detection": True,
        "require_manual_confirm": True,
        "use_fourrier_gate": False,
        "fourrier_symbols": ["BreakX 1200"],
        "fourrier_buy_threshold": 0.5,
        "fourrier_sell_threshold": 0.5,
        "enable_stacking": False,
        "max_size_multiplier": 1.5,
        "min_strategy_votes": 2,
        "min_edge_win_rate": 0.65,
        "min_edge_samples": 5,
        "enable_edge_exploration": True,
        "exploration_min_votes": 7,
        "exploration_min_vote_share": 0.70,
        "exploration_size_multiplier": 0.25,
        "max_exploration_open_per_cell": 1,
    }

    def save_config(config, path=None):
        path = path or DEFAULT_CONFIG_PATH
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w") as f:
            json.dump(config, f, indent=2)
        print(f"Config saved: {path}")

    def load_config(path=None):
        path = path or DEFAULT_CONFIG_PATH
        if not os.path.exists(path):
            return None
        try:
            with open(path) as f:
                return json.load(f)
        except Exception as e:
            print(f"⚠ Failed to load config {path}: {e}")
            return None

    def prompt_user(*args, **kwargs):
        return DEFAULT_CONFIG.copy()

# ---------------------------------------------------------------------------
# CONFIG VALIDATION
# ---------------------------------------------------------------------------
def validate_config(cfg: dict) -> list:
    errors = []
    if "symbols" in cfg and not isinstance(cfg["symbols"], list):
        errors.append("symbols must be a list")
    if "strategies" in cfg and not isinstance(cfg["strategies"], list):
        errors.append("strategies must be a list")
    risk = cfg.get("risk", 1.0)
    if not isinstance(risk, (int, float)) or risk <= 0 or risk > 10:
        errors.append(f"risk must be 0 < risk <= 10, got {risk}")
    interval = cfg.get("interval", 16)
    if not isinstance(interval, (int, float)) or interval < 1:
        errors.append(f"interval must be >= 1, got {interval}")
    cycles = cfg.get("cycles", 100)
    if not isinstance(cycles, int) or cycles < 1:
        errors.append(f"cycles must be >= 1, got {cycles}")
    max_pos = cfg.get("max_positions", 7)
    if not isinstance(max_pos, int) or max_pos < 1:
        errors.append(f"max_positions must be >= 1, got {max_pos}")
    max_per = cfg.get("max_per_strategy", 3)
    if not isinstance(max_per, int) or max_per < 1:
        errors.append(f"max_per_strategy must be >= 1, got {max_per}")
    if max_per > max_pos:
        errors.append(f"max_per_strategy ({max_per}) > max_positions ({max_pos})")
    max_per_symbol = cfg.get("max_positions_symbol", 2)
    if not isinstance(max_per_symbol, int) or isinstance(max_per_symbol, bool) or max_per_symbol < 1:
        errors.append(f"max_positions_symbol must be an integer >= 1, got {max_per_symbol}")
    return errors


def load_config_file(path: str) -> dict:
    if not os.path.exists(path):
        print(f"⚠ Config file not found: {path}")
        return {}
    try:
        with open(path) as f:
            data = json.load(f)
        if not isinstance(data, dict):
            print(f"⚠ Config is not a dict: {path}")
            return {}
        print(f"✓ Loaded config: {path}")
        return data
    except Exception as e:
        print(f"⚠ Failed to parse config {path}: {e}")
        return {}


# ---------------------------------------------------------------------------
# AUTO-POPULATE STRATEGIES
# ---------------------------------------------------------------------------
def auto_populate_quantx_strategies(config: dict, load_all: bool = False) -> dict:
    if not _QUANTX_AVAILABLE:
        return config
    existing = config.get("strategies", [])
    if existing and not load_all:
        return config
    if load_all:
        config["strategies"] = list(_QUANTX_STRATEGIES)
        print(f"✓ Auto-populated ALL {len(_QUANTX_STRATEGIES)} quantX strategies")
        return config
    SAFE_SUBSET = [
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
    safe = [s for s in SAFE_SUBSET if s in available]
    config["strategies"] = safe if safe else list(_QUANTX_STRATEGIES[:10])
    print(f"✓ Auto-populated {len(config['strategies'])} quantX strategies")
    return config


# ---------------------------------------------------------------------------
# CONFIRM
# ---------------------------------------------------------------------------
def confirm_live_mode(config: dict, auto_confirm: bool, require_confirm_flag: bool) -> bool:
    is_live = not config.get("demo", True)
    if not is_live:
        return True
    require_confirm = config.get("require_manual_confirm", True)
    if auto_confirm:
        require_confirm = False
    if require_confirm_flag:
        require_confirm = True
    if require_confirm:
        print()
        print("⚠️  LIVE MODE — Type 'CONFIRM' to place real orders: ", end="")
        try:
            user_input = input().strip()
        except (EOFError, KeyboardInterrupt):
            print("\nAborted.")
            return False
        if user_input != "CONFIRM":
            print("Aborted.")
            return False
        return True
    print()
    print("⚠️  LIVE MODE — CONFIRM skipped")
    print("    Starting in 5 seconds... Ctrl+C to abort.")
    try:
        time.sleep(5)
    except KeyboardInterrupt:
        print("\nAborted.")
        return False
    return True


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="GenX live engine")
    p.add_argument("-c", "--config", default=None)
    p.add_argument("--list-quantx", action="store_true", default=False)
    p.add_argument("--all-quantx", action="store_true", default=False)
    p.add_argument("--symbols", default=None)
    p.add_argument("--strategies", default=None)
    p.add_argument("--demo", action="store_true", default=False)
    p.add_argument("--live", action="store_true", default=False)
    p.add_argument("--auto-confirm", action="store_true", default=False)
    p.add_argument("--require-confirm", action="store_true", default=False)
    p.add_argument("--cycles", type=int, default=None)
    p.add_argument("--interval", type=int, default=None)
    p.add_argument("--risk", type=float, default=None)
    p.add_argument("--max-positions", type=int, default=None)
    p.add_argument("--max-positions-symbol", type=int, default=None,
                   help="Maximum concurrent positions per symbol (default: 2).")
    p.add_argument("--max-per-strategy", type=int, default=None)
    p.add_argument("--breakeven", type=float, default=None)
    p.add_argument("--profit-lock", type=float, default=None)
    p.add_argument("--terminal", default=None)
    p.add_argument("--use-optimized", action="store_true", default=False)
    p.add_argument("--no-regime", action="store_true", default=False)
    p.add_argument("--use-fourrier-gate", action="store_true", default=False)
    p.add_argument("--fourrier-symbols", default=None)
    p.add_argument("--fourrier-buy-threshold", type=float, default=None)
    p.add_argument("--fourrier-sell-threshold", type=float, default=None)
    p.add_argument("--enable-stacking", action="store_true", default=False)
    p.add_argument("--max-size-multiplier", type=float, default=None)
    p.add_argument("--min-strategy-votes", type=int, default=None,
                   help="Minimum agreeing strategy signals required for an entry (minimum 2).")
    p.add_argument("--min-edge-win-rate", type=float, default=None,
                   help="Minimum exact edge-cell win rate, from 0 to 1 (default 0.65).")
    p.add_argument("--min-edge-samples", type=int, default=None,
                   help="Minimum historical trades in the exact edge cell (default 5).")
    p.add_argument("--no-edge-exploration", action="store_true", default=False,
                   help="Disable small, flagged probes for allow-listed cells with insufficient probability data.")
    p.add_argument("--exploration-min-votes", type=int, default=None)
    p.add_argument("--exploration-min-vote-share", type=float, default=None)
    p.add_argument("--exploration-size-multiplier", type=float, default=None)
    p.add_argument("--max-exploration-open-per-cell", type=int, default=None)
    # Edge overrides
    p.add_argument("--edge-rotation", default=None)
    p.add_argument("--edge-matrix-dir", default=None)
    p.add_argument("--no-edge", action="store_true", default=False,
                   help="Disable edge matrix router")
    return p


def run_interactive_setup() -> dict:
    saved = load_config(DEFAULT_CONFIG_PATH)
    if saved:
        print("\n✅ Found previous config:")
        for k, v in list(saved.items())[:10]:
            print(f"   {k}: {v}")
        use = input("Use? (y/n) [y]: ").strip().lower()
        if use in ("", "y", "yes"):
            return saved
    try:
        return prompt_user()
    except Exception as e:
        print(f"⚠ Prompt failed: {e}")
        return DEFAULT_CONFIG.copy()


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------
def main():
    parser = build_parser()
    args = parser.parse_args()

    if args.list_quantx:
        print(f"\n=== quantX strategies ({len(_QUANTX_STRATEGIES)}) ===")
        if _QUANTX_AVAILABLE:
            for s in _QUANTX_STRATEGIES:
                print(f"  {s}")
        else:
            print(f"✗ Unavailable: {_QUANTX_ERROR}")
        return 0

    if not _ENGINE_OK:
        print("✗ No engine available.")
        return 1

    print()
    if _QUANTX_AVAILABLE:
        print(f"✓ quantX bridge: {len(_QUANTX_STRATEGIES)} strategies")
    else:
        print(f"⚠ quantX unavailable: {_QUANTX_ERROR}")

    # Load config
    overrides = {}
    if args.config:
        overrides = load_config_file(args.config)

    interactive = None
    if not args.config and not args.symbols and not args.strategies and not args.all_quantx:
        print("\nNo config — entering interactive setup...")
        interactive = run_interactive_setup()

    # Merge
    merged = DEFAULT_CONFIG.copy()
    if overrides:
        merged.update(overrides)
    if interactive:
        merged.update(interactive)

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
    if args.max_positions_symbol is not None:
        merged["max_positions_symbol"] = args.max_positions_symbol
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
        merged["fourrier_symbols"] = [s.strip() for s in args.fourrier_symbols.split(",")]
    if args.fourrier_buy_threshold is not None:
        merged["fourrier_buy_threshold"] = args.fourrier_buy_threshold
    if args.fourrier_sell_threshold is not None:
        merged["fourrier_sell_threshold"] = args.fourrier_sell_threshold
    if args.enable_stacking:
        merged["enable_stacking"] = True
    if args.max_size_multiplier is not None:
        merged["max_size_multiplier"] = args.max_size_multiplier
    if args.min_strategy_votes is not None:
        merged["min_strategy_votes"] = args.min_strategy_votes
    if args.min_edge_win_rate is not None:
        merged["min_edge_win_rate"] = args.min_edge_win_rate
    if args.min_edge_samples is not None:
        merged["min_edge_samples"] = args.min_edge_samples
    if args.no_edge_exploration:
        merged["enable_edge_exploration"] = False
    if args.exploration_min_votes is not None:
        merged["exploration_min_votes"] = args.exploration_min_votes
    if args.exploration_min_vote_share is not None:
        merged["exploration_min_vote_share"] = args.exploration_min_vote_share
    if args.exploration_size_multiplier is not None:
        merged["exploration_size_multiplier"] = args.exploration_size_multiplier
    if args.max_exploration_open_per_cell is not None:
        merged["max_exploration_open_per_cell"] = args.max_exploration_open_per_cell

    # Edge overrides
    if args.edge_rotation:
        merged["edge_rotation_path"] = args.edge_rotation
    if args.edge_matrix_dir:
        merged["edge_matrix_dir"] = args.edge_matrix_dir
    if args.no_edge:
        merged["enable_edge_router"] = False

    # Auto-populate strategies
    merged = auto_populate_quantx_strategies(merged, load_all=args.all_quantx)

    # Validate
    errors = validate_config(merged)
    if errors:
        print("\n✗ CONFIG ERRORS:")
        for e in errors:
            print(f"   • {e}")
        return 1

    if not merged.get("strategies"):
        print("\n✗ No strategies. Use --strategies, --all-quantx, or config.")
        return 1
    if merged.get("min_strategy_votes", 2) < 2:
        print("\n✗ min_strategy_votes must be at least 2.")
        return 1
    if not 0 <= merged.get("min_edge_win_rate", 0.65) <= 1:
        print("\n✗ min_edge_win_rate must be between 0 and 1.")
        return 1
    if merged.get("min_edge_samples", 5) < 1:
        print("\n✗ min_edge_samples must be at least 1.")
        return 1
    if merged.get("exploration_min_votes", 7) < merged.get("min_strategy_votes", 2):
        print("\n✗ exploration_min_votes cannot be below min_strategy_votes.")
        return 1
    if not 0.5 <= merged.get("exploration_min_vote_share", 0.70) <= 1:
        print("\n✗ exploration_min_vote_share must be between 0.5 and 1.")
        return 1
    if not 0.1 <= merged.get("exploration_size_multiplier", 0.25) <= 0.5:
        print("\n✗ exploration_size_multiplier must be between 0.1 and 0.5.")
        return 1
    if merged.get("max_exploration_open_per_cell", 1) < 1:
        print("\n✗ max_exploration_open_per_cell must be at least 1.")
        return 1

    if interactive is not None:
        try:
            save_config(merged, DEFAULT_CONFIG_PATH)
        except Exception as e:
            print(f"⚠ Save failed: {e}")

    # Print resolved
    print("\n" + "=" * 70)
    print("📋 RESOLVED CONFIGURATION")
    print("=" * 70)
    print(f"   Engine source:        {_ENGINE_SOURCE}")
    print(f"   Regime bridge:        {'available' if _REGIME_BRIDGE_OK else 'unavailable'}")
    print(f"   quantX bridge:        {'available (' + str(len(_QUANTX_STRATEGIES)) + ')' if _QUANTX_AVAILABLE else 'unavailable'}")

    symbols = merged.get("symbols", [])
    print(f"   Symbols ({len(symbols)}):")
    for s in symbols[:15]:
        print(f"      - {s}")
    if len(symbols) > 15:
        print(f"      ... +{len(symbols)-15}")

    strategies = merged.get("strategies", [])
    qx = sum(1 for s in strategies if s.startswith("quantX"))
    print(f"   Strategies ({len(strategies)}): quantX={qx} native={len(strategies)-qx}")
    for s in strategies[:10]:
        print(f"      - {s}")
    if len(strategies) > 10:
        print(f"      ... +{len(strategies)-10}")

    print(f"   Demo:                 {merged.get('demo', True)}")
    print(f"   Confirm required:     {merged.get('require_manual_confirm', True)}")
    print(f"   Cycles:               {merged.get('cycles', 100)}")
    print(f"   Interval:             {merged.get('interval', 16)}s")
    print(f"   Risk:                 {merged.get('risk', 1.0)}%")
    print(f"   Max positions:        {merged.get('max_positions', 7)}")
    print(f"   Max per symbol:       {merged.get('max_positions_symbol', 2)}")
    print(f"   Max per strategy:     {merged.get('max_per_strategy', 3)}")
    print(f"   Edge router:          {merged.get('enable_edge_router', True)}")
    print(f"   Edge rotation path:   {merged.get('edge_rotation_path', 'auto')}")
    print(f"   Edge matrix dir:      {merged.get('edge_matrix_dir', 'auto')}")
    print(f"   Strategy votes:       {merged.get('min_strategy_votes', 2)} minimum, strict majority")
    print(f"   Edge win rate:        {merged.get('min_edge_win_rate', 0.65):.1%} minimum")
    print(f"   Edge sample count:    {merged.get('min_edge_samples', 5)} minimum")
    print(f"   Native blocklist:     {len(BLOCKLIST)} entries")
    print("=" * 70)

    if not confirm_live_mode(merged, args.auto_confirm, args.require_confirm):
        return 0

    # Build engine
    engine_kwargs = {
        "symbols": merged.get("symbols") or None,
        "strategy_list": merged.get("strategies") or None,
        "demo_mode": merged.get("demo", True),
        "verbose": True,
        "risk_per_trade": merged.get("risk", 1.0),
        "terminal_path": merged.get("terminal") or None,
        "max_total_positions": merged.get("max_positions", 7),
        "max_positions_symbol": merged.get("max_positions_symbol", 2),
        "max_positions_per_strategy": merged.get("max_per_strategy", 3),
        "use_optimized": merged.get("use_optimized", True),
        "breakeven_trigger": merged.get("breakeven_trigger", 0.4),
        "profit_lock_fraction": merged.get("profit_lock_fraction", 0.5),
        "use_regime_detection": merged.get("use_regime_detection", True),
        "use_fourrier_gate": merged.get("use_fourrier_gate", False),
        "fourrier_symbols": merged.get("fourrier_symbols", ["BreakX 1200"]),
        "fourrier_buy_threshold": merged.get("fourrier_buy_threshold", 0.5),
        "fourrier_sell_threshold": merged.get("fourrier_sell_threshold", 0.5),
        "enable_stacking": merged.get("enable_stacking", False),
        "max_size_multiplier": merged.get("max_size_multiplier", 1.5),
        "enable_edge_router": merged.get("enable_edge_router", True),
        "min_strategy_votes": merged.get("min_strategy_votes", 2),
        "min_edge_win_rate": merged.get("min_edge_win_rate", 0.65),
        "min_edge_samples": merged.get("min_edge_samples", 5),
        "enable_edge_exploration": merged.get("enable_edge_exploration", True),
        "exploration_min_votes": merged.get("exploration_min_votes", 7),
        "exploration_min_vote_share": merged.get("exploration_min_vote_share", 0.70),
        "exploration_size_multiplier": merged.get("exploration_size_multiplier", 0.25),
        "max_exploration_open_per_cell": merged.get("max_exploration_open_per_cell", 1),
    }

    # Forward edge overrides if present
    if merged.get("edge_rotation_path"):
        engine_kwargs["edge_rotation_path"] = merged["edge_rotation_path"]
    if merged.get("edge_matrix_dir"):
        engine_kwargs["edge_matrix_dir"] = merged["edge_matrix_dir"]

    try:
        engine = LiveTradingEngine(
            **engine_kwargs,
            require_manual_confirm=merged.get("require_manual_confirm", True),
        )
    except TypeError:
        engine = LiveTradingEngine(**engine_kwargs)

    # Run
    cycles = merged.get("cycles", 100)
    interval = merged.get("interval", 16)
    print()
    print(f"🚀 Starting: {cycles} cycles @ {interval}s")
    print()
    try:
        engine.run(cycles=cycles, bars=500, interval=interval)
    except KeyboardInterrupt:
        print("\n⚠ Interrupted")
        return 130
    except Exception as e:
        print(f"\n✗ Crashed: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
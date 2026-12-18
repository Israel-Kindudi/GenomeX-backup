#!/usr/bin/env python
"""
CLI launcher for the GenX live trading engine with Regime Detection + ML Filter.
"""

import sys
import os
import json
import argparse
from datetime import datetime

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from live_trading.live_fx_integrated import LiveTradingEngine, ALL_SYMBOLS
from live_trading.live_fx_integrated import load_strategies_from_backtest

try:
    from utils.interactive_config import (
        interactive_select_strategies, interactive_select_symbols,
        save_config, load_config, DEFAULT_CONFIG_PATH,
    )
except ImportError:
    def interactive_select_strategies(strategies, grouping_csv=None): return strategies
    def interactive_select_symbols(symbols): return symbols
    def save_config(config, path=None): print("Config save unavailable")
    def load_config(path=None): return {}
    DEFAULT_CONFIG_PATH = "utils/live_config_interactive.json"


def parse_args():
    parser = argparse.ArgumentParser(
        description="GenX Live Trading Engine (Regime Detection + ML Filter)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python run_live_reg_detection.py
  python run_live_reg_detection.py -c utils/live_config_interactive.json
  python run_live_reg_detection.py --use-optimized --breakeven 0.4 --profit-lock 0.5
  python run_live_reg_detection.py --use-ml-filter --ml-threshold 0.55
  python run_live_reg_detection.py --no-regime --use-ml-filter
        """
    )

    # Symbol/strategy selection
    parser.add_argument("-s", "--symbols", type=str, help="Comma-separated symbols.")
    parser.add_argument("-t", "--strategies", type=str, help="Comma-separated strategies.")

    # Mode
    parser.add_argument("--demo", action="store_true", default=True, help="Demo mode.")
    parser.add_argument("--real", action="store_false", dest="demo", help="Real mode.")

    # Core params
    parser.add_argument("--cycles", type=int, default=100, help="Number of cycles.")
    parser.add_argument("--bars", type=int, default=200, help="Bars per cycle.")
    parser.add_argument("--interval", type=int, default=60, help="Seconds between cycles.")
    parser.add_argument("--risk", type=float, default=1.0, help="Risk per trade in percent.")
    parser.add_argument("--terminal", type=str, help="MT5 terminal executable path.")

    # Engine options
    parser.add_argument("--max-positions", type=int, default=7, help="Max total positions.")
    parser.add_argument("--max-per-strategy", type=int, default=3, help="Max per strategy.")
    parser.add_argument("--use-optimized", action="store_true", help="Use optimized params.")
    parser.add_argument("--breakeven", type=float, default=0.0,
                        help="Breakeven trigger as fraction of TP distance (0.0 = off).")
    parser.add_argument("--profit-lock", type=float, default=0.5,
                        help="Profit lock fraction (0.5 = 50 percent).")
    parser.add_argument("--no-regime", action="store_true", help="Disable regime detection.")

    # ML filter
    parser.add_argument("--use-ml-filter", action="store_true",
                        help="Enable ML-based trade filtering (per-symbol predictor).")
    parser.add_argument("--ml-threshold", type=float, default=0.55,
                        help="Minimum win probability to accept a trade (default: 0.55).")

    # Config
    parser.add_argument("-c", "--config", type=str, help="Load config from JSON.")

    # Utilities
    parser.add_argument("--list-symbols", action="store_true", help="List symbols.")
    parser.add_argument("--list-strategies", action="store_true", help="List strategies.")

    return parser.parse_args()


def load_config_file(path):
    with open(path) as f:
        return json.load(f)


def main():
    args = parse_args()

    if args.list_symbols:
        print("Available symbols:")
        for s in ALL_SYMBOLS:
            print(f"  - {s}")
        return

    if args.list_strategies:
        strategies = load_strategies_from_backtest()
        print("Strategies:")
        for s in strategies:
            print(f"  - {s}")
        return

    # Load config
    if args.config:
        config = load_config_file(args.config)
        for key, value in config.items():
            if key == 'symbols' and isinstance(value, list):
                args.symbols = ",".join(value)
            elif key == 'strategies' and isinstance(value, list):
                args.strategies = ",".join(value)
            elif key == 'demo': args.demo = value
            elif key == 'cycles': args.cycles = value
            elif key == 'bars': args.bars = value
            elif key == 'interval': args.interval = value
            elif key == 'risk': args.risk = value
            elif key == 'terminal': args.terminal = value
            elif key == 'max_positions': args.max_positions = value
            elif key == 'max_per_strategy': args.max_per_strategy = value
            elif key == 'use_optimized': args.use_optimized = value
            elif key == 'breakeven_trigger': args.breakeven = value
            elif key == 'profit_lock_fraction': args.profit_lock = value
            elif key == 'use_regime_detection': args.no_regime = not value
            elif key == 'use_ml_filter': args.use_ml_filter = value
            elif key == 'ml_threshold': args.ml_threshold = value

    # Interactive mode
    if not args.config and not args.symbols and not args.strategies:
        print("No configuration provided. Entering interactive setup...")
        saved = load_config(DEFAULT_CONFIG_PATH)
        if saved:
            print("\n✅ Found previous configuration:")
            print(f"  Strategies: {saved.get('strategies', [])}")
            print(f"  Symbols: {saved.get('symbols', [])}")
            use_saved = input("Use this configuration? (y/n) [default=y]: ").strip().lower()
            if use_saved != 'n':
                if 'symbols' in saved and saved['symbols']:
                    args.symbols = ",".join(saved['symbols'])
                if 'strategies' in saved and saved['strategies']:
                    args.strategies = ",".join(saved['strategies'])
                for key, arg_name in [
                    ('demo', 'demo'), ('cycles', 'cycles'), ('interval', 'interval'),
                    ('risk', 'risk'), ('terminal', 'terminal'),
                    ('max_positions', 'max_positions'),
                    ('max_per_strategy', 'max_per_strategy'),
                    ('use_optimized', 'use_optimized'),
                    ('breakeven_trigger', 'breakeven'),
                    ('profit_lock_fraction', 'profit_lock'),
                    ('use_ml_filter', 'use_ml_filter'),
                    ('ml_threshold', 'ml_threshold'),
                ]:
                    if key in saved:
                        setattr(args, arg_name, saved[key])
                if 'use_regime_detection' in saved:
                    args.no_regime = not saved['use_regime_detection']

        if not args.symbols:
            args.symbols = ",".join(interactive_select_symbols(ALL_SYMBOLS))

        if not args.strategies:
            strategies = load_strategies_from_backtest()
            grouping_csv = os.getenv("STRATEGY_GROUPING_CSV", "analysis/strategy_groups.csv")
            if not os.path.exists(grouping_csv):
                for p in ["strategy_groups.csv", "../analysis/strategy_groups.csv"]:
                    if os.path.exists(p):
                        grouping_csv = p
                        break
            args.strategies = ",".join(interactive_select_strategies(strategies, grouping_csv))

        # Save config for next time
        save_config({
            'symbols': [s.strip() for s in args.symbols.split(',')] if args.symbols else [],
            'strategies': [s.strip() for s in args.strategies.split(',')] if args.strategies else [],
            'demo': args.demo,
            'cycles': args.cycles,
            'interval': args.interval,
            'risk': args.risk,
            'terminal': getattr(args, 'terminal', None),
            'max_positions': args.max_positions,
            'max_per_strategy': args.max_per_strategy,
            'use_optimized': args.use_optimized,
            'breakeven_trigger': args.breakeven,
            'profit_lock_fraction': args.profit_lock,
            'use_regime_detection': not args.no_regime,
            'use_ml_filter': args.use_ml_filter,
            'ml_threshold': args.ml_threshold,
        }, DEFAULT_CONFIG_PATH)

    # Validate symbols
    if args.symbols:
        symbols = [s.strip() for s in args.symbols.split(",")]
        invalid = [s for s in symbols if s not in ALL_SYMBOLS]
        if invalid:
            print(f"❌ Invalid symbol(s): {invalid}")
            return
    else:
        symbols = None

    terminal_path = getattr(args, 'terminal', None) or os.getenv("MT5_TERMINAL")

    print("\n📋 Configuration Summary:")
    print(f"   Symbols: {symbols or 'ALL'}")
    print(f"   Strategies: {args.strategies or 'from backtest'}")
    print(f"   Demo mode: {args.demo}")
    print(f"   Risk: {args.risk} percent per trade")
    print(f"   Max total positions: {args.max_positions}")
    print(f"   Max per strategy: {args.max_per_strategy}")
    print(f"   Use optimized: {args.use_optimized}")
    print(f"   Terminal: {terminal_path or 'default'}")
    print(f"   Breakeven trigger: {args.breakeven*100:.1f} percent of TP")
    print(f"   Profit lock: {args.profit_lock*100:.1f} percent")
    print(f"   Regime detection: {not args.no_regime}")
    print(f"   ML filter: {args.use_ml_filter} (threshold: {args.ml_threshold})")
    print("=" * 60)

    confirm = input("Start trading? (y/n) [default=y]: ").strip().lower()
    if confirm not in ['', 'y', 'yes']:
        print("Aborted.")
        return

    engine = LiveTradingEngine(
        symbols=symbols,
        strategy_list=[s.strip() for s in args.strategies.split(",")] if args.strategies else None,
        demo_mode=args.demo,
        verbose=True,
        risk_per_trade=args.risk,
        terminal_path=terminal_path,
        max_total_positions=args.max_positions,
        max_positions_per_strategy=args.max_per_strategy,
        use_optimized=args.use_optimized,
        breakeven_trigger=args.breakeven,
        profit_lock_fraction=args.profit_lock,
        use_regime_detection=not args.no_regime,
        use_ml_filter=args.use_ml_filter,
        ml_threshold=args.ml_threshold,
    )
    engine.run(cycles=args.cycles, bars=args.bars, interval=args.interval)


if __name__ == "__main__":
    main()
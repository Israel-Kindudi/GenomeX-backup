#!/usr/bin/env python
"""Run the edge-qualified tie-break live engine.

The launcher defaults to demo mode even when the config file says otherwise.
Pass --live explicitly to enable real orders; the engine still requires the
interactive CONFIRM prompt.
"""

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Optional


_THIS_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _THIS_DIR.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

DEFAULT_CONFIG = _PROJECT_ROOT / "utils" / "live_config_interactive.json"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help=f"JSON live configuration (default: {DEFAULT_CONFIG})",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Enable real orders; interactive CONFIRM is still required",
    )
    parser.add_argument(
        "--terminal",
        type=Path,
        help="Path to the MetaTrader 5 terminal executable (overrides config)",
    )
    parser.add_argument("--cycles", type=int)
    parser.add_argument("--interval", type=float)
    parser.add_argument("--bars", type=int, default=500)
    return parser


def _validate_config(config: dict, args: argparse.Namespace) -> list[str]:
    errors = []
    if not isinstance(config.get("symbols"), list) or not config["symbols"]:
        errors.append("config must contain a non-empty symbols list")
    elif any(not isinstance(symbol, str) or not symbol.strip() for symbol in config["symbols"]):
        errors.append("symbols must contain non-empty strings")

    if not isinstance(config.get("strategies"), list) or not config["strategies"]:
        errors.append("config must contain a non-empty strategies list")
    elif any(
        not isinstance(strategy, str) or not strategy.strip()
        for strategy in config["strategies"]
    ):
        errors.append("strategies must contain non-empty strings")

    risk = config.get("risk", 1.0)
    if (
        isinstance(risk, bool)
        or not isinstance(risk, (int, float))
        or not math.isfinite(risk)
        or not 0 < risk <= 10
    ):
        errors.append("risk must be a finite number in (0, 10]")

    for key, value in (
        ("max_positions", config.get("max_positions", 7)),
        ("max_positions_symbol", config.get("max_positions_symbol", 2)),
        ("max_per_strategy", config.get("max_per_strategy", 3)),
        ("min_edge_samples", config.get("min_edge_samples", 5)),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            errors.append(f"{key} must be an integer >= 1")
    min_strategy_votes = config.get("min_strategy_votes", 2)
    if (
        isinstance(min_strategy_votes, bool)
        or not isinstance(min_strategy_votes, int)
        or min_strategy_votes < 2
    ):
        errors.append("min_strategy_votes must be an integer >= 2")
    max_per_strategy = config.get("max_per_strategy", 3)
    max_positions = config.get("max_positions", 7)
    if (
        isinstance(max_per_strategy, int)
        and not isinstance(max_per_strategy, bool)
        and isinstance(max_positions, int)
        and not isinstance(max_positions, bool)
        and max_per_strategy > max_positions
    ):
        errors.append("max_per_strategy cannot exceed max_positions")

    edge_win_rate = config.get("min_edge_win_rate", 0.65)
    if (
        isinstance(edge_win_rate, bool)
        or not isinstance(edge_win_rate, (int, float))
        or not math.isfinite(edge_win_rate)
        or not 0 <= edge_win_rate <= 1
    ):
        errors.append("min_edge_win_rate must be a finite number in [0, 1]")
    tie_size_multiplier = config.get("edgefilter_tie_size_multiplier", 0.25)
    if (
        isinstance(tie_size_multiplier, bool)
        or not isinstance(tie_size_multiplier, (int, float))
        or not math.isfinite(tie_size_multiplier)
        or not 0.1 <= tie_size_multiplier <= 0.5
    ):
        errors.append("edgefilter_tie_size_multiplier must be a finite number in [0.1, 0.5]")
    missing_matrix_min_votes = config.get("edgefilter_missing_matrix_min_votes", 4)
    if (
        isinstance(missing_matrix_min_votes, bool)
        or not isinstance(missing_matrix_min_votes, int)
        or missing_matrix_min_votes < 1
    ):
        errors.append("edgefilter_missing_matrix_min_votes must be an integer >= 1")
    missing_matrix_vote_share = config.get(
        "edgefilter_missing_matrix_min_vote_share", 0.60
    )
    if (
        isinstance(missing_matrix_vote_share, bool)
        or not isinstance(missing_matrix_vote_share, (int, float))
        or not math.isfinite(missing_matrix_vote_share)
        or not 0.5 <= missing_matrix_vote_share <= 1
    ):
        errors.append(
            "edgefilter_missing_matrix_min_vote_share must be a finite number in [0.5, 1]"
        )
    missing_matrix_size = config.get(
        "edgefilter_missing_matrix_size_multiplier", 0.25
    )
    if (
        isinstance(missing_matrix_size, bool)
        or not isinstance(missing_matrix_size, (int, float))
        or not math.isfinite(missing_matrix_size)
        or not 0.1 <= missing_matrix_size <= 0.5
    ):
        errors.append(
            "edgefilter_missing_matrix_size_multiplier must be a finite number in [0.1, 0.5]"
        )

    cycles = args.cycles if args.cycles is not None else config.get("cycles", 100)
    interval = args.interval if args.interval is not None else config.get("interval", 16)
    if isinstance(cycles, bool) or not isinstance(cycles, int) or cycles < 1:
        errors.append("cycles must be an integer >= 1")
    if (
        isinstance(interval, bool)
        or not isinstance(interval, (int, float))
        or not math.isfinite(interval)
        or interval < 1
    ):
        errors.append("interval must be a finite number >= 1")
    if isinstance(args.bars, bool) or not isinstance(args.bars, int) or args.bars < 50:
        errors.append("bars must be an integer >= 50")
    return errors


def load_config(
    config_path: Path,
    *,
    cycles: Optional[int] = None,
    interval: Optional[float] = None,
    bars: int = 500,
) -> dict:
    try:
        with config_path.open("r", encoding="utf-8") as config_file:
            config = json.load(config_file)
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not load config {config_path}: {error}") from error
    if not isinstance(config, dict):
        raise ValueError(f"Config root must be a JSON object: {config_path}")

    errors = _validate_config(
        config,
        argparse.Namespace(cycles=cycles, interval=interval, bars=bars),
    )
    if errors:
        raise ValueError("Invalid configuration: " + "; ".join(errors))
    return config


def build_engine_kwargs(
    config: dict,
    *,
    live: bool = False,
    terminal_override: Optional[Path] = None,
) -> dict:
    return {
        "symbols": config["symbols"],
        "strategy_list": config["strategies"],
        "max_total_positions": config.get("max_positions", 7),
        "max_positions_symbol": config.get("max_positions_symbol", 2),
        "max_positions_per_strategy": config.get("max_per_strategy", 3),
        "use_optimized": config.get("use_optimized", True),
        "demo_mode": not live,
        "verbose": True,
        "risk_per_trade": config.get("risk", 1.0),
        "terminal_path": str(terminal_override) if terminal_override else config.get("terminal") or None,
        "breakeven_trigger": config.get("breakeven_trigger", 0.0),
        "profit_lock_fraction": config.get("profit_lock_fraction", 0.5),
        "use_regime_detection": config.get("use_regime_detection", True),
        "enable_stacking": config.get("enable_stacking", False),
        "max_size_multiplier": config.get("max_size_multiplier", 1.5),
        "use_fourrier_gate": config.get("use_fourrier_gate", False),
        "fourrier_symbols": config.get("fourrier_symbols"),
        "fourrier_buy_threshold": config.get("fourrier_buy_threshold", 0.5),
        "fourrier_sell_threshold": config.get("fourrier_sell_threshold", 0.5),
        "require_manual_confirm": True,
        "enable_edge_router": config.get("enable_edge_router", True),
        "edge_rotation_path": config.get("edge_rotation_path"),
        "edge_matrix_dir": config.get("edge_matrix_dir"),
        "min_strategy_votes": config.get("min_strategy_votes", 2),
        "min_edge_win_rate": config.get("min_edge_win_rate", 0.65),
        "min_edge_samples": config.get("min_edge_samples", 5),
        "enable_edge_exploration": config.get("enable_edge_exploration", True),
        "exploration_min_votes": config.get("exploration_min_votes", 7),
        "exploration_min_vote_share": config.get(
            "exploration_min_vote_share", 0.70
        ),
        "exploration_size_multiplier": config.get(
            "exploration_size_multiplier", 0.25
        ),
        "max_exploration_open_per_cell": config.get(
            "max_exploration_open_per_cell", 1
        ),
        "edgefilter_tie_size_multiplier": config.get(
            "edgefilter_tie_size_multiplier", 0.25
        ),
        "edgefilter_missing_matrix_min_votes": config.get(
            "edgefilter_missing_matrix_min_votes", 4
        ),
        "edgefilter_missing_matrix_min_vote_share": config.get(
            "edgefilter_missing_matrix_min_vote_share", 0.60
        ),
        "edgefilter_missing_matrix_size_multiplier": config.get(
            "edgefilter_missing_matrix_size_multiplier", 0.25
        ),
    }


def create_engine(
    config: dict,
    *,
    live: bool = False,
    terminal_override: Optional[Path] = None,
):
    from live_trading.live_trading_edgefilter_alpha import (
        LiveTradingEdgeFilterAlphaEngine,
    )

    return LiveTradingEdgeFilterAlphaEngine(
        **build_engine_kwargs(
            config,
            live=live,
            terminal_override=terminal_override,
        )
    )


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_config(
            args.config,
            cycles=args.cycles,
            interval=args.interval,
            bars=args.bars,
        )
    except Exception as error:
        print(str(error), file=sys.stderr)
        return 2

    cycles = args.cycles if args.cycles is not None else config.get("cycles", 100)
    interval = args.interval if args.interval is not None else config.get("interval", 16)

    try:
        engine = create_engine(
            config,
            live=args.live,
            terminal_override=args.terminal,
        )
        print(
            f"EdgeFilter Alpha | mode={'LIVE' if args.live else 'DEMO'} | "
            f"symbols={len(config['symbols'])} | "
            f"strategies={len(config['strategies'])} | "
            f"cycles={cycles} | interval={interval}s"
        )
        if args.live:
            print("Live orders require typing CONFIRM at the engine prompt.")
        engine.run(cycles=cycles, bars=args.bars, interval=interval)
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130
    except Exception as error:
        print(f"Engine failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

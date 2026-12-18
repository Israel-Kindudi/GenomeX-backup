"""Run the paper-trading engine with advisory outcome probabilities.

Examples:
    python -m quant_live.outcome_cli sim --model models/outcome_model.pkl --csv data.csv
    python -m quant_live.outcome_cli mt5 --model models/outcome_model.pkl --mt5-path "C:\\Program Files\\Weltrade MT5 Terminal\\terminal64.exe"
"""

import argparse
from pathlib import Path

from .cli import setup_logging
from .config import FeedConfig, LiveConfig
from .outcome_engine import OutcomeAdvisoryLiveEngine


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("feed", choices=("sim", "mt5"))
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--parameter-map", type=Path)
    parser.add_argument("--csv", help="Historical CSV used by the sim feed")
    parser.add_argument("--speed", type=float, default=1.0)
    parser.add_argument("--symbol", default="XAUUSD_i")
    parser.add_argument(
        "--timeframe",
        default="M5",
        choices=("M1", "M5", "M15", "M30", "H1", "H4", "D1"),
    )
    parser.add_argument("--strategies", help="Comma-separated strategy names")
    parser.add_argument("--output", default="live_data")
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument("--login", type=int)
    parser.add_argument("--password")
    parser.add_argument("--server")
    parser.add_argument("--mt5-path")
    args = parser.parse_args()

    if args.feed == "sim" and not args.csv:
        parser.error("--csv is required when feed is sim")

    config = LiveConfig()
    config.feed = FeedConfig(
        source=args.feed,
        symbol=args.symbol,
        timeframe=args.timeframe,
        mt5_login=args.login,
        mt5_password=args.password,
        mt5_server=args.server,
        mt5_path=args.mt5_path,
        sim_data_path=args.csv,
        sim_speed=args.speed,
    )
    config.recording.output_dir = args.output
    if args.strategies:
        config.strategies = [
            strategy.strip()
            for strategy in args.strategies.split(",")
            if strategy.strip()
        ]
    setup_logging(args.log_level, str(Path(args.output) / "engine.log"))
    OutcomeAdvisoryLiveEngine(
        config, args.model, parameter_map_path=args.parameter_map
    ).run()


if __name__ == "__main__":
    main()

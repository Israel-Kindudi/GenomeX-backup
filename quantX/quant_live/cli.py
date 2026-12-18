# quant_live/cli.py
"""
Command-line interface for the live paper trading engine.

Usage:
    python -m quant_live.cli sim --csv "path/to/history.csv" --speed 60
    python -m quant_live.cli mt5 --symbol XAUUSD_i --timeframe M1
    python -m quant_live.cli --help
"""
import argparse
import logging
import sys
from pathlib import Path

from .config import LiveConfig, FeedConfig, RecordingConfig
from .engine import LiveEngine


def setup_logging(level: str = "INFO", log_file: str = None):
    """Configure logging with directory creation."""
    handlers = [logging.StreamHandler(sys.stdout)]
    
    if log_file:
        # Ensure parent directory exists
        log_path = Path(log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, mode='a', encoding='utf-8'))
    
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        handlers=handlers,
        force=True,   # override any existing config (needed if called twice)
    )


def cmd_sim(args):
    """Simulate live trading on historical data."""
    cfg = LiveConfig()
    cfg.feed.source = 'sim'
    cfg.feed.sim_data_path = args.csv
    cfg.feed.sim_speed = args.speed
    cfg.feed.symbol = args.symbol or "SIMULATED"
    cfg.feed.timeframe = args.timeframe
    cfg.recording.output_dir = args.output
    cfg.strategies = args.strategies.split(',') if args.strategies else cfg.strategies
    
    setup_logging(args.log_level, str(Path(args.output) / 'engine.log'))
    
    engine = LiveEngine(cfg)
    engine.run()


def cmd_mt5(args):
    cfg = LiveConfig()
    cfg.feed.source = 'mt5'
    cfg.feed.symbol = args.symbol
    cfg.feed.timeframe = args.timeframe
    # Pass None if not provided — MT5Feed will attach to running terminal
    cfg.feed.mt5_login = args.login
    cfg.feed.mt5_password = args.password
    cfg.feed.mt5_server = args.server
    cfg.feed.mt5_path = args.mt5_path
    cfg.recording.output_dir = args.output
    cfg.strategies = args.strategies.split(',') if args.strategies else cfg.strategies
    
    setup_logging(args.log_level, str(Path(args.output) / 'engine.log'))
    
    engine = LiveEngine(cfg)
    engine.run()


def main():
    parser = argparse.ArgumentParser(
        description='Live Paper Trading Engine',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  Simulate (60x speed, historical data):
    python -m quant_live.cli sim --csv "data/OHLC_XAUUSD_i_M5.csv" --speed 60

  Real MT5 paper trading:
    python -m quant_live.cli mt5 --symbol XAUUSD_i --timeframe M1
        """
    )
    subparsers = parser.add_subparsers(dest='cmd', required=True)
    
    # Common args
    def add_common(p):
        p.add_argument('--symbol', default='XAUUSD_i')
        p.add_argument('--timeframe', default='M5',
                        choices=['M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1'])
        p.add_argument('--strategies', default=None,
                        help='Comma-separated list')
        p.add_argument('--output', default='live_data')
        p.add_argument('--log-level', default='INFO',
                        choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'])
    
    # Sim subcommand
    p_sim = subparsers.add_parser('sim', help='Replay historical data')
    p_sim.add_argument('--csv', required=True,
                        help='Path to historical CSV')
    p_sim.add_argument('--speed', type=float, default=1.0,
                        help='Replay speed (1.0=real-time, 60=60x faster)')
    add_common(p_sim)
    p_sim.set_defaults(func=cmd_sim)
    
    # MT5 subcommand
    p_mt5 = subparsers.add_parser('mt5', help='Live MT5 data')
    p_mt5.add_argument('--login', type=int, default=None)
    p_mt5.add_argument('--password', default=None)
    p_mt5.add_argument('--server', default=None)
    p_mt5.add_argument('--mt5-path', default=None)
    add_common(p_mt5)
    p_mt5.set_defaults(func=cmd_mt5)
    
    args = parser.parse_args()
    args.func(args)


if __name__ == '__main__':
    main()
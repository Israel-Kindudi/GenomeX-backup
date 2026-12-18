# quant_live/config.py
from dataclasses import dataclass, field
from typing import List, Optional
import os


@dataclass
class FeedConfig:
    """Data feed configuration."""
    source: str = "sim"           # "mt5", "sim", "csv_tail"
    symbol: str = "XAUUSD_i"
    timeframe: str = "M1"         # M1, M5, M15, ...
    # MT5-specific
    mt5_login: Optional[int] = None
    mt5_password: Optional[str] = None
    mt5_server: Optional[str] = None
    mt5_path: Optional[str] = None
    # Simulation
    sim_data_path: Optional[str] = None   # historical CSV to replay
    sim_speed: float = 1.0                 # 1.0 = real-time, 60.0 = 60x
    # CSV tail
    csv_dir: Optional[str] = None


@dataclass
class ExecutionConfig:
    """Paper execution simulator."""
    initial_capital: float = 10000.0
    commission_bps: float = 5.0
    slippage_bps: float = 2.0
    fill_delay_bars: int = 1              # realistic: fill on next bar
    max_position_pct: float = 0.30
    risk_per_trade_pct: float = 1.0


@dataclass
class RiskConfig:
    """Safety limits — engine pauses if violated."""
    max_daily_loss_pct: float = 5.0
    max_open_positions: int = 5
    max_trades_per_day: int = 100
    kill_switch: bool = False
    symbol_whitelist: List[str] = field(default_factory=list)


@dataclass
class RecordingConfig:
    """Where to write data."""
    output_dir: str = "live_data"
    flush_interval_bars: int = 100       # flush to disk every N bars
    rotate_daily: bool = True            # new file per day
    save_parquet: bool = True
    save_csv: bool = False               # optional CSV for easy viewing


@dataclass
class LiveConfig:
    feed: FeedConfig = field(default_factory=FeedConfig)
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    recording: RecordingConfig = field(default_factory=RecordingConfig)
    strategies: List[str] = field(default_factory=lambda: [
        'rsi_bollinger_reversion',
        'adx_trend',
        'donchian_breakout',
        'macd_histogram_trend',
        'vwap_reversion',
    ])
    log_level: str = "INFO"
    
    @classmethod
    def from_env(cls) -> 'LiveConfig':
        """Load from environment variables."""
        cfg = cls()
        cfg.feed.source = os.getenv('LIVE_FEED_SOURCE', 'sim')
        cfg.feed.symbol = os.getenv('LIVE_SYMBOL', 'XAUUSD_i')
        cfg.feed.timeframe = os.getenv('LIVE_TIMEFRAME', 'M1')
        cfg.recording.output_dir = os.getenv('LIVE_OUTPUT_DIR', 'live_data')
        cfg.risk.kill_switch = os.getenv('LIVE_KILL_SWITCH', '').lower() == 'true'
        return cfg
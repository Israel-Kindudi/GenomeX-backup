# quant_live/data_feed.py
"""
Market data feeds.

Three implementations:
  - MT5Feed: live bars from MetaTrader 5 terminal
  - SimFeed: replays historical CSV at configurable speed
  - CSVTailFeed: tails a CSV file that another process keeps appending

All feeds yield bar dicts as they arrive.
"""
import logging
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Iterator, Dict, Optional

import numpy as np
import pandas as pd

from .config import FeedConfig
from quant_strategies.core.session import classify_session

logger = logging.getLogger(__name__)


class BaseFeed(ABC):
    """Abstract market data feed."""
    
    def __init__(self, config: FeedConfig):
        self.config = config
        self._running = True
    
    @abstractmethod
    def stream(self) -> Iterator[Dict]:
        """Yield bar dicts as they arrive."""
        pass
    
    def stop(self):
        self._running = False


# =============================================================================
# SIM FEED — replays historical CSV
# =============================================================================

class SimFeed(BaseFeed):
    """
    Replays a historical CSV at configurable speed.
    
    sim_speed semantics:
      > 0  : real-time multiplier (1.0 = 1x, 60.0 = 60x, 1000.0 = 1000x)
      -1   : no throttle (full speed, bounded only by CPU)
      <= 0 (other than -1) : treated as 1x (safest default)
    """
    
    def __init__(self, config: FeedConfig):
        super().__init__(config)
        self._df = self._load_data()
        self._interval = self._tf_to_seconds(config.timeframe)
    
    def _load_data(self) -> pd.DataFrame:
        path = Path(self.config.sim_data_path)
        if not path.exists():
            raise FileNotFoundError(f"Sim data not found: {path}")
        
        try:
            from quant_bt.data.mt5_loader import MT5CSVLoader, LoadConfig
            df = MT5CSVLoader(LoadConfig()).load(path)
        except Exception:
            df = pd.read_csv(path, index_col=0, parse_dates=True)
        
        logger.info(f"[SimFeed] Loaded {len(df)} bars from {path.name}")
        return df
    
    @staticmethod
    def _tf_to_seconds(timeframe: str) -> float:
        mapping = {
            'M1': 60, 'M5': 300, 'M15': 900, 'M30': 1800,
            'H1': 3600, 'H4': 14400, 'D1': 86400,
        }
        return mapping.get(timeframe, 60)
    
    def stream(self) -> Iterator[Dict]:
        speed = self.config.sim_speed
        no_throttle = speed == -1 or speed is None
        
        if no_throttle:
            delay = 0.0
        else:
            effective_speed = max(float(speed), 0.1)
            delay = self._interval / effective_speed
        
        logger.info(
            f"[SimFeed] Streaming {len(self._df)} bars "
            f"at speed={speed} "
            f"({delay:.3f}s per bar, "
            f"est. {(len(self._df) * delay) / 60:.1f} min)"
        )
        
        for i in range(len(self._df)):
            if not self._running:
                break
            
            row = self._df.iloc[i]
            bar = {
                'timestamp': self._df.index[i],
                'open': float(row['open']),
                'high': float(row['high']),
                'low': float(row['low']),
                'close': float(row['close']),
                'volume': float(row.get('volume', 0)),
                'spread': float(row.get('spread_price', row.get('spread', 0))),
                'is_new': True,
            }
            if 'session' in row.index and pd.notna(row['session']):
                bar['session'] = str(row['session'])
            yield bar
            
            if delay > 0:
                time.sleep(delay)


# =============================================================================
# MT5 FEED — live bars from MetaTrader 5
# =============================================================================

class MT5Feed(BaseFeed):
    """
    Live feed from MT5 terminal.
    
    Uses terminal's existing session credentials — no login required
    if the terminal is already connected. This is the standard way
    to use MT5: open the terminal manually, log in, then attach.
    """
    
    def __init__(self, config: FeedConfig):
        super().__init__(config)
        self._mt5 = None
        self._symbol = config.symbol
        self._connected = False
    
    def _connect(self):
        try:
            import MetaTrader5 as mt5
        except ImportError:
            raise ImportError(
                "MetaTrader5 package required. "
                "Install on Windows: pip install MetaTrader5"
            )
        
        # Attempt to attach to running terminal
        # If credentials provided, use them; otherwise rely on
        # the terminal's existing logged-in session.
        init_kwargs = {}
        if self.config.mt5_path:
            init_kwargs['path'] = self.config.mt5_path
        
        if self.config.mt5_login and self.config.mt5_password:
            init_kwargs['login'] = self.config.mt5_login
            init_kwargs['password'] = self.config.mt5_password
            if self.config.mt5_server:
                init_kwargs['server'] = self.config.mt5_server
        
        if not mt5.initialize(**init_kwargs):
            err = mt5.last_error()
            raise RuntimeError(
                f"MT5 initialize failed: {err}. "
                f"Ensure the MT5 terminal is running and logged in."
            )
        
        self._mt5 = mt5
        
        # Verify account is connected
        account_info = mt5.account_info()
        if account_info is None:
            raise RuntimeError(
                "MT5 connected but no account info. "
                "Log into the terminal first."
            )
        
        logger.info(
            f"[MT5Feed] Connected: account={account_info.login} "
            f"server={account_info.server} "
            f"balance={account_info.balance}"
        )
        
        # Ensure symbol is selected
        if not mt5.symbol_select(self._symbol, True):
            raise RuntimeError(f"Symbol {self._symbol} not available")
        
        self._connected = True
    
    def _tf_map(self) -> Dict[str, int]:
        mt5 = self._mt5
        return {
            'M1': mt5.TIMEFRAME_M1,
            'M5': mt5.TIMEFRAME_M5,
            'M15': mt5.TIMEFRAME_M15,
            'M30': mt5.TIMEFRAME_M30,
            'H1': mt5.TIMEFRAME_H1,
            'H4': mt5.TIMEFRAME_H4,
            'D1': mt5.TIMEFRAME_D1,
        }
    
    def stream(self) -> Iterator[Dict]:
        if not self._connected:
            self._connect()
        
        mt5 = self._mt5
        tf = self._tf_map()[self.config.timeframe]
        
        logger.info(
            f"[MT5Feed] Streaming {self._symbol} @ {self.config.timeframe}"
        )
        
        last_time = None
        poll_count = 0
        
        while self._running:
            try:
                rates = mt5.copy_rates_from_pos(self._symbol, tf, 0, 2)
                if rates is None or len(rates) == 0:
                    time.sleep(1)
                    continue
                
                latest = rates[-1]
                bar_time = pd.Timestamp(latest['time'], unit='s')
                
                # Only yield when a NEW bar closed
                if last_time is None or bar_time > last_time:
                    symbol_info = mt5.symbol_info(self._symbol)
                    point = symbol_info.point if symbol_info else 0.01
                    
                    bar = {
                        'timestamp': bar_time,
                        'open': float(latest['open']),
                        'high': float(latest['high']),
                        'low': float(latest['low']),
                        'close': float(latest['close']),
                        'volume': float(latest['tick_volume']),
                        'spread': float(latest['spread']) * point,
                        'is_new': True,
                        'session': classify_session(bar_time.to_pydatetime()),
                    }
                    last_time = bar_time
                    yield bar
                
                poll_count += 1
                if poll_count % 60 == 0:
                    logger.debug(
                        f"[MT5Feed] Polling, last_bar={last_time}"
                    )
            
            except Exception as e:
                logger.error(f"[MT5Feed] Poll error: {e}", exc_info=True)
            
            time.sleep(5)   # poll every 5 seconds
    
    def stop(self):
        super().stop()
        if self._mt5 is not None:
            try:
                self._mt5.shutdown()
                logger.info("[MT5Feed] Shutdown complete")
            except Exception:
                pass


# =============================================================================
# CSV TAIL FEED — tails an externally-appended CSV
# =============================================================================

class CSVTailFeed(BaseFeed):
    """
    Tails a CSV file that another process keeps appending to.
    Good for external data pipelines (broker export, webhook receiver, etc.).
    """
    
    def __init__(self, config: FeedConfig):
        super().__init__(config)
        self._path = Path(config.csv_dir or '')
        self._last_row_count = 0
    
    def stream(self) -> Iterator[Dict]:
        logger.info(f"[CSVTailFeed] Tailing {self._path}")
        
        while self._running:
            try:
                if not self._path.exists():
                    time.sleep(30)
                    continue
                
                df = pd.read_csv(self._path)
                if len(df) > self._last_row_count:
                    new_rows = df.iloc[self._last_row_count:]
                    self._last_row_count = len(df)
                    
                    for _, row in new_rows.iterrows():
                        ts = row.get('timestamp', row.get('Time'))
                        bar = {
                            'timestamp': pd.Timestamp(ts),
                            'open': float(row['open']),
                            'high': float(row['high']),
                            'low': float(row['low']),
                            'close': float(row['close']),
                            'volume': float(row.get('volume', 0)),
                            'spread': float(row.get('spread', 0)),
                            'is_new': True,
                        }
                        if 'session' in row.index and pd.notna(row['session']):
                            bar['session'] = str(row['session'])
                        yield bar
            
            except Exception as e:
                logger.error(f"[CSVTailFeed] Error: {e}")
            
            time.sleep(30)


# =============================================================================
# FACTORY
# =============================================================================

def create_feed(config: FeedConfig) -> BaseFeed:
    """Factory: pick feed based on config."""
    if config.source == 'mt5':
        return MT5Feed(config)
    elif config.source == 'sim':
        return SimFeed(config)
    elif config.source == 'csv_tail':
        return CSVTailFeed(config)
    else:
        raise ValueError(f"Unknown feed source: {config.source}")
# quant_live/recorder.py
"""
Buffered Parquet logger.

Buffers all events in memory and flushes to disk every N bars
or when the day rolls over. Flushing is atomic (write-temp-then-rename)
so partial writes never corrupt files.
"""
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional
import pandas as pd

from .config import RecordingConfig


class DataRecorder:
    """Records all live events to Parquet."""
    
    def __init__(self, config: RecordingConfig):
        self.config = config
        self.output_dir = Path(config.output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        
        # Buffers
        self._signals: List[Dict] = []
        self._fills: List[Dict] = []
        self._positions: List[Dict] = []
        self._equity: List[Dict] = []
        self._trades: List[Dict] = []
        self._market: List[Dict] = []
        
        self._bar_count = 0
        self._current_day = None
        self._file_paths: Dict[str, Path] = {}
    
    def _day_stamp(self) -> str:
        return datetime.now(timezone.utc).strftime('%Y%m%d')
    
    def _path_for(self, name: str) -> Path:
        """Get file path for a stream, rotating daily if configured."""
        day = self._day_stamp() if self.config.rotate_daily else "all"
        if name not in self._file_paths or self._current_day != day:
            self._file_paths[name] = self.output_dir / f"{name}_{day}.parquet"
        return self._file_paths[name]
    
    def _rotate_if_needed(self):
        day = self._day_stamp() if self.config.rotate_daily else "all"
        if self._current_day is not None and self._current_day != day:
            self.flush()
            self._file_paths = {}
        self._current_day = day
    
    # ---- Recording APIs ----
    
    def record_market(self, bar: dict, regime: str = "unknown"):
        """Record market context per bar."""
        self._market.append({
            'timestamp': bar['timestamp'],
            'symbol': self.config.symbol if hasattr(self.config, 'symbol') else '',
            'open': bar['open'],
            'high': bar['high'],
            'low': bar['low'],
            'close': bar['close'],
            'volume': bar.get('volume', 0),
            'spread': bar.get('spread', 0),
            'regime': regime,
            'session': bar.get('session'),
        })
    
    def record_signal(
        self, timestamp, strategy: str, direction: int,
        price: float, confidence: float = 1.0,
        regime: str = "unknown", metadata: dict = None,
    ):
        self._signals.append({
            'timestamp': timestamp,
            'strategy': strategy,
            'direction': direction,
            'price': price,
            'confidence': confidence,
            'regime': regime,
            'metadata': str(metadata or {}),
        })
    
    def record_fill(
        self, timestamp, strategy: str, symbol: str,
        direction: int, quantity: float, price: float,
        commission: float, spread: float, reason: str,
    ):
        self._fills.append({
            'timestamp': timestamp,
            'strategy': strategy,
            'symbol': symbol,
            'direction': direction,
            'quantity': quantity,
            'price': price,
            'commission': commission,
            'spread': spread,
            'reason': reason,
        })
    
    def record_trade(self, trade):
        """Record a closed trade."""
        self._trades.append({
            'symbol': trade.symbol,
            'strategy': trade.strategy,
            'direction': trade.direction,
            'quantity': trade.quantity,
            'entry_price': trade.entry_price,
            'exit_price': trade.exit_price,
            'entry_time': trade.entry_time,
            'exit_time': trade.exit_time,
            'pnl_gross': trade.pnl_gross,
            'pnl_net': trade.pnl_net,
            'return_pct': trade.return_pct,
            'r_multiple': trade.r_multiple,
            'bars_held': trade.bars_held,
            'exit_reason': trade.exit_reason,
            'regime_at_entry': trade.regime_at_entry,
        })
    
    def record_equity(self, timestamp, equity: float, cash: float,
                       unrealized: float, n_positions: int):
        self._equity.append({
            'timestamp': timestamp,
            'equity': equity,
            'cash': cash,
            'unrealized': unrealized,
            'n_positions': n_positions,
        })
    
    # ---- Flushing ----
    
    def _flush_stream(self, name: str, data: List[Dict], append: bool):
        """Atomically append a batch to a Parquet file."""
        if not data:
            return
        
        df = pd.DataFrame(data)
        path = self._path_for(name)
        
        if append and path.exists():
            existing = pd.read_parquet(path)
            df = pd.concat([existing, df], ignore_index=True)
        
        # Atomic write: temp file then rename
        tmp_fd, tmp_path = tempfile.mkstemp(
            dir=str(path.parent), suffix='.tmp.parquet'
        )
        os.close(tmp_fd)
        try:
            df.to_parquet(tmp_path, engine='pyarrow', index=False)
            os.replace(tmp_path, path)
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        
        # Optional CSV
        if self.config.save_csv:
            csv_path = path.with_suffix('.csv')
            df.to_csv(csv_path, index=False)
    
    def tick(self):
        """Called every bar. Increments counter, flushes if due."""
        self._bar_count += 1
        self._rotate_if_needed()
        if self._bar_count % self.config.flush_interval_bars == 0:
            self.flush()
    
    def flush(self):
        """Flush all buffers to disk."""
        self._flush_stream('market', self._market, append=True)
        self._flush_stream('signals', self._signals, append=True)
        self._flush_stream('fills', self._fills, append=True)
        self._flush_stream('equity', self._equity, append=True)
        self._flush_stream('trades', self._trades, append=True)
        
        self._market.clear()
        self._signals.clear()
        self._fills.clear()
        self._equity.clear()
        self._trades.clear()
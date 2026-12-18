# quant_live/engine.py
"""
Main paper trading engine.

Loop:
  1. Pull bar from feed
  2. Update state (positions, stops)
  3. Run strategies on rolling window
  4. Execute new signals
  5. Record everything
  6. Check risk limits
"""
import logging
import threading
import time
from collections import deque
from datetime import datetime
from typing import Dict, List, Optional

import pandas as pd
import numpy as np

from .config import LiveConfig
from .data_feed import create_feed, BaseFeed
from .execution import PaperExecutor, ClosedTrade
from .recorder import DataRecorder
from .risk import RiskManager

logger = logging.getLogger(__name__)


class LiveEngine:
    def __init__(self, config: LiveConfig):
        self.config = config
        self.feed: Optional[BaseFeed] = None
        self.executor = PaperExecutor(config.execution)
        self.recorder = DataRecorder(config.recording)
        self.risk = RiskManager(config.risk)
        
        # Rolling buffer of recent bars (enough for any strategy's warm-up)
        self.buffer_size = 500
        self.bars: deque = deque(maxlen=self.buffer_size)
        
        # Strategy instances
        self.strategies = {}
        self._load_strategies()
        
        # State
        self._running = False
        self._stop_event = threading.Event()
        self._start_time = None
        self._bar_count = 0
        
        # Regime detector (optional, for context recording)
        try:
            from quant_strategies.core.regime import RegimeDetector
            self._regime_detector = RegimeDetector(lookback=50)
        except Exception:
            self._regime_detector = None
    
    def _load_strategies(self):
        """Instantiate all configured strategies."""
        from quant_strategies.strategies import get_strategy
        from quant_strategies.core.base import StrategyConfig
        
        for name in self.config.strategies:
            try:
                cfg = StrategyConfig(name=name, regime_filter=False)
                self.strategies[name] = get_strategy(name, cfg)
                logger.info(f"Loaded strategy: {name}")
            except Exception as e:
                logger.error(f"Failed to load {name}: {e}")
        
        if not self.strategies:
            raise RuntimeError("No strategies loaded — check config")
    
    def _bars_to_df(self) -> Optional[pd.DataFrame]:
        """Convert buffer to DataFrame for strategy consumption."""
        # Progress during warmup
        if len(self.bars) < 100:
            if len(self.bars) > 0 and len(self.bars) % 20 == 0:
                logger.info(f"[WARMUP] {len(self.bars)}/100 bars buffered")
            return None
        df = pd.DataFrame(list(self.bars))
        df = df.set_index('timestamp')
        columns = ['open', 'high', 'low', 'close', 'volume', 'spread']
        if 'session' in df.columns and self._include_session_context():
            columns.append('session')
        return df[columns]

    def _include_session_context(self) -> bool:
        return False

    def _signal_advisory(
        self, df: pd.DataFrame, strategy: str, direction: int, regime: str,
    ) -> dict:
        """Return optional signal metadata without changing execution decisions."""
        return {}

    def _strategy_for_context(
        self, name: str, regime: str, session: str,
    ):
        """Return the configured strategy; subclasses may apply contextual params."""
        return self.strategies[name]

    def _detect_regime(self, df: pd.DataFrame) -> str:
        """Detect regime on rolling window."""
        if self._regime_detector is None:
            return "unknown"
        try:
            regimes = self._regime_detector.detect(df)
            return str(regimes.iloc[-1])
        except Exception:
            return "unknown"
    
    def _process_bar(self, bar: dict):
        """Handle a newly closed bar."""
        self._bar_count += 1
        ts = bar['timestamp']
        symbol = self.config.feed.symbol
        spread = bar.get('spread', 0.0)
        
        # Update bar buffer
        self.bars.append(bar)
        
        # 1. Update positions with current bar
        closed = self.executor.check_stops(symbol, bar)
        if closed:
            self.recorder.record_trade(closed)
            self.risk.record_trade()
            logger.info(
                f"[EXIT] {closed.strategy} {symbol} "
                f"{'LONG' if closed.direction == 1 else 'SHORT'} "
                f"@ {closed.exit_price:.4f} "
                f"({closed.exit_reason}) "
                f"PnL={closed.pnl_net:+.2f} "
                f"R={closed.r_multiple:+.2f}"
            )
        
        # 2. Get rolling df for strategy computation
        df = self._bars_to_df()
        if df is None:
            return
        
        # 3. Detect regime for context
        regime = self._detect_regime(df)
        
        # 4. Record market snapshot
        self.recorder.record_market(bar, regime)
        
        # 5. Run strategies
        current_price = bar['close']
        equity = self.executor.current_equity({symbol: current_price})
        
        # Risk check
        should_halt, reason = self.risk.should_halt(self.executor, equity)
        if should_halt:
            logger.warning(f"[RISK] Halted: {reason}")
            self._stop_event.set()
            return
        
        session = (
            str(df['session'].iloc[-1])
            if 'session' in df.columns and pd.notna(df['session'].iloc[-1])
            else "unknown"
        )
        for name in self.strategies:
            try:
                strategy = self._strategy_for_context(name, regime, session)
                sig_df = strategy.generate_signals(df.copy())
                if sig_df is None or 'signal' not in sig_df.columns:
                    continue
                
                latest_signal = int(sig_df['signal'].iloc[-1])
                latest_confidence = float(sig_df.get('confidence', pd.Series([1.0])).iloc[-1])
                advisory = {}
                if latest_signal in (1, -1):
                    advisory = self._signal_advisory(
                        df, name, latest_signal, regime
                    )
                
                # Record signal (even neutral, for training)
                self.recorder.record_signal(
                    timestamp=ts, strategy=name,
                    direction=latest_signal,
                    price=current_price,
                    confidence=latest_confidence,
                    regime=regime,
                    metadata=advisory,
                )
                
                # Execute signals
                if latest_signal in (1, -1):
                    # Check whitelist
                    if self.config.risk.symbol_whitelist and \
                       symbol not in self.config.risk.symbol_whitelist:
                        continue
                    
                    # Check position state
                    if symbol in self.executor.positions:
                        existing = self.executor.positions[symbol]
                        if existing.direction == latest_signal:
                            continue   # already have this position
                        # Reverse: close then open
                        closed = self.executor.close_position(
                            symbol, current_price, ts,
                            'signal_reverse', spread,
                        )
                        if closed:
                            self.recorder.record_trade(closed)
                            self.risk.record_trade()
                    
                    # Calculate stops
                    stop_pct = self.config.execution.risk_per_trade_pct
                    if latest_signal == 1:
                        sl = current_price * (1 - stop_pct / 100)
                        tp = current_price * (1 + 2 * stop_pct / 100)
                    else:
                        sl = current_price * (1 + stop_pct / 100)
                        tp = current_price * (1 - 2 * stop_pct / 100)
                    
                    # Open
                    pos = self.executor.open_position(
                        symbol=symbol,
                        direction=latest_signal,
                        entry_price=current_price,
                        timestamp=ts,
                        stop_loss=sl,
                        take_profit=tp,
                        strategy=name,
                        spread=spread,
                        regime=regime,
                        equity=equity,
                    )
                    
                    if pos:
                        self.recorder.record_fill(
                            timestamp=ts, strategy=name, symbol=symbol,
                            direction=latest_signal, quantity=pos.quantity,
                            price=pos.entry_price,
                            commission=pos.entry_price * pos.quantity * self.config.execution.commission_bps / 10000,
                            spread=spread, reason='signal',
                        )
                        logger.info(
                            f"[ENTRY] {name} {symbol} "
                            f"{'LONG' if latest_signal == 1 else 'SHORT'} "
                            f"@ {pos.entry_price:.4f} qty={pos.quantity:.4f} "
                            f"SL={sl:.4f} TP={tp:.4f}"
                        )
                
                elif latest_signal in (2, -2):
                    # Explicit exit signal
                    if symbol in self.executor.positions:
                        closed = self.executor.close_position(
                            symbol, current_price, ts,
                            'signal_exit', spread,
                        )
                        if closed:
                            self.recorder.record_trade(closed)
                            self.risk.record_trade()
                            logger.info(
                                f"[EXIT] {closed.strategy} {symbol} "
                                f"signal (PnL={closed.pnl_net:+.2f})"
                            )
            
            except Exception as e:
                logger.error(f"Strategy {name} failed: {e}", exc_info=True)
        
        # 6. Record equity
        equity = self.executor.current_equity({symbol: current_price})
        self.recorder.record_equity(
            timestamp=ts,
            equity=equity,
            cash=self.executor.cash,
            unrealized=equity - self.executor.cash,
            n_positions=len(self.executor.positions),
        )
        
        # 7. Tick recorder (flushes if due)
        self.recorder.tick()
        
        # Log progress
        if self._bar_count % 100 == 0:
            n_trades = len(self.executor.closed_trades)
            logger.info(
                f"[STATUS] bar={self._bar_count} "
                f"equity={equity:.2f} "
                f"positions={len(self.executor.positions)} "
                f"trades={n_trades}"
            )
    
    def run(self):
        """Main loop — blocks until stop or kill switch."""
        self._running = True
        self._start_time = time.time()
        
        logger.info("=" * 60)
        logger.info("LIVE PAPER TRADING ENGINE")
        logger.info(f"  Symbol:     {self.config.feed.symbol}")
        logger.info(f"  Timeframe:  {self.config.feed.timeframe}")
        logger.info(f"  Feed:       {self.config.feed.source}")
        logger.info(f"  Strategies: {len(self.strategies)}")
        logger.info(f"  Capital:    {self.config.execution.initial_capital}")
        logger.info(f"  Output:     {self.config.recording.output_dir}")
        logger.info("=" * 60)
        
        try:
            self.feed = create_feed(self.config.feed)
            
            for bar in self.feed.stream():
                if self._stop_event.is_set():
                    logger.info("Stop signal received")
                    break
                if not self._running:
                    break
                
                if bar.get('is_new', True):
                    self._process_bar(bar)
        
        except KeyboardInterrupt:
            logger.info("Interrupted by user")
        except Exception as e:
            logger.error(f"Engine crashed: {e}", exc_info=True)
        finally:
            self.stop()
    
    def stop(self):
        """Graceful shutdown."""
        self._running = False
        self._stop_event.set()
        
        if self.feed:
            try:
                self.feed.stop()
            except Exception:
                pass
        
        # Force close any remaining positions
        for symbol in list(self.executor.positions.keys()):
            try:
                last_bar = self.bars[-1] if self.bars else None
                if last_bar:
                    closed = self.executor.close_position(
                        symbol, last_bar['close'],
                        last_bar['timestamp'],
                        'engine_shutdown', last_bar.get('spread', 0),
                    )
                    if closed:
                        self.recorder.record_trade(closed)
            except Exception:
                pass
        
        # Flush remaining data
        try:
            self.recorder.flush()
        except Exception as e:
            logger.error(f"Final flush failed: {e}")
        
        elapsed = time.time() - self._start_time if self._start_time else 0
        
        logger.info("=" * 60)
        logger.info("ENGINE STOPPED")
        logger.info(f"  Bars processed: {self._bar_count}")
        logger.info(f"  Runtime:        {elapsed:.0f}s")
        logger.info(f"  Final equity:   {self.executor.current_equity({}):.2f}")
        logger.info(f"  Total trades:   {len(self.executor.closed_trades)}")
        logger.info(f"  Data saved to:  {self.config.recording.output_dir}")
        logger.info("=" * 60)
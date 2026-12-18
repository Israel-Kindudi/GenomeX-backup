"""
Generic Backtester Engine – uses any BaseStrategy.

PATCH (2026-10-14): Same broker-spec fixes as fast_engine.py.
"""
import os
import json
import pandas as pd
import numpy as np
from datetime import datetime
from tqdm import tqdm
from backtester.metrics import PerformanceMetrics


_BROKER_SPECS_PATH = "data/processed/broker_specs_cache.json"
_BROKER_SPECS = {}
if os.path.exists(_BROKER_SPECS_PATH):
    try:
        with open(_BROKER_SPECS_PATH, "r") as _f:
            _BROKER_SPECS = json.load(_f)
    except Exception:
        _BROKER_SPECS = {}


def _lookup_spec(symbol):
    if symbol in _BROKER_SPECS:
        return _BROKER_SPECS[symbol]
    for k, v in _BROKER_SPECS.items():
        if k.lower() == symbol.lower():
            return v
    return {
        "tick_size": 0.01, "point": 0.01,
        "min_lot": 0.01, "max_lot": 100.0, "lot_step": 0.01,
        "min_stop_distance_ticks": 0, "spread_current": 0,
    }


class BacktesterEngine:
    def __init__(self, df, strategy, symbol="Unknown",
                 initial_capital=10000, risk_per_trade=1.0,
                 commission=0.0, timeframe='5m', verbose=True):
        self.df = df.copy()
        self.strategy = strategy
        self.symbol = symbol
        self.initial_capital = initial_capital
        self.risk_per_trade = risk_per_trade / 100.0
        self.commission = commission
        self.timeframe = timeframe
        self.verbose = verbose
        self.trades = []
        self.equity_curve = []
        self.current_position = None
        self.cash = initial_capital
        self.equity = initial_capital
        self.n = len(df)

        self.spec = _lookup_spec(symbol)
        self.tick_size = float(self.spec.get("tick_size", 0.01)) or 0.01
        self.point = float(self.spec.get("point", self.tick_size)) or self.tick_size
        self.min_lot = float(self.spec.get("min_lot", 0.01))
        self.max_lot = float(self.spec.get("max_lot", 100.0))
        self.lot_step = float(self.spec.get("lot_step", 0.01)) or 0.01
        self.min_stop_ticks = int(self.spec.get("min_stop_distance_ticks", 0))
        self.min_stop_distance = self.min_stop_ticks * self.point
        self.spread_price = float(self.spec.get("spread_current", 0)) * self.point

        self.rejected_by_min_stop = 0
        self.rejected_by_spec = 0

    def _log(self, msg, level="INFO"):
        if self.verbose:
            print(f"[{datetime.now().strftime('%H:%M:%S')}] [{level}] {msg}")

    def _resolve_exit_intent(self, pos_type, signal_action):
        if pos_type == 'BUY' and signal_action == 'CLOSE_LONG':
            return True
        if pos_type == 'SELL' and signal_action == 'CLOSE_SHORT':
            return True
        return False

    def _round_volume(self, volume):
        step = self.lot_step
        vol = round(volume / step) * step
        vol = max(self.min_lot, min(self.max_lot, vol))
        return round(vol, 4)

    def run(self, show_progress=True):
        self._log("=" * 60)
        self._log(f"📊 BACKTEST: {self.strategy.get_name()}")
        self._log(f"Symbol: {self.symbol}")
        self._log(f"Broker: min_lot={self.min_lot} max_lot={self.max_lot} "
                  f"min_stop={self.min_stop_distance:.4f} spread={self.spread_price:.4f}")
        self._log("-" * 60)

        warmup = 100
        pbar = tqdm(total=self.n - warmup, desc="Processing", unit="bars") if show_progress else None

        for i in range(warmup, self.n):
            bar = self.df.iloc[i]
            date = bar['Date']
            high, low, close = bar['High'], bar['Low'], bar['Close']

            signal = self.strategy.generate_signal(self.df.iloc[:i + 1])

            if self.current_position:
                pos = self.current_position
                exit_price = None
                reason = None

                if pos['type'] == 'BUY':
                    bid_low = low - self.spread_price / 2
                    bid_high = high - self.spread_price / 2
                    if bid_low <= pos['sl']:
                        exit_price = pos['sl']; reason = 'SL'
                    elif bid_high >= pos['tp']:
                        exit_price = pos['tp']; reason = 'TP'
                else:
                    ask_low = low + self.spread_price / 2
                    ask_high = high + self.spread_price / 2
                    if ask_high >= pos['sl']:
                        exit_price = pos['sl']; reason = 'SL'
                    elif ask_low <= pos['tp']:
                        exit_price = pos['tp']; reason = 'TP'

                if exit_price is not None:
                    self._close_position(exit_price, date, reason)
                    pbar.update(1) if pbar else None
                    continue

                if self._resolve_exit_intent(pos['type'], signal['action']):
                    close_exec = (close - self.spread_price / 2) if pos['type'] == 'BUY' \
                                 else (close + self.spread_price / 2)
                    self._close_position(close_exec, date, signal.get('reason', 'Signal'))
                    pbar.update(1) if pbar else None
                    continue

            if signal['action'] in ['BUY', 'SELL'] and self.current_position is None:
                self._open_position(signal, date, bar)
                pbar.update(1) if pbar else None
                continue

            if self.current_position:
                pos = self.current_position
                if pos['type'] == 'BUY':
                    mark = close - self.spread_price / 2
                    self.equity = self.cash + pos['volume'] * (mark - pos['entry'])
                else:
                    mark = close + self.spread_price / 2
                    self.equity = self.cash + pos['volume'] * (pos['entry'] - mark)
                self.equity_curve.append({'date': date, 'equity': self.equity})

            pbar.update(1) if pbar else None

        if pbar:
            pbar.close()

        if self.current_position:
            last_bar = self.df.iloc[-1]
            self._close_position(last_bar['Close'], last_bar['Date'], 'END_OF_DATA')

        self._log(f"✅ Backtest complete. "
                  f"Rejected by min-stop: {self.rejected_by_min_stop}, "
                  f"by spec: {self.rejected_by_spec}")
        return PerformanceMetrics.calculate(self)

    def _open_position(self, signal, date, bar):
        action = signal['action']
        raw_entry = signal['entry']
        sl = signal['stop_loss']
        tp = signal['take_profit']

        if raw_entry is None or sl is None or tp is None:
            self.rejected_by_spec += 1
            return

        if action == 'BUY':
            entry = raw_entry + self.spread_price / 2
        else:
            entry = raw_entry - self.spread_price / 2

        sl_adj = entry + (sl - raw_entry)
        tp_adj = entry + (tp - raw_entry)

        if self.min_stop_distance > 0 and abs(entry - sl_adj) < self.min_stop_distance:
            self.rejected_by_min_stop += 1
            return
        if self.min_stop_distance > 0 and abs(tp_adj - entry) < self.min_stop_distance:
            self.rejected_by_min_stop += 1
            return

        risk_amount = self.cash * self.risk_per_trade
        risk_per_unit = abs(entry - sl_adj)
        if risk_per_unit <= 0:
            self.rejected_by_spec += 1
            return
        volume = self._round_volume(risk_amount / risk_per_unit)

        pos_type = 'BUY' if action == 'BUY' else 'SELL'
        self.current_position = {
            'type': pos_type, 'entry': entry, 'raw_entry': raw_entry,
            'sl': sl_adj, 'tp': tp_adj, 'volume': volume,
            'entry_date': date, 'entry_bar': bar,
        }
        self.trades.append({
            'entry_date': date, 'exit_date': None, 'type': pos_type,
            'entry_price': entry, 'exit_price': None, 'volume': volume,
            'pnl': 0, 'reason': 'OPEN',
            'confidence': signal.get('confidence', 50),
            'signal_reason': signal.get('reason', ''),
        })

    def _close_position(self, exit_price, date, reason, partial_volume=None):
        if self.current_position is None:
            return
        pos = self.current_position
        volume = partial_volume if partial_volume else pos['volume']
        if pos['type'] == 'BUY':
            pnl = (exit_price - pos['entry']) * volume
        else:
            pnl = (pos['entry'] - exit_price) * volume
        pnl -= self.commission * volume
        self.cash += pnl

        self.trades.append({
            'entry_date': pos['entry_date'], 'exit_date': date,
            'type': pos['type'], 'entry_price': pos['entry'],
            'exit_price': exit_price, 'volume': volume,
            'pnl': pnl, 'reason': reason,
            'confidence': 0, 'signal_reason': '',
        })

        if partial_volume and partial_volume < pos['volume']:
            pos['volume'] -= partial_volume
            if pos['type'] == 'BUY':
                self.equity = self.cash + pos['volume'] * (exit_price - pos['entry'])
            else:
                self.equity = self.cash + pos['volume'] * (pos['entry'] - exit_price)
            self.equity_curve.append({'date': date, 'equity': self.equity})
        else:
            self.current_position = None
            self.equity = self.cash
            self.equity_curve.append({'date': date, 'equity': self.equity})
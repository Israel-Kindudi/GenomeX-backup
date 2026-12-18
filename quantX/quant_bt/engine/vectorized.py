# quant_bt/engine/vectorized.py
"""
Vectorized backtester — fast path for parameter sweeps.

Tradeoffs vs EventDrivenBacktester:
  - 10-100x faster
  - Fills at close (not next-open)
  - No intra-bar stops
  - No portfolio constraints

Signals: 1=long entry, -1=short entry, 2=long exit, -2=short exit, 0=neutral
"""
from dataclasses import dataclass, field
from typing import Dict
import numpy as np
import pandas as pd

from quant_bt.analysis.metrics import compute_metrics


@dataclass
class VectorizedResult:
    equity_curve: pd.Series
    returns: pd.Series
    trades: pd.DataFrame
    signals: pd.DataFrame
    metrics: Dict = field(default_factory=dict)


class VectorizedBacktester:
    def __init__(
        self,
        initial_capital: float = 10000.0,
        commission_bps: float = 5.0,
        slippage_bps: float = 2.0,
        position_size_pct: float = 1.0,
        allow_shorts: bool = True,
        timeframe: str = 'M5',
        trading_hours_per_day: float = 24.0,
    ):
        self.initial_capital = initial_capital
        self.commission_bps = commission_bps
        self.slippage_bps = slippage_bps
        self.position_size_pct = position_size_pct
        self.allow_shorts = allow_shorts
        self.timeframe = timeframe
        self.trading_hours_per_day = trading_hours_per_day

    def run(self, df: pd.DataFrame, signals: pd.Series) -> VectorizedResult:
        df = df.copy()
        df['signal'] = signals.reindex(df.index).fillna(0).astype(int)
        df['position'] = self._signals_to_positions(df['signal'])
        df['position_lagged'] = df['position'].shift(1).fillna(0)
        df['ret'] = df['close'].pct_change().fillna(0)
        df['gross_pnl'] = df['position_lagged'] * df['ret']
        df['position_change'] = df['position_lagged'].diff().abs().fillna(0)
        df['cost'] = df['position_change'] * (self.commission_bps + self.slippage_bps) / 10000
        df['net_pnl'] = df['gross_pnl'] - df['cost']
        df['strategy_return'] = df['net_pnl'] * self.position_size_pct
        df['equity'] = self.initial_capital * (1 + df['strategy_return']).cumprod()

        trades_df = self._extract_trades(df)
        metrics = compute_metrics(
            df['equity'], df['strategy_return'], trades_df,
            timeframe=self.timeframe,
            trading_hours_per_day=self.trading_hours_per_day,
        )
        return VectorizedResult(
            equity_curve=df['equity'],
            returns=df['strategy_return'],
            trades=trades_df,
            signals=df[['signal', 'position']],
            metrics=metrics,
        )

    def _signals_to_positions(self, signals: pd.Series) -> pd.Series:
        positions = np.zeros(len(signals), dtype=int)
        current = 0
        for i, sig in enumerate(signals.values):
            if sig == 1:
                current = 1
            elif sig == -1:
                current = -1 if self.allow_shorts else 0
            elif sig in (2, -2):
                current = 0
            positions[i] = current
        return pd.Series(positions, index=signals.index, name='position')

    def _extract_trades(self, df: pd.DataFrame) -> pd.DataFrame:
        trades = []
        current_dir = 0
        entry_idx = None
        entry_price = None
        positions = df['position'].to_numpy(dtype=int)
        closes = df['close'].to_numpy(dtype=float)
        timestamps = df.index

        for i, position in enumerate(positions):
            pos = int(position)

            if current_dir == 0 and pos != 0:
                current_dir = pos
                entry_idx = i
                entry_price = closes[i]

            elif current_dir != 0 and pos != current_dir:
                exit_price = closes[i]
                pnl_pct = (exit_price - entry_price) / entry_price * 100 * current_dir
                cost_pct = (self.commission_bps + self.slippage_bps) / 100 * 2
                net_pct = pnl_pct - cost_pct

                trades.append({
                    'entry_time': timestamps[entry_idx],
                    'exit_time': timestamps[i],
                    'direction': current_dir,
                    'entry_price': entry_price,
                    'exit_price': exit_price,
                    'gross_pnl_pct': pnl_pct,
                    'net_pnl_pct': net_pct,
                    'pnl_net': net_pct / 100 * entry_price * self.position_size_pct,
                    'r_multiple': net_pct / 1.0,
                    'bars_held': i - entry_idx,
                    'exit_reason': 'signal_exit',
                    'strategy': 'vectorized',
                })

                if pos != 0:
                    current_dir = pos
                    entry_idx = i
                    entry_price = exit_price
                else:
                    current_dir = 0
                    entry_idx = None
                    entry_price = None

        if current_dir != 0:
            i = len(df) - 1
            exit_price = closes[i]
            pnl_pct = (exit_price - entry_price) / entry_price * 100 * current_dir
            cost_pct = (self.commission_bps + self.slippage_bps) / 100 * 2
            net_pct = pnl_pct - cost_pct

            trades.append({
                'entry_time': timestamps[entry_idx],
                'exit_time': timestamps[i],
                'direction': current_dir,
                'entry_price': entry_price,
                'exit_price': exit_price,
                'gross_pnl_pct': pnl_pct,
                'net_pnl_pct': net_pct,
                'pnl_net': net_pct / 100 * entry_price * self.position_size_pct,
                'r_multiple': net_pct / 1.0,
                'bars_held': i - entry_idx,
                'exit_reason': 'end_of_data',
                'strategy': 'vectorized',
            })

        return pd.DataFrame(trades)
"""Live audit – compare live sessions to backtest expectations."""

import pandas as pd
import numpy as np


class LiveAuditCheck:
    NAME = "Live Session Audit"
    DESCRIPTION = "Compare live performance to backtest expectations"

    def __init__(self, loader, config):
        self.loader = loader
        self.config = config
        self.issues = []
        self.stats = {}
        self.thresholds = config.get('thresholds', {})

    def run(self):
        sessions = self.loader.load_live_sessions()
        if not sessions:
            return {'name': self.NAME, 'stats': {}, 'issues': [('warning', 'No live sessions')]}

        self.stats['sessions_analyzed'] = len(sessions)

        total_trades = 0
        total_closed = 0
        total_stale = 0
        total_pnl = 0.0

        for sid, data in sessions.items():
            trades = data['trades']
            total_trades += len(trades)

            for t in trades:
                status = t.get('status', '')
                if status == 'closed':
                    total_closed += 1
                    if t.get('pnl') is not None:
                        total_pnl += t['pnl']
                elif status == 'stale':
                    total_stale += 1

        self.stats['total_trades'] = total_trades
        self.stats['total_closed'] = total_closed
        self.stats['total_stale'] = total_stale
        self.stats['total_pnl'] = round(total_pnl, 2)

        # Stale ratio check
        if total_trades > 0:
            stale_ratio = total_stale / total_trades
            self.stats['stale_ratio'] = round(stale_ratio, 3)
            max_stale = self.thresholds.get('max_stale_ratio', 0.20)
            if stale_ratio > max_stale:
                self.issues.append((
                    'critical',
                    f'Stale trade ratio {stale_ratio * 100:.1f}% exceeds {max_stale * 100:.0f}%'
                ))

        # Live vs backtest divergence per strategy/symbol
        opt = self.loader.load_optimized_finals()
        if not opt.empty and total_closed > 0:
            # Aggregate live PnL by strategy/symbol
            live_by_combo = {}
            for sid, data in sessions.items():
                for t in data['trades']:
                    if t.get('status') != 'closed':
                        continue
                    key = (t.get('strategy'), t.get('symbol'))
                    live_by_combo.setdefault(key, 0.0)
                    live_by_combo[key] += t.get('pnl', 0) or 0

            max_div = self.thresholds.get('max_pnl_divergence_pct', 50.0)
            divergent = 0
            for _, row in opt.iterrows():
                key = (row['strategy'], row['symbol'])
                if key not in live_by_combo:
                    continue
                live_pnl = live_by_combo[key]
                bt_pnl = row.get('total_pnl', 0) or 0
                if bt_pnl == 0:
                    continue
                divergence = abs(live_pnl - bt_pnl) / abs(bt_pnl) * 100
                if divergence > max_div:
                    divergent += 1

            self.stats['strategies_diverging_from_backtest'] = divergent
            if divergent > 0:
                self.issues.append((
                    'warning',
                    f'{divergent} strategies show > {max_div:.0f}% PnL divergence vs backtest'
                ))

        return {'name': self.NAME, 'stats': self.stats, 'issues': self.issues}
"""Trade consistency checks."""

import pandas as pd
import numpy as np


class TradeConsistencyCheck:
    NAME = "Trade Consistency"
    DESCRIPTION = "Verify PnL, prices, and timing are internally consistent"

    def __init__(self, loader, config):
        self.loader = loader
        self.config = config
        self.issues = []
        self.stats = {}

    def run(self):
        db = self.loader.load_research_db()
        if db.empty:
            return {'name': self.NAME, 'stats': {}, 'issues': [('warning', 'No trades to check')]}

        # ---- PnL vs entry/exit prices ----
        if all(c in db.columns for c in ['pnl', 'entry_price', 'exit_price', 'volume', 'action']):
            df = db.dropna(subset=['pnl', 'entry_price', 'exit_price', 'volume', 'action']).copy()
            if not df.empty:
                # For BUY: pnl should correlate with (exit - entry)
                df['expected_sign'] = np.where(df['action'] == 'BUY',
                                                df['exit_price'] - df['entry_price'],
                                                df['entry_price'] - df['exit_price'])
                # Sign mismatch where pnl and expected_sign disagree
                df['sign_mismatch'] = (
                    (df['pnl'] > 0) & (df['expected_sign'] < 0)
                ) | (
                    (df['pnl'] < 0) & (df['expected_sign'] > 0)
                )
                mismatches = df['sign_mismatch'].sum()
                self.stats['pnl_sign_mismatches'] = int(mismatches)
                if mismatches > 0:
                    pct = mismatches / len(df) * 100
                    self.issues.append((
                        'warning' if pct < 5 else 'critical',
                        f'{mismatches} trades with PnL sign not matching entry/exit ({pct:.1f}%)'
                    ))

        # ---- Zero or negative volume ----
        if 'volume' in db.columns:
            bad_volume = (db['volume'] <= 0).sum()
            self.stats['invalid_volumes'] = int(bad_volume)
            if bad_volume > 0:
                self.issues.append(('warning', f'{bad_volume} trades with non-positive volume'))

        # ---- Entry/exit time ordering ----
        if all(c in db.columns for c in ['entry_time', 'exit_time']):
            df = db.dropna(subset=['entry_time', 'exit_time']).copy()
            if not df.empty:
                df['entry_time'] = pd.to_datetime(df['entry_time'], errors='coerce')
                df['exit_time'] = pd.to_datetime(df['exit_time'], errors='coerce')
                bad_time = (df['exit_time'] < df['entry_time']).sum()
                self.stats['time_order_violations'] = int(bad_time)
                if bad_time > 0:
                    self.issues.append(('critical', f'{bad_time} trades with exit before entry'))

        # ---- Extreme holding times ----
        if all(c in db.columns for c in ['entry_time', 'exit_time']):
            df = db.dropna(subset=['entry_time', 'exit_time']).copy()
            if not df.empty:
                df['holding_minutes'] = (
                    pd.to_datetime(df['exit_time']) - pd.to_datetime(df['entry_time'])
                ).dt.total_seconds() / 60
                very_long = (df['holding_minutes'] > 7 * 24 * 60).sum()
                self.stats['holding_over_7days'] = int(very_long)
                if very_long > 0:
                    self.issues.append(('warning', f'{very_long} trades held over 7 days'))

        # ---- Duplicate tickets ----
        if 'ticket' in db.columns:
            dupes = db['ticket'].duplicated().sum()
            self.stats['duplicate_tickets'] = int(dupes)
            if dupes > 0:
                self.issues.append(('warning', f'{dupes} duplicate tickets'))

        self.stats['total_trades_checked'] = len(db)
        return {'name': self.NAME, 'stats': self.stats, 'issues': self.issues}
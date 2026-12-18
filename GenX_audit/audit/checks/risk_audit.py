"""Risk audit – portfolio-level metrics."""

import numpy as np
import pandas as pd


class RiskAuditCheck:
    NAME = "Risk Audit"
    DESCRIPTION = "Portfolio-level risk metrics"

    def __init__(self, loader, config):
        self.loader = loader
        self.config = config
        self.issues = []
        self.stats = {}
        self.thresholds = config.get('thresholds', {})

    def run(self):
        db = self.loader.load_research_db()
        if db.empty or 'pnl' not in db.columns:
            return {'name': self.NAME, 'stats': {}, 'issues': [('warning', 'No trades')]}

        closed = db[db['pnl'].notna()]
        if closed.empty:
            return {'name': self.NAME, 'stats': {}, 'issues': [('warning', 'No closed trades')]}

        # Total PnL
        self.stats['total_pnl'] = round(closed['pnl'].sum(), 2)
        self.stats['avg_pnl'] = round(closed['pnl'].mean(), 2)
        self.stats['std_pnl'] = round(closed['pnl'].std(), 2)

        # Sharpe-like ratio (annualised crude)
        if closed['pnl'].std() > 0:
            sharpe_like = closed['pnl'].mean() / closed['pnl'].std() * np.sqrt(252)
            self.stats['sharpe_like'] = round(sharpe_like, 3)
            min_sharpe = self.thresholds.get('min_sharpe_ratio', 0.5)
            if sharpe_like < min_sharpe:
                self.issues.append((
                    'warning',
                    f'Portfolio Sharpe-like ratio {sharpe_like:.2f} below {min_sharpe}'
                ))

        # Max drawdown from cumulative PnL
        cum = closed['pnl'].cumsum()
        running_max = cum.cummax()
        drawdown = cum - running_max
        max_dd = drawdown.min()
        self.stats['max_drawdown_abs'] = round(max_dd, 2)

        # Drawdown as percent of peak
        peak = running_max.max()
        if peak > 0:
            max_dd_pct = abs(max_dd) / peak * 100
            self.stats['max_drawdown_pct'] = round(max_dd_pct, 2)
            max_dd_threshold = self.thresholds.get('max_drawdown_pct', 30.0)
            if max_dd_pct > max_dd_threshold:
                self.issues.append((
                    'critical',
                    f'Max drawdown {max_dd_pct:.1f}% exceeds {max_dd_threshold:.0f}%'
                ))

        # Win rate
        win_rate = (closed['pnl'] > 0).mean() * 100
        self.stats['win_rate'] = round(win_rate, 2)

        # Profit factor
        wins = closed[closed['pnl'] > 0]['pnl'].sum()
        losses = abs(closed[closed['pnl'] < 0]['pnl'].sum())
        if losses > 0:
            self.stats['profit_factor'] = round(wins / losses, 2)

        # Concentration: single symbol/strategy risk
        if 'symbol' in closed.columns:
            by_sym = closed.groupby('symbol')['pnl'].sum()
            top_symbol_pct = by_sym.max() / by_sym.sum() * 100 if by_sym.sum() != 0 else 0
            self.stats['top_symbol_pnl_pct'] = round(top_symbol_pct, 2)
            if top_symbol_pct > 50:
                self.issues.append((
                    'warning',
                    f'Top symbol accounts for {top_symbol_pct:.1f}% of total PnL'
                ))

        return {'name': self.NAME, 'stats': self.stats, 'issues': self.issues}
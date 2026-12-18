"""Optimization audit – GA convergence and overfitting detection."""

import numpy as np
import pandas as pd


class OptimizationAuditCheck:
    NAME = "Optimization Audit"
    DESCRIPTION = "Check GA convergence and overfitting indicators"

    def __init__(self, loader, config):
        self.loader = loader
        self.config = config
        self.issues = []
        self.stats = {}

    def run(self):
        opt = self.loader.load_optimized_finals()
        if opt.empty:
            return {'name': self.NAME, 'stats': {}, 'issues': [('warning', 'No optimization results')]}

        # ---- GA convergence ----
        converged = 0
        slow = []
        for _, row in opt.iterrows():
            hist = row.get('fitness_history')
            if not hist or len(hist) < 3:
                continue
            # If last 30% of generations don't improve, considered converged
            n = len(hist)
            cutoff = max(2, int(n * 0.7))
            delta = hist[-1] - hist[cutoff]
            if abs(delta) < 0.01:
                converged += 1
            else:
                slow.append((row['strategy'], row['symbol']))

        self.stats['ga_converged'] = converged
        self.stats['ga_not_converged'] = len(slow)
        if len(slow) > len(opt) * 0.3:
            self.issues.append((
                'warning',
                f'{len(slow)} optimizations did not converge in the last 30% of generations'
            ))

        # ---- Overfitting heuristics ----
        # 1. Very high Sharpe with few trades
        if 'sharpe' in opt.columns and 'total_trades' in opt.columns:
            suspicious = opt[(opt['sharpe'] > 3.0) & (opt['total_trades'] < 30)]
            self.stats['high_sharpe_low_trades'] = len(suspicious)
            if len(suspicious) > 0:
                self.issues.append((
                    'warning',
                    f'{len(suspicious)} optimizations have Sharpe > 3.0 with < 30 trades '
                    f'(possible overfitting)'
                ))

        # 2. Best fitness very high but PnL negative
        if 'best_fitness' in opt.columns and 'total_pnl' in opt.columns:
            contradictory = opt[(opt['best_fitness'] > 2.0) & (opt['total_pnl'] < 0)]
            self.stats['fitness_pnl_contradiction'] = len(contradictory)
            if len(contradictory) > 0:
                self.issues.append((
                    'critical',
                    f'{len(contradictory)} optimizations have high fitness but negative PnL'
                ))

        # ---- Elapsed time anomalies ----
        if 'elapsed_seconds' in opt.columns:
            med = opt['elapsed_seconds'].median()
            very_fast = (opt['elapsed_seconds'] < med * 0.1).sum()
            very_slow = (opt['elapsed_seconds'] > med * 10).sum()
            self.stats['optimizations_too_fast'] = int(very_fast)
            self.stats['optimizations_too_slow'] = int(very_slow)
            if very_fast > 0:
                self.issues.append(('warning', f'{very_fast} optimizations ran suspiciously fast'))

        self.stats['total_optimizations'] = len(opt)
        return {'name': self.NAME, 'stats': self.stats, 'issues': self.issues}
"""
Analyze strategy performance per market regime.
Enhanced with Rich pivot matrix and best-per-regime panel.
"""

import os
import sys

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pandas as pd
import numpy as np

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich import box

console = Console()


class StrategyRegimeAnalyzer:
    def __init__(self, df, verbose=True):
        self.df = df.copy()
        self.verbose = verbose
        if 'is_win' not in self.df.columns and 'pnl' in self.df.columns:
            self.df['is_win'] = (self.df['pnl'] > 0).astype(int)

    def performance_by_regime(self):
        required = ['strategy', 'regime_label' if 'regime_label' in self.df else 'regime', 'pnl']
        for col in ['strategy', 'pnl']:
            if col not in self.df.columns:
                raise ValueError(f"Missing '{col}'.")
        regime_col = 'regime_label' if 'regime_label' in self.df.columns else 'regime'
        grouped = self.df.groupby(['strategy', regime_col]).agg({
            'pnl': ['count', 'sum', 'mean'],
            'is_win': 'mean',
        }).round(3)
        grouped.columns = ['Trades', 'Total PnL', 'Avg PnL', 'Win Rate']
        return grouped.reset_index()

    def best_strategy_per_regime(self):
        if 'regime' not in self.df.columns and 'regime_label' not in self.df.columns:
            return {}
        perf = self.performance_by_regime()
        regime_col = 'regime_label' if 'regime_label' in self.df.columns else 'regime'
        best = perf.loc[perf.groupby(regime_col)['Total PnL'].idxmax()]
        result = {}
        for _, row in best.iterrows():
            result[row[regime_col]] = row['strategy']
        return result

    def summary_table(self):
        perf = self.performance_by_regime()
        regime_col = 'regime_label' if 'regime_label' in self.df.columns else 'regime'
        pivot = perf.pivot_table(
            index='strategy',
            columns=regime_col,
            values=['Trades', 'Total PnL', 'Win Rate'],
            fill_value=0,
        )
        return pivot

    def print_report(self):
        if not self.verbose:
            return
        console.print()
        console.rule("[bold cyan]📊 STRATEGY × REGIME ANALYSIS[/bold cyan]", style="cyan")

        if 'regime_label' not in self.df.columns and 'regime' not in self.df.columns:
            console.print("[yellow]No regime column found.[/yellow]")
            return

        perf = self.performance_by_regime()
        regime_col = 'regime_label' if 'regime_label' in self.df.columns else 'regime'

        # Pivot by regime
        pivot = perf.pivot_table(
            index='strategy',
            columns=regime_col,
            values='Total PnL',
            fill_value=0,
        ).round(2)

        # Render matrix with colour coding
        matrix = Table(title="💰 Total PnL: Strategy × Regime", box=box.ROUNDED)
        matrix.add_column("Strategy", style="bold cyan")
        for col in pivot.columns:
            matrix.add_column(str(col)[:18], justify="right")
        for strategy, row in pivot.iterrows():
            row_vals = []
            for v in row:
                style = "green" if v > 0 else ("red" if v < 0 else "dim")
                row_vals.append(f"[{style}]${v:,.2f}[/{style}]")
            matrix.add_row(str(strategy)[:25], *row_vals)
        console.print(matrix)

        # Best per regime
        best = self.best_strategy_per_regime()
        if best:
            best_table = Table(title="🏆 Best Strategy per Regime", box=box.ROUNDED)
            best_table.add_column("Regime", style="cyan")
            best_table.add_column("Best Strategy", style="green")
            for regime, strat in best.items():
                best_table.add_row(str(regime), str(strat))
            console.print(best_table)

        console.rule(style="dim")
        console.print()
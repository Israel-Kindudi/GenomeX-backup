"""
Regime Detection using clustering on market features.
Enhanced with Rich terminal report.
"""

import os
import sys

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pandas as pd
import numpy as np
from sklearn.cluster import KMeans
from sklearn.preprocessing import StandardScaler
import warnings
warnings.filterwarnings('ignore')

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich import box

console = Console()


class RegimeDetector:
    def __init__(self, df, n_regimes=4, feature_cols=None, verbose=True):
        self.df = df.copy()
        self.n_regimes = n_regimes
        self.scaler = StandardScaler()
        self.model = None
        self.verbose = verbose

        if feature_cols is None:
            defaults = [
                'entry_price', 'sl_distance_pct', 'tp_distance_pct',
                'holding_minutes', 'pnl_pct',
            ]
            self.feature_cols = [c for c in defaults if c in df.columns]
        else:
            self.feature_cols = [c for c in feature_cols if c in df.columns]

    def fit(self):
        df = self.df.copy()
        if not self.feature_cols:
            console.print("[yellow]⚠️ No features for clustering.[/yellow]")
            df['regime'] = 0
            return df

        X = df[self.feature_cols].fillna(0)
        X_scaled = self.scaler.fit_transform(X)

        kmeans = KMeans(n_clusters=self.n_regimes, random_state=42, n_init=10)
        df['regime'] = kmeans.fit_predict(X_scaled)
        self.model = kmeans

        # Assign meaningful names to regimes based on their centroids
        df = self._label_regimes(df)

        self.df = df

        if self.verbose:
            self._print_report(df)

        return df

    def _label_regimes(self, df):
        """Give human-readable names to regimes based on their statistics."""
        names = {}
        stats = df.groupby('regime').agg({
            'pnl_pct': 'mean',
            'holding_minutes': 'mean',
        }).fillna(0)

        # Assign labels based on PnL and holding time
        for regime in stats.index:
            pnl = stats.loc[regime, 'pnl_pct']
            hold = stats.loc[regime, 'holding_minutes']
            if pnl > 0.1 and hold > 30:
                names[regime] = f"TRENDING_WIN_{regime}"
            elif pnl > 0.1:
                names[regime] = f"QUICK_WIN_{regime}"
            elif pnl < -0.1 and hold > 30:
                names[regime] = f"SLOW_LOSS_{regime}"
            else:
                names[regime] = f"NEUTRAL_{regime}"

        df['regime_label'] = df['regime'].map(names)
        return df

    def describe_regimes(self):
        if 'regime' not in self.df.columns:
            return pd.DataFrame()

        stats = self.df.groupby('regime_label' if 'regime_label' in self.df else 'regime').agg({
            'pnl': ['count', 'mean', 'sum'],
            'is_win': 'mean',
            'holding_minutes': 'mean',
            'entry_price': 'mean',
        }).round(3)
        stats.columns = ['Count', 'Avg PnL', 'Total PnL',
                         'Win Rate', 'Avg Hold (min)', 'Avg Price']
        return stats

    def _print_report(self, df):
        console.print()
        console.rule("[bold cyan]🌊 REGIME DETECTION[/bold cyan]", style="cyan")

        # Summary
        summary = Table(show_header=False, box=box.ROUNDED, padding=(0, 2))
        summary.add_column("Metric", style="bold cyan")
        summary.add_column("Value", justify="right", style="green")
        summary.add_row("Rows", f"{len(df):,}")
        summary.add_row("Features used", str(len(self.feature_cols)))
        summary.add_row("Regimes detected", str(self.n_regimes))
        console.print(summary)

        # Regime stats
        stats = df.groupby('regime_label').agg({
            'pnl': ['count', 'mean', 'sum'],
            'is_win': 'mean',
            'holding_minutes': 'mean',
        }).round(3) if 'regime_label' in df.columns else pd.DataFrame()

        if not stats.empty:
            table = Table(title="📊 Regime Breakdown", box=box.ROUNDED)
            table.add_column("Regime", style="cyan")
            table.add_column("Trades", justify="right", style="yellow")
            table.add_column("Win Rate", justify="right", style="green")
            table.add_column("Avg PnL", justify="right", style="yellow")
            table.add_column("Total PnL", justify="right", style="yellow")
            table.add_column("Avg Hold", justify="right", style="dim")
            for regime, row in stats.iterrows():
                table.add_row(
                    str(regime),
                    f"{int(row[('pnl', 'count')]):,}",
                    f"{row[('is_win', 'mean')] * 100:.1f}%",
                    f"${row[('pnl', 'mean')]:.2f}",
                    f"${row[('pnl', 'sum')]:.2f}",
                    f"{row[('holding_minutes', 'mean')]:.0f} min",
                )
            console.print(table)

        console.rule(style="dim")
        console.print()

    def predict_regime(self, new_trade):
        if self.model is None:
            raise ValueError("Model not fitted.")
        features = [new_trade.get(col, 0) for col in self.feature_cols]
        X = np.array(features).reshape(1, -1)
        X_scaled = self.scaler.transform(X)
        return int(self.model.predict(X_scaled)[0])
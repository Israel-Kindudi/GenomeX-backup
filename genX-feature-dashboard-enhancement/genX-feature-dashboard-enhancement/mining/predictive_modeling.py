"""
Win/Loss Prediction with Random Forest.
Enhanced with Rich terminal model report.
"""

import os
import sys

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pandas as pd
import numpy as np
from sklearn.model_selection import train_test_split, cross_val_score
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix
from sklearn.preprocessing import StandardScaler
import warnings
warnings.filterwarnings('ignore')

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich import box

console = Console()


class WinPredictor:
    def __init__(self, df, target_col='is_win', feature_cols=None, verbose=True):
        self.df = df.copy()
        self.target_col = target_col
        self.model = None
        self.scaler = StandardScaler()
        self.verbose = verbose

        if target_col not in df.columns:
            raise ValueError(f"Target '{target_col}' not found.")

        if feature_cols is None:
            exclude = {target_col, 'entry_time', 'exit_time', 'symbol', 'strategy',
                       'action', 'status', 'ticket', 'session_id', 'source',
                       'timeframe', 'regime', 'close_reason', 'dna', 'entry_date',
                       'exit_date', 'is_loss'}
            feature_cols = [
                c for c in df.columns
                if c not in exclude
                and pd.api.types.is_numeric_dtype(df[c])
                and df[c].notna().mean() > 0.5
            ]
        self.feature_cols = feature_cols

    def train(self, test_size=0.2, random_state=42, use_cv=True):
        df = self.df.copy()
        df = df[df[self.target_col].notna()]

        if len(df) < 50:
            console.print(f"[yellow]⚠️ Only {len(df)} samples — skipping.[/yellow]")
            return {'accuracy': 0, 'feature_importance': pd.DataFrame()}

        X = df[self.feature_cols].fillna(0)
        y = df[self.target_col]

        X_train, X_test, y_train, y_test = train_test_split(
            X, y, test_size=test_size, random_state=random_state, stratify=y
        )

        X_train_scaled = self.scaler.fit_transform(X_train)
        X_test_scaled = self.scaler.transform(X_test)

        with Progress(
            SpinnerColumn(),
            TextColumn("[cyan]Training Random Forest…[/cyan]"),
            transient=True,
        ) as progress:
            progress.add_task("training", total=None)
            clf = RandomForestClassifier(
                n_estimators=200, max_depth=10, min_samples_split=10,
                min_samples_leaf=5, random_state=random_state,
                n_jobs=-1, class_weight='balanced',
            )
            clf.fit(X_train_scaled, y_train)

        self.model = clf
        y_pred = clf.predict(X_test_scaled)
        acc = accuracy_score(y_test, y_pred)
        report = classification_report(y_test, y_pred, output_dict=True, zero_division=0)
        cm = confusion_matrix(y_test, y_pred)

        importance = pd.DataFrame({
            'feature': self.feature_cols,
            'importance': clf.feature_importances_,
        }).sort_values('importance', ascending=False)

        result = {
            'accuracy': acc,
            'classification_report': report,
            'confusion_matrix': cm,
            'feature_importance': importance,
            'model': clf,
            'X_test': X_test,
            'y_test': y_test,
            'train_size': len(X_train),
            'test_size': len(X_test),
        }

        if use_cv and len(df) >= 500:
            cv_scores = cross_val_score(clf, X_train_scaled, y_train, cv=5)
            result['cv_mean'] = cv_scores.mean()
            result['cv_std'] = cv_scores.std()

        if self.verbose:
            self._print_report(result, df)

        return result

    def _print_report(self, result, df):
        console.print()
        console.rule("[bold cyan]🤖 WIN PREDICTION MODEL[/bold cyan]", style="cyan")

        # Summary
        summary = Table(show_header=False, box=box.ROUNDED, padding=(0, 2))
        summary.add_column("Metric", style="bold cyan")
        summary.add_column("Value", justify="right", style="green")
        summary.add_row("Total samples", f"{len(df):,}")
        summary.add_row("Train / Test", f"{result['train_size']} / {result['test_size']}")
        summary.add_row("Features", str(len(self.feature_cols)))
        summary.add_row("Accuracy", f"[bold green]{result['accuracy']:.4f}[/bold green]")
        if 'cv_mean' in result:
            summary.add_row("CV (5-fold)", f"{result['cv_mean']:.4f} ± {result['cv_std']:.4f}")
        console.print(summary)

        # Win/loss distribution
        dist = df[self.target_col].value_counts()
        dist_table = Table(title="🎯 Class Distribution", box=box.ROUNDED)
        dist_table.add_column("Class", style="cyan")
        dist_table.add_column("Count", justify="right", style="yellow")
        dist_table.add_column("Pct", justify="right", style="dim")
        for label, count in dist.items():
            name = "Win" if label == 1 else "Loss"
            dist_table.add_row(name, f"{count:,}", f"{count / len(df) * 100:.1f}%")
        console.print(dist_table)

        # Top features
        imp = result['feature_importance'].head(15)
        imp_table = Table(title="📊 Top 15 Feature Importances", box=box.ROUNDED)
        imp_table.add_column("Rank", justify="right", style="dim", width=6)
        imp_table.add_column("Feature", style="cyan")
        imp_table.add_column("Importance", justify="right", style="green")
        imp_table.add_column("Bar", style="green")
        max_imp = imp['importance'].max()
        for i, (_, row) in enumerate(imp.iterrows(), 1):
            bar_len = int(row['importance'] / max_imp * 25)
            bar = "█" * bar_len
            imp_table.add_row(f"{i}.", row['feature'], f"{row['importance']:.4f}", bar)
        console.print(imp_table)

        # Confusion matrix
        cm = result['confusion_matrix']
        cm_table = Table(title="🔍 Confusion Matrix", box=box.ROUNDED)
        cm_table.add_column("", style="dim")
        cm_table.add_column("Predicted Loss", justify="center", style="yellow")
        cm_table.add_column("Predicted Win", justify="center", style="green")
        if cm.shape == (2, 2):
            cm_table.add_row("Actual Loss", str(cm[0, 0]), str(cm[0, 1]))
            cm_table.add_row("Actual Win", str(cm[1, 0]), str(cm[1, 1]))
        console.print(cm_table)

        console.rule(style="dim")
        console.print()

    def predict(self, new_trade):
        if self.model is None:
            raise ValueError("Model not trained.")
        if isinstance(new_trade, dict):
            df = pd.DataFrame([new_trade])
        else:
            df = new_trade.copy()
        X = df[self.feature_cols].fillna(0)
        X_scaled = self.scaler.transform(X)
        probs = self.model.predict_proba(X_scaled)[:, 1]
        preds = self.model.predict(X_scaled)
        return preds, probs
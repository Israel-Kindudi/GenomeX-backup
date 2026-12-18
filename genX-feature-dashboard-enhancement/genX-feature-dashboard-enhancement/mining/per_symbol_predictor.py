"""
Per-Symbol Trade Predictor.
Trains a specialized Random Forest for each symbol with a live Rich dashboard.
"""

import os
import sys
import json
import glob
import pickle
import time
from datetime import datetime
from collections import deque

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pandas as pd
import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.model_selection import train_test_split, cross_val_score
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import accuracy_score, classification_report
import warnings
warnings.filterwarnings('ignore')

from rich.console import Console, Group
from rich.table import Table
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn
from rich.live import Live
from rich.layout import Layout
from rich.text import Text
from rich.align import Align
from rich import box

console = Console()


# ===========================================================================
# TRAINING DASHBOARD
# ===========================================================================
class TrainingDashboard:
    def __init__(self, total_symbols=0):
        self.total_symbols = total_symbols
        self.current_symbol = ""
        self.current_index = 0
        self.started_at = time.time()
        self.results = []           # list of dicts
        self.skipped = []
        self.errors = []
        self.logs = deque(maxlen=8)

    def log(self, msg, level="info"):
        elapsed = time.time() - self.started_at
        styles = {"info": "cyan", "success": "green", "warn": "yellow",
                  "error": "red", "debug": "dim"}
        style = styles.get(level, "cyan")
        self.logs.append((elapsed, f"[{style}]{msg}[/{style}]"))

    def _header(self):
        return Panel(
            Align.center(Text("🧠 PER-SYMBOL PREDICTOR TRAINING", style="bold cyan")),
            box=box.DOUBLE, border_style="cyan", height=3,
        )

    def _progress(self):
        pct = (self.current_index / self.total_symbols) if self.total_symbols else 0
        width = 50
        filled = int(width * pct)
        bar = "█" * filled + "░" * (width - filled)
        text = Text()
        text.append(f"[{bar}] ", style="green")
        text.append(f"{self.current_index}/{self.total_symbols} ", style="bold white")
        text.append(f"({pct * 100:.0f}%)", style="dim")
        return Panel(Align.center(text), box=box.SIMPLE, border_style="green", height=3)

    def _current_panel(self):
        if not self.current_symbol:
            return Panel(Text("Preparing…", style="dim", justify="center"),
                         title="🎯 Current Symbol", border_style="yellow", height=3)
        return Panel(
            Align.center(Text(f"Training: [bold cyan]{self.current_symbol}[/bold cyan]")),
            title="🎯 Current Symbol", border_style="yellow", height=3,
        )

    def _results_panel(self):
        table = Table(box=box.ROUNDED, show_header=True, header_style="bold cyan")
        table.add_column("Symbol", style="cyan", no_wrap=True)
        table.add_column("Acc", justify="right", style="green")
        table.add_column("Win %", justify="right", style="yellow")
        table.add_column("N", justify="right", style="dim")

        for r in self.results[-15:]:
            table.add_row(
                str(r['symbol'])[:20],
                f"{r['accuracy']:.3f}",
                f"{r['win_rate'] * 100:.1f}%",
                f"{r['n_samples']:,}",
            )

        if not self.results:
            table.add_row("[dim]Waiting…[/dim]", "", "", "")

        # Summary stats
        if self.results:
            accs = [r['accuracy'] for r in self.results]
            avg_acc = sum(accs) / len(accs)
            best = max(self.results, key=lambda r: r['accuracy'])
            footer = f"\n[bold]Avg: [green]{avg_acc:.3f}[/green] | Best: {best['symbol']} ({best['accuracy']:.3f})[/bold]"
            return Panel(Group(table, Text.from_markup(footer)), title="✅ Trained Models",
                         border_style="green")
        return Panel(table, title="✅ Trained Models", border_style="green")

    def _skipped_panel(self):
        table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
        table.add_column("Symbol", style="dim")
        table.add_column("Reason", style="dim")
        for s, r in self.skipped[-5:]:
            table.add_row(str(s)[:20], r)
        if not self.skipped:
            table.add_row("[dim]None[/dim]", "")
        return Panel(table, title="⏭️ Skipped", border_style="dim")

    def _errors_panel(self):
        table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
        table.add_column("Error", style="red")
        for e in self.errors[-4:]:
            table.add_row(str(e)[:60])
        if not self.errors:
            table.add_row("[dim]None[/dim]")
        return Panel(table, title="❌ Errors",
                     border_style="red" if self.errors else "dim")

    def _log_panel(self):
        table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
        table.add_column("Log")
        for elapsed, msg in self.logs:
            table.add_row(f"[dim]{elapsed:5.1f}s[/dim] {msg}")
        if not self.logs:
            table.add_row("[dim]Waiting…[/dim]")
        return Panel(table, title="📣 Log", border_style="magenta")

    def render(self):
        layout = Layout()
        layout.split(
            Layout(name="header", size=3),
            Layout(name="progress", size=3),
            Layout(name="current", size=3),
            Layout(name="body"),
            Layout(name="log", size=9),
        )
        layout["body"].split_row(
            Layout(name="results", ratio=3),
            Layout(name="side", ratio=1),
        )
        layout["side"].split(
            Layout(name="skipped", ratio=1),
            Layout(name="errors", ratio=1),
        )

        layout["header"].update(self._header())
        layout["progress"].update(self._progress())
        layout["current"].update(self._current_panel())
        layout["results"].update(self._results_panel())
        layout["side"]["skipped"].update(self._skipped_panel())
        layout["side"]["errors"].update(self._errors_panel())
        layout["log"].update(self._log_panel())
        return layout


# ===========================================================================
# PREDICTOR
# ===========================================================================
class PerSymbolPredictor:
    def __init__(self, models_dir="trade_models/per_symbol"):
        self.models_dir = models_dir
        os.makedirs(models_dir, exist_ok=True)
        self.models = {}

    def load_trades(self):
        from research.database import ResearchDatabase
        db = ResearchDatabase()
        return db.read_all_trades()

    def prepare_features(self, df):
        df = df.copy()
        if 'pnl' not in df.columns:
            return None
        df = df[df['pnl'].notna()]
        if df.empty:
            return None
        df['is_winner'] = (df['pnl'] > 0).astype(int)

        # Basic features (all available)
        if 'entry_time' in df.columns:
            df['entry_time'] = pd.to_datetime(df['entry_time'], errors='coerce')
            df['entry_hour'] = df['entry_time'].dt.hour
            df['entry_day'] = df['entry_time'].dt.dayofweek

        if 'entry_price' in df.columns and 'sl' in df.columns:
            df['sl_distance_pct'] = ((df['entry_price'] - df['sl']).abs() / df['entry_price']) * 100
        if 'entry_price' in df.columns and 'tp' in df.columns:
            df['tp_distance_pct'] = ((df['tp'] - df['entry_price']).abs() / df['entry_price']) * 100
        if 'sl_distance_pct' in df.columns and 'tp_distance_pct' in df.columns:
            df['rr_ratio'] = df['tp_distance_pct'] / df['sl_distance_pct'].replace(0, np.nan)
        if 'action' in df.columns:
            df['is_buy'] = (df['action'] == 'BUY').astype(int)
        if 'lot' in df.columns:
            df['log_lot'] = np.log1p(df['lot'])

        return df

    def train_all(self, min_samples=50):
        console.print()
        console.rule("[bold cyan]🧠 PER-SYMBOL PREDICTOR TRAINING[/bold cyan]", style="cyan")
        console.print("[cyan]Loading trades from research DB…[/cyan]")

        df = self.load_trades()
        if df.empty:
            console.print("[red]❌ No trades found in research DB.[/red]")
            console.print("[yellow]Run the bridge first:[/yellow]")
            console.print("[yellow]  python backtest/import_reports_to_db.py[/yellow]")
            return {}

        df = self.prepare_features(df)
        if df is None:
            console.print("[red]❌ Could not prepare features.[/red]")
            return {}

        symbols = sorted(df['symbol'].dropna().unique())
        dashboard = TrainingDashboard(total_symbols=len(symbols))

        exclude = {'is_winner', 'pnl', 'ticket', 'entry_time', 'exit_time',
                   'symbol', 'strategy', 'action', 'status', 'close_reason',
                   'session_id', 'source', 'timeframe', 'regime', 'dna'}
        feature_cols = [c for c in df.columns
                        if c not in exclude and pd.api.types.is_numeric_dtype(df[c])]

        dashboard.log(f"Loaded {len(df):,} trades across {len(symbols)} symbols")
        dashboard.log(f"Using {len(feature_cols)} features")

        with Live(dashboard.render(), refresh_per_second=8, screen=False) as live:
            for i, symbol in enumerate(symbols, 1):
                dashboard.current_symbol = symbol
                dashboard.current_index = i - 1
                dashboard.log(f"Training {symbol}…")
                live.update(dashboard.render())

                symbol_df = df[df['symbol'] == symbol]
                if len(symbol_df) < min_samples:
                    dashboard.skipped.append((symbol, f"{len(symbol_df)} < {min_samples}"))
                    dashboard.log(f"⏭️  Skipped {symbol} ({len(symbol_df)} samples)", level="warn")
                    dashboard.current_index = i
                    live.update(dashboard.render())
                    continue

                try:
                    metrics = self._train_symbol(symbol, symbol_df, feature_cols)
                    if metrics:
                        dashboard.results.append(metrics)
                        dashboard.log(f"✓ {symbol} acc={metrics['accuracy']:.3f}", level="success")
                    else:
                        dashboard.skipped.append((symbol, "no variance"))
                except Exception as e:
                    dashboard.errors.append(f"{symbol}: {e}")
                    dashboard.log(f"✗ {symbol}: {e}", level="error")

                dashboard.current_index = i
                live.update(dashboard.render())

            dashboard.current_symbol = ""
            dashboard.log("✅ Training complete", level="success")
            live.update(dashboard.render())
            time.sleep(1)

        # Save summary
        self._save_summary(dashboard.results)

        # Print final summary table
        self._print_summary(dashboard.results, dashboard.skipped)

        return {r['symbol']: r for r in dashboard.results}

    def _train_symbol(self, symbol, df, feature_cols):
        X = df[feature_cols].fillna(0)
        y = df['is_winner']
        if y.nunique() < 2:
            return None

        try:
            X_train, X_test, y_train, y_test = train_test_split(
                X, y, test_size=0.25, random_state=42, stratify=y
            )
        except ValueError:
            X_train, X_test, y_train, y_test = train_test_split(
                X, y, test_size=0.25, random_state=42
            )

        scaler = StandardScaler()
        X_train_scaled = scaler.fit_transform(X_train)
        X_test_scaled = scaler.transform(X_test)

        model = RandomForestClassifier(
            n_estimators=200, max_depth=8, min_samples_split=10,
            min_samples_leaf=5, random_state=42, n_jobs=-1,
            class_weight='balanced',
        )
        model.fit(X_train_scaled, y_train)
        y_pred = model.predict(X_test_scaled)
        acc = accuracy_score(y_test, y_pred)
        report = classification_report(y_test, y_pred, output_dict=True, zero_division=0)

        importance = pd.DataFrame({
            'feature': feature_cols,
            'importance': model.feature_importances_,
        }).sort_values('importance', ascending=False)

        safe = symbol.replace(' ', '_').replace('/', '_')
        with open(os.path.join(self.models_dir, f"{safe}_model.pkl"), 'wb') as f:
            pickle.dump(model, f)
        with open(os.path.join(self.models_dir, f"{safe}_scaler.pkl"), 'wb') as f:
            pickle.dump(scaler, f)
        with open(os.path.join(self.models_dir, f"{safe}_meta.json"), 'w') as f:
            json.dump({
                'symbol': symbol,
                'feature_cols': feature_cols,
                'accuracy': acc,
                'n_samples': len(df),
                'win_rate': float(y.mean()),
                'trained_at': datetime.now().isoformat(),
                'feature_importance': importance.head(20).to_dict('records'),
            }, f, indent=2)

        return {
            'symbol': symbol,
            'accuracy': acc,
            'n_samples': len(df),
            'win_rate': float(y.mean()),
            'precision': report.get('1', {}).get('precision', 0),
            'recall': report.get('1', {}).get('recall', 0),
            'f1': report.get('1', {}).get('f1-score', 0),
        }

    def _save_summary(self, results):
        summary_file = os.path.join(self.models_dir, "summary.json")
        with open(summary_file, 'w') as f:
            json.dump({r['symbol']: r for r in results}, f, indent=2, default=str)
        console.print(f"\n[green]💾 Summary saved to {summary_file}[/green]")

    def _print_summary(self, results, skipped):
        if not results:
            return
        console.print()
        console.rule("[bold cyan]📊 TRAINING SUMMARY[/bold cyan]", style="cyan")

        # Sorted by accuracy
        sorted_res = sorted(results, key=lambda r: -r['accuracy'])
        table = Table(title="🏆 Models by Accuracy", box=box.ROUNDED)
        table.add_column("Rank", justify="right", style="dim")
        table.add_column("Symbol", style="cyan")
        table.add_column("Acc", justify="right", style="green")
        table.add_column("Precision", justify="right", style="green")
        table.add_column("Recall", justify="right", style="yellow")
        table.add_column("F1", justify="right", style="yellow")
        table.add_column("Samples", justify="right", style="dim")
        table.add_column("Win %", justify="right", style="magenta")

        for i, r in enumerate(sorted_res, 1):
            style = "green" if r['accuracy'] > 0.65 else ("yellow" if r['accuracy'] > 0.55 else "red")
            table.add_row(
                f"{i}.",
                str(r['symbol'])[:22],
                f"[{style}]{r['accuracy']:.3f}[/{style}]",
                f"{r['precision']:.3f}",
                f"{r['recall']:.3f}",
                f"{r['f1']:.3f}",
                f"{r['n_samples']:,}",
                f"{r['win_rate'] * 100:.1f}%",
            )
        console.print(table)

        # Aggregates
        avg_acc = sum(r['accuracy'] for r in results) / len(results)
        avg_samples = sum(r['n_samples'] for r in results) / len(results)
        console.print(f"\n[bold]Average accuracy: [green]{avg_acc:.3f}[/green] "
                      f"| Average samples: [yellow]{avg_samples:.0f}[/yellow] "
                      f"| Skipped: [dim]{len(skipped)}[/dim][/bold]")
        console.rule(style="dim")
        console.print()

    # -----------------------------------------------------------------------
    # INFERENCE
    # -----------------------------------------------------------------------
    def load_symbol_model(self, symbol):
        safe = symbol.replace(' ', '_').replace('/', '_')
        m_file = os.path.join(self.models_dir, f"{safe}_model.pkl")
        s_file = os.path.join(self.models_dir, f"{safe}_scaler.pkl")
        meta_file = os.path.join(self.models_dir, f"{safe}_meta.json")
        if not all(os.path.exists(f) for f in [m_file, s_file, meta_file]):
            return None
        with open(m_file, 'rb') as f:
            model = pickle.load(f)
        with open(s_file, 'rb') as f:
            scaler = pickle.load(f)
        with open(meta_file, 'r') as f:
            meta = json.load(f)
        return {'model': model, 'scaler': scaler,
                'feature_cols': meta['feature_cols'], 'accuracy': meta['accuracy']}

    def predict(self, symbol, trade_data):
        if symbol not in self.models:
            loaded = self.load_symbol_model(symbol)
            if loaded is None:
                return None
            self.models[symbol] = loaded
        bundle = self.models[symbol]
        features = [trade_data.get(col, 0) or 0 for col in bundle['feature_cols']]
        X = np.array(features).reshape(1, -1)
        X_scaled = bundle['scaler'].transform(X)
        return float(bundle['model'].predict_proba(X_scaled)[0, 1])


# ===========================================================================
# CLI
# ===========================================================================
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Train per-symbol trade predictors")
    parser.add_argument("--min-samples", type=int, default=50, help="Minimum samples per symbol")
    args = parser.parse_args()

    predictor = PerSymbolPredictor()
    predictor.train_all(min_samples=args.min_samples)
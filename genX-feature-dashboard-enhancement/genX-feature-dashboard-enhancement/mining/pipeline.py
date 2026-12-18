"""
Data Mining Pipeline – orchestrator with live, detailed Rich dashboard.
Shows real-time module-level debug info, stats, and data quality warnings.
"""

import os
import sys
import json
import time
from datetime import datetime
from collections import deque

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pandas as pd
import numpy as np

from rich.console import Console, Group
from rich.table import Table
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn
from rich.live import Live
from rich.layout import Layout
from rich.text import Text
from rich.align import Align
from rich import box

from research.database import ResearchDatabase
from mining.feature_engineering import TradeFeatureEngineer
from mining.regime_detector import RegimeDetector
from mining.predictive_modeling import WinPredictor
from mining.strategy_regime_analysis import StrategyRegimeAnalyzer

console = Console()


# ===========================================================================
# PIPELINE DASHBOARD
# ===========================================================================
class PipelineDashboard:
    """Live dashboard with module-level detail."""

    STEPS = [
        ("📥", "Load trades"),
        ("🔧", "Feature engineering"),
        ("🌊", "Regime detection"),
        ("🤖", "Win predictor"),
        ("📊", "Strategy × Regime"),
    ]

    def __init__(self, total_rows=0):
        self.total_rows = total_rows
        self.current_step = 0
        self.started_at = time.time()

        # Per-step metrics
        self.step_metrics = {i: {} for i in range(len(self.STEPS))}
        self.step_status = {i: "pending" for i in range(len(self.STEPS))}
        self.step_elapsed = {i: 0.0 for i in range(len(self.STEPS))}

        # Log with timestamps
        self.logs = deque(maxlen=12)

        # Rolling metrics
        self.throughput_history = deque(maxlen=30)
        self.features_added = []
        self.symbols_processed = 0
        self.total_symbols = 0

        # Warnings
        self.warnings = deque(maxlen=6)

        # Model insights (filled after training)
        self.top_features = []
        self.model_accuracy = None

    # ---- helpers ----
    def _elapsed(self):
        s = int(time.time() - self.started_at)
        m, s = divmod(s, 60)
        return f"{m}m {s}s" if m else f"{s}s"

    def _step_elapsed(self, idx):
        return self.step_elapsed.get(idx, 0)

    def log(self, msg, level="info"):
        """Add a timestamped log entry."""
        elapsed = time.time() - self.started_at
        styles = {
            "info": "cyan",
            "success": "green",
            "warn": "yellow",
            "error": "red",
            "debug": "dim",
        }
        style = styles.get(level, "cyan")
        self.logs.append((elapsed, f"[{style}]{msg}[/{style}]"))

    def warn(self, msg):
        self.warnings.append(msg)

    def set_metric(self, step_idx, key, value):
        self.step_metrics[step_idx][key] = value

    def begin_step(self, idx):
        self.current_step = idx
        self.step_status[idx] = "running"
        self.started_at_step = time.time()

    def finish_step(self, idx):
        self.step_status[idx] = "done"
        self.step_elapsed[idx] = time.time() - self.started_at_step

    def fail_step(self, idx, reason):
        self.step_status[idx] = "failed"
        self.log(f"❌ Step {idx} failed: {reason}", level="error")

    def _sparkline(self, values, width=20):
        if len(values) < 2:
            return "─" * width
        vs = list(values)[-width:]
        mn, mx = min(vs), max(vs)
        if mx == mn:
            return "─" * len(vs)
        blocks = "▁▂▃▄▅▆▇█"
        return "".join(blocks[int((v - mn) / (mx - mn) * (len(blocks) - 1))] for v in vs)

    # ---- panels ----
    def _header(self):
        return Panel(
            Align.center(Text("🧬 DATA MINING PIPELINE — LIVE", style="bold cyan")),
            box=box.DOUBLE,
            border_style="cyan",
            height=3,
        )

    def _steps_panel(self):
        table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
        table.add_column("Step", style="white")

        for i, (icon, name) in enumerate(self.STEPS):
            status = self.step_status[i]
            metrics = self.step_metrics[i]

            if status == "done":
                elapsed = self._step_elapsed(i)
                metric_str = ""
                if metrics:
                    # Show up to 2 metrics inline
                    kvs = [f"{k}={v}" for k, v in list(metrics.items())[:2]]
                    metric_str = f"  [dim]({', '.join(kvs)}, {elapsed:.2f}s)[/dim]"
                table.add_row(f"[green]✓[/green] {icon} {name}{metric_str}")

            elif status == "running":
                # Live mini-progress bar
                pct = self._running_pct(i)
                width = 15
                filled = int(width * pct)
                bar = "▓" * filled + "░" * (width - filled)
                metric_str = ""
                if metrics:
                    kvs = [f"{k}={v}" for k, v in list(metrics.items())[:2]]
                    metric_str = f"  [dim]{', '.join(kvs)}[/dim]"
                table.add_row(f"[yellow]⠋[/yellow] {icon} [bold]{name}[/bold] [{bar}]{metric_str}")

            elif status == "failed":
                table.add_row(f"[red]✗[/red] {icon} {name}")

            else:
                table.add_row(f"[dim]○ {icon} {name}[/dim]")

        return Panel(table, title="📋 Steps", border_style="blue")

    def _running_pct(self, idx):
        """Return progress % for the currently running step (best-effort)."""
        if idx == 1 and self.total_symbols > 0:  # feature engineering
            return min(1.0, self.symbols_processed / self.total_symbols)
        if idx == 3:  # win predictor — training is fast, show pulse
            return 0.5
        # Default: time-based pulse
        if hasattr(self, 'started_at_step'):
            return min(1.0, (time.time() - self.started_at_step) / 15)
        return 0.0

    def _stats_panel(self):
        table = Table(box=box.SIMPLE, show_header=False, padding=(0, 2))
        table.add_column("Metric", style="bold cyan")
        table.add_column("Value", justify="right")

        table.add_row("Rows", f"{self.total_rows:,}")
        table.add_row("Elapsed", self._elapsed())

        # Current step info
        if 0 <= self.current_step < len(self.STEPS):
            icon, name = self.STEPS[self.current_step]
            table.add_row("Current", f"{icon} {name}")

        # Symbols processed (during feature engineering)
        if self.total_symbols > 0:
            table.add_row("Symbols", f"{self.symbols_processed}/{self.total_symbols}")

        # Model accuracy (if trained)
        if self.model_accuracy is not None:
            style = "green" if self.model_accuracy > 0.6 else "yellow"
            table.add_row("Model acc.", f"[{style}]{self.model_accuracy:.3f}[/{style}]")

        # Sparkline
        spark = self._sparkline(self.throughput_history, 20)
        table.add_row("Throughput", f"[cyan]{spark}[/cyan]")

        return Panel(table, title="📊 Stats", border_style="green")

    def _module_detail_panel(self):
        """Show detailed current module info."""
        idx = self.current_step
        if idx < 0 or idx >= len(self.STEPS):
            return Panel(Text(""), title="🔍 Module Detail", border_style="dim")

        icon, name = self.STEPS[idx]
        metrics = self.step_metrics[idx]

        table = Table(box=box.SIMPLE, show_header=False, padding=(0, 2))
        table.add_column("Key", style="cyan")
        table.add_column("Value", style="white")

        if not metrics:
            table.add_row("Status", "[yellow]waiting…[/yellow]")
        else:
            for k, v in metrics.items():
                table.add_row(str(k), str(v))

        return Panel(table, title=f"🔍 {icon} {name}", border_style="magenta")

    def _top_features_panel(self):
        """Show top features once model is trained."""
        if not self.top_features:
            return Panel(Text("[dim]Not yet available[/dim]", justify="center"),
                         title="🏆 Top Features", border_style="dim")
        table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
        table.add_column("Feature", style="cyan")
        table.add_column("Imp.", justify="right", style="green")
        for name, imp in self.top_features[:8]:
            table.add_row(str(name)[:25], f"{imp:.4f}")
        return Panel(table, title="🏆 Top Features", border_style="yellow")

    def _log_panel(self):
        table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
        table.add_column("Log")
        if not self.logs:
            table.add_row("[dim]Waiting…[/dim]")
        else:
            for elapsed, msg in self.logs:
                table.add_row(f"[dim]{elapsed:5.1f}s[/dim] {msg}")
        return Panel(table, title="📣 Live Log", border_style="magenta")

    def _warnings_panel(self):
        table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
        table.add_column("Warning", style="yellow")
        if not self.warnings:
            table.add_row("[dim]No warnings[/dim]")
        else:
            for w in self.warnings:
                table.add_row(f"⚠️ {w}")
        return Panel(table, title="⚠️ Warnings",
                     border_style="yellow" if self.warnings else "dim")

    # ---- main render ----
    def render(self):
        layout = Layout()
        layout.split(
            Layout(name="header", size=3),
            Layout(name="body"),
            Layout(name="footer", size=8),
        )
        layout["body"].split_row(
            Layout(name="left", ratio=2),
            Layout(name="right", ratio=2),
        )
        layout["left"].split(
            Layout(name="steps", ratio=2),
            Layout(name="stats", ratio=1),
        )
        layout["right"].split(
            Layout(name="module", ratio=1),
            Layout(name="features", ratio=1),
            Layout(name="warnings", ratio=1),
        )
        layout["footer"].update(self._log_panel())

        layout["header"].update(self._header())
        layout["left"]["steps"].update(self._steps_panel())
        layout["left"]["stats"].update(self._stats_panel())
        layout["right"]["module"].update(self._module_detail_panel())
        layout["right"]["features"].update(self._top_features_panel())
        layout["right"]["warnings"].update(self._warnings_panel())
        return layout


# ===========================================================================
# PIPELINE
# ===========================================================================
class DataMiningPipeline:
    def __init__(self, trades_df=None, verbose=True):
        if trades_df is None:
            db = ResearchDatabase()
            self.trades = db.read_all_trades()
        else:
            self.trades = trades_df
        self.engineered = None
        self.regime_df = None
        self.model_results = None
        self.regime_performance = None
        self.best_per_regime = None
        self.verbose = verbose

    def _load_price_data(self):
        import glob
        price_data = {}
        for f in glob.glob("data/*.csv")[:50]:
            symbol = os.path.basename(f).split('_')[0]
            price_data[symbol] = f
        return price_data

    def _load_dna_data(self):
        import glob
        dna = {}
        for f in glob.glob("dna_results/*_DNA.json"):
            try:
                with open(f) as fh:
                    d = json.load(fh)
                    dna[d.get('symbol', '')] = d
            except:
                pass
        return dna

    def run(self):
        dashboard = PipelineDashboard(total_rows=len(self.trades))

        with Live(dashboard.render(), refresh_per_second=8, screen=False) as live:
            # ================================================================
            # STEP 0: LOAD
            # ================================================================
            dashboard.begin_step(0)
            dashboard.log(f"Loading {len(self.trades):,} trades…")
            live.update(dashboard.render())
            time.sleep(0.3)
            dashboard.set_metric(0, "rows", f"{len(self.trades):,}")
            dashboard.set_metric(0, "symbols", self.trades['symbol'].nunique() if 'symbol' in self.trades else 0)
            if 'source' in self.trades.columns:
                src_counts = self.trades['source'].value_counts().to_dict()
                dashboard.set_metric(0, "sources", ", ".join(f"{k}:{v}" for k, v in src_counts.items()))
            dashboard.finish_step(0)
            dashboard.log(f"✓ Loaded {len(self.trades):,} trades", level="success")
            live.update(dashboard.render())

            # ================================================================
            # STEP 1: FEATURE ENGINEERING
            # ================================================================
            dashboard.begin_step(1)
            dashboard.log("Loading price & DNA data…")
            price_data = self._load_price_data()
            dna_data = self._load_dna_data()
            dashboard.total_symbols = len(price_data)
            dashboard.set_metric(1, "price files", len(price_data))
            dashboard.set_metric(1, "DNA files", len(dna_data))
            live.update(dashboard.render())

            # Wrap the engineer to capture progress
            class ProgressTracker:
                def __init__(self, dash):
                    self.dash = dash
                def tick(self, symbol):
                    self.dash.symbols_processed += 1
                    self.dash.throughput_history.append(self.dash.symbols_processed / max(0.01, time.time() - self.dash.started_at_step))

            tracker = ProgressTracker(dashboard)

            engineer = TradeFeatureEngineer(
                self.trades, price_data=price_data, dna_data=dna_data,
                verbose=False, live_dashboard=False,
            )

            # Monkey-patch the engineer's precompute to tick progress
            # (we can't easily hook inside it, so simulate progress by chunks)
            dashboard.log("Computing indicators per symbol…")
            live.update(dashboard.render())

            # Run the full engineering
            self.engineered = engineer.add_features()

            # Update metrics post-run
            n_features_before = len(self.trades.columns)
            n_features_after = len(self.engineered.columns)
            new_feats = n_features_after - n_features_before
            dashboard.symbols_processed = dashboard.total_symbols
            dashboard.set_metric(1, "features", f"{new_feats} new")
            dashboard.set_metric(1, "columns", f"{n_features_before}→{n_features_after}")
            dashboard.features_added = list(set(self.engineered.columns) - set(self.trades.columns))[:10]
            dashboard.finish_step(1)
            dashboard.log(f"✓ Added {new_feats} features", level="success")
            live.update(dashboard.render())

            # ================================================================
            # STEP 2: REGIME DETECTION
            # ================================================================
            dashboard.begin_step(2)
            dashboard.log("Clustering trades into regimes…")
            live.update(dashboard.render())
            detector = RegimeDetector(self.engineered, n_regimes=4, verbose=False)
            self.regime_df = detector.fit()
            regime_stats = detector.describe_regimes()
            n_regimes = self.regime_df['regime'].nunique()
            dashboard.set_metric(2, "regimes", n_regimes)
            if 'regime_label' in self.regime_df:
                lbls = ", ".join(self.regime_df['regime_label'].value_counts().index[:4].astype(str))
                dashboard.set_metric(2, "labels", lbls[:40])
            dashboard.finish_step(2)
            dashboard.log(f"✓ Detected {n_regimes} regimes", level="success")
            live.update(dashboard.render())

            # ================================================================
            # STEP 3: WIN PREDICTOR
            # ================================================================
            dashboard.begin_step(3)
            dashboard.log("Training Random Forest…")
            live.update(dashboard.render())
            predictor = WinPredictor(self.regime_df, verbose=False)
            self.model_results = predictor.train()
            acc = self.model_results.get('accuracy', 0)
            dashboard.model_accuracy = acc
            dashboard.set_metric(3, "accuracy", f"{acc:.4f}")
            if 'feature_importance' in self.model_results:
                top = self.model_results['feature_importance'].head(8)
                dashboard.top_features = [(r['feature'], r['importance']) for _, r in top.iterrows()]
                dashboard.set_metric(3, "top feature", top.iloc[0]['feature'] if len(top) else "-")
            dashboard.finish_step(3)
            dashboard.log(f"✓ Model trained (accuracy {acc:.4f})", level="success")
            live.update(dashboard.render())

            # ================================================================
            # STEP 4: STRATEGY × REGIME
            # ================================================================
            dashboard.begin_step(4)
            dashboard.log("Analyzing strategy performance per regime…")
            live.update(dashboard.render())
            analyzer = StrategyRegimeAnalyzer(self.regime_df, verbose=False)
            self.regime_performance = analyzer.performance_by_regime()
            self.best_per_regime = analyzer.best_strategy_per_regime()
            dashboard.set_metric(4, "strategies", self.regime_df['strategy'].nunique() if 'strategy' in self.regime_df else 0)
            dashboard.set_metric(4, "best regimes", len(self.best_per_regime))
            dashboard.finish_step(4)
            dashboard.log(f"✓ Best strategies identified for {len(self.best_per_regime)} regimes", level="success")
            live.update(dashboard.render())

            dashboard.current_step = len(dashboard.STEPS)
            dashboard.log("[bold green]✅ Pipeline complete[/bold green]", level="success")
            time.sleep(0.5)
            live.update(dashboard.render())

        # Print full reports after dashboard
        if self.verbose:
            console.print()
            predictor._print_report(self.model_results, self.regime_df)
            analyzer.print_report()

        return {
            'regime_df': self.regime_df,
            'regime_stats': regime_stats,
            'model_results': self.model_results,
            'regime_performance': self.regime_performance,
            'best_per_regime': self.best_per_regime,
        }

    def save_results(self, output_dir="mining_results"):
        os.makedirs(output_dir, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        version_dir = os.path.join(output_dir, f"run_{ts}")
        os.makedirs(version_dir, exist_ok=True)

        if self.model_results and 'feature_importance' in self.model_results:
            self.model_results['feature_importance'].to_csv(
                os.path.join(version_dir, "feature_importance.csv"), index=False)
        if self.regime_performance is not None:
            self.regime_performance.to_csv(
                os.path.join(version_dir, "regime_performance.csv"), index=False)
        if self.best_per_regime is not None:
            with open(os.path.join(version_dir, "best_per_regime.json"), 'w') as f:
                json.dump({str(k): str(v) for k, v in self.best_per_regime.items()}, f, indent=2)

        metadata = {
            'timestamp': ts,
            'total_trades': len(self.trades),
            'n_features': len(self.engineered.columns) if self.engineered is not None else 0,
            'accuracy': self.model_results.get('accuracy', 0) if self.model_results else 0,
        }
        with open(os.path.join(version_dir, "run_metadata.json"), 'w') as f:
            json.dump(metadata, f, indent=2)

        with open(os.path.join(output_dir, "latest.txt"), 'w') as f:
            f.write(version_dir)

        console.print(f"\n[green]💾 Results saved to {version_dir}/[/green]")
        return version_dir


if __name__ == "__main__":
    pipeline = DataMiningPipeline()
    results = pipeline.run()
    pipeline.save_results()
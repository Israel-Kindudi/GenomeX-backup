"""
Load all GenX outputs from disk.
Read-only access to the GenX project root.
"""

import os
import glob
import json
import pandas as pd
from pathlib import Path

from audit.utils import sanitize_path, validate_path, load_json, load_jsonl


class GenXLoader:
    """Loads everything the audit tool needs from a GenX project root."""

    def __init__(self, genx_root, progress_hook=None):
        sanitized = sanitize_path(genx_root)
        if not sanitized:
            raise ValueError("GenX root is empty")

        ok, msg = validate_path(sanitized)
        if not ok:
            raise FileNotFoundError(msg)

        self.root = Path(sanitized)
        self._hook = progress_hook or (lambda _: None)
        self.cache = {}

        self._hook(f"[dim]Root: {self.root}[/dim]")
        self._scan()

    # =====================================================================
    # SCAN (counts for the dashboard)
    # =====================================================================
    def _scan(self):
        """Count files in each directory so the UI can display them."""
        self._hook("[dim]Scanning directories…[/dim]")

        self.cache['backtest_files'] = len(glob.glob(str(self.backtest_reports_dir / "*_trades.csv"))) \
            if self.backtest_reports_dir.exists() else 0
        self.cache['backtest_summaries'] = len(glob.glob(str(self.backtest_reports_dir / "*_summary.csv"))) \
            if self.backtest_reports_dir.exists() else 0
        self.cache['optimized_files'] = len(glob.glob(str(self.optimized_dir / "*_final.json"))) \
            if self.optimized_dir.exists() else 0
        self.cache['dna_files'] = len(glob.glob(str(self.dna_dir / "*_DNA.json"))) \
            if self.dna_dir.exists() else 0
        self.cache['live_sessions'] = len([f for f in os.listdir(self.live_results_dir)
                                            if f.startswith('session_')]) \
            if self.live_results_dir.exists() else 0
        self.cache['ml_models'] = len(glob.glob(str(self.models_dir / "*_meta.json"))) \
            if self.models_dir.exists() else 0

        self._hook(
            f"[dim]Found: {self.cache['backtest_files']} trades, "
            f"{self.cache['optimized_files']} optimizations, "
            f"{self.cache['dna_files']} DNA, "
            f"{self.cache['live_sessions']} live sessions, "
            f"{self.cache['ml_models']} ML models[/dim]"
        )

    # =====================================================================
    # PATHS
    # =====================================================================
    @property
    def backtest_reports_dir(self):
        return self.root / "backtest_reports"

    @property
    def optimized_dir(self):
        return self.root / "optimized_strategies"

    @property
    def live_results_dir(self):
        return self.root / "live_results"

    @property
    def research_db_file(self):
        return self.root / "research_data" / "trades.jsonl"

    @property
    def dna_dir(self):
        return self.root / "dna_results"

    @property
    def models_dir(self):
        return self.root / "trade_models" / "per_symbol"

    # =====================================================================
    # RESEARCH DATABASE
    # =====================================================================
    def load_research_db(self):
        """Load all trades from research_data/trades.jsonl."""
        if not self.research_db_file.exists():
            self._hook(f"[yellow]No trades.jsonl at {self.research_db_file}[/yellow]")
            return pd.DataFrame()

        records = load_jsonl(self.research_db_file)
        if not records:
            self._hook(f"[yellow]trades.jsonl is empty[/yellow]")
            return pd.DataFrame()

        self._hook(f"[dim]Loaded {len(records):,} records from trades.jsonl[/dim]")
        df = pd.DataFrame(records)

        for col in ['entry_time', 'exit_time']:
            if col in df.columns:
                df[col] = pd.to_datetime(df[col], errors='coerce')

        return df

    # =====================================================================
    # BACKTEST REPORTS
    # =====================================================================
    def load_backtest_summaries(self):
        """Load all *_summary.csv files from backtest_reports/."""
        if not self.backtest_reports_dir.exists():
            return pd.DataFrame()

        files = sorted(glob.glob(str(self.backtest_reports_dir / "*_summary.csv")))
        if not files:
            return pd.DataFrame()

        self._hook(f"[dim]Loading {len(files)} backtest summaries…[/dim]")
        frames = []
        for f in files:
            try:
                df = pd.read_csv(f)
                df['_source_file'] = os.path.basename(f)
                frames.append(df)
            except Exception:
                continue

        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    def load_backtest_trades(self):
        """Load all *_trades.csv files from backtest_reports/."""
        if not self.backtest_reports_dir.exists():
            return pd.DataFrame()

        files = sorted(glob.glob(str(self.backtest_reports_dir / "*_trades.csv")))
        if not files:
            return pd.DataFrame()

        self._hook(f"[dim]Loading {len(files)} trade files…[/dim]")
        frames = []
        for i, f in enumerate(files):
            try:
                df = pd.read_csv(f)
                df['_source_file'] = os.path.basename(f)
                frames.append(df)
            except Exception:
                continue
            if i % 50 == 0 and i > 0:
                self._hook(f"[dim]  … {i}/{len(files)} trade files[/dim]")

        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    # =====================================================================
    # OPTIMIZATION
    # =====================================================================
    def load_optimized_finals(self):
        """Load all *_final.json files from optimized_strategies/."""
        if not self.optimized_dir.exists():
            self._hook("[yellow]No optimized_strategies/ folder[/yellow]")
            return pd.DataFrame()

        files = sorted(glob.glob(str(self.optimized_dir / "*_final.json")))
        if not files:
            return pd.DataFrame()

        self._hook(f"[dim]Loading {len(files)} optimized results…[/dim]")
        records = []
        for f in files:
            data = load_json(f)
            if not data:
                continue
            report = data.get('best_report', {}) or {}
            records.append({
                'strategy': data.get('strategy'),
                'symbol': data.get('symbol'),
                'best_fitness': data.get('best_fitness'),
                'best_params': data.get('best_params'),
                'total_trades': report.get('total_trades'),
                'total_pnl': report.get('total_pnl'),
                'win_rate': report.get('win_rate'),
                'sharpe': report.get('sharpe_ratio'),
                'max_drawdown': report.get('max_drawdown'),
                'elapsed_seconds': data.get('elapsed_seconds'),
                'fitness_history': data.get('fitness_history'),
                'file': os.path.basename(f),
            })

        return pd.DataFrame(records)

    # =====================================================================
    # LIVE SESSIONS
    # =====================================================================
    def load_live_sessions(self):
        """Load all live sessions from live_results/session_*."""
        sessions = {}
        if not self.live_results_dir.exists():
            self._hook("[yellow]No live_results/ folder[/yellow]")
            return sessions

        folders = [f for f in sorted(os.listdir(self.live_results_dir))
                   if f.startswith('session_')]
        if not folders:
            self._hook("[yellow]No live sessions found[/yellow]")
            return sessions

        self._hook(f"[dim]Loading {len(folders)} live sessions…[/dim]")

        for folder in folders:
            path = self.live_results_dir / folder
            trades_file = path / "trades.json"
            events_file = path / "events.jsonl"
            perf_file = path / "performance.json"

            trades = load_json(trades_file) or []
            events = load_jsonl(events_file)
            perf = load_json(perf_file) or {}

            equity = []
            for ev in events:
                if ev.get('type') == 'equity':
                    equity.append(ev.get('data', {}))

            sessions[folder] = {
                'trades': trades,
                'events': events,
                'equity': pd.DataFrame(equity),
                'performance': perf,
                'path': str(path),
            }

        self._hook(f"[dim]  Loaded {len(sessions)} sessions[/dim]")
        return sessions

    # =====================================================================
    # DNA
    # =====================================================================
    def load_dna_profiles(self):
        """Load all DNA profiles from dna_results/."""
        if not self.dna_dir.exists():
            return []

        files = sorted(glob.glob(str(self.dna_dir / "*_DNA.json")))
        if not files:
            return []

        self._hook(f"[dim]Loading {len(files)} DNA profiles…[/dim]")
        records = []
        for f in files:
            data = load_json(f)
            if not data:
                continue
            records.append({
                'file': os.path.basename(f),
                'symbol': data.get('symbol'),
                'timeframe': data.get('timeframe'),
                'bars': data.get('bars'),
                'dna': data.get('dna'),
            })
        return records

    # =====================================================================
    # ML MODELS
    # =====================================================================
    def load_ml_models_meta(self):
        """Load all ML model metadata from trade_models/per_symbol/."""
        if not self.models_dir.exists():
            return pd.DataFrame()

        files = sorted(glob.glob(str(self.models_dir / "*_meta.json")))
        if not files:
            return pd.DataFrame()

        self._hook(f"[dim]Loading {len(files)} ML model metadata files…[/dim]")
        records = []
        for f in files:
            data = load_json(f)
            if not data:
                continue
            records.append(data)

        return pd.DataFrame(records)
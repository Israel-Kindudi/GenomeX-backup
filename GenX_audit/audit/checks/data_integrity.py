"""Data integrity checks."""

from rich.table import Table
from rich import box
from audit.utils import ensure_dir
import pandas as pd


class DataIntegrityCheck:
    """Validate presence and quality of GenX artifacts."""

    NAME = "Data Integrity"
    DESCRIPTION = "Ensure required files exist and contain valid data"

    def __init__(self, loader, config):
        self.loader = loader
        self.config = config
        self.issues = []
        self.stats = {}

    def run(self):
        # ---- Research DB ----
        db = self.loader.load_research_db()
        self.stats['research_db_records'] = len(db)
        if db.empty:
            self.issues.append(('critical', 'Research DB is empty or missing'))

        # ---- Backtest reports ----
        summaries = self.loader.load_backtest_summaries()
        self.stats['backtest_summaries'] = len(summaries)
        if summaries.empty:
            self.issues.append(('warning', 'No backtest summaries found'))

        # ---- Optimization ----
        opt = self.loader.load_optimized_finals()
        self.stats['optimized_combinations'] = len(opt)
        if opt.empty:
            self.issues.append(('warning', 'No optimization results found'))

        # ---- DNA ----
        dna = self.loader.load_dna_profiles()
        self.stats['dna_profiles'] = len(dna)
        if not dna:
            self.issues.append(('warning', 'No DNA profiles found'))

        # ---- Live sessions ----
        sessions = self.loader.load_live_sessions()
        self.stats['live_sessions'] = len(sessions)

        # ---- ML models ----
        ml = self.loader.load_ml_models_meta()
        self.stats['ml_models'] = len(ml)

        return {
            'name': self.NAME,
            'stats': self.stats,
            'issues': self.issues,
        }
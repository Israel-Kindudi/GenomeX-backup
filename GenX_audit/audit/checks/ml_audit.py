"""ML model audit – accuracy, drift, coverage."""

import numpy as np
import pandas as pd


class MLAuditCheck:
    NAME = "ML Model Audit"
    DESCRIPTION = "Verify trained ML models meet quality thresholds"

    def __init__(self, loader, config):
        self.loader = loader
        self.config = config
        self.issues = []
        self.stats = {}
        self.thresholds = config.get('thresholds', {})

    def run(self):
        models = self.loader.load_ml_models_meta()
        if models.empty:
            return {'name': self.NAME, 'stats': {}, 'issues': [('warning', 'No ML models trained')]}

        self.stats['models_trained'] = len(models)

        min_acc = self.thresholds.get('ml_min_accuracy', 0.55)

        # Models below accuracy threshold
        if 'accuracy' in models.columns:
            low_acc = models[models['accuracy'] < min_acc]
            self.stats['low_accuracy_models'] = len(low_acc)
            if len(low_acc) > 0:
                self.issues.append((
                    'warning',
                    f'{len(low_acc)} models below accuracy threshold {min_acc}'
                ))

            self.stats['avg_accuracy'] = round(models['accuracy'].mean(), 3)
            self.stats['best_accuracy'] = round(models['accuracy'].max(), 3)
            self.stats['worst_accuracy'] = round(models['accuracy'].min(), 3)

        # Coverage: how many symbols have a model
        if 'symbol' in models.columns:
            self.stats['symbols_with_models'] = models['symbol'].nunique()

        # Sample sizes
        if 'n_samples' in models.columns:
            tiny = (models['n_samples'] < 50).sum()
            self.stats['models_with_few_samples'] = int(tiny)
            if tiny > 0:
                self.issues.append((
                    'warning',
                    f'{tiny} models trained on < 50 samples'
                ))

        return {'name': self.NAME, 'stats': self.stats, 'issues': self.issues}
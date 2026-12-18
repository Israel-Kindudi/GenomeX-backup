# vps/api/workers/training_tasks.py
import os
import logging
import pandas as pd
import joblib
from datetime import datetime
from dataclasses import asdict

from .celery_app import celery_app
from ...config import settings

logger = logging.getLogger(__name__)


@celery_app.task(bind=True, name="run_training")
def run_training_task(self, job_id: str, params: dict, data_path: str):
    try:
        self.update_state(state='PROGRESS', meta={'progress': 0.05})
        
        df = pd.read_parquet(data_path)
        
        from ...quant_ml.training.trainer import MLTrainer
        from ...quant_ml.data.dataset_builder import LabelingConfig
        from ...quant_ml.data.triple_barrier import BarrierConfig
        from ...quant_ml.ensemble.combiner import EnsembleConfig
        from ...quant_ml.ensemble.heterogeneous_combiner import (
            HeterogeneousEnsembleConfig,
        )
        
        # Build labeling config
        labeling_kwargs = params.get('labeling', {})
        barrier_kwargs = params.get('barrier', None)
        
        barrier = None
        if barrier_kwargs is not None:
            barrier = BarrierConfig(**barrier_kwargs)
        
        labeling = LabelingConfig(
            **{k: v for k, v in labeling_kwargs.items() if k != 'barrier'}
        )
        if barrier:
            labeling.barrier = barrier
        
        # Ensemble config
        use_svm = params.get('use_svm', True)
        if use_svm:
            ensemble = HeterogeneousEnsembleConfig(**params.get('ensemble', {}))
        else:
            ensemble = EnsembleConfig(**params.get('ensemble', {}))
        
        self.update_state(state='PROGRESS', meta={'progress': 0.15})
        
        trainer = MLTrainer(
            strategy_names=params['strategy_names'],
            labeling_config=labeling,
            ensemble_config=ensemble,
            n_splits=params.get('n_splits', 5),
            use_svm=use_svm,
        )
        
        self.update_state(state='PROGRESS', meta={'progress': 0.20})
        reports = trainer.train(df)
        self.update_state(state='PROGRESS', meta={'progress': 0.85})
        
        # Save versioned
        version = datetime.utcnow().strftime('v%Y%m%d_%H%M%S')
        save_dir = os.path.join(settings.model_dir, version)
        os.makedirs(save_dir, exist_ok=True)
        
        trainer.save(save_dir)
        df.to_parquet(os.path.join(save_dir, 'training_data.parquet'))
        
        try:
            os.remove(data_path)
        except OSError:
            pass
        
        # Summarize
        mean_edge = sum(r.ensemble_edge for r in reports) / len(reports)
        mean_agreement = np.mean([
            r.agreement_mean for r in reports
            if r.agreement_mean is not None
        ]) if use_svm else None
        
        return {
            'version': version,
            'n_folds': len(reports),
            'combiner_type': trainer.combiner_type,
            'use_svm': use_svm,
            'mean_edge': mean_edge,
            'mean_agreement': float(mean_agreement) if mean_agreement else None,
            'folds': [r.__dict__ for r in reports],
            'save_dir': save_dir,
        }
    
    except Exception as e:
        logger.exception(f"Training {job_id} failed: {e}")
        raise
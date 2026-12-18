# vps/api/routes/training.py
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from typing import List, Optional
import uuid

from ..security import auth_required
from ..workers.training_tasks import run_training_task
from ..workers.celery_app import celery_app
from celery.result import AsyncResult
from .strategies import _decode_data


router = APIRouter()


class BarrierSpec(BaseModel):
    """
    Barrier configuration. Overrides `labeling.stop_loss_pct` etc.
    when provided.
    """
    barrier_type: str = Field("atr", pattern="^(fixed_pct|atr|sigma)$")
    fixed_sl_pct: float = 1.0
    fixed_tp_pct: float = 2.0
    atr_period: int = 14
    atr_mult_sl: float = 1.5
    atr_mult_tp: float = 3.0
    sigma_window: int = 30
    sigma_mult_sl: float = 1.0
    sigma_mult_tp: float = 2.0
    horizon_bars: int = 20
    emit_meta_label: bool = True
    apply_time_decay: bool = True
    time_decay_halflife: float = 10.0


class LabelingSpec(BaseModel):
    horizon_bars: int = 20
    stop_loss_pct: float = 1.0
    take_profit_pct: float = 2.0
    cost_bps: float = 10.0
    use_atr_stops: bool = False
    atr_multiplier: float = 1.5
    triple_barrier: bool = True


class TrainingRequest(BaseModel):
    strategy_names: List[str]
    data_b64: str
    labeling: LabelingSpec = Field(default_factory=LabelingSpec)
    barrier: Optional[BarrierSpec] = None
    ensemble: dict = {
        "min_ensemble_score": 0.55,
        "meta_min_prob": 0.55,
        "block_regimes": ["volatile"],
        "disagreement_penalty": 0.5,
    }
    n_splits: int = 5
    use_svm: bool = True


class TrainingSubmitResponse(BaseModel):
    job_id: str
    status: str = "queued"


@router.post("", response_model=TrainingSubmitResponse)
async def submit_training(req: TrainingRequest, actor=Depends(auth_required)):
    df = _decode_data(req.data_b64)
    job_id = str(uuid.uuid4())
    data_path = f"/tmp/train_{job_id}.parquet"
    df.to_parquet(data_path)
    
    task = run_training_task.apply_async(
        args=[job_id, req.model_dump(exclude={'data_b64'})],
        kwargs={'data_path': data_path},
        task_id=job_id,
    )
    return TrainingSubmitResponse(job_id=task.id)


@router.get("/{job_id}")
async def get_training_status(job_id: str, actor=Depends(auth_required)):
    task = AsyncResult(job_id, app=celery_app)
    result = task.result if task.state == 'SUCCESS' else None
    return {
        'job_id': job_id,
        'status': task.state.lower(),
        'progress': (task.info or {}).get('progress', 0.0)
                    if task.state == 'PROGRESS' else None,
        'result': result,
        'error': str(task.info) if task.state == 'FAILURE' else None,
    }
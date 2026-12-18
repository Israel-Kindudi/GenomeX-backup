# vps/api/routes/backtest.py
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional
from celery.result import AsyncResult
import uuid
import io
import base64
import pandas as pd

from ..security import auth_required
from ..workers.celery_app import celery_app
from ..workers.backtest_tasks import run_backtest_task
from .strategies import _decode_data


router = APIRouter()


class BacktestRequest(BaseModel):
    strategy_name: str
    data_b64: str
    config: Optional[dict] = None
    params: Optional[dict] = None
    initial_capital: float = 10000.0
    commission_bps: float = 5.0
    slippage_bps: float = 2.0
    stop_loss_pct: float = 1.0
    take_profit_pct: float = 2.0
    use_ml_filter: bool = False
    model_version: Optional[str] = None


class BacktestSubmitResponse(BaseModel):
    job_id: str
    status: str = "queued"


class BacktestStatusResponse(BaseModel):
    job_id: str
    status: str
    progress: float = 0.0
    result: Optional[dict] = None
    error: Optional[str] = None


@router.post("", response_model=BacktestSubmitResponse)
async def submit_backtest(
    req: BacktestRequest,
    actor=Depends(auth_required),
):
    """
    Enqueue a backtest job. Returns immediately with job ID.
    Client polls /backtest/{job_id} for results.
    """
    df = _decode_data(req.data_b64)
    
    # Persist data to a temp file (worker will read it)
    job_id = str(uuid.uuid4())
    data_path = f"/tmp/backtest_{job_id}.parquet"
    df.to_parquet(data_path)
    
    task = run_backtest_task.apply_async(
        args=[job_id, req.strategy_name, data_path, req.model_dump(exclude={'data_b64'})],
        task_id=job_id,
    )
    
    return BacktestSubmitResponse(job_id=task.id)


@router.get("/{job_id}", response_model=BacktestStatusResponse)
async def get_backtest_status(job_id: str, actor=Depends(auth_required)):
    task = AsyncResult(job_id, app=celery_app)
    if task.state == 'PENDING':
        return BacktestStatusResponse(job_id=job_id, status='pending')
    elif task.state == 'PROGRESS':
        info = task.info or {}
        return BacktestStatusResponse(
            job_id=job_id, status='running',
            progress=info.get('progress', 0.0),
        )
    elif task.state == 'SUCCESS':
        return BacktestStatusResponse(
            job_id=job_id, status='completed', result=task.result,
        )
    elif task.state == 'FAILURE':
        return BacktestStatusResponse(
            job_id=job_id, status='failed', error=str(task.info),
        )
    else:
        return BacktestStatusResponse(job_id=job_id, status=task.state.lower())


@router.delete("/{job_id}")
async def cancel_backtest(job_id: str, actor=Depends(auth_required)):
    celery_app.control.revoke(job_id, terminate=True)
    return {"status": "revoked"}
# vps/api/routes/inference.py
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import List
import pandas as pd
import joblib
import os
import re

from ..security import auth_required
from ..config import settings
from .strategies import _decode_data


router = APIRouter()


class InferenceRequest(BaseModel):
    model_version: str
    strategy_names: List[str]
    data_b64: str


class InferenceResponse(BaseModel):
    decisions: list[dict]
    model_version: str


class OutcomeInferenceResponse(BaseModel):
    probabilities: list[dict]
    model_version: str


@router.post("/signals", response_model=InferenceResponse)
async def generate_ml_signals(req: InferenceRequest, actor=Depends(auth_required)):
    """
    Run ML-filtered signals for provided data.
    Useful for validating ML on new data before deploying.
    """
    model_path = os.path.join(settings.model_dir, req.model_version, 'fold_models.pkl')
    if not os.path.exists(model_path):
        raise HTTPException(404, f"Model version not found: {req.model_version}")
    
    fold_models = joblib.load(model_path)
    
    from ...quant_ml.inference.engine import MLInferenceEngine
    from ...quant_ml.ensemble.combiner import EnsembleConfig
    
    engine = MLInferenceEngine(
        trained_models=fold_models,
        strategy_names=req.strategy_names,
        ensemble_config=EnsembleConfig(),
    )
    
    df = _decode_data(req.data_b64)
    decisions = engine.generate_decisions(df)
    
    return InferenceResponse(
        decisions=decisions.to_dict(orient='records'),
        model_version=req.model_version,
    )


@router.post("/outcomes", response_model=OutcomeInferenceResponse)
async def predict_trade_outcomes(
    req: InferenceRequest,
    actor=Depends(auth_required),
):
    """Return advisory TP/adverse/timeout probabilities for latest signals."""
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", req.model_version)
        or ".." in req.model_version
    ):
        raise HTTPException(400, "Invalid model version")
    model_path = os.path.join(
        settings.model_dir, req.model_version, "outcome_model.pkl"
    )
    if not os.path.exists(model_path):
        raise HTTPException(404, f"Outcome model version not found: {req.model_version}")

    df = _decode_data(req.data_b64)
    if "session" not in df.columns:
        raise HTTPException(400, "Inference data must include provided session labels")

    model = joblib.load(model_path)
    from ...quant_ml.inference.outcomes import OutcomeInferenceEngine

    engine = OutcomeInferenceEngine(model)
    try:
        probabilities = engine.generate_probabilities(df, req.strategy_names)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error

    return OutcomeInferenceResponse(
        probabilities=probabilities.to_dict(orient="records"),
        model_version=req.model_version,
    )


@router.get("/latest")
async def latest_signals(actor=Depends(auth_required)):
    """
    Get latest generated signals from the background signal generator.
    For polling clients (fallback when WebSocket unavailable).
    """
    import json
    cache_path = f"{settings.dataset_dir}/latest_signals.json"
    if not os.path.exists(cache_path):
        return {"signals": []}
    with open(cache_path) as f:
        return json.load(f)
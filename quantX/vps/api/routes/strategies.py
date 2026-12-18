# vps/api/routes/strategies.py
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from typing import Any, Optional
import pandas as pd
import io

from ..security import auth_required
from ...strategies import STRATEGY_REGISTRY, get_strategy
from ...core.base import StrategyConfig
from ...quant_strategies.api import StrategyAPI


router = APIRouter()


class StrategyListResponse(BaseModel):
    strategies: list[str]
    families: dict[str, list[str]]
    total: int


class SignalsRequest(BaseModel):
    """Client sends OHLCV data, receives signals."""
    data_b64: str = Field(..., description="Base64-encoded Parquet of OHLCV data")
    config: Optional[dict] = None
    params: Optional[dict] = None


class SignalsResponse(BaseModel):
    signals: list[dict]
    metadata: dict


@router.get("", response_model=StrategyListResponse)
async def list_strategies(actor=Depends(auth_required)):
    """List all available strategies grouped by family."""
    from ...quant_ml.data.feature_pipeline import FeaturePipeline
    families = FeaturePipeline.STRATEGY_FAMILIES
    return StrategyListResponse(
        strategies=list(STRATEGY_REGISTRY.keys()),
        families=families,
        total=len(STRATEGY_REGISTRY),
    )


@router.get("/{name}/config")
async def get_strategy_default_config(name: str, actor=Depends(auth_required)):
    """Return default StrategyConfig + params schema for a strategy."""
    if name not in STRATEGY_REGISTRY:
        raise HTTPException(404, f"Unknown strategy: {name}")
    
    from dataclasses import asdict
    cfg = StrategyConfig(name=name)
    return {
        "config": asdict(cfg),
        "params_documented": _document_params(name),
    }


@router.post("/{name}/signals", response_model=SignalsResponse)
async def generate_signals(
    name: str,
    req: SignalsRequest,
    actor=Depends(auth_required),
):
    """
    Stateless signal generation.
    Client sends data + config; server runs strategy and returns signals.
    """
    if name not in STRATEGY_REGISTRY:
        raise HTTPException(404, f"Unknown strategy: {name}")
    
    df = _decode_data(req.data_b64)
    
    if len(df) > 2_000_000:
        raise HTTPException(413, "Data too large; split into chunks")
    
    try:
        signals_df = StrategyAPI.generate_signals(
            name, df, config=req.config, params=req.params,
        )
    except Exception as e:
        raise HTTPException(500, f"Strategy execution failed: {str(e)}")
    
    return SignalsResponse(
        signals=_serialize_signals(signals_df),
        metadata={
            "strategy": name,
            "bars_processed": len(df),
            "signals_generated": int((signals_df['signal'] != 0).sum()),
        },
    )


def _decode_data(data_b64: str) -> pd.DataFrame:
    import base64
    buf = io.BytesIO(base64.b64decode(data_b64))
    df = pd.read_parquet(buf)
    if not isinstance(df.index, pd.DatetimeIndex):
        raise HTTPException(400, "Data index must be DatetimeIndex")
    return df


def _serialize_signals(signals_df: pd.DataFrame) -> list[dict]:
    """Serialize to JSON-safe records (only non-neutral rows)."""
    non_zero = signals_df[signals_df['signal'] != 0].copy()
    records = []
    for ts, row in non_zero.iterrows():
        records.append({
            'timestamp': ts.isoformat(),
            'signal': int(row['signal']),
            'confidence': float(row.get('confidence', 1.0)),
            'regime': str(row.get('regime', 'unknown')),
        })
    return records


def _document_params(name: str) -> dict:
    """Return documented parameters for a strategy."""
    docs = {
        'pmax_nsm_trend': {
            'atr_length': 'ATR period (default 8)',
            'atr_mult': 'ATR multiplier (default 3.6)',
            'ma_type': 'Moving average type: SMA, EMA, SMMA, HMA, VAR',
            'ma_length': 'MA period (default 10)',
            'nsm_threshold': 'Normalized MACD threshold (default 0.7)',
        },
        'weltrade_logou_halflife': {
            'vol_param': 'Known vol parameter (e.g., 75 for Vol 75 index)',
            'bar_interval': 'Bar interval (e.g., 1min)',
            'fit_window': 'OU fit window',
            'entry_z': 'Entry z-score threshold',
        },
        # ... add for all strategies
    }
    return docs.get(name, {})
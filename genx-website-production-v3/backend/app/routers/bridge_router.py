"""
bridge_router.py — client bridge onboarding + telemetry ingest (Seam 3, step 2/4).

  POST /api/bridge/register -> requires user JWT (require_active); creates a
                               client_bridges row (bridge_id -> user_id) and
                               returns {bridge_id, token}.
  POST /api/bridge/sync     -> requires X-Bridge-Token; validates against the
                               client_bridges row (DB, not memory); writes
                               <backend>/client_results/{bridge_id}/performance.json.

Anchored to this file's location. backend/app/routers/bridge_router.py:
parents[0]=routers, [1]=app, [2]=backend. NOT settings.genx_root.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..auth import require_active
from ..database import get_db
from ..models import ClientBridge, User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/bridge", tags=["bridge"])

BACKEND_ROOT = Path(__file__).resolve().parents[2]   # .../genx_website/backend
CLIENT_RESULTS_ROOT = BACKEND_ROOT / "client_results"
logger.info(f"[bridge] client_results anchor: {CLIENT_RESULTS_ROOT}")


class RegisterIn(BaseModel):
    label: str = Field(default="", max_length=120)


class RegisterOut(BaseModel):
    bridge_id: str
    token: str


class Position(BaseModel):
    ticket: int
    symbol: str
    action: str
    pnl: float = 0.0


class SyncIn(BaseModel):
    bridge_id: str
    equity: float
    balance: float
    open_positions: int = 0
    positions: list[Position] = []
    initial_capital: float = 0.0
    currency: str = "USD"
    latency_ms: int | None = None
    engine_connected: bool = True


class ClientEquityPoint(BaseModel):
    timestamp: str = Field(max_length=64)
    equity: float = Field(allow_inf_nan=False)
    balance: float | None = Field(default=None, allow_inf_nan=False)


class ClientAnalyticsMetrics(BaseModel):
    realized_pnl: float = Field(allow_inf_nan=False)
    win_rate: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    max_drawdown: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    profit_factor: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    sharpe: float | None = Field(default=None, allow_inf_nan=False)
    annualized_return: float | None = Field(default=None, allow_inf_nan=False)
    calmar: float | None = Field(default=None, allow_inf_nan=False)
    realized_rr: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    expectancy: float | None = Field(default=None, allow_inf_nan=False)
    closed_trades: int = Field(ge=0)
    open_trades: int = Field(ge=0)
    daily_observations: int = Field(ge=0)


class ClientAnalyticsIn(BaseModel):
    source: Literal["mt5_history_deals"]
    currency: str = Field(min_length=1, max_length=12)
    history_start: str | None = Field(default=None, max_length=64)
    updated_at: str = Field(max_length=64)
    initial_capital: float = Field(ge=0, allow_inf_nan=False)
    equity_points: list[ClientEquityPoint] = Field(max_length=4000)
    metrics: ClientAnalyticsMetrics


def _require_bridge(db: Session, bridge_id: str, token: str | None) -> ClientBridge:
    if token is None:
        raise HTTPException(status_code=401, detail="missing bridge token")
    row = db.query(ClientBridge).filter(ClientBridge.bridge_id == bridge_id).first()
    if row is None or not secrets.compare_digest(row.token, token):
        raise HTTPException(status_code=403, detail="unknown bridge or bad token")
    return row


def _client_analytics_path(user_id: int) -> Path:
    return CLIENT_RESULTS_ROOT / "users" / str(user_id) / "analytics.json"


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=".analytics-",
        suffix=".tmp",
        dir=path.parent,
        text=True,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(payload, output, separators=(",", ":"), allow_nan=False)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)


@router.post("/register", response_model=RegisterOut)
def register(
    body: RegisterIn,
    user: User = Depends(require_active),
    db: Session = Depends(get_db),
) -> RegisterOut:
    bridge_id = "br_" + secrets.token_hex(4)
    token = secrets.token_hex(16)
    row = ClientBridge(
        bridge_id=bridge_id,
        token=token,
        user_id=user.id,
        label=body.label,
    )
    db.add(row)
    db.commit()
    logger.info(f"[bridge] registered {bridge_id} user_id={user.id} label={body.label!r}")
    return RegisterOut(bridge_id=bridge_id, token=token)


@router.get("/analytics")
def get_client_analytics(user: User = Depends(require_active)) -> dict[str, Any]:
    path = _client_analytics_path(user.id)
    if not path.exists():
        return {"available": False}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        logger.exception("[bridge] failed to read private client analytics")
        raise HTTPException(status_code=500, detail="Unable to read client analytics") from error
    return {"available": True, **payload}


@router.post("/analytics")
def store_client_analytics(
    body: ClientAnalyticsIn,
    user: User = Depends(require_active),
) -> dict[str, Any]:
    payload = body.model_dump()
    payload["user_id"] = user.id
    payload["received_at"] = datetime.now(timezone.utc).isoformat()
    try:
        _write_json_atomic(_client_analytics_path(user.id), payload)
    except (OSError, ValueError, TypeError) as error:
        logger.exception("[bridge] failed to persist private client analytics")
        raise HTTPException(status_code=500, detail="Unable to store client analytics") from error
    return {"ok": True, "updated_at": payload["received_at"]}


@router.post("/sync")
def sync(
    body: SyncIn,
    x_bridge_token: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    row = _require_bridge(db, body.bridge_id, x_bridge_token)

    out_dir = CLIENT_RESULTS_ROOT / body.bridge_id
    out_dir.mkdir(parents=True, exist_ok=True)

    payload = {
        "bridge_id": body.bridge_id,
        "user_id": row.user_id,
        "equity": body.equity,
        "balance": body.balance,
        "open_positions": body.open_positions,
        "positions": [p.model_dump() for p in body.positions],
        "initial_capital": body.initial_capital,
        "currency": body.currency,
        "latency_ms": body.latency_ms,
        "engine_connected": body.engine_connected,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    target = out_dir / "performance.json"
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    row.last_seen = datetime.utcnow()
    db.commit()

    logger.info(f"[bridge] sync {body.bridge_id} user_id={row.user_id} equity={body.equity} -> {target}")
    return {"ok": True, "bridge_id": body.bridge_id, "wrote": str(target)}
# --- END FILE ---
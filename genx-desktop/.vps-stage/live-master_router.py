"""
master_router.py — master engine ingest (Seam 2).

  POST /api/master/equity -> requires X-Master-Token; writes
                             <backend>/live_results/master/performance.json
                             (watcher broadcasts {"type":"master_equity"} — PUBLIC)
  POST /api/master/trade  -> requires X-Master-Token; appends the event to
                             <backend>/live_results/master/trades.jsonl and
                             broadcasts {"type":"master_trade"} — PUBLIC
  GET  /api/master/trades -> replay: folds trades.jsonl into one row per ticket
                             (last event wins). Query: ?limit=200

Anchored to this file's location. backend/app/routers/master_router.py:
parents[0]=routers, [1]=app, [2]=backend. NOT settings.genx_root.
"""
from __future__ import annotations

import json
import logging
import math
import os
import secrets
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field

from ..config import settings
from ..websocket_manager import manager

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/master", tags=["master"])

BACKEND_ROOT = Path(__file__).resolve().parents[2]   # .../genx_website/backend
MASTER_RESULTS_ROOT = BACKEND_ROOT / "live_results" / "master"
MASTER_TRADES_FILE = MASTER_RESULTS_ROOT / "trades.jsonl"
MASTER_EQUITY_FILE = MASTER_RESULTS_ROOT / "performance.json"
MASTER_EQUITY_HISTORY_FILE = MASTER_RESULTS_ROOT / "equity_history.json"
MASTER_EQUITY_HISTORY_JSONL_FILE = MASTER_RESULTS_ROOT / "equity_history.jsonl"
MASTER_EQUITY_HISTORY_DAYS = 30
MASTER_EQUITY_MAX_HISTORY_DAYS = 365
logger.info(f"[master] master anchor: {MASTER_RESULTS_ROOT}")


def _parse_utc_timestamp(value: Any) -> datetime:
    timestamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone(timezone.utc)


def _isoformat_z(timestamp: datetime) -> str:
    return timestamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _read_master_equity_history(
    path: Path | None = None,
) -> list[dict[str, Any]]:
    path = path or MASTER_EQUITY_HISTORY_FILE
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as history_file:
        history = json.load(history_file)
    if not isinstance(history, list) or any(not isinstance(point, dict) for point in history):
        raise ValueError(f"Invalid master equity history format in {path}")
    return history


def _read_master_equity_history_jsonl(
    path: Path | None = None,
) -> list[dict[str, Any]]:
    path = path or MASTER_EQUITY_HISTORY_JSONL_FILE
    if not path.exists():
        return []

    history = []
    previous_sample = None
    with path.open("r", encoding="utf-8") as history_file:
        for line in history_file:
            try:
                point = json.loads(line)
                if not isinstance(point, dict):
                    continue
                timestamp = _parse_utc_timestamp(point["timestamp"])
                equity = float(point["equity"])
                balance = point.get("balance")
                if not math.isfinite(equity):
                    continue
                if balance is not None:
                    balance = float(balance)
                    if not math.isfinite(balance):
                        continue
                sample = (timestamp, equity, balance)
                if sample == previous_sample:
                    continue
                previous_sample = sample
                history.append({
                    "timestamp": timestamp,
                    "equity": equity,
                    "balance": balance,
                })
            except (json.JSONDecodeError, KeyError, TypeError, ValueError, OverflowError):
                logger.warning("[master] skipping malformed point in equity history JSONL")
    return history


def _append_master_equity_history_jsonl(
    payload: dict[str, Any],
    path: Path | None = None,
    legacy_path: Path | None = None,
) -> None:
    path = path or MASTER_EQUITY_HISTORY_JSONL_FILE
    legacy_path = legacy_path or MASTER_EQUITY_HISTORY_FILE
    path.parent.mkdir(parents=True, exist_ok=True)

    migrated_history = []
    if not path.exists():
        migrated_history = _read_master_equity_history(legacy_path)
        if migrated_history:
            with path.open("a", encoding="utf-8") as history_file:
                for point in migrated_history:
                    history_file.write(json.dumps(point, separators=(",", ":")) + "\n")

    point = {
        "timestamp": _isoformat_z(_parse_utc_timestamp(payload["updated_at"])),
        "equity": payload["equity"],
        "balance": payload.get("balance"),
    }
    if migrated_history:
        last_point = migrated_history[-1]
        if (
            _parse_utc_timestamp(last_point["timestamp"])
            == _parse_utc_timestamp(point["timestamp"])
            and last_point.get("equity") == point["equity"]
            and last_point.get("balance") == point["balance"]
        ):
            return
    with path.open("a", encoding="utf-8") as history_file:
        history_file.write(json.dumps(point, separators=(",", ":")) + "\n")


def _write_master_equity_history(
    payload: dict[str, Any],
    path: Path | None = None,
) -> None:
    path = path or MASTER_EQUITY_HISTORY_FILE
    timestamp = _parse_utc_timestamp(payload["updated_at"])
    point = {
        "timestamp": _isoformat_z(timestamp),
        "equity": payload["equity"],
        "balance": payload.get("balance"),
    }

    history = _read_master_equity_history(path)
    utc_day = timestamp.date()
    history = [
        item
        for item in history
        if _parse_utc_timestamp(item["timestamp"]).date() != utc_day
    ]
    history.append(point)
    history.sort(key=lambda item: item["timestamp"])
    history = history[-MASTER_EQUITY_HISTORY_DAYS:]

    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=".equity-history-",
        suffix=".tmp",
        dir=path.parent,
        text=True,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as history_file:
            json.dump(history, history_file, separators=(",", ":"))
        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)


class MasterEquityIn(BaseModel):
    session_id: str = Field(default="master")
    cycle: int = 0
    equity: float
    balance: float
    open_positions: int = 0
    initial_capital: float = 0.0
    account_currency: str = "USD"
    timestamp: str | None = None


class MasterTradeIn(BaseModel):
    """One engine trade event (open or close) from the operator PC.

    open  fields: ticket, strategy, symbol, action, entry_price, lot, sl, tp,
                  regime, session, size_multiplier, matrix_source, timeframe
    close fields: ticket, exit_price, pnl, reason, timeframe
    Extra fields are accepted and stored verbatim.
    """
    event: Literal["open", "close"]
    ticket: int
    strategy: str | None = None
    symbol: str | None = None
    action: str | None = None
    entry_price: float | None = None
    exit_price: float | None = None
    lot: float | None = None
    sl: float | None = None
    tp: float | None = None
    pnl: float | None = None
    reason: str | None = None
    regime: str | None = None
    session: str | None = None
    size_multiplier: float | None = None
    matrix_source: str | None = None
    timeframe: str | None = None
    timestamp: str | None = None


def _require_master(token: str | None) -> None:
    expected = getattr(settings, "master_token", "") or ""
    if not expected:
        raise HTTPException(status_code=503, detail="MASTER_TOKEN not configured")
    if token is None or not secrets.compare_digest(expected, token):
        raise HTTPException(status_code=401, detail="invalid master token")


@router.post("/equity")
def receive_master_equity(
    body: MasterEquityIn,
    x_master_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_master(x_master_token)

    payload = body.model_dump()
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()

    out_dir = MASTER_RESULTS_ROOT
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "performance.json"
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    try:
        _write_master_equity_history(payload)
        _append_master_equity_history_jsonl(payload)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.exception("[master] equity history update failed")
        raise HTTPException(status_code=500, detail="Unable to persist master equity history") from exc

    logger.info(f"[master] equity cycle={body.cycle} equity={body.equity} -> {target}")
    return {"ok": True, "wrote": str(target)}


@router.post("/trade")
async def receive_master_trade(
    body: MasterTradeIn,
    x_master_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_master(x_master_token)

    payload = body.model_dump()
    payload["received_at"] = datetime.now(timezone.utc).isoformat()
    payload.setdefault("timestamp", payload["received_at"])

    MASTER_RESULTS_ROOT.mkdir(parents=True, exist_ok=True)
    with MASTER_TRADES_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, default=str) + "\n")

    # PUBLIC (master = marketing). The page is behind auth; the message is not user-scoped.
    await manager.broadcast({"type": "master_trade", "data": payload, "timestamp": payload["timestamp"]})

    logger.info(
        f"[master] trade event={body.event} ticket={body.ticket} "
        f"strategy={body.strategy!r} symbol={body.symbol!r}"
    )
    return {"ok": True, "event": body.event, "ticket": body.ticket}


@router.get("/trades")
def list_master_trades(limit: int = Query(default=200, ge=1, le=2000)) -> dict[str, Any]:
    """Replay: fold trades.jsonl into one row per ticket (last event wins)."""
    if not MASTER_TRADES_FILE.exists():
        return {"trades": []}

    by_ticket: dict[int, dict[str, Any]] = {}
    order: list[int] = []
    try:
        with MASTER_TRADES_FILE.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                t = ev.get("ticket")
                if t is None:
                    continue
                t = int(t)
                if t not in by_ticket:
                    order.append(t)
                    by_ticket[t] = {}
                cur = by_ticket[t]
                cur.update({k: v for k, v in ev.items() if v is not None})
                cur["status"] = "closed" if ev.get("event") == "close" else "open"
    except Exception as e:
        logger.error(f"[master] trades replay failed: {e}")
        return {"trades": []}

    # newest activity last-written; return most recent first, capped
    rows = [by_ticket[t] for t in order]
    rows = rows[-limit:]
    rows.reverse()
    return {"trades": rows}
# --- END FILE ---
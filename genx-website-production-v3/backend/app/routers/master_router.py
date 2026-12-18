"""Public, read-only master performance backed by persisted equity and trade history.

Legacy session event files remain a fallback until the publisher's persisted
master history has data.
"""
import gzip
import io
import json
import logging
import os
import secrets
import tempfile
import threading
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationError

from ..config import settings
from ..websocket_manager import manager

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/public/master", tags=["public"])
ingest_router = APIRouter(prefix="/api/master", tags=["master"])

MASTER_ROOT = Path(__file__).resolve().parents[2] / "live_results"
MASTER_RESULTS_ROOT = MASTER_ROOT / "master"
MASTER_EQUITY_FILE = MASTER_RESULTS_ROOT / "performance.json"
MASTER_EQUITY_HISTORY_FILE = MASTER_RESULTS_ROOT / "equity_history.json"
MASTER_EQUITY_HISTORY_JSONL_FILE = MASTER_RESULTS_ROOT / "equity_history.jsonl"
MASTER_TRADES_FILE = MASTER_RESULTS_ROOT / "trades.jsonl"
MASTER_ANALYTICS_FILE = MASTER_RESULTS_ROOT / "analytics.json"
MASTER_LIVE_SESSIONS_ROOT = Path(settings.genx_root).resolve() / "live_results"
WINDOW_DAYS = 30
EQUITY_SAMPLE_SECONDS = 60
_MASTER_TRADES_LOCK = threading.RLock()
_MASTER_LIVE_SESSIONS_LOCK = threading.RLock()
MAX_LIVE_SESSION_BODY_BYTES = 4 * 1024 * 1024
MAX_COMPRESSED_LIVE_SESSION_BODY_BYTES = 900_000

# (path -> (mtime, size, parsed)) so unchanged files are never re-parsed
_cache: Dict[str, tuple] = {}
_EQUITY_HISTORY_CACHE: Dict[str, tuple] = {}
_MASTER_TRADES_CACHE: Optional[tuple] = None


def _parse_ts(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _num(value: Any) -> Optional[float]:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def _read_master_equity_history() -> list[dict]:
    path = (
        MASTER_EQUITY_HISTORY_JSONL_FILE
        if MASTER_EQUITY_HISTORY_JSONL_FILE.exists()
        else MASTER_EQUITY_HISTORY_FILE
    )
    try:
        stat = path.stat()
    except OSError:
        return []
    key = str(path)
    cached = _EQUITY_HISTORY_CACHE.get(key)
    if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return [dict(point) for point in cached[2]]

    points = []
    if path == MASTER_EQUITY_HISTORY_JSONL_FILE:
        try:
            with path.open("r", encoding="utf-8") as history_file:
                for line in history_file:
                    try:
                        point = json.loads(line)
                        timestamp = _parse_ts(point.get("timestamp"))
                        equity = _num(point.get("equity"))
                        if timestamp is None or equity is None:
                            continue
                        points.append({
                            "ts": timestamp,
                            "equity": equity,
                            "balance": _num(point.get("balance")),
                        })
                    except (json.JSONDecodeError, AttributeError, TypeError):
                        logger.warning("[master] skipping malformed equity history row")
        except OSError:
            logger.exception("[master] failed reading equity history")
    else:
        try:
            raw_points = json.loads(path.read_text(encoding="utf-8"))
            for point in raw_points if isinstance(raw_points, list) else []:
                timestamp = _parse_ts(point.get("timestamp"))
                equity = _num(point.get("equity"))
                if timestamp is not None and equity is not None:
                    points.append({
                        "ts": timestamp,
                        "equity": equity,
                        "balance": _num(point.get("balance")),
                    })
        except (OSError, json.JSONDecodeError, AttributeError, TypeError):
            logger.exception("[master] failed reading legacy equity history")
    points.sort(key=lambda point: point["ts"])
    _EQUITY_HISTORY_CACHE[key] = (
        stat.st_mtime_ns,
        stat.st_size,
        [dict(point) for point in points],
    )
    return points


def _read_master_performance() -> dict:
    if not MASTER_EQUITY_FILE.exists():
        return {}
    try:
        result = json.loads(MASTER_EQUITY_FILE.read_text(encoding="utf-8"))
        return result if isinstance(result, dict) else {}
    except (OSError, json.JSONDecodeError):
        logger.exception("[master] failed reading current equity snapshot")
        return {}


def _read_master_trades() -> list[dict]:
    return sorted(
        _fold_master_trades().values(),
        key=lambda trade: trade.get("last_activity") or "",
        reverse=True,
    )


def _build_persisted_master_equity(
    equity: list[dict],
    performance: dict,
) -> Dict[str, Any]:
    now = _utc_now()
    latest = dict(equity[-1]) if equity else {}
    performance_ts = _parse_ts(
        performance.get("updated_at") or performance.get("timestamp")
    )
    current_equity = _num(performance.get("equity"))
    if current_equity is not None and performance_ts is not None:
        current = {
            "ts": performance_ts,
            "equity": current_equity,
            "balance": _num(performance.get("balance")),
            "cycle": int(_num(performance.get("cycle")) or 0),
            "open_positions": int(_num(performance.get("open_positions")) or 0),
        }
        if not latest or performance_ts >= latest["ts"]:
            latest = current
        if not equity or performance_ts > equity[-1]["ts"]:
            equity.append(current)
        elif performance_ts == equity[-1]["ts"]:
            equity[-1] = current

    if not latest:
        return {"available": False, "points": [], "summary": None}

    equity.sort(key=lambda point: point["ts"])
    cutoff = now - timedelta(days=WINDOW_DAYS)
    daily: Dict[str, dict] = {}
    for point in equity:
        if point["ts"] >= cutoff:
            daily[point["ts"].date().isoformat()] = point
    points = [
        {
            "timestamp": point["ts"].isoformat(),
            "equity": round(point["equity"], 2),
            "balance": round(point["balance"], 2) if point.get("balance") is not None else None,
        }
        for point in daily.values()
    ]
    latest_point = {
        "timestamp": latest["ts"].isoformat(),
        "equity": round(latest["equity"], 2),
        "balance": round(latest["balance"], 2) if latest.get("balance") is not None else None,
    }
    if not points or points[-1]["timestamp"] != latest_point["timestamp"]:
        points.append(latest_point)

    initial = _num(performance.get("initial_capital"))
    if not initial:
        initial = equity[0]["equity"]
    current_day = [point for point in equity if point["ts"].date() == now.date()]
    day_start = current_day[0]["equity"] if current_day else latest["equity"]
    pnl_today = latest["equity"] - day_start
    cycle = _num(performance.get("cycle"))
    open_positions = _num(performance.get("open_positions"))

    trades = _read_master_trades()
    closed = [trade for trade in trades if trade.get("status") == "closed" and _num(trade.get("pnl")) is not None]
    wins = sum(1 for trade in closed if float(trade["pnl"]) > 0)
    currency = performance.get("account_currency") or "USD"

    return {
        "available": True,
        "points": points,
        "summary": {
            "equity": round(latest["equity"], 2),
            "balance": latest.get("balance"),
            "cycle": int(cycle if cycle is not None else latest.get("cycle", 0)),
            "open_positions": int(
                open_positions
                if open_positions is not None
                else latest.get("open_positions", 0)
            ),
            "timestamp": latest["ts"].isoformat(),
            "initial_capital": round(float(initial), 2),
            "account_currency": currency,
            "pnl_today": round(pnl_today, 2),
            "pnl_total": round(latest["equity"] - float(initial), 2),
            "win_rate": round(wins / len(closed) * 100.0, 1) if closed else None,
            "trades_closed": len(closed),
        },
    }


def _read_session(path: Path) -> Dict[str, list]:
    """Return {"equity": [...], "closes": [...]} parsed from one events.jsonl."""
    try:
        st = path.stat()
    except OSError:
        return {"equity": [], "closes": []}
    key = str(path)
    hit = _cache.get(key)
    if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
        return hit[2]

    equity: list = []
    closes: list = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ts = _parse_ts(ev.get("timestamp"))
                data = ev.get("data") or {}
                if ts is None or not isinstance(data, dict):
                    continue
                kind = ev.get("type")
                if kind == "equity":
                    eq = _num(data.get("equity"))
                    if eq is None:
                        continue
                    equity.append({
                        "ts": ts,
                        "equity": eq,
                        "balance": _num(data.get("balance")),
                        "cycle": int(_num(data.get("cycle")) or 0),
                        "open_positions": int(_num(data.get("open_positions")) or 0),
                        "initial_capital": _num(
                            data.get("initial_capital", data.get("initialCapital"))
                        ),
                        "currency": data.get("account_currency") or data.get("currency"),
                    })
                elif kind == "trade_close":
                    pnl = _num(data.get("pnl"))
                    if pnl is not None:
                        closes.append({"ts": ts, "pnl": pnl})
    except Exception as e:
        logger.error(f"[master] failed reading {path}: {e}")
        return {"equity": [], "closes": []}

    parsed = {"equity": equity, "closes": closes}
    _cache[key] = (st.st_mtime, st.st_size, parsed)
    return parsed


def build_master_equity() -> Dict[str, Any]:
    persisted_equity = _read_master_equity_history()
    performance = _read_master_performance()
    if persisted_equity or performance:
        return _build_persisted_master_equity(persisted_equity, performance)

    equity: list = []
    closes: list = []
    if MASTER_ROOT.exists():
        for path in MASTER_ROOT.glob("session_*/events.jsonl"):
            s = _read_session(path)
            equity.extend(s["equity"])
            closes.extend(s["closes"])

    if not equity:
        return {"available": False, "points": [], "summary": None}

    equity.sort(key=lambda p: p["ts"])
    latest = equity[-1]
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=WINDOW_DAYS)

    # last snapshot of each day inside the window
    daily: Dict[str, dict] = {}
    for p in equity:
        if p["ts"] >= cutoff:
            daily[p["ts"].date().isoformat()] = p
    points = [
        {
            "timestamp": p["ts"].isoformat(),
            "equity": round(p["equity"], 2),
            "balance": round(p["balance"], 2) if p["balance"] is not None else None,
        }
        for p in daily.values()
    ]
    # make sure the chart ends on the true latest value
    if not points or points[-1]["timestamp"] != latest["ts"].isoformat():
        points.append({
            "timestamp": latest["ts"].isoformat(),
            "equity": round(latest["equity"], 2),
            "balance": round(latest["balance"], 2) if latest["balance"] is not None else None,
        })

    initial = next(
        (p["initial_capital"] for p in equity if p["initial_capital"]), None
    )
    if initial is None:
        initial = equity[0]["equity"]
    currency = next(
        (p["currency"] for p in reversed(equity) if p["currency"]), "USD"
    )

    today = now.date()
    day_start = next(
        (p["equity"] for p in equity if p["ts"].date() == today), None
    )
    prev = [p for p in equity if p["ts"].date() < today]
    day_ref = prev[-1]["equity"] if prev else day_start
    pnl_today = latest["equity"] - day_ref if day_ref is not None else 0.0

    wins = sum(1 for c in closes if c["pnl"] > 0)
    win_rate = (wins / len(closes) * 100.0) if closes else None

    return {
        "available": True,
        "points": points,
        "summary": {
            "equity": round(latest["equity"], 2),
            "balance": latest["balance"],
            "cycle": latest["cycle"],
            "open_positions": latest["open_positions"],
            "timestamp": latest["ts"].isoformat(),
            "initial_capital": round(initial, 2),
            "account_currency": currency,
            "pnl_today": round(pnl_today, 2),
            "pnl_total": round(latest["equity"] - initial, 2),
            "win_rate": round(win_rate, 1) if win_rate is not None else None,
            "trades_closed": len(closes),
        },
    }


@router.get("/equity")
def master_equity():
    return build_master_equity()


class MasterAnalyticsPoint(BaseModel):
    timestamp: str = Field(max_length=64)
    equity: float = Field(allow_inf_nan=False)
    balance: float | None = Field(default=None, allow_inf_nan=False)


class MasterAnalyticsMetrics(BaseModel):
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


class MasterAnalyticsIn(BaseModel):
    source: Literal["mt5_history_deals"]
    currency: str = Field(min_length=1, max_length=12)
    history_start: str | None = Field(default=None, max_length=64)
    updated_at: str = Field(max_length=64)
    initial_capital: float = Field(ge=0, allow_inf_nan=False)
    equity_points: list[MasterAnalyticsPoint] = Field(max_length=4000)
    metrics: MasterAnalyticsMetrics


@router.get("/analytics")
def public_master_analytics() -> dict[str, Any]:
    if not MASTER_ANALYTICS_FILE.exists():
        return {"available": False}
    try:
        payload = json.loads(MASTER_ANALYTICS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        logger.exception("[master] failed to read published analytics")
        raise HTTPException(status_code=500, detail="Unable to read master analytics") from error
    if not isinstance(payload, dict):
        raise HTTPException(status_code=500, detail="Invalid master analytics artifact")
    return {
        "available": True,
        "currency": payload.get("currency", "USD"),
        "history_start": payload.get("history_start"),
        "updated_at": payload.get("updated_at"),
        "metrics": payload.get("metrics"),
    }


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=f".{path.stem}-",
        suffix=".tmp",
        dir=path.parent,
        text=True,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(payload, output, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)


def _last_equity_history_point(path: Path) -> Optional[dict]:
    if not path.exists():
        return None
    try:
        with path.open("rb") as history_file:
            history_file.seek(0, os.SEEK_END)
            end = history_file.tell()
            history_file.seek(max(0, end - 4096))
            lines = history_file.read().splitlines()
        if not lines:
            return None
        point = json.loads(lines[-1])
        timestamp = _parse_ts(point.get("timestamp"))
        equity = _num(point.get("equity"))
        if timestamp is None or equity is None:
            return None
        return {"ts": timestamp, "equity": equity, "balance": _num(point.get("balance"))}
    except (OSError, json.JSONDecodeError, AttributeError, TypeError):
        logger.exception("[master] failed reading latest equity history point")
        return None


def _write_daily_equity_history(payload: dict) -> None:
    timestamp = _parse_ts(payload["updated_at"])
    point = {
        "timestamp": timestamp.isoformat().replace("+00:00", "Z"),
        "equity": payload["equity"],
        "balance": payload.get("balance"),
    }
    history = []
    if MASTER_EQUITY_HISTORY_FILE.exists():
        try:
            history = json.loads(MASTER_EQUITY_HISTORY_FILE.read_text(encoding="utf-8"))
            if not isinstance(history, list):
                raise ValueError("equity history must be a list")
        except (OSError, json.JSONDecodeError, ValueError):
            logger.exception("[master] failed reading daily equity history")
            history = []
    retained = []
    for row in history:
        if not isinstance(row, dict):
            continue
        row_timestamp = _parse_ts(row.get("timestamp"))
        if row_timestamp is not None and row_timestamp.date() != timestamp.date():
            retained.append(row)
    history = retained
    history.append(point)
    history.sort(key=lambda row: row["timestamp"])
    history = history[-WINDOW_DAYS:]
    _write_json_atomic(MASTER_EQUITY_HISTORY_FILE, history)


def _append_equity_history(payload: dict) -> None:
    path = MASTER_EQUITY_HISTORY_JSONL_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    timestamp = _parse_ts(payload["updated_at"])
    previous = _last_equity_history_point(path)
    should_append = (
        previous is None
        or timestamp.date() != previous["ts"].date()
        or (timestamp - previous["ts"]).total_seconds() >= EQUITY_SAMPLE_SECONDS
    )
    if not should_append:
        return
    point = {
        "timestamp": timestamp.isoformat().replace("+00:00", "Z"),
        "equity": payload["equity"],
        "balance": payload.get("balance"),
    }
    with path.open("a", encoding="utf-8") as history_file:
        history_file.write(json.dumps(point, separators=(",", ":")) + "\n")
        history_file.flush()
        os.fsync(history_file.fileno())


class MasterEquityIn(BaseModel):
    session_id: str = "master"
    cycle: int = 0
    equity: float = Field(allow_inf_nan=False)
    balance: float = Field(allow_inf_nan=False)
    open_positions: int = 0
    initial_capital: float = Field(default=0.0, allow_inf_nan=False)
    account_currency: str = "USD"


class MasterTradeIn(BaseModel):
    event: Literal["open", "close"]
    ticket: int = Field(gt=0)
    strategy: Optional[str] = None
    symbol: Optional[str] = None
    action: Optional[str] = None
    entry_price: Optional[float] = None
    exit_price: Optional[float] = None
    lot: Optional[float] = None
    sl: Optional[float] = None
    tp: Optional[float] = None
    pnl: Optional[float] = None
    reason: Optional[str] = None
    regime: Optional[str] = None
    session: Optional[str] = None
    size_multiplier: Optional[float] = None
    matrix_source: Optional[str] = None
    timeframe: Optional[str] = None
    timestamp: Optional[str] = None
    entry_time: Optional[str] = None
    exit_time: Optional[str] = None


class MasterTradeBatchIn(BaseModel):
    trades: list[MasterTradeIn] = Field(max_length=1000)


class MasterLiveSessionTradeIn(BaseModel):
    ticket: int | str | None = None
    strategy: str | None = Field(default=None, max_length=160)
    symbol: str | None = Field(default=None, max_length=40)
    action: str | None = Field(default=None, max_length=24)
    entry_price: float | None = Field(default=None, allow_inf_nan=False)
    exit_price: float | None = Field(default=None, allow_inf_nan=False)
    lot: float | None = Field(default=None, allow_inf_nan=False)
    pnl: float | None = Field(default=None, allow_inf_nan=False)
    status: str | None = Field(default=None, max_length=16)
    entry_time: str | None = Field(default=None, max_length=64)
    exit_time: str | None = Field(default=None, max_length=64)
    regime: str | None = Field(default=None, max_length=80)
    session: str | None = Field(default=None, max_length=80)


class MasterLiveSessionEquityIn(BaseModel):
    timestamp: str = Field(max_length=64)
    equity: float = Field(allow_inf_nan=False)
    balance: float | None = Field(default=None, allow_inf_nan=False)
    open_positions: int | None = Field(default=None, ge=0)
    cycle: int | None = Field(default=None, ge=0)


class MasterLiveSessionIn(BaseModel):
    session_id: str = Field(pattern=r"^session_[A-Za-z0-9_-]{1,64}$", max_length=72)
    trades: list[MasterLiveSessionTradeIn] = Field(max_length=10000)
    equity: list[MasterLiveSessionEquityIn] = Field(max_length=10000)


def _require_master(token: Optional[str]) -> None:
    expected = getattr(settings, "master_token", "") or ""
    if not expected:
        raise HTTPException(status_code=503, detail="MASTER_TOKEN not configured")
    if token is None or not secrets.compare_digest(expected, token):
        raise HTTPException(status_code=401, detail="invalid master token")


@ingest_router.post("/analytics")
async def receive_master_analytics(
    body: MasterAnalyticsIn,
    x_master_token: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    _require_master(x_master_token)
    payload = body.model_dump()
    payload["received_at"] = _utc_now().isoformat()
    try:
        _write_json_atomic(MASTER_ANALYTICS_FILE, payload)
    except (OSError, ValueError, TypeError) as error:
        logger.exception("[master] analytics artifact update failed")
        raise HTTPException(
            status_code=500,
            detail="Unable to persist master analytics",
        ) from error
    await manager.broadcast({
        "type": "master_analytics",
        "timestamp": payload["updated_at"],
        "data": payload,
    })
    return {"ok": True, "updated_at": payload["received_at"]}


@ingest_router.post("/live-sessions")
def receive_master_live_session(
    body: MasterLiveSessionIn,
    x_master_token: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    _require_master(x_master_token)
    return _store_master_live_session(body)


@ingest_router.post("/live-sessions/compressed")
async def receive_compressed_master_live_session(
    request: Request,
    x_master_token: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    _require_master(x_master_token)
    if request.headers.get("content-encoding", "").lower() != "gzip":
        raise HTTPException(status_code=415, detail="gzip content encoding required")
    try:
        compressed_body = bytearray()
        async for chunk in request.stream():
            compressed_body.extend(chunk)
            if len(compressed_body) > MAX_COMPRESSED_LIVE_SESSION_BODY_BYTES:
                raise HTTPException(status_code=413, detail="compressed session payload is too large")
        with gzip.GzipFile(fileobj=io.BytesIO(compressed_body)) as stream:
            raw_body = stream.read(MAX_LIVE_SESSION_BODY_BYTES + 1)
    except HTTPException:
        raise
    except (EOFError, OSError, zlib.error) as error:
        raise HTTPException(status_code=400, detail="invalid compressed session payload") from error
    if len(raw_body) > MAX_LIVE_SESSION_BODY_BYTES:
        raise HTTPException(status_code=413, detail="session payload is too large")
    try:
        body = MasterLiveSessionIn.model_validate_json(raw_body)
    except ValidationError as error:
        raise HTTPException(status_code=422, detail="invalid master live session payload") from error
    return _store_master_live_session(body)


def _store_master_live_session(body: MasterLiveSessionIn) -> dict[str, Any]:
    session_dir = MASTER_LIVE_SESSIONS_ROOT / body.session_id
    trades = [trade.model_dump(exclude_none=True) for trade in body.trades]
    equity = [point.model_dump(exclude_none=True) for point in body.equity]
    try:
        with _MASTER_LIVE_SESSIONS_LOCK:
            _write_json_atomic(session_dir / "trades.json", trades)
            _write_json_atomic(session_dir / "equity.json", equity)
    except (OSError, ValueError, TypeError) as error:
        logger.exception("[master] live session snapshot update failed")
        raise HTTPException(
            status_code=500,
            detail="Unable to persist master live session",
        ) from error
    return {
        "ok": True,
        "session_id": body.session_id,
        "trades": len(trades),
        "equity_points": len(equity),
    }


def _merge_trade_event(current: Optional[dict], event: dict) -> dict:
    merged = dict(current or {
        "ticket": int(event["ticket"]),
        "session_id": event.get("session") or "master",
    })
    for key, value in event.items():
        if value is not None and key not in {"event", "received_at"}:
            merged[key] = value
    if event["event"] == "open":
        if not merged.get("entry_time"):
            merged["entry_time"] = event.get("entry_time") or event.get("timestamp")
        if merged.get("status") != "closed":
            merged["status"] = "open"
    else:
        merged["status"] = "closed"
        merged["exit_time"] = event.get("exit_time") or event.get("timestamp")
    merged["last_activity"] = (
        event.get("exit_time") if event["event"] == "close"
        else event.get("entry_time") or event.get("timestamp")
    )
    return merged


def _fold_master_trades() -> dict[int, dict]:
    global _MASTER_TRADES_CACHE
    if not MASTER_TRADES_FILE.exists():
        return {}
    try:
        stat = MASTER_TRADES_FILE.stat()
    except OSError as exc:
        logger.exception("[master] failed statting trade history")
        raise HTTPException(status_code=500, detail="Unable to read master trade history") from exc
    key = str(MASTER_TRADES_FILE)
    if (
        _MASTER_TRADES_CACHE
        and _MASTER_TRADES_CACHE[0] == key
        and _MASTER_TRADES_CACHE[1] == stat.st_mtime_ns
        and _MASTER_TRADES_CACHE[2] == stat.st_size
    ):
        return {
            ticket: dict(trade)
            for ticket, trade in _MASTER_TRADES_CACHE[3].items()
        }

    by_ticket: dict[int, dict] = {}
    try:
        with MASTER_TRADES_FILE.open("r", encoding="utf-8") as trade_file:
            for line in trade_file:
                try:
                    event = json.loads(line)
                    ticket = int(event["ticket"])
                except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                    logger.warning("[master] skipping malformed trade history row")
                    continue
                if event.get("event") not in {"open", "close"}:
                    continue
                by_ticket[ticket] = _merge_trade_event(by_ticket.get(ticket), event)
    except OSError as exc:
        logger.exception("[master] failed reading trade history")
        raise HTTPException(status_code=500, detail="Unable to read master trade history") from exc
    _MASTER_TRADES_CACHE = (
        key,
        stat.st_mtime_ns,
        stat.st_size,
        {ticket: dict(trade) for ticket, trade in by_ticket.items()},
    )
    return by_ticket


def _store_master_trades(trades: list[MasterTradeIn]) -> list[dict]:
    global _MASTER_TRADES_CACHE
    with _MASTER_TRADES_LOCK:
        state = _fold_master_trades()
        changed = []
        for trade in trades:
            payload = trade.model_dump(exclude_none=True)
            supplied_timestamp = bool(payload.get("timestamp"))
            received_at = _utc_now().isoformat()
            payload["timestamp"] = payload.get("timestamp") or received_at
            payload["received_at"] = received_at
            if payload["event"] == "open":
                payload["entry_time"] = payload.get("entry_time") or payload["timestamp"]
            else:
                payload["exit_time"] = payload.get("exit_time") or payload["timestamp"]

            current = state.get(payload["ticket"])
            if payload["event"] == "open":
                keys = ("strategy", "symbol", "action", "entry_price", "lot", "sl", "tp")
                if supplied_timestamp:
                    keys += ("entry_time",)
                is_changed = current is None or any(
                    payload.get(key) is not None and current.get(key) != payload[key]
                    for key in keys
                )
            else:
                keys = ("exit_price", "pnl", "reason")
                is_changed = current is None or current.get("status") != "closed" or any(
                    payload.get(key) is not None and current.get(key) != payload[key]
                    for key in keys
                )
                if supplied_timestamp and current and current.get("exit_time") != payload["exit_time"]:
                    is_changed = True

            if is_changed:
                changed.append(payload)
                state[payload["ticket"]] = _merge_trade_event(current, payload)

        if changed:
            MASTER_RESULTS_ROOT.mkdir(parents=True, exist_ok=True)
            with MASTER_TRADES_FILE.open("a", encoding="utf-8") as trade_file:
                trade_file.writelines(
                    json.dumps(payload, separators=(",", ":")) + "\n"
                    for payload in changed
                )
                trade_file.flush()
                os.fsync(trade_file.fileno())
            stat = MASTER_TRADES_FILE.stat()
            _MASTER_TRADES_CACHE = (
                str(MASTER_TRADES_FILE),
                stat.st_mtime_ns,
                stat.st_size,
                {ticket: dict(trade) for ticket, trade in state.items()},
            )
        return changed


def _store_master_trade(trade: MasterTradeIn) -> tuple[dict, bool]:
    changed = _store_master_trades([trade])
    if changed:
        return changed[0], True
    existing = _fold_master_trades().get(trade.ticket)
    return (existing or trade.model_dump(exclude_none=True)), False


@ingest_router.post("/equity")
async def receive_master_equity(
    body: MasterEquityIn,
    x_master_token: Optional[str] = Header(default=None),
) -> dict:
    _require_master(x_master_token)
    if body.open_positions < 0:
        raise HTTPException(status_code=422, detail="open_positions cannot be negative")

    timestamp = _utc_now()
    payload = body.model_dump()
    payload["timestamp"] = timestamp.isoformat()
    payload["updated_at"] = timestamp.isoformat()
    try:
        _write_json_atomic(MASTER_EQUITY_FILE, payload)
        _write_daily_equity_history(payload)
        _append_equity_history(payload)
    except (OSError, ValueError, TypeError) as exc:
        logger.exception("[master] equity history update failed")
        raise HTTPException(status_code=500, detail="Unable to persist master equity history") from exc

    summary = build_master_equity().get("summary") or {}
    broadcast_data = {
        **payload,
        "pnl_today": summary.get("pnl_today"),
        "pnl_total": summary.get("pnl_total"),
    }
    await manager.broadcast({
        "type": "master_equity",
        "session_id": body.session_id,
        "timestamp": payload["timestamp"],
        "data": broadcast_data,
    })
    return {"ok": True, "updated_at": payload["updated_at"]}


@ingest_router.post("/trade")
async def receive_master_trade(
    body: MasterTradeIn,
    x_master_token: Optional[str] = Header(default=None),
) -> dict:
    _require_master(x_master_token)
    payload, changed = _store_master_trade(body)
    if changed:
        await manager.broadcast({
            "type": "master_trade",
            "session_id": payload.get("session") or "master",
            "timestamp": payload.get("timestamp"),
            "data": payload,
        })
    return {"ok": True, "ticket": body.ticket, "changed": changed}


@ingest_router.post("/trades/sync")
async def sync_master_trades(
    body: MasterTradeBatchIn,
    x_master_token: Optional[str] = Header(default=None),
) -> dict:
    _require_master(x_master_token)
    changed = _store_master_trades(body.trades)
    for payload in changed:
        await manager.broadcast({
            "type": "master_trade",
            "session_id": payload.get("session") or "master",
            "timestamp": payload.get("timestamp"),
            "data": payload,
        })
    return {
        "ok": True,
        "received": len(body.trades),
        "changed": len(changed),
        "unchanged": len(body.trades) - len(changed),
    }


@ingest_router.get("/trades")
def list_master_trades(
    limit: int = Query(default=200, ge=1, le=10000),
) -> dict:
    with _MASTER_TRADES_LOCK:
        trades = list(_fold_master_trades().values())
    trades.sort(key=lambda trade: trade.get("last_activity") or "", reverse=True)
    return {"trades": trades[:limit]}

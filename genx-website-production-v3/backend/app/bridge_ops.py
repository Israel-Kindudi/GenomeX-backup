from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import math
import os
import re
import secrets
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    inspect as sqlalchemy_inspect,
    text,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .auth import require_active, require_admin
from .config import settings
from .database import Base, SessionLocal, get_db
from .models import AuditLog, Plan, User
import resend

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/bridge/operator", tags=["bridge-operator"])
ws_router = APIRouter()

MAX_LICENSE_POSITIONS = 3
DEFAULT_RISK_PER_TRADE_PCT = 0.25
DEFAULT_DAILY_LOSS_STOP_PCT = 1.0
MAX_RISK_PER_TRADE_PCT = 2.0
MAX_DAILY_LOSS_STOP_PCT = 20.0
SIGNAL_HISTORY_RETENTION_DAYS = 30
LICENSE_PREFIX = "genx_bridge_"
_SYMBOL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,31}$")
ENGINE_SUPPORTED_SYMBOLS = [
    "BreakX 600", "BreakX 1200", "GainX 600", "BreakX 1800",
    "FX Vol 20", "GainX 999", "FX Vol 40", "FX Vol 99", "GainX 400",
    "FX Vol 60", "FiboX", "PainX 600", "FlipX 1", "FlipX 2", "FlipX 3",
    "FlipX 4", "PlusX 1", "TrendX 600", "TrendX 1200", "GainX 1200",
    "GainX 1800", "PainX 400", "PainX 800", "PainX 1200", "PainX 1800",
    "SwitchX 600", "SwitchX 1200", "SwitchX 1800", "TrendX 1800",
    "SFX Vol 20", "SFX Vol 40", "SFX Vol 60", "SFX Vol 99",
    "MAX GainX 1000", "MAX PainX 1000", "MAX PainX 2000", "MAX GainX 2000",
    "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD", "NZDUSD", "USDCAD",
    "EURGBP", "EURJPY", "GBPJPY", "AUDJPY", "EURAUD", "EURCHF", "GBPCHF",
    "XAUUSD", "XAGUSD",
]
_ENGINE_SYMBOL_BY_CASEFOLD = {symbol.casefold(): symbol for symbol in ENGINE_SUPPORTED_SYMBOLS}
_FINGERPRINT_RE = re.compile(r"^[a-fA-F0-9]{64}$")


class BridgeLicense(Base):
    __tablename__ = "bridge_licenses"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False, index=True)
    key_hash = Column(String(64), unique=True, nullable=False, index=True)
    status = Column(String(16), nullable=False, default="active", index=True)
    symbols_json = Column(Text, nullable=False, default="[]")
    max_positions = Column(Integer, nullable=False, default=MAX_LICENSE_POSITIONS)
    device_binding_hash = Column(String(64), nullable=True)
    account_binding_hash = Column(String(64), nullable=True)
    issued_by = Column(Integer, nullable=False)
    issued_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    revoked_at = Column(DateTime, nullable=True)


class BridgeLicenseSymbolMapping(Base):
    __tablename__ = "bridge_license_symbol_mappings"
    __table_args__ = (
        UniqueConstraint("license_id", "canonical_symbol", name="uq_bridge_license_symbol"),
    )

    id = Column(Integer, primary_key=True, index=True)
    license_id = Column(Integer, ForeignKey("bridge_licenses.id", ondelete="CASCADE"), nullable=False, index=True)
    canonical_symbol = Column(String(32), nullable=False)
    broker_symbol = Column(String(32), nullable=False)


class BridgeLicenseRiskSettings(Base):
    __tablename__ = "bridge_license_risk_settings"

    id = Column(Integer, primary_key=True, index=True)
    license_id = Column(
        Integer,
        ForeignKey("bridge_licenses.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )
    risk_per_trade_pct = Column(Float, nullable=False, default=DEFAULT_RISK_PER_TRADE_PCT)
    daily_loss_stop_pct = Column(Float, nullable=False, default=DEFAULT_DAILY_LOSS_STOP_PCT)


class BridgePublisherMessage(Base):
    __tablename__ = "bridge_publisher_messages"
    __table_args__ = (
        UniqueConstraint("publisher_id", "message_id", name="uq_bridge_publisher_message"),
    )

    id = Column(Integer, primary_key=True, index=True)
    publisher_id = Column(String(128), nullable=False, index=True)
    message_id = Column(String(128), nullable=False, index=True)
    signal_id = Column(String(128), nullable=False, index=True)
    payload_json = Column(Text, nullable=False)
    delivery_count = Column(Integer, nullable=False, default=0)
    status = Column(String(16), nullable=False, default="pending")
    received_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class BridgeSignalDelivery(Base):
    __tablename__ = "bridge_signal_deliveries"
    __table_args__ = (
        UniqueConstraint("session_id", "signal_id", name="uq_bridge_delivery_session_signal"),
    )

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(String(64), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    signal_id = Column(String(128), nullable=False, index=True)
    symbol = Column(String(32), nullable=False)
    status = Column(String(24), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    sent_at = Column(DateTime, nullable=True)
    acknowledged_at = Column(DateTime, nullable=True)
    latency_ms = Column(Integer, nullable=True)


class BridgeSignalEvent(Base):
    __tablename__ = "bridge_signal_events"

    id = Column(Integer, primary_key=True, index=True)
    event_type = Column(String(32), nullable=False, index=True)
    status = Column(String(32), nullable=False, index=True)
    publisher_id = Column(String(128), nullable=True, index=True)
    message_id = Column(String(128), nullable=True, index=True)
    session_id = Column(String(64), nullable=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    signal_id = Column(String(128), nullable=False, index=True)
    order_kind = Column(String(24), nullable=False, default="")
    symbol = Column(String(32), nullable=False, default="")
    action = Column(String(8), nullable=True)
    details_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)


class LicenseIssueIn(BaseModel):
    symbols: list[str] = Field(min_length=1, max_length=100)
    symbol_mappings: dict[str, str] = Field(default_factory=dict, max_length=100)
    max_positions: int = Field(default=MAX_LICENSE_POSITIONS, ge=1, le=MAX_LICENSE_POSITIONS)


class LicenseRiskSettingsIn(BaseModel):
    risk_per_trade_pct: float = Field(gt=0, le=MAX_RISK_PER_TRADE_PCT)
    daily_loss_stop_pct: float = Field(gt=0, le=MAX_DAILY_LOSS_STOP_PCT)


class BridgeAuthResult:
    def __init__(
        self,
        *,
        ok: bool,
        reason: str = "",
        user_id: str = "",
        username: str = "",
        plan: str = "",
        license_id: int | None = None,
        max_positions: int = MAX_LICENSE_POSITIONS,
        symbol_whitelist: list[str] | None = None,
        symbol_mappings: dict[str, str] | None = None,
        risk_per_trade_pct: float = DEFAULT_RISK_PER_TRADE_PCT,
        daily_loss_stop_pct: float = DEFAULT_DAILY_LOSS_STOP_PCT,
    ) -> None:
        self.ok = ok
        self.reason = reason
        self.user_id = user_id
        self.username = username
        self.plan = plan
        self.license_id = license_id
        self.max_positions = max_positions
        self.symbol_whitelist = symbol_whitelist or []
        self.symbol_mappings = symbol_mappings or {}
        self.risk_per_trade_pct = risk_per_trade_pct
        self.daily_loss_stop_pct = daily_loss_stop_pct
        self.expires_at = ""
        self.license_key = ""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _order_audit_details(order: Any) -> dict[str, Any]:
    if order is None:
        return {}
    details: dict[str, Any] = {}
    for field_name in (
        "risk_pct",
        "entry_price",
        "sl_points",
        "tp_points",
        "sl",
        "tp",
        "volume",
        "position_ticket",
        "server_ticket",
        "new_sl",
    ):
        value = getattr(order, field_name, None)
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, (int, float)):
            if math.isfinite(float(value)):
                details[field_name] = value
        elif isinstance(value, str):
            details[field_name] = value[:128]
    close_reason = getattr(order, "close_reason", None)
    if isinstance(close_reason, str) and close_reason:
        details["close_reason"] = close_reason[:64]
    return details


def _add_signal_event(
    db: Session,
    *,
    event_type: str,
    status: str,
    signal_id: str,
    publisher_id: str | None = None,
    message_id: str | None = None,
    session_id: str | None = None,
    user_id: int | None = None,
    order: Any = None,
    order_kind: str | None = None,
    symbol: str | None = None,
    action: str | None = None,
    details: dict[str, Any] | None = None,
    created_at: datetime | None = None,
) -> None:
    event_details = _order_audit_details(order)
    event_details.update(details or {})
    db.add(BridgeSignalEvent(
        event_type=event_type[:32],
        status=status[:32],
        publisher_id=publisher_id[:128] if publisher_id else None,
        message_id=message_id[:128] if message_id else None,
        session_id=session_id[:64] if session_id else None,
        user_id=user_id,
        signal_id=str(signal_id)[:128],
        order_kind=str(
            order_kind if order_kind is not None else getattr(order, "kind", "") or ""
        )[:24],
        symbol=str(symbol if symbol is not None else getattr(order, "symbol", "") or "")[:32],
        action=str(action if action is not None else getattr(order, "action", "") or "")[:8] or None,
        details_json=json.dumps(event_details, separators=(",", ":"), allow_nan=False),
        created_at=created_at or _utcnow(),
    ))


def _prune_signal_history(db: Session, now: datetime | None = None) -> None:
    cutoff = (now or _utcnow()) - timedelta(days=SIGNAL_HISTORY_RETENTION_DAYS)
    db.query(BridgeSignalEvent).filter(
        BridgeSignalEvent.created_at < cutoff
    ).delete(synchronize_session=False)
    db.query(BridgeSignalDelivery).filter(
        BridgeSignalDelivery.created_at < cutoff
    ).delete(synchronize_session=False)


def _key_hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _new_license_key() -> str:
    return LICENSE_PREFIX + secrets.token_urlsafe(32)


def _send_license_email(user: User, key: str, symbols: list[str], action: str) -> str:
    if not settings.resend_api_key:
        logger.warning("Resend is not configured; bridge license email was not sent")
        return "not_configured"

    safe_name = html.escape(user.full_name or "Trader")
    safe_key = html.escape(key)
    safe_symbols = html.escape(", ".join(symbols))
    resend.api_key = settings.resend_api_key
    try:
        resend.Emails.send({
            "from": settings.resend_from_email,
            "to": user.email,
            "subject": f"Your GenX bridge license {action}",
            "html": f"""
                <div style="margin:0;background:#0b0f17;padding:36px 16px;font-family:Arial,sans-serif;color:#e2e8f0">
                  <div style="max-width:560px;margin:0 auto;border:1px solid #1e293b;border-radius:18px;background:#111723;overflow:hidden">
                    <div style="padding:28px 32px;border-bottom:1px solid #1e293b">
                      <p style="margin:0;color:#34d399;font-size:12px;font-weight:700;letter-spacing:2px">VORTECH MARKETS</p>
                      <h1 style="margin:12px 0 0;font-size:24px;color:#f8fafc">Your GenX bridge is ready</h1>
                    </div>
                    <div style="padding:28px 32px">
                      <p style="margin:0 0 16px">Hello {safe_name},</p>
                      <p style="margin:0 0 20px;color:#cbd5e1">A GenX operator has {html.escape(action)} your bridge license. Save this key in the GenX desktop app to connect your demo MT5 account.</p>
                      <div style="padding:16px;border:1px solid #334155;border-radius:10px;background:#0b0f17">
                        <p style="margin:0 0 8px;color:#94a3b8;font-size:11px;text-transform:uppercase;letter-spacing:1px">Your one-time license key</p>
                        <code style="display:block;overflow-wrap:anywhere;color:#6ee7b7;font-size:14px">{safe_key}</code>
                      </div>
                      <p style="margin:20px 0 8px;color:#94a3b8;font-size:12px;text-transform:uppercase;letter-spacing:1px">Allowed symbols</p>
                      <p style="margin:0;color:#cbd5e1;font-size:13px;line-height:1.6">{safe_symbols}</p>
                      <div style="margin-top:24px;padding:14px;border-radius:10px;background:#172033;color:#cbd5e1;font-size:13px;line-height:1.6">
                        Keep this key private. It is bound to your GenX account, device, and MT5 account. Trading access is demo-only; verify your broker symbol mappings before connecting.
                      </div>
                      <p style="margin:24px 0 0"><a href="https://genx.vortech.markets/dashboard" style="color:#6ee7b7;font-weight:600;text-decoration:none">Open your GenX dashboard</a></p>
                    </div>
                    <div style="padding:18px 32px;border-top:1px solid #1e293b;color:#64748b;font-size:11px">Vortech Markets · This is an automated license notice.</div>
                  </div>
                </div>
            """,
        })
    except Exception:
        logger.exception("Resend failed to deliver a bridge license email to user_id=%s", user.id)
        return "failed"
    return "sent"


def _normalized_symbols(symbols: list[str]) -> list[str]:
    result: list[str] = []
    for symbol in symbols:
        value = symbol.strip()
        if not _SYMBOL_RE.fullmatch(value):
            raise HTTPException(status_code=422, detail="Invalid symbol in allowlist")
        canonical = _ENGINE_SYMBOL_BY_CASEFOLD.get(value.casefold())
        if canonical is None:
            raise HTTPException(status_code=422, detail=f"Symbol {value!r} is not supported by the engine")
        if canonical not in result:
            result.append(canonical)
    if not result:
        raise HTTPException(status_code=422, detail="At least one allowed symbol is required")
    return result


def _normalized_symbol_mappings(
    mappings: dict[str, str],
    allowed_symbols: list[str],
) -> dict[str, str]:
    allowed_by_casefold = {symbol.casefold(): symbol for symbol in allowed_symbols}
    normalized: dict[str, str] = {}
    for canonical, broker_symbol in mappings.items():
        key = allowed_by_casefold.get(canonical.strip().casefold())
        if key is None:
            raise HTTPException(
                status_code=422,
                detail=f"Symbol mapping source {canonical.strip()!r} is not in the license allowlist",
            )
        target = broker_symbol.strip()
        if key in normalized:
            raise HTTPException(
                status_code=422,
                detail=f"Duplicate symbol mapping source {key!r}",
            )
        if not re.fullmatch(r"[A-Za-z0-9 ._#-]{1,32}", target):
            raise HTTPException(status_code=422, detail="Invalid broker symbol in mapping")
        normalized[key] = target
    return normalized


def _client_allows_symbol(client: Any, symbol: str) -> bool:
    metadata = getattr(client, "metadata", {}) or {}
    canonical = symbol.strip().upper()
    mappings = metadata.get("symbol_mappings", {})
    if isinstance(mappings, dict) and any(
        isinstance(source, str) and source.strip().upper() == canonical
        for source in mappings
    ):
        return True
    return canonical in {
        value.strip().upper()
        for value in metadata.get("symbol_whitelist", [])
        if isinstance(value, str)
    }


def _replace_symbol_mappings(
    db: Session,
    license_id: int,
    mappings: dict[str, str],
) -> None:
    db.query(BridgeLicenseSymbolMapping).filter(
        BridgeLicenseSymbolMapping.license_id == license_id
    ).delete(synchronize_session=False)
    db.add_all(
        BridgeLicenseSymbolMapping(
            license_id=license_id,
            canonical_symbol=canonical,
            broker_symbol=broker,
        )
        for canonical, broker in mappings.items()
    )


def require_bridge_operator(admin: User = Depends(require_admin)) -> User:
    if not admin.is_active or not admin.email_verified:
        raise HTTPException(status_code=403, detail="An active, verified operator account is required")
    return admin


class WebsiteBridgeAuth:
    def record_publisher_message(
        self,
        *,
        publisher_id: str,
        message_id: str,
        signal_id: str,
        payload_json: str,
        order: Any = None,
    ) -> dict[str, Any]:
        db = SessionLocal()
        try:
            row = db.query(BridgePublisherMessage).filter(
                BridgePublisherMessage.publisher_id == publisher_id,
                BridgePublisherMessage.message_id == message_id,
            ).first()
            if row is not None:
                if (
                    row.signal_id != signal_id
                    or row.payload_json != payload_json
                ):
                    raise ValueError("publisher message_id was reused with a different payload")
                _add_signal_event(
                    db,
                    event_type="publisher_replay",
                    status=row.status,
                    publisher_id=publisher_id,
                    message_id=message_id,
                    signal_id=row.signal_id,
                    order=order,
                    details={"delivery_count": row.delivery_count},
                )
                _prune_signal_history(db)
                db.commit()
                return {
                    "duplicate": True,
                    "completed": row.status == "completed",
                    "signal_id": row.signal_id,
                    "delivery_count": row.delivery_count,
                }
            row = BridgePublisherMessage(
                publisher_id=publisher_id,
                message_id=message_id,
                signal_id=signal_id,
                payload_json=payload_json,
                delivery_count=0,
                status="pending",
                received_at=_utcnow(),
            )
            db.add(row)
            _add_signal_event(
                db,
                event_type="publisher_received",
                status="received",
                publisher_id=publisher_id,
                message_id=message_id,
                signal_id=signal_id,
                order=order,
            )
            _prune_signal_history(db)
            db.commit()
            db.refresh(row)
            return {
                "duplicate": False,
                "completed": False,
                "signal_id": row.signal_id,
                "delivery_count": 0,
            }
        finally:
            db.close()

    def complete_publisher_message(
        self,
        *,
        publisher_id: str,
        message_id: str,
        delivery_count: int,
        order: Any = None,
    ) -> None:
        db = SessionLocal()
        try:
            updated = db.query(BridgePublisherMessage).filter(
                BridgePublisherMessage.publisher_id == publisher_id,
                BridgePublisherMessage.message_id == message_id,
            ).update(
                {
                    BridgePublisherMessage.delivery_count: delivery_count,
                    BridgePublisherMessage.status: "completed",
                },
                synchronize_session=False,
            )
            if updated != 1:
                raise RuntimeError("publisher message was not persisted before completion")
            message = db.query(BridgePublisherMessage).filter(
                BridgePublisherMessage.publisher_id == publisher_id,
                BridgePublisherMessage.message_id == message_id,
            ).first()
            client_events = db.query(
                BridgeSignalEvent.session_id,
                BridgeSignalEvent.status,
            ).filter(
                BridgeSignalEvent.event_type == "client_delivery",
                BridgeSignalEvent.signal_id == (
                    message.signal_id if message is not None else message_id
                ),
            ).order_by(BridgeSignalEvent.id.asc()).all()
            latest_status_by_session = {
                session_id: status for session_id, status in client_events
            }
            outcome_counts = {
                status: list(latest_status_by_session.values()).count(status)
                for status in set(latest_status_by_session.values())
            }
            if outcome_counts.get("sent", 0):
                fanout_status = "distributed"
            elif outcome_counts.get("send_error", 0):
                fanout_status = "delivery_error"
            elif outcome_counts.get("symbol_denied", 0):
                fanout_status = "no_authorized_recipients"
            elif delivery_count:
                fanout_status = "fanout_attempted"
            else:
                fanout_status = "no_recipients"
            _add_signal_event(
                db,
                event_type="fanout_completed",
                status=fanout_status,
                publisher_id=publisher_id,
                message_id=message_id,
                signal_id=message.signal_id if message is not None else message_id,
                order=order,
                details={
                    "recipient_count": len(latest_status_by_session),
                    "attempted_recipients": delivery_count,
                    "sent_count": outcome_counts.get("sent", 0),
                    "send_error_count": outcome_counts.get("send_error", 0),
                    "symbol_denied_count": outcome_counts.get("symbol_denied", 0),
                },
            )
            _prune_signal_history(db)
            db.commit()
        finally:
            db.close()

    def record_publisher_failure(
        self,
        *,
        publisher_id: str,
        message_id: str,
        signal_id: str,
        order: Any,
        status: str,
        reason: str,
    ) -> None:
        db = SessionLocal()
        try:
            _add_signal_event(
                db,
                event_type="publisher_error",
                status=status,
                publisher_id=publisher_id,
                message_id=message_id,
                signal_id=signal_id,
                order=order,
                details={"reason": reason[:256]},
            )
            _prune_signal_history(db)
            db.commit()
        finally:
            db.close()

    def authenticate(
        self,
        username: str,
        sha256_password: str,
        license_key: str,
        hw_fingerprint: str,
    ) -> BridgeAuthResult:
        del username, sha256_password
        if not license_key.startswith(LICENSE_PREFIX) or len(license_key) > 256:
            return BridgeAuthResult(ok=False, reason="license_invalid")

        db = SessionLocal()
        try:
            license_row = db.query(BridgeLicense).filter(
                BridgeLicense.key_hash == _key_hash(license_key)
            ).first()
            if license_row is None or license_row.status != "active":
                return BridgeAuthResult(ok=False, reason="license_invalid")
            user = db.query(User).filter(User.id == license_row.user_id).first()
            if user is None or not user.is_active:
                return BridgeAuthResult(ok=False, reason="user_disabled")
            if not user.email_verified:
                return BridgeAuthResult(ok=False, reason="user_not_verified")

            plan = db.query(Plan).filter(Plan.id == user.plan_id).first() if user.plan_id else None
            symbol_whitelist = json.loads(license_row.symbols_json)
            symbol_mappings = {symbol: symbol for symbol in symbol_whitelist}
            symbol_mappings.update({
                row.canonical_symbol: row.broker_symbol
                for row in db.query(BridgeLicenseSymbolMapping).filter(
                    BridgeLicenseSymbolMapping.license_id == license_row.id
                ).all()
            })
            risk_settings = db.query(BridgeLicenseRiskSettings).filter(
                BridgeLicenseRiskSettings.license_id == license_row.id
            ).first()
            return BridgeAuthResult(
                ok=True,
                user_id=str(user.id),
                username=user.email,
                plan=plan.code if plan and plan.code else "default",
                license_id=license_row.id,
                max_positions=min(license_row.max_positions, MAX_LICENSE_POSITIONS),
                symbol_whitelist=symbol_whitelist,
                symbol_mappings=symbol_mappings,
                risk_per_trade_pct=(
                    risk_settings.risk_per_trade_pct
                    if risk_settings
                    else DEFAULT_RISK_PER_TRADE_PCT
                ),
                daily_loss_stop_pct=(
                    risk_settings.daily_loss_stop_pct
                    if risk_settings
                    else DEFAULT_DAILY_LOSS_STOP_PCT
                ),
            )
        finally:
            db.close()

    def bind_session(
        self,
        *,
        result: BridgeAuthResult,
        license_key: str,
        hw_fingerprint: str,
        mt5_account: int,
        mt5_server: str,
    ) -> BridgeAuthResult:
        if not _FINGERPRINT_RE.fullmatch(hw_fingerprint or ""):
            return BridgeAuthResult(ok=False, reason="device_fingerprint_invalid")
        try:
            account_login = int(mt5_account)
        except (TypeError, ValueError):
            return BridgeAuthResult(ok=False, reason="account_binding_invalid")
        if account_login <= 0:
            return BridgeAuthResult(ok=False, reason="account_binding_invalid")

        device_hash = _key_hash(hw_fingerprint.lower())
        normalized_server = (mt5_server or "").strip().casefold()
        account_hash = _key_hash(f"{normalized_server}|{account_login}")
        db = SessionLocal()
        try:
            license_row = db.query(BridgeLicense).filter(
                BridgeLicense.id == result.license_id,
                BridgeLicense.user_id == int(result.user_id),
                BridgeLicense.key_hash == _key_hash(license_key),
                BridgeLicense.status == "active",
            ).first()
            if license_row is None:
                return BridgeAuthResult(ok=False, reason="license_invalid")
            user = db.query(User).filter(User.id == license_row.user_id).first()
            if user is None or not user.is_active:
                return BridgeAuthResult(ok=False, reason="user_disabled")
            if not user.email_verified:
                return BridgeAuthResult(ok=False, reason="user_not_verified")

            updates: dict[Any, Any] = {}
            conditions = [BridgeLicense.id == license_row.id, BridgeLicense.status == "active"]
            if license_row.device_binding_hash is None:
                conditions.append(BridgeLicense.device_binding_hash.is_(None))
                updates[BridgeLicense.device_binding_hash] = device_hash
            if license_row.account_binding_hash is None:
                conditions.append(BridgeLicense.account_binding_hash.is_(None))
                updates[BridgeLicense.account_binding_hash] = account_hash

            if updates:
                db.query(BridgeLicense).filter(*conditions).update(
                    updates, synchronize_session=False
                )
                db.commit()
                db.refresh(license_row)

            if license_row.device_binding_hash != device_hash:
                return BridgeAuthResult(ok=False, reason="device_mismatch")
            if license_row.account_binding_hash != account_hash:
                return BridgeAuthResult(ok=False, reason="account_mismatch")
            return result
        finally:
            db.close()

    def record_delivery(self, client: Any, msg: Any, status: str, order: Any = None) -> None:
        user_id = int(client.client_id)
        signal_id = str(msg.id)[:128]
        symbol = str(getattr(order, "symbol", getattr(msg, "symbol", "")))[:32]
        now = _utcnow()
        db = SessionLocal()
        try:
            row = db.query(BridgeSignalDelivery).filter(
                BridgeSignalDelivery.session_id == client.session_id,
                BridgeSignalDelivery.signal_id == signal_id,
            ).first()
            if row is None:
                row = BridgeSignalDelivery(
                    session_id=client.session_id,
                    user_id=user_id,
                    signal_id=signal_id,
                    symbol=symbol,
                    status=status,
                    created_at=now,
                    sent_at=now if status == "sent" else None,
                )
                db.add(row)
            else:
                row.status = status
                row.sent_at = now if status == "sent" else None
            action = getattr(msg, "action", None)
            _add_signal_event(
                db,
                event_type="client_delivery",
                status=status,
                signal_id=signal_id,
                session_id=client.session_id,
                user_id=user_id,
                order=order,
                symbol=symbol,
                action=getattr(action, "value", action),
                details={
                    "client_symbol": str(getattr(msg, "symbol", symbol) or "")[:32],
                    "client_tier": str(getattr(client, "tier", "") or "")[:64],
                },
                created_at=now,
            )
            _prune_signal_history(db, now)
            db.commit()
        finally:
            db.close()

    def record_ack(
        self,
        *,
        session_id: str,
        user_id: str,
        signal_id: str,
        status: str,
        ticket: int | None = None,
        price: float | None = None,
        volume: float | None = None,
        new_sl: float | None = None,
        reason: str | None = None,
    ) -> None:
        db = SessionLocal()
        try:
            row = db.query(BridgeSignalDelivery).filter(
                BridgeSignalDelivery.session_id == session_id,
                BridgeSignalDelivery.user_id == int(user_id),
                BridgeSignalDelivery.signal_id == signal_id[:128],
            ).first()
            now = _utcnow()
            if row is not None:
                row.status = status[:24]
                row.acknowledged_at = now
                row.latency_ms = max(0, int((now - row.sent_at).total_seconds() * 1000)) if row.sent_at else None
            delivery_event = db.query(BridgeSignalEvent).filter(
                BridgeSignalEvent.event_type == "client_delivery",
                BridgeSignalEvent.session_id == session_id,
                BridgeSignalEvent.signal_id == signal_id[:128],
            ).order_by(BridgeSignalEvent.id.desc()).first()
            details: dict[str, Any] = {}
            if ticket is not None:
                details["client_ticket"] = int(ticket)
            for name, value in (("fill_price", price), ("fill_volume", volume), ("new_sl", new_sl)):
                if value is not None and math.isfinite(float(value)):
                    details[name] = float(value)
            if reason:
                details["reason"] = str(reason)[:512]
            _add_signal_event(
                db,
                event_type="client_ack",
                status=status,
                signal_id=signal_id,
                session_id=session_id,
                user_id=int(user_id),
                order_kind=delivery_event.order_kind if delivery_event else None,
                symbol=row.symbol if row is not None else (
                    delivery_event.symbol if delivery_event else None
                ),
                action=delivery_event.action if delivery_event else None,
                details=details,
                created_at=now,
            )
            _prune_signal_history(db, now)
            db.commit()
        finally:
            db.close()

    def record_client_exit(
        self,
        *,
        session_id: str,
        user_id: str,
        signal_id: str,
        master_ticket: int,
        ticket: int,
        symbol: str,
        action: str,
        volume: float,
        price: float,
        profit: float,
        commission: float,
        swap: float,
        reason: str,
        occurred_at: str,
    ) -> None:
        db = SessionLocal()
        try:
            occurred = datetime.fromisoformat(occurred_at.replace("Z", "+00:00"))
            if occurred.tzinfo is None:
                occurred = occurred.replace(tzinfo=timezone.utc)
            occurred = occurred.astimezone(timezone.utc).replace(tzinfo=None)
            now = _utcnow()
            if occurred < now - timedelta(days=SIGNAL_HISTORY_RETENTION_DAYS):
                _prune_signal_history(db, now)
                db.commit()
                return
            user_id_int = int(user_id)
            existing = db.query(BridgeSignalEvent.id).filter(
                BridgeSignalEvent.event_type == "client_exit",
                BridgeSignalEvent.user_id == user_id_int,
                BridgeSignalEvent.signal_id == signal_id[:128],
            ).first()
            if existing is None:
                _add_signal_event(
                    db,
                    event_type="client_exit",
                    status="closed",
                    signal_id=signal_id,
                    session_id=session_id,
                    user_id=user_id_int,
                    order_kind="close",
                    symbol=symbol,
                    action=action,
                    details={
                        "master_ticket": master_ticket,
                        "client_ticket": ticket,
                        "volume": volume,
                        "exit_price": price,
                        "profit": profit,
                        "commission": commission,
                        "swap": swap,
                        "close_reason": reason,
                        "occurred_at": occurred.isoformat(),
                    },
                    created_at=occurred,
                )
            _prune_signal_history(db, now)
            db.commit()
        finally:
            db.close()

    def session_is_active(self, user_id: str, license_id: int | None) -> bool:
        if license_id is None:
            return False
        db = SessionLocal()
        try:
            license_row = db.query(BridgeLicense).filter(
                BridgeLicense.id == license_id,
                BridgeLicense.user_id == int(user_id),
                BridgeLicense.status == "active",
            ).first()
            user = db.query(User).filter(User.id == int(user_id)).first()
            return bool(license_row and user and user.is_active and user.email_verified)
        finally:
            db.close()


def _get_stack(request: Request) -> Any:
    stack = getattr(request.app.state, "bridge_stack", None)
    if stack is None:
        raise HTTPException(status_code=503, detail="Bridge runtime is not ready")
    return stack


def _audit(db: Session, actor_id: int, user_id: int, action: str, detail: str) -> None:
    db.add(AuditLog(
        user_id=user_id,
        actor_id=actor_id,
        action=action,
        detail=detail,
        created_at=_utcnow(),
    ))


def ensure_bridge_publisher_schema(engine: Any) -> None:
    inspector = sqlalchemy_inspect(engine)
    if "bridge_publisher_messages" not in inspector.get_table_names():
        return
    columns = {
        column["name"]
        for column in inspector.get_columns("bridge_publisher_messages")
    }
    if "status" in columns:
        return
    with engine.begin() as connection:
        connection.execute(text(
            "ALTER TABLE bridge_publisher_messages "
            "ADD COLUMN status VARCHAR(16) NOT NULL DEFAULT 'pending'"
        ))


async def _close_user_sessions(stack: Any, user_id: int) -> int:
    session_ids = [
        session.session_id for session in stack.registry.all_sessions()
        if str((session.metadata or {}).get("user_id")) == str(user_id)
    ]
    for session_id in session_ids:
        await stack.server.disconnect(session_id)
    return len(session_ids)


@ws_router.get("/api/bridge/status")
def client_bridge_status(
    request: Request,
    user: User = Depends(require_active),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    license_row = db.query(BridgeLicense).filter(
        BridgeLicense.user_id == user.id
    ).first()
    risk_settings = (
        db.query(BridgeLicenseRiskSettings)
        .filter(BridgeLicenseRiskSettings.license_id == license_row.id)
        .first()
        if license_row
        else None
    )
    stack = getattr(request.app.state, "bridge_stack", None)
    sessions = [
        session for session in (stack.registry.all_sessions() if stack else [])
        if str(session.client_id) == str(user.id)
    ]
    session = max(
        sessions,
        key=lambda item: (
            (item.metadata or {}).get("last_heartbeat")
            or (item.metadata or {}).get("connected_at")
            or ""
        ),
        default=None,
    )
    metadata = (session.metadata or {}) if session else {}
    account_data = metadata.get("account") or {}
    account = None
    if session and metadata.get("mt5_account") is not None:
        account = {
            "login": int(metadata["mt5_account"]),
            "server": str(metadata.get("mt5_server") or ""),
            "currency": account_data.get("currency", metadata.get("currency")),
            "balance": account_data.get("balance", metadata.get("balance")),
            "equity": account_data.get("equity", metadata.get("equity")),
            "marginFree": account_data.get("margin_free", metadata.get("margin_free")),
            "marginLevel": account_data.get("margin_level"),
            "openPositions": account_data.get("open_positions"),
            "connected": bool(metadata.get("mt5_connected", False)),
            "tradeAllowed": metadata.get("trade_allowed"),
            "isDemo": metadata.get("is_demo"),
            "positions": [],
            "updatedAt": str(
                metadata.get("last_heartbeat")
                or metadata.get("connected_at")
                or ""
            ),
        }

    return {
        "available": bool(license_row and license_row.status == "active"),
        "connected": session is not None,
        "authenticated": session is not None,
        "configured": bool(metadata.get("configured", False)),
        "autoTrading": metadata.get("auto_trading"),
        "autoTradingBlocked": metadata.get("auto_trading_blocked"),
        "account": account,
        "risk": {
            "riskPerTradeCapPct": (
                risk_settings.risk_per_trade_pct
                if risk_settings
                else DEFAULT_RISK_PER_TRADE_PCT
            ),
            "maxOpenPositions": (
                license_row.max_positions if license_row else MAX_LICENSE_POSITIONS
            ),
            "dailyLossStopPct": (
                risk_settings.daily_loss_stop_pct
                if risk_settings
                else DEFAULT_DAILY_LOSS_STOP_PCT
            ),
            "symbolPolicy": (
                "Authenticated bridge allowlist"
                if session and metadata.get("configured")
                else "Waiting for authenticated bridge allowlist"
            ),
        },
    }


@router.get("/overview")
def operator_overview(
    request: Request,
    _: User = Depends(require_bridge_operator),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stack = _get_stack(request)
    _prune_signal_history(db)
    db.commit()
    users = db.query(User).order_by(User.id.asc()).limit(500).all()
    user_by_id = {str(user.id): user for user in users}
    sessions = []
    for session in stack.registry.all_sessions():
        metadata = session.metadata or {}
        user = user_by_id.get(str(metadata.get("user_id")))
        sessions.append({
            "session_id": session.session_id,
            "user_id": int(metadata.get("user_id")) if metadata.get("user_id") else None,
            "email": user.email if user else "",
            "plan": metadata.get("plan", ""),
            "tier": session.tier,
            "connected_at": metadata.get("connected_at"),
            "last_heartbeat": metadata.get("last_heartbeat"),
            "mt5_connected": bool(metadata.get("mt5_connected", False)),
            "mt5_account": metadata.get("mt5_account"),
            "mt5_server": metadata.get("mt5_server"),
            "auto_trading": metadata.get("auto_trading"),
        })

    rows = (
        db.query(BridgeSignalDelivery, User.email)
        .join(User, User.id == BridgeSignalDelivery.user_id)
        .order_by(BridgeSignalDelivery.created_at.desc())
        .limit(100)
        .all()
    )
    deliveries = [{
        "user_id": event.user_id,
        "email": email,
        "session_id": event.session_id,
        "signal_id": event.signal_id,
        "symbol": event.symbol,
        "status": event.status,
        "created_at": event.created_at.isoformat() if event.created_at else None,
        "sent_at": event.sent_at.isoformat() if event.sent_at else None,
        "acknowledged_at": event.acknowledged_at.isoformat() if event.acknowledged_at else None,
        "latency_ms": event.latency_ms,
    } for event, email in rows]

    return {
        "engine_configured": stack.endpoint is not None,
        "engine_connected": bool(getattr(request.app.state, "engine_connected", False)),
        "sessions": sessions,
        "deliveries": deliveries,
    }


@router.get("/events")
def operator_events(
    _: User = Depends(require_bridge_operator),
    db: Session = Depends(get_db),
    limit: int = Query(default=100, ge=1, le=500),
    before_id: int | None = Query(default=None, gt=0),
) -> dict[str, Any]:
    now = _utcnow()
    _prune_signal_history(db, now)
    db.commit()
    query = (
        db.query(BridgeSignalEvent, User.email)
        .outerjoin(User, User.id == BridgeSignalEvent.user_id)
        .filter(
            BridgeSignalEvent.created_at
            >= now - timedelta(days=SIGNAL_HISTORY_RETENTION_DAYS)
        )
    )
    if before_id is not None:
        query = query.filter(BridgeSignalEvent.id < before_id)
    rows = query.order_by(BridgeSignalEvent.id.desc()).limit(limit + 1).all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    events = [{
        "id": event.id,
        "event_type": event.event_type,
        "status": event.status,
        "publisher_id": event.publisher_id,
        "message_id": event.message_id,
        "session_id": event.session_id,
        "user_id": event.user_id,
        "email": email or "",
        "signal_id": event.signal_id,
        "order_kind": event.order_kind,
        "symbol": event.symbol,
        "action": event.action,
        "details": json.loads(event.details_json),
        "created_at": event.created_at.isoformat() if event.created_at else None,
    } for event, email in rows]
    return {
        "events": events,
        "has_more": has_more,
        "next_before_id": events[-1]["id"] if has_more and events else None,
    }


@router.get("/users")
def operator_users(
    _: User = Depends(require_bridge_operator),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    licenses = {
        row.user_id: row for row in db.query(BridgeLicense).all()
    }
    symbol_mappings: dict[int, dict[str, str]] = {}
    for mapping in db.query(BridgeLicenseSymbolMapping).all():
        symbol_mappings.setdefault(mapping.license_id, {})[
            mapping.canonical_symbol
        ] = mapping.broker_symbol
    risk_settings = {
        row.license_id: row
        for row in db.query(BridgeLicenseRiskSettings).all()
    }
    users = db.query(User).order_by(User.id.asc()).limit(500).all()
    return [{
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name or "",
        "email_verified": bool(user.email_verified),
        "is_active": bool(user.is_active),
        "license": ({
            "id": licenses[user.id].id,
            "status": licenses[user.id].status,
            "symbols": json.loads(licenses[user.id].symbols_json),
            "symbol_mappings": symbol_mappings.get(licenses[user.id].id, {}),
            "max_positions": licenses[user.id].max_positions,
            "risk_per_trade_pct": risk_settings.get(
                licenses[user.id].id
            ).risk_per_trade_pct if licenses[user.id].id in risk_settings else DEFAULT_RISK_PER_TRADE_PCT,
            "daily_loss_stop_pct": risk_settings.get(
                licenses[user.id].id
            ).daily_loss_stop_pct if licenses[user.id].id in risk_settings else DEFAULT_DAILY_LOSS_STOP_PCT,
            "device_bound": bool(licenses[user.id].device_binding_hash),
            "account_bound": bool(licenses[user.id].account_binding_hash),
            "issued_at": licenses[user.id].issued_at.isoformat(),
        } if user.id in licenses else None),
    } for user in users]


@router.get("/symbols")
def engine_symbols(_: User = Depends(require_bridge_operator)) -> list[str]:
    return ENGINE_SUPPORTED_SYMBOLS


@router.post("/licenses/{license_id}/risk")
async def update_license_risk_settings(
    license_id: int,
    payload: LicenseRiskSettingsIn,
    request: Request,
    admin: User = Depends(require_bridge_operator),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stack = _get_stack(request)
    license_row = db.query(BridgeLicense).filter(
        BridgeLicense.id == license_id
    ).first()
    if license_row is None:
        raise HTTPException(status_code=404, detail="Bridge license not found")

    settings_row = db.query(BridgeLicenseRiskSettings).filter(
        BridgeLicenseRiskSettings.license_id == license_id
    ).first()
    if settings_row is None:
        settings_row = BridgeLicenseRiskSettings(license_id=license_id)
        db.add(settings_row)
    settings_row.risk_per_trade_pct = payload.risk_per_trade_pct
    settings_row.daily_loss_stop_pct = payload.daily_loss_stop_pct
    _audit(
        db,
        admin.id,
        license_row.user_id,
        "bridge.license.risk_updated",
        (
            f"license_id={license_id}; "
            f"risk_per_trade_pct={payload.risk_per_trade_pct}; "
            f"daily_loss_stop_pct={payload.daily_loss_stop_pct}"
        ),
    )
    db.commit()
    disconnected_sessions = await _close_user_sessions(stack, license_row.user_id)
    return {
        "license_id": license_id,
        "risk_per_trade_pct": settings_row.risk_per_trade_pct,
        "daily_loss_stop_pct": settings_row.daily_loss_stop_pct,
        "disconnected_sessions": disconnected_sessions,
    }


@router.post("/users/{user_id}/license")
def issue_user_license(
    user_id: int,
    payload: LicenseIssueIn,
    admin: User = Depends(require_bridge_operator),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if not user.is_active or not user.email_verified:
        raise HTTPException(status_code=409, detail="Only active, verified users may receive a bridge license")

    symbols = _normalized_symbols(payload.symbols)
    symbol_mappings = _normalized_symbol_mappings(payload.symbol_mappings, symbols)
    key = _new_license_key()
    row = db.query(BridgeLicense).filter(BridgeLicense.user_id == user_id).first()
    if row and row.status == "active":
        raise HTTPException(status_code=409, detail="User already has an active bridge license")

    now = _utcnow()
    if row is None:
        row = BridgeLicense(
            user_id=user_id,
            key_hash=_key_hash(key),
            status="active",
            symbols_json=json.dumps(symbols),
            max_positions=payload.max_positions,
            issued_by=admin.id,
            issued_at=now,
            updated_at=now,
        )
        db.add(row)
    else:
        row.key_hash = _key_hash(key)
        row.status = "active"
        row.symbols_json = json.dumps(symbols)
        row.max_positions = payload.max_positions
        row.device_binding_hash = None
        row.account_binding_hash = None
        row.issued_by = admin.id
        row.issued_at = now
        row.updated_at = now
        row.revoked_at = None
    try:
        db.flush()
        _replace_symbol_mappings(db, row.id, symbol_mappings)
        _audit(db, admin.id, user_id, "bridge.license.issued", f"license_id={row.id}")
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="User already has a bridge license")
    db.refresh(row)
    email_status = _send_license_email(user, key, symbols, "issued")
    return {
        "license_id": row.id,
        "user_id": user_id,
        "license_key": key,
        "status": row.status,
        "issued_at": row.issued_at.isoformat(),
        "email_status": email_status,
    }


@router.post("/licenses/{license_id}/rotate")
async def rotate_license(
    license_id: int,
    request: Request,
    admin: User = Depends(require_bridge_operator),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    row = db.query(BridgeLicense).filter(BridgeLicense.id == license_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Bridge license not found")
    if row.status != "active":
        raise HTTPException(status_code=409, detail="Only an active bridge license can be rotated")
    key = _new_license_key()
    row.key_hash = _key_hash(key)
    row.issued_by = admin.id
    row.issued_at = _utcnow()
    row.updated_at = row.issued_at
    _audit(db, admin.id, row.user_id, "bridge.license.rotated", f"license_id={row.id}")
    db.commit()
    user = db.query(User).filter(User.id == row.user_id).first()
    email_status = _send_license_email(
        user,
        key,
        json.loads(row.symbols_json),
        "rotated",
    ) if user is not None else "failed"
    disconnected = await _close_user_sessions(_get_stack(request), row.user_id)
    return {
        "license_id": row.id,
        "license_key": key,
        "status": "active",
        "issued_at": row.issued_at.isoformat(),
        "email_status": email_status,
        "disconnected_sessions": disconnected,
    }


async def _change_license_status(
    request: Request,
    license_id: int,
    status_value: str,
    admin: User,
    db: Session,
) -> dict[str, Any]:
    row = db.query(BridgeLicense).filter(BridgeLicense.id == license_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Bridge license not found")
    row.status = status_value
    row.updated_at = _utcnow()
    row.revoked_at = row.updated_at if status_value == "revoked" else None
    _audit(db, admin.id, row.user_id, f"bridge.license.{status_value}", f"license_id={row.id}")
    db.commit()
    disconnected = await _close_user_sessions(_get_stack(request), row.user_id)
    return {"license_id": row.id, "status": row.status, "disconnected_sessions": disconnected}


@router.post("/licenses/{license_id}/revoke")
async def revoke_license(
    license_id: int,
    request: Request,
    admin: User = Depends(require_bridge_operator),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return await _change_license_status(request, license_id, "revoked", admin, db)


@router.post("/licenses/{license_id}/suspend")
async def suspend_license(
    license_id: int,
    request: Request,
    admin: User = Depends(require_bridge_operator),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return await _change_license_status(request, license_id, "suspended", admin, db)


@router.post("/clients/{session_id}/disconnect")
async def disconnect_client(
    session_id: str,
    request: Request,
    _: User = Depends(require_bridge_operator),
) -> dict[str, Any]:
    stack = _get_stack(request)
    if stack.registry.get(session_id) is None:
        raise HTTPException(status_code=404, detail="Connected bridge session not found")
    await stack.server.disconnect(session_id)
    return {"session_id": session_id, "disconnected": True}


class _StarletteTransport:
    def __init__(self, websocket: WebSocket) -> None:
        self.websocket = websocket

    async def send_raw(self, text: str) -> None:
        await self.websocket.send_text(text)

    async def close(self) -> None:
        await self.websocket.close()


async def _process_publisher_order(
    websocket: WebSocket,
    stack: Any,
    auth: WebsiteBridgeAuth,
    publisher_id: str,
    message: Any,
    raw: str,
) -> None:
    from genx.protocol_engine import (
        EngineSignalAckMsg,
        EngineSignalNackMsg,
        dumps,
    )

    try:
        persisted = auth.record_publisher_message(
            publisher_id=publisher_id,
            message_id=message.message_id,
            signal_id=str(message.order.id),
            payload_json=raw,
            order=message.order,
        )
    except ValueError as exc:
        try:
            auth.record_publisher_failure(
                publisher_id=publisher_id,
                message_id=message.message_id,
                signal_id=str(message.order.id),
                order=message.order,
                status="rejected",
                reason=str(exc),
            )
        except Exception:
            logger.exception("publisher rejection event recording failed")
        await websocket.send_text(dumps(EngineSignalNackMsg(
            message_id=message.message_id,
            reason=str(exc),
            retriable=False,
        )))
        return
    except Exception as exc:
        logger.exception("publisher message persistence failed")
        await websocket.send_text(dumps(EngineSignalNackMsg(
            message_id=message.message_id,
            reason=f"publisher persistence failed: {type(exc).__name__}",
            retriable=True,
        )))
        return

    if persisted["completed"]:
        await websocket.send_text(dumps(EngineSignalAckMsg(
            message_id=message.message_id,
            signal_id=persisted["signal_id"],
            delivery_count=int(persisted["delivery_count"]),
        )))
        return

    try:
        delivery_count = await stack.consumer._dispatch_order(
            message.order,
            strict_delivery=True,
        )
        auth.complete_publisher_message(
            publisher_id=publisher_id,
            message_id=message.message_id,
            delivery_count=delivery_count,
            order=message.order,
        )
    except Exception as exc:
        logger.exception("publisher signal fanout or delivery commit failed")
        try:
            auth.record_publisher_failure(
                publisher_id=publisher_id,
                message_id=message.message_id,
                signal_id=str(message.order.id),
                order=message.order,
                status="retryable_error",
                reason=f"{type(exc).__name__}: {exc}",
            )
        except Exception:
            logger.exception("publisher fanout failure event recording failed")
        await websocket.send_text(dumps(EngineSignalNackMsg(
            message_id=message.message_id,
            reason=f"fanout or delivery commit failed: {type(exc).__name__}",
            retriable=True,
        )))
        return

    await websocket.send_text(dumps(EngineSignalAckMsg(
        message_id=message.message_id,
        signal_id=str(message.order.id),
        delivery_count=delivery_count,
    )))


@ws_router.websocket("/bridge/")
async def bridge_websocket(websocket: WebSocket) -> None:
    stack = getattr(websocket.app.state, "bridge_stack", None)
    if stack is None:
        await websocket.close(code=1013)
        return
    await websocket.accept()
    session_id = stack.server.accept(transport=_StarletteTransport(websocket))
    try:
        while True:
            raw = await websocket.receive_text()
            await stack.server.handle_frame(session_id, raw)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.warning("bridge websocket failed session=%s (%s)", session_id, type(exc).__name__)
    finally:
        await stack.server.disconnect(session_id)


@ws_router.websocket("/ws/engine")
async def engine_websocket(websocket: WebSocket) -> None:
    stack = getattr(websocket.app.state, "bridge_stack", None)
    endpoint = stack.endpoint if stack is not None else None
    if endpoint is None:
        await websocket.close(code=1013)
        return
    token = endpoint.token_from_headers(websocket.headers)
    if not endpoint.authorize(token):
        await websocket.close(code=4401)
        return

    await websocket.accept()
    websocket.app.state.engine_connections = getattr(websocket.app.state, "engine_connections", 0) + 1
    websocket.app.state.engine_connected = True
    try:
        while True:
            raw = await websocket.receive_text()
            from genx.protocol_engine import (
                EngineOrderMsg,
                EngineSignalAckMsg,
                EngineSignalNackMsg,
                dumps,
                parse_engine_message,
            )

            try:
                message = parse_engine_message(raw)
            except Exception as exc:
                await websocket.send_text(dumps(EngineSignalNackMsg(
                    message_id="",
                    reason=f"invalid engine frame: {exc}",
                    retriable=False,
                )))
                continue

            if isinstance(message, EngineOrderMsg):
                publisher_id = str(
                    endpoint.hello_sink.get("operator_id", "")
                    or "default-publisher"
                )
                auth = getattr(websocket.app.state, "bridge_auth", None)
                publisher_lock = getattr(
                    websocket.app.state, "publisher_message_lock", None
                )
                if auth is None or publisher_lock is None:
                    await websocket.send_text(dumps(EngineSignalNackMsg(
                        message_id=message.message_id,
                        reason="durable publisher persistence is unavailable",
                        retriable=True,
                    )))
                    continue

                async with publisher_lock:
                    await _process_publisher_order(
                        websocket,
                        stack,
                        auth,
                        publisher_id,
                        message,
                        raw,
                    )
            else:
                await endpoint.handle_frame(raw)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.warning("engine websocket failed (%s)", type(exc).__name__)
    finally:
        websocket.app.state.engine_connections = max(
            0, getattr(websocket.app.state, "engine_connections", 1) - 1
        )
        websocket.app.state.engine_connected = websocket.app.state.engine_connections > 0
        endpoint.handle_close()
        try:
            await websocket.close()
        except Exception:
            pass


async def _reap_invalid_sessions(app: Any, auth: WebsiteBridgeAuth) -> None:
    while True:
        await asyncio.sleep(10)
        stack = getattr(app.state, "bridge_stack", None)
        if stack is None:
            continue
        for session in stack.registry.all_sessions():
            metadata = session.metadata or {}
            try:
                active = auth.session_is_active(
                    str(metadata.get("user_id", "")),
                    metadata.get("license_id"),
                )
            except Exception as exc:
                logger.error("bridge session validation failed (%s)", type(exc).__name__)
                active = False
            if not active:
                await stack.server.disconnect(session.session_id)


def start_bridge_runtime(app: Any) -> None:
    source_parent = Path(__file__).resolve().parents[3]
    if str(source_parent) not in sys.path:
        sys.path.insert(0, str(source_parent))

    from genx.bridge.run_all import build_stack
    from genx.signal_bus import BUS

    auth = WebsiteBridgeAuth()
    stack = build_stack(
        auth=auth,
        bus=BUS,
        engine_auth_token=os.environ.get("GENX_ENGINE_TOKEN", ""),
    )
    stack.consumer.on_delivery = auth.record_delivery
    stack.consumer.start()
    app.state.bridge_auth = auth
    app.state.bridge_stack = stack
    app.state.engine_connections = 0
    app.state.engine_connected = False
    app.state.publisher_message_lock = asyncio.Lock()
    app.state.bridge_reaper = asyncio.create_task(_reap_invalid_sessions(app, auth))


async def stop_bridge_runtime(app: Any) -> None:
    reaper = getattr(app.state, "bridge_reaper", None)
    if reaper is not None:
        reaper.cancel()
        try:
            await reaper
        except asyncio.CancelledError:
            pass
    stack = getattr(app.state, "bridge_stack", None)
    if stack is None:
        return
    for session in stack.registry.all_sessions():
        await stack.server.disconnect(session.session_id)
    await stack.consumer.stop()
    app.state.bridge_stack = None

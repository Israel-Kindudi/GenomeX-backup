from __future__ import annotations

import asyncio
import html
import json
import logging
import threading
import time
from datetime import date, datetime, time, timedelta, timezone
from json import JSONDecodeError
from typing import Any
from urllib.parse import quote

import resend
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel, ValidationError
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .auth import get_current_user, require_admin
from .config import settings
from .database import SessionLocal, get_db
from .models import (
    NewsletterDailyRun,
    NewsletterDelivery,
    NewsletterPreference,
    User,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/newsletter", tags=["newsletter"])
_serializer = URLSafeTimedSerializer(settings.jwt_secret, salt="genx-newsletter-unsubscribe-v1")
_scheduler_task: asyncio.Task | None = None
_campaign_lock = threading.Lock()

MAX_ATTEMPTS = 5
DISPATCH_BATCH_SIZE = 50
STALE_SENDING_AFTER = timedelta(minutes=10)


class PreferenceUpdate(BaseModel):
    opted_in: bool


class UnsubscribeRequest(BaseModel):
    token: str


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _get_preference(db: Session, user_id: int) -> NewsletterPreference | None:
    return db.query(NewsletterPreference).filter(
        NewsletterPreference.user_id == user_id
    ).first()


def set_newsletter_preference(
    db: Session,
    user: User,
    opted_in: bool,
    *,
    source: str,
) -> NewsletterPreference:
    preference = _get_preference(db, user.id)
    if preference is None:
        preference = NewsletterPreference(
            user_id=user.id,
            opted_in=opted_in,
            consented_at=_utcnow() if opted_in else None,
            unsubscribed_at=(
                None if opted_in or source == "registration_form" else _utcnow()
            ),
            source=source[:32],
        )
        db.add(preference)
    else:
        preference.opted_in = opted_in
        preference.source = source[:32]
        if opted_in:
            preference.consented_at = _utcnow()
            preference.unsubscribed_at = None
        else:
            preference.unsubscribed_at = _utcnow()
    db.flush()
    return preference


def _queue_delivery(
    db: Session,
    *,
    user_id: int,
    campaign_type: str,
    dedupe_key: str,
    payload: dict[str, Any] | None = None,
) -> bool:
    if db.query(NewsletterDelivery.id).filter(
        NewsletterDelivery.dedupe_key == dedupe_key
    ).first():
        return False
    try:
        with db.begin_nested():
            db.add(NewsletterDelivery(
                user_id=user_id,
                campaign_type=campaign_type,
                dedupe_key=dedupe_key,
                status="pending",
                payload_json=json.dumps(payload or {}, separators=(",", ":"), allow_nan=False),
            ))
            db.flush()
    except IntegrityError:
        return False
    return True


def queue_welcome_for_user(db: Session, user: User) -> bool:
    preference = _get_preference(db, user.id)
    if not user.is_active or not user.email_verified or not preference or not preference.opted_in:
        return False
    queued = _queue_delivery(
        db,
        user_id=user.id,
        campaign_type="welcome",
        dedupe_key=f"welcome:{user.id}",
    )
    if queued:
        db.commit()
    return queued


def _master_trade_digest(report_date: date) -> dict[str, Any]:
    from .routers import master_router

    start = datetime.combine(report_date, time.min, tzinfo=timezone.utc)
    end = start + timedelta(days=1)
    closed: list[dict[str, Any]] = []
    for trade in master_router._read_master_trades():
        if trade.get("status") != "closed":
            continue
        try:
            pnl = float(trade.get("pnl"))
            if not (pnl == pnl and abs(pnl) != float("inf")):
                continue
        except (TypeError, ValueError):
            continue
        timestamp = trade.get("exit_time") or trade.get("timestamp")
        if not isinstance(timestamp, str):
            continue
        try:
            exit_time = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError:
            continue
        if exit_time.tzinfo is None:
            exit_time = exit_time.replace(tzinfo=timezone.utc)
        exit_time = exit_time.astimezone(timezone.utc)
        if start <= exit_time < end:
            closed.append({
                "ticket": int(trade.get("ticket", 0)),
                "strategy": str(trade.get("strategy") or "GenX strategy")[:120],
                "symbol": str(trade.get("symbol") or "—")[:40],
                "action": str(trade.get("action") or "")[:8],
                "pnl": round(pnl, 2),
                "exit_time": exit_time.isoformat(),
            })

    closed.sort(key=lambda item: item["exit_time"], reverse=True)
    winners = [trade for trade in closed if trade["pnl"] > 0]
    losers = [trade for trade in closed if trade["pnl"] < 0]
    breakeven = len(closed) - len(winners) - len(losers)
    performance = master_router._read_master_performance()
    return {
        "report_date": report_date.isoformat(),
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "currency": str(performance.get("account_currency") or "USD")[:12],
        "closed_count": len(closed),
        "winner_count": len(winners),
        "loser_count": len(losers),
        "breakeven_count": breakeven,
        "net_pnl": round(sum(trade["pnl"] for trade in closed), 2),
        "win_rate_pct": round(len(winners) / len(closed) * 100, 1) if closed else None,
        "profitable_trades": winners[:10],
    }


def _valid_report_date(value: str | None) -> date:
    if value is None:
        return datetime.now(timezone.utc).date() - timedelta(days=1)
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise HTTPException(status_code=422, detail="date must use YYYY-MM-DD") from error


def _eligible_recipients(db: Session) -> list[tuple[User, NewsletterPreference]]:
    return db.query(User, NewsletterPreference).join(
        NewsletterPreference, NewsletterPreference.user_id == User.id
    ).filter(
        User.is_active.is_(True),
        User.email_verified.is_(True),
        NewsletterPreference.opted_in.is_(True),
        NewsletterPreference.unsubscribed_at.is_(None),
    ).order_by(User.id.asc()).all()


def _queue_daily_campaign(report_date: date) -> dict[str, Any]:
    with _campaign_lock:
        db = SessionLocal()
        try:
            existing = db.query(NewsletterDailyRun).filter(
                NewsletterDailyRun.report_date == report_date.isoformat()
            ).first()
            if existing is not None:
                return {"status": existing.status, "recipients": existing.recipient_count}

            report = _master_trade_digest(report_date)
            run = NewsletterDailyRun(
                report_date=report_date.isoformat(),
                status="no_winners" if report["winner_count"] == 0 else "queued",
                recipient_count=0,
                completed_at=_utcnow() if report["winner_count"] == 0 else None,
            )
            db.add(run)
            db.flush()
            if report["winner_count"] == 0:
                db.commit()
                return {"status": "no_winners", "recipients": 0}

            recipients = _eligible_recipients(db)
            for user, _preference in recipients:
                _queue_delivery(
                    db,
                    user_id=user.id,
                    campaign_type="daily",
                    dedupe_key=f"daily:{report_date.isoformat()}:{user.id}",
                    payload=report,
                )
            run.recipient_count = len(recipients)
            if not recipients:
                run.status = "no_recipients"
                run.completed_at = _utcnow()
            db.commit()
            return {"status": run.status, "recipients": run.recipient_count}
        except Exception:
            db.rollback()
            logger.exception("Could not queue daily newsletter campaign date=%s", report_date)
            raise
        finally:
            db.close()


def _unsubscribe_url(user_id: int) -> str:
    token = _serializer.dumps({"user_id": user_id, "purpose": "unsubscribe"})
    return f"https://genx.vortech.markets/newsletter/unsubscribe?token={quote(token, safe='')}"


def _welcome_content(user: User, unsubscribe_url: str) -> tuple[str, str, str]:
    name = html.escape((user.full_name or "").strip() or "there")
    subject = "Welcome to GenX"
    text = (
        f"Hello {user.full_name or 'there'},\n\n"
        "Welcome to GenX. For help, reply to this email or contact "
        "genxinbox@genx.vortech.markets, WhatsApp +243 832 082 287, "
        "or call +243 986 417 909.\n\n"
        f"Unsubscribe from GenX updates: {unsubscribe_url}\n"
    )
    body = f"""
      <h1>Welcome to GenX, {name}</h1>
      <p>Thanks for joining us. If you have a question or would like help getting started, get in touch:</p>
      <ul>
        <li><a href="mailto:genxinbox@genx.vortech.markets">genxinbox@genx.vortech.markets</a></li>
        <li><a href="https://wa.me/243832082287">WhatsApp: +243 832 082 287</a></li>
        <li><a href="tel:+243986417909">Phone: +243 986 417 909</a></li>
      </ul>
      <p>You are receiving this because you opted in to GenX updates.
      <a href="{html.escape(unsubscribe_url, quote=True)}">Unsubscribe</a>.</p>
    """
    return subject, body, text


def _daily_content(report: dict[str, Any], unsubscribe_url: str) -> tuple[str, str, str]:
    report_date = html.escape(str(report["report_date"]))
    currency = html.escape(str(report["currency"]))
    trades = report["profitable_trades"]
    rows = "".join(
        "<tr>"
        f"<td>{html.escape(str(trade['strategy']))}</td>"
        f"<td>{html.escape(str(trade['symbol']))}</td>"
        f"<td>{html.escape(str(trade['action']))}</td>"
        f"<td>{html.escape(str(trade['pnl']))} {currency}</td>"
        "</tr>"
        for trade in trades
    )
    subject = f"GenX daily performance — {report_date}"
    net_pnl = html.escape(str(report["net_pnl"]))
    win_rate = report["win_rate_pct"]
    win_rate_text = f"{win_rate}%" if win_rate is not None else "N/A"
    text = (
        f"GenX master-trade report for {report['report_date']} UTC\n"
        f"Closed: {report['closed_count']}; winners: {report['winner_count']}; "
        f"losers: {report['loser_count']}; breakeven: {report['breakeven_count']}\n"
        f"Net recorded P&L: {report['net_pnl']} {report['currency']}; "
        f"win rate: {win_rate_text}\n\n"
        + "\n".join(
            f"{trade['strategy']} | {trade['symbol']} {trade['action']} | "
            f"+{trade['pnl']} {report['currency']}"
            for trade in trades
        )
        + "\n\nHistorical results are not a guarantee of future performance. "
        "Figures use recorded master-trade P&L and may not include fees or slippage "
        "unless those costs are included in the source data.\n"
        f"Unsubscribe: {unsubscribe_url}\n"
    )
    body = f"""
      <h1>GenX daily performance</h1>
      <p>Reporting window: {report_date} UTC (previous full UTC day).</p>
      <ul>
        <li>Closed trades: {report['closed_count']}</li>
        <li>Profitable / losing / breakeven: {report['winner_count']} / {report['loser_count']} / {report['breakeven_count']}</li>
        <li>Net recorded P&amp;L: {net_pnl} {currency}</li>
        <li>Win rate: {html.escape(win_rate_text)}</li>
      </ul>
      <h2>Recent profitable closes</h2>
      <table border="1" cellpadding="6" cellspacing="0">
        <thead><tr><th>Strategy</th><th>Symbol</th><th>Side</th><th>Recorded P&amp;L</th></tr></thead>
        <tbody>{rows}</tbody>
      </table>
      <p><strong>Historical results are not a guarantee of future performance.</strong>
      Figures use recorded master-trade P&amp;L and may not include fees or slippage
      unless those costs are included in the source data. This report is not investment advice.</p>
      <p><a href="mailto:genxinbox@genx.vortech.markets">Contact GenX</a> |
      <a href="https://wa.me/243832082287">WhatsApp</a> |
      <a href="tel:+243986417909">Call +243 986 417 909</a></p>
      <p><a href="{html.escape(unsubscribe_url, quote=True)}">Unsubscribe</a></p>
    """
    return subject, body, text


def _send_one(delivery_id: int) -> bool:
    db = SessionLocal()
    try:
        delivery = db.query(NewsletterDelivery).filter(
            NewsletterDelivery.id == delivery_id
        ).with_for_update().first()
        if delivery is None or delivery.status == "sent":
            return False

        user = db.query(User).filter(User.id == delivery.user_id).first()
        preference = _get_preference(db, delivery.user_id)
        if (
            user is None or not user.is_active or not user.email_verified or
            preference is None or not preference.opted_in or
            preference.unsubscribed_at is not None
        ):
            delivery.status = "suppressed"
            delivery.updated_at = _utcnow()
            db.commit()
            return False

        delivery.status = "sending"
        delivery.updated_at = _utcnow()
        delivery.attempts += 1
        db.commit()

        unsubscribe_url = _unsubscribe_url(user.id)
        if delivery.campaign_type == "welcome":
            subject, body, text = _welcome_content(user, unsubscribe_url)
        elif delivery.campaign_type == "daily":
            subject, body, text = _daily_content(
                json.loads(delivery.payload_json), unsubscribe_url
            )
        else:
            raise ValueError(f"Unknown newsletter campaign type: {delivery.campaign_type}")

        resend.api_key = settings.resend_api_key
        response = resend.Emails.send(
            {
                "from": settings.newsletter_from_email,
                "to": [user.email],
                "reply_to": settings.newsletter_reply_to,
                "subject": subject,
                "html": body,
                "text": text,
                "headers": {
                    "List-Unsubscribe": (
                        f"<{unsubscribe_url}>, "
                        "<mailto:genxinbox@genx.vortech.markets?subject=unsubscribe>"
                    ),
                    "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
                },
                "tags": [
                    {"name": "campaign", "value": delivery.campaign_type},
                ],
            },
            options={"idempotency_key": delivery.dedupe_key},
        )
        provider_id = getattr(response, "id", None)
        delivery.provider_id = str(provider_id)[:128] if provider_id else None
        delivery.status = "sent"
        delivery.sent_at = _utcnow()
        delivery.updated_at = delivery.sent_at
        delivery.last_error = None
        db.commit()
        return True
    except Exception as error:
        db.rollback()
        current = db.query(NewsletterDelivery).filter(
            NewsletterDelivery.id == delivery_id
        ).first()
        if current is not None:
            current.status = "failed"
            current.last_error = f"{type(error).__name__}: {error}"[:512]
            current.next_attempt_at = _utcnow() + timedelta(
                seconds=min(60 * (2 ** max(current.attempts - 1, 0)), 3600)
            )
            current.updated_at = _utcnow()
            db.commit()
        logger.exception("Newsletter delivery failed delivery_id=%s", delivery_id)
        return False
    finally:
        db.close()


def _dispatch_pending() -> int:
    if not settings.newsletter_enabled:
        return 0
    if not settings.resend_api_key:
        logger.error("Newsletter sending is enabled but RESEND_API_KEY is missing")
        return 0

    now = _utcnow()
    stale_before = now - STALE_SENDING_AFTER
    db = SessionLocal()
    try:
        ids = [
            row[0] for row in db.query(NewsletterDelivery.id).filter(
                or_(
                    NewsletterDelivery.status == "pending",
                    (
                        (NewsletterDelivery.status == "failed") &
                        (NewsletterDelivery.attempts < MAX_ATTEMPTS) &
                        (NewsletterDelivery.next_attempt_at <= now)
                    ),
                    (
                        (NewsletterDelivery.status == "sending") &
                        (NewsletterDelivery.updated_at <= stale_before) &
                        (NewsletterDelivery.attempts < MAX_ATTEMPTS)
                    ),
                )
            ).order_by(NewsletterDelivery.id.asc()).limit(DISPATCH_BATCH_SIZE).all()
        ]
    finally:
        db.close()

    sent_count = 0
    for index, delivery_id in enumerate(ids):
        if index:
            time.sleep(0.5)
        sent_count += int(_send_one(delivery_id))
    _refresh_daily_run_statuses()
    return sent_count


def _refresh_daily_run_statuses() -> None:
    db = SessionLocal()
    try:
        runs = db.query(NewsletterDailyRun).filter(
            NewsletterDailyRun.status == "queued"
        ).all()
        for run in runs:
            prefix = f"daily:{run.report_date}:%"
            statuses = [
                (status, attempts)
                for status, attempts in db.query(
                    NewsletterDelivery.status,
                    NewsletterDelivery.attempts,
                ).filter(NewsletterDelivery.dedupe_key.like(prefix)).all()
            ]
            if not statuses:
                run.status = "no_recipients"
                run.completed_at = _utcnow()
            elif all(status in {"sent", "suppressed"} for status, _ in statuses):
                run.status = "sent"
                run.completed_at = _utcnow()
            elif all(
                status in {"sent", "suppressed"} or
                (status == "failed" and attempts >= MAX_ATTEMPTS)
                for status, attempts in statuses
            ) and any(status == "failed" for status, _ in statuses):
                run.status = "partial_failure"
                run.completed_at = _utcnow()
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Could not update daily newsletter campaign status")
    finally:
        db.close()


def _run_daily_if_due(now: datetime | None = None) -> None:
    current = now or datetime.now(timezone.utc)
    if current.hour < settings.newsletter_daily_utc_hour:
        return
    report_date = current.date() - timedelta(days=1)
    _queue_daily_campaign(report_date)


async def _newsletter_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_run_daily_if_due)
            await asyncio.to_thread(_dispatch_pending)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Newsletter worker iteration failed")
        await asyncio.sleep(30)


def start_newsletter_scheduler() -> asyncio.Task | None:
    global _scheduler_task
    if not settings.newsletter_enabled:
        logger.info("Newsletter sender is disabled (NEWSLETTER_ENABLED=false)")
        return None
    if not settings.resend_api_key:
        raise RuntimeError("NEWSLETTER_ENABLED requires RESEND_API_KEY")
    if not 0 <= settings.newsletter_daily_utc_hour <= 23:
        raise ValueError("NEWSLETTER_DAILY_UTC_HOUR must be between 0 and 23")
    if _scheduler_task is None or _scheduler_task.done():
        _scheduler_task = asyncio.create_task(_newsletter_loop(), name="genx-newsletter")
    return _scheduler_task


async def stop_newsletter_scheduler() -> None:
    global _scheduler_task
    if _scheduler_task is not None:
        _scheduler_task.cancel()
        try:
            await _scheduler_task
        except asyncio.CancelledError:
            pass
        _scheduler_task = None


@router.get("/preferences")
def get_preferences(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    preference = _get_preference(db, user.id)
    return {
        "opted_in": bool(preference and preference.opted_in and not preference.unsubscribed_at),
        "consented_at": preference.consented_at.isoformat() if preference and preference.consented_at else None,
    }


@router.put("/preferences")
def update_preferences(
    payload: PreferenceUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not user.is_active or not user.email_verified:
        raise HTTPException(status_code=403, detail="An active verified account is required")
    preference = set_newsletter_preference(
        db, user, payload.opted_in, source="account_settings"
    )
    if payload.opted_in:
        queue_welcome_for_user(db, user)
    db.commit()
    return {
        "opted_in": preference.opted_in,
        "consented_at": preference.consented_at.isoformat() if preference.consented_at else None,
    }


@router.post("/unsubscribe")
async def unsubscribe(request: Request, db: Session = Depends(get_db)):
    token = request.query_params.get("token", "")
    if not token and request.headers.get("content-type", "").startswith("application/json"):
        try:
            payload = UnsubscribeRequest.model_validate(await request.json())
            token = payload.token
        except (JSONDecodeError, ValidationError, TypeError) as error:
            raise HTTPException(status_code=400, detail="Invalid unsubscribe request") from error
    if not token and request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
        form = await request.form()
        token = str(form.get("token") or "")
    if not token:
        token = request.query_params.get("token", "")
    try:
        data = _serializer.loads(token, max_age=60 * 60 * 24 * 365 * 5)
    except BadSignature as error:
        raise HTTPException(status_code=400, detail="Invalid or expired unsubscribe link") from error
    if data.get("purpose") != "unsubscribe":
        raise HTTPException(status_code=400, detail="Invalid unsubscribe link")
    try:
        user_id = int(data.get("user_id"))
    except (TypeError, ValueError) as error:
        raise HTTPException(status_code=400, detail="Invalid unsubscribe link") from error
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        return {"unsubscribed": True}
    preference = _get_preference(db, user.id)
    if preference is not None:
        preference.opted_in = False
        preference.unsubscribed_at = _utcnow()
        preference.source = "email_unsubscribe"
        preference.updated_at = _utcnow()
        db.commit()
    return {"unsubscribed": True}


@router.get("/operator/daily-preview")
def daily_preview(
    report_date: str | None = Query(default=None, alias="date"),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _require_newsletter_admin(admin)
    report_day = _valid_report_date(report_date)
    report = _master_trade_digest(report_day)
    return {
        "report": report,
        "eligible_recipients": len(_eligible_recipients(db)),
        "send_enabled": settings.newsletter_enabled,
    }


@router.post("/operator/welcome-existing")
def queue_existing_welcome_campaign(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _require_newsletter_admin(admin)
    queued = 0
    for user, _preference in _eligible_recipients(db):
        queued += int(_queue_delivery(
            db,
            user_id=user.id,
            campaign_type="welcome",
            dedupe_key=f"welcome:{user.id}",
        ))
    db.commit()
    return {
        "queued": queued,
        "eligible_recipients": len(_eligible_recipients(db)),
        "send_enabled": settings.newsletter_enabled,
    }


def _require_newsletter_admin(user: User) -> None:
    if not user.is_active or not user.email_verified:
        raise HTTPException(status_code=403, detail="An active verified administrator is required")

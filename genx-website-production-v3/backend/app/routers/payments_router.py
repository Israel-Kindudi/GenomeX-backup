import json
import logging
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import get_current_user, require_admin
from ..database import get_db
from ..models import AuditLog, Invoice, PaymentIntent, Plan, Subscription, User

router = APIRouter(prefix="/api/payments", tags=["payments"])
logger = logging.getLogger(__name__)


def require_payment_operator(admin: User = Depends(require_admin)) -> User:
    if not admin.is_active or not admin.email_verified:
        raise HTTPException(403, "An active, verified operator account is required")
    return admin


class CheckoutIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_code: str
    billing_cycle: Literal["monthly", "yearly"]
    payment_method: Literal["card", "mobile_money"]
    country_code: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    phone_number: str | None = Field(default=None, pattern=r"^\+\d{8,15}$")
    mobile_money_provider: str | None = Field(default=None, max_length=32)
    idempotency_key: str = Field(min_length=1, max_length=128)


@router.post("/checkout")
def create_checkout(
    payload: CheckoutIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not user.is_active:
        raise HTTPException(403, "Account is disabled")
    if not payload.country_code:
        raise HTTPException(422, "A billing country is required")
    if payload.payment_method == "mobile_money" and (
        not payload.phone_number or not payload.mobile_money_provider
    ):
        raise HTTPException(422, "Mobile Money requires a country, phone number, and provider")

    plan = db.query(Plan).filter(Plan.code == payload.plan_code).first()
    if plan is None or not plan.is_active:
        raise HTTPException(404, "Plan not found")

    amount = plan.price_yearly if payload.billing_cycle == "yearly" else plan.price_monthly
    if amount <= 0:
        raise HTTPException(400, "Free plan — no checkout needed")

    payment_details = {
        "payment_method": payload.payment_method,
        "country_code": payload.country_code,
        "phone_number": payload.phone_number if payload.payment_method == "mobile_money" else None,
        "mobile_money_provider": (
            payload.mobile_money_provider if payload.payment_method == "mobile_money" else None
        ),
    }

    existing = db.query(PaymentIntent).filter(
        PaymentIntent.idempotency_key == payload.idempotency_key,
        PaymentIntent.user_id == user.id,
    ).first()
    if existing is not None:
        if (
            existing.plan_id != plan.id
            or existing.billing_cycle != payload.billing_cycle
            or json.loads(existing.meta_json or "{}") != payment_details
        ):
            raise HTTPException(409, "This checkout request key was already used for a different order")
        return _checkout_response(existing, plan)

    intent = PaymentIntent(
        user_id=user.id,
        plan_id=plan.id,
        amount=amount,
        currency=plan.currency,
        billing_cycle=payload.billing_cycle,
        status="pending_manual_review",
        provider="manual",
        idempotency_key=payload.idempotency_key,
        meta_json=json.dumps(payment_details),
    )
    db.add(intent)
    db.add(AuditLog(
        user_id=user.id,
        actor_id=user.id,
        action="payment.manual_checkout_requested",
        detail=f"plan={plan.code} cycle={payload.billing_cycle} amount={amount:.2f} {plan.currency}",
    ))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        duplicate = db.query(PaymentIntent).filter(
            PaymentIntent.idempotency_key == payload.idempotency_key,
        ).first()
        if duplicate is None:
            logger.exception("Could not save manual checkout request")
            raise HTTPException(500, "Could not save checkout request")
        if duplicate.user_id != user.id:
            raise HTTPException(409, "This checkout request key has already been used")
        if (
            duplicate.plan_id != plan.id
            or duplicate.billing_cycle != payload.billing_cycle
            or json.loads(duplicate.meta_json or "{}") != payment_details
        ):
            raise HTTPException(409, "This checkout request key was already used for a different order")
        return _checkout_response(duplicate, plan)

    db.refresh(intent)
    return _checkout_response(intent, plan)


def _checkout_response(intent: PaymentIntent, plan: Plan) -> dict:
    return {
        "intent_id": intent.id,
        "status": intent.status,
        "amount": intent.amount,
        "currency": intent.currency,
        "plan_name": plan.name,
        "billing_cycle": intent.billing_cycle,
    }


@router.get("/operator/requests")
def list_manual_requests(
    _: User = Depends(require_payment_operator),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(PaymentIntent, User.email, User.full_name, Plan.name, Plan.code)
        .join(User, User.id == PaymentIntent.user_id)
        .join(Plan, Plan.id == PaymentIntent.plan_id)
        .filter(PaymentIntent.provider == "manual")
        .order_by(PaymentIntent.created_at.desc())
        .limit(200)
        .all()
    )
    result = []
    for intent, email, full_name, plan_name, plan_code in rows:
        try:
            details = json.loads(intent.meta_json or "{}")
        except (TypeError, json.JSONDecodeError):
            details = {}
        result.append({
            "id": intent.id,
            "user_email": email,
            "full_name": full_name or "",
            "plan_name": plan_name,
            "plan_code": plan_code,
            "billing_cycle": intent.billing_cycle,
            "amount": intent.amount,
            "currency": intent.currency,
            "status": intent.status,
            "created_at": intent.created_at.isoformat() if intent.created_at else None,
            "payment_method": details.get("payment_method", ""),
            "country_code": details.get("country_code"),
            "phone_number": details.get("phone_number"),
            "mobile_money_provider": details.get("mobile_money_provider"),
        })
    return result


@router.post("/operator/requests/{intent_id}/confirm")
def confirm_manual_payment(
    intent_id: int,
    admin: User = Depends(require_payment_operator),
    db: Session = Depends(get_db),
):
    intent = db.query(PaymentIntent).filter(
        PaymentIntent.id == intent_id,
        PaymentIntent.provider == "manual",
    ).first()
    if intent is None:
        raise HTTPException(404, "Checkout request not found")
    if intent.status == "succeeded":
        return {"intent_id": intent.id, "status": intent.status}
    if intent.status != "pending_manual_review":
        raise HTTPException(409, f"Checkout request is already {intent.status}")

    claimed = db.query(PaymentIntent).filter(
        PaymentIntent.id == intent.id,
        PaymentIntent.status == "pending_manual_review",
    ).update({"status": "processing"}, synchronize_session=False)
    if claimed != 1:
        db.rollback()
        latest = db.query(PaymentIntent).filter(PaymentIntent.id == intent_id).first()
        if latest and latest.status == "succeeded":
            return {"intent_id": latest.id, "status": latest.status}
        raise HTTPException(409, "Checkout request is already being processed")

    user = db.query(User).filter(User.id == intent.user_id).first()
    plan = db.query(Plan).filter(Plan.id == intent.plan_id).first()
    if user is None or plan is None or not user.is_active:
        db.rollback()
        raise HTTPException(409, "The user or plan is no longer available")

    now = datetime.utcnow()
    period_end = now + timedelta(days=365 if intent.billing_cycle == "yearly" else 30)
    db.query(Subscription).filter(
        Subscription.user_id == user.id,
        Subscription.status.in_(["active", "trialing", "past_due"]),
    ).update(
        {"status": "canceled", "cancel_at_period_end": False},
        synchronize_session=False,
    )
    subscription = Subscription(
        user_id=user.id,
        plan_id=plan.id,
        status="active",
        started_at=now,
        current_period_end=period_end,
        cancel_at_period_end=False,
        external_ref=f"manual-payment-intent:{intent.id}",
        meta_json=json.dumps({"billing_cycle": intent.billing_cycle}),
    )
    user.plan_id = plan.id
    intent.status = "succeeded"
    intent.completed_at = now
    intent.updated_at = now
    intent.provider_ref = f"manual-payment-intent:{intent.id}"
    db.add(subscription)
    db.flush()
    db.add(Invoice(
        user_id=user.id,
        subscription_id=subscription.id,
        amount=intent.amount,
        currency=intent.currency,
        status="paid",
        description=f"{plan.name} plan ({intent.billing_cycle})",
        period_start=now,
        period_end=period_end,
        issued_at=now,
        external_ref=intent.provider_ref,
    ))
    db.add(AuditLog(
        user_id=user.id,
        actor_id=admin.id,
        action="payment.manual_checkout_confirmed",
        detail=f"intent_id={intent.id} plan={plan.code}",
        created_at=now,
    ))
    db.commit()
    return {"intent_id": intent.id, "status": intent.status}


@router.post("/operator/requests/{intent_id}/reject")
def reject_manual_request(
    intent_id: int,
    admin: User = Depends(require_payment_operator),
    db: Session = Depends(get_db),
):
    intent = db.query(PaymentIntent).filter(PaymentIntent.id == intent_id).first()
    if intent is None or intent.provider != "manual":
        raise HTTPException(404, "Checkout request not found")
    if intent.status != "pending_manual_review":
        raise HTTPException(409, f"Checkout request is already {intent.status}")
    now = datetime.utcnow()
    updated = db.query(PaymentIntent).filter(
        PaymentIntent.id == intent.id,
        PaymentIntent.status == "pending_manual_review",
    ).update(
        {"status": "failed", "completed_at": now},
        synchronize_session=False,
    )
    if updated != 1:
        db.rollback()
        raise HTTPException(409, "Checkout request is already being processed")
    db.add(AuditLog(
        user_id=intent.user_id,
        actor_id=admin.id,
        action="payment.manual_checkout_rejected",
        detail=f"intent_id={intent.id}",
        created_at=now,
    ))
    db.commit()
    return {"intent_id": intent.id, "status": intent.status}
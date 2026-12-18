import json
from datetime import datetime

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import AuditLog, Invoice, PaymentIntent, Plan, Subscription, User
from app.routers import payments_router, subscriptions_router
from app.routers.payments_router import CheckoutIn
from app.schemas import ChangePlanIn


@pytest.fixture
def db_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    test_session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = test_session()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.mark.parametrize(
    ("billing_cycle", "monthly_price", "yearly_price"),
    [
        ("monthly", 25, 200),
        ("yearly", 25, 200),
    ],
)
def test_paid_plan_change_is_rejected_without_mutating_subscription(
    db_session, billing_cycle, monthly_price, yearly_price
):
    free_plan = Plan(code="trial", name="Trial", price_monthly=0, price_yearly=0)
    paid_plan = Plan(
        code="pro",
        name="Pro",
        price_monthly=monthly_price,
        price_yearly=yearly_price,
    )
    db_session.add_all([free_plan, paid_plan])
    db_session.flush()
    user = User(
        email="billing-test@example.test",
        role="user",
        is_active=True,
        plan_id=free_plan.id,
    )
    db_session.add(user)
    db_session.flush()
    existing = Subscription(
        user_id=user.id,
        plan_id=free_plan.id,
        status="active",
        started_at=datetime.utcnow(),
    )
    db_session.add(existing)
    db_session.commit()

    with pytest.raises(HTTPException) as error:
        subscriptions_router.change_plan(
            ChangePlanIn(plan_code="pro", billing_cycle=billing_cycle),
            user,
            db_session,
        )

    assert error.value.status_code == 503
    db_session.refresh(user)
    db_session.refresh(existing)
    assert user.plan_id == free_plan.id
    assert existing.status == "active"
    assert existing.plan_id == free_plan.id
    assert db_session.query(Subscription).count() == 1
    assert db_session.query(Invoice).count() == 0


def test_paid_checkout_is_saved_for_manual_review_without_changing_plan(db_session):
    plan = Plan(
        code="pro",
        name="Pro",
        price_monthly=25,
        price_yearly=200,
    )
    user = User(email="checkout-test@example.test", role="user", is_active=True)
    db_session.add_all([plan, user])
    db_session.commit()

    result = payments_router.create_checkout(
        CheckoutIn(
            plan_code="pro",
            billing_cycle="monthly",
            payment_method="card",
            country_code="US",
            idempotency_key="checkout-test-1",
        ),
        user,
        db_session,
    )

    intent = db_session.query(PaymentIntent).one()
    assert result == {
        "intent_id": intent.id,
        "status": "pending_manual_review",
        "amount": 25,
        "currency": "USD",
        "plan_name": "Pro",
        "billing_cycle": "monthly",
    }
    assert intent.provider == "manual"
    assert json.loads(intent.meta_json) == {
        "payment_method": "card",
        "country_code": "US",
        "phone_number": None,
        "mobile_money_provider": None,
    }
    assert db_session.query(Subscription).count() == 0
    assert db_session.query(Invoice).count() == 0
    assert db_session.query(AuditLog).one().action == "payment.manual_checkout_requested"


def test_checkout_rejects_card_details_in_request_payload():
    with pytest.raises(ValidationError):
        CheckoutIn(
            plan_code="pro",
            billing_cycle="monthly",
            payment_method="card",
            country_code="US",
            idempotency_key="no-card-data",
            card_number="4242424242424242",
        )


def test_checkout_request_is_idempotent(db_session):
    plan = Plan(code="pro", name="Pro", price_monthly=25, price_yearly=200)
    user = User(email="checkout-idempotent@example.test", role="user", is_active=True)
    db_session.add_all([plan, user])
    db_session.commit()
    request = CheckoutIn(
        plan_code="pro",
        billing_cycle="monthly",
        payment_method="mobile_money",
        country_code="CD",
        phone_number="+243812345678",
        mobile_money_provider="MPESA",
        idempotency_key="same-checkout",
    )

    first = payments_router.create_checkout(request, user, db_session)
    second = payments_router.create_checkout(request, user, db_session)

    assert first == second
    assert db_session.query(PaymentIntent).count() == 1


def test_admin_confirmation_activates_plan_once(db_session):
    plan = Plan(code="pro", name="Pro", price_monthly=25, price_yearly=200)
    current_plan = Plan(code="trial", name="Trial", price_monthly=0, price_yearly=0)
    admin = User(email="checkout-admin@example.test", role="admin", is_active=True)
    user = User(email="checkout-confirm@example.test", role="user", is_active=True)
    db_session.add_all([plan, current_plan, admin, user])
    db_session.flush()
    user.plan_id = current_plan.id
    intent = PaymentIntent(
        user_id=user.id,
        plan_id=plan.id,
        amount=25,
        currency="USD",
        billing_cycle="monthly",
        status="pending_manual_review",
        provider="manual",
        idempotency_key="confirm-checkout",
    )
    subscription = Subscription(
        user_id=user.id,
        plan_id=current_plan.id,
        status="active",
        started_at=datetime.utcnow(),
    )
    db_session.add_all([intent, subscription])
    db_session.commit()

    result = payments_router.confirm_manual_payment(intent.id, admin, db_session)
    assert result["status"] == "succeeded"
    assert db_session.query(Subscription).filter_by(user_id=user.id, status="active").count() == 1
    assert db_session.query(Invoice).filter_by(user_id=user.id, status="paid").count() == 1
    assert db_session.query(AuditLog).filter_by(action="payment.manual_checkout_confirmed").count() == 1

    duplicate = payments_router.confirm_manual_payment(intent.id, admin, db_session)
    assert duplicate == result
    assert db_session.query(Invoice).filter_by(user_id=user.id, status="paid").count() == 1


def test_free_plan_change_still_works_without_a_fake_invoice(db_session):
    current_plan = Plan(code="trial", name="Trial", price_monthly=0, price_yearly=0)
    free_plan = Plan(code="starter", name="Starter", price_monthly=0, price_yearly=0)
    db_session.add_all([current_plan, free_plan])
    db_session.flush()
    user = User(
        email="free-plan-test@example.test",
        role="user",
        is_active=True,
        plan_id=current_plan.id,
    )
    db_session.add(user)
    db_session.flush()
    current_subscription = Subscription(
        user_id=user.id,
        plan_id=current_plan.id,
        status="active",
        started_at=datetime.utcnow(),
    )
    db_session.add(current_subscription)
    db_session.commit()

    result = subscriptions_router.change_plan(
        ChangePlanIn(plan_code="starter", billing_cycle="yearly"),
        user,
        db_session,
    )

    db_session.refresh(user)
    db_session.refresh(current_subscription)
    new_subscription = db_session.query(Subscription).filter_by(
        user_id=user.id,
        plan_id=free_plan.id,
    ).one()
    assert result.plan.code == "starter"
    assert user.plan_id == free_plan.id
    assert current_subscription.status == "canceled"
    assert new_subscription.status == "active"
    assert db_session.query(Invoice).count() == 0

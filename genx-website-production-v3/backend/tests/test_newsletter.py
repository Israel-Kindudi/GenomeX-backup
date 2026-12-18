from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import newsletter
from app.database import Base
from app.models import (
    NewsletterDailyRun,
    NewsletterDelivery,
    NewsletterPreference,
    User,
)


@pytest.fixture
def db_session(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    test_session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(newsletter, "SessionLocal", test_session)
    session = test_session()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def create_user(
    db,
    email: str,
    *,
    opted_in: bool,
    verified: bool = True,
    active: bool = True,
) -> User:
    user = User(
        email=email,
        full_name="Newsletter User",
        is_active=active,
        email_verified=verified,
    )
    db.add(user)
    db.flush()
    newsletter.set_newsletter_preference(
        db, user, opted_in, source="test"
    )
    db.commit()
    db.refresh(user)
    return user


def test_eligible_recipients_require_active_verified_explicit_consent(db_session):
    accepted = create_user(db_session, "accepted@example.test", opted_in=True)
    create_user(db_session, "no-consent@example.test", opted_in=False)
    create_user(db_session, "unverified@example.test", opted_in=True, verified=False)
    create_user(db_session, "inactive@example.test", opted_in=True, active=False)

    recipients = newsletter._eligible_recipients(db_session)

    assert [user.id for user, _ in recipients] == [accepted.id]


def test_new_opt_in_queues_one_welcome_after_email_verification(db_session):
    user = User(
        email="new-user@example.test",
        full_name="New user",
        is_active=True,
        email_verified=False,
    )
    db_session.add(user)
    db_session.flush()
    newsletter.set_newsletter_preference(
        db_session, user, True, source="registration_form"
    )

    assert newsletter.queue_welcome_for_user(db_session, user) is False
    assert db_session.query(NewsletterDelivery).count() == 0

    user.email_verified = True
    assert newsletter.queue_welcome_for_user(db_session, user) is True
    assert newsletter.queue_welcome_for_user(db_session, user) is False
    assert db_session.query(NewsletterDelivery).count() == 1


def test_daily_digest_uses_only_closed_master_trades_in_previous_utc_day(monkeypatch):
    monkeypatch.setattr(
        "app.routers.master_router._read_master_trades",
        lambda: [
            {
                "ticket": 11,
                "status": "closed",
                "pnl": 25,
                "exit_time": "2026-11-26T23:59:00Z",
                "strategy": "Trend",
                "symbol": "EURUSD",
            },
            {
                "ticket": 12,
                "status": "closed",
                "pnl": -5,
                "exit_time": "2026-11-26T10:00:00Z",
            },
            {
                "ticket": 13,
                "status": "open",
                "pnl": 100,
                "exit_time": "2026-11-26T12:00:00Z",
            },
            {
                "ticket": 14,
                "status": "closed",
                "pnl": 9,
                "exit_time": "2026-11-27T00:00:00Z",
            },
        ],
    )
    monkeypatch.setattr(
        "app.routers.master_router._read_master_performance",
        lambda: {"account_currency": "USD"},
    )

    digest = newsletter._master_trade_digest(date(2026, 11, 26))

    assert digest["closed_count"] == 2
    assert digest["winner_count"] == 1
    assert digest["loser_count"] == 1
    assert digest["net_pnl"] == 20
    assert [trade["ticket"] for trade in digest["profitable_trades"]] == [11]


def test_daily_campaign_skips_and_records_a_day_with_no_profitable_closes(
    db_session, monkeypatch
):
    monkeypatch.setattr(
        newsletter,
        "_master_trade_digest",
        lambda report_date: {
            "report_date": report_date.isoformat(),
            "winner_count": 0,
            "profitable_trades": [],
        },
    )
    create_user(db_session, "subscriber@example.test", opted_in=True)

    result = newsletter._queue_daily_campaign(date(2026, 11, 26))

    assert result == {"status": "no_winners", "recipients": 0}
    run = db_session.query(NewsletterDailyRun).one()
    assert run.status == "no_winners"
    assert db_session.query(NewsletterDelivery).count() == 0


def test_daily_campaign_queues_only_opted_in_recipients_and_is_idempotent(
    db_session, monkeypatch
):
    opted_in = create_user(db_session, "subscriber@example.test", opted_in=True)
    create_user(db_session, "not-subscribed@example.test", opted_in=False)
    report = {
        "report_date": "2026-11-26",
        "winner_count": 1,
        "profitable_trades": [{"ticket": 1, "pnl": 10}],
    }
    monkeypatch.setattr(newsletter, "_master_trade_digest", lambda _day: report)

    first = newsletter._queue_daily_campaign(date(2026, 11, 26))
    second = newsletter._queue_daily_campaign(date(2026, 11, 26))

    assert first == {"status": "queued", "recipients": 1}
    assert second == first
    delivery = db_session.query(NewsletterDelivery).one()
    assert delivery.user_id == opted_in.id
    assert delivery.dedupe_key == "daily:2026-11-26:1"


def test_unsubscribe_token_updates_preference_without_get_side_effect(db_session):
    user = create_user(db_session, "subscriber@example.test", opted_in=True)
    preference = db_session.query(NewsletterPreference).one()
    token = newsletter._serializer.dumps({
        "user_id": user.id,
        "purpose": "unsubscribe",
    })
    request = SimpleNamespace(
        query_params={"token": token},
        headers={"content-type": "application/json"},
        json=lambda: asyncio.sleep(0, result={"token": token}),
    )

    result = asyncio.run(newsletter.unsubscribe(
        request,
        db_session,
    ))

    assert result == {"unsubscribed": True}
    db_session.refresh(preference)
    assert preference.opted_in is False
    assert preference.unsubscribed_at is not None
    assert newsletter._eligible_recipients(db_session) == []


def test_invalid_unsubscribe_token_is_rejected(db_session):
    request = SimpleNamespace(
        query_params={"token": "not-a-valid-token"},
        headers={"content-type": "application/json"},
    )
    with pytest.raises(HTTPException) as error:
        asyncio.run(newsletter.unsubscribe(request, db_session))
    assert error.value.status_code == 400


def test_resend_dispatch_uses_stable_idempotency_and_suppresses_unsubscribed(
    db_session, monkeypatch
):
    user = create_user(db_session, "subscriber@example.test", opted_in=True)
    newsletter._queue_delivery(
        db_session,
        user_id=user.id,
        campaign_type="welcome",
        dedupe_key=f"welcome:{user.id}",
    )
    db_session.commit()
    delivery = db_session.query(NewsletterDelivery).one()
    sent = {}
    monkeypatch.setattr(newsletter.settings, "newsletter_enabled", True)
    monkeypatch.setattr(newsletter.settings, "resend_api_key", "re_test_key")

    def fake_send(params, options=None):
        sent["params"] = params
        sent["options"] = options
        return SimpleNamespace(id="email_123")

    monkeypatch.setattr(newsletter.resend.Emails, "send", fake_send)

    assert newsletter._send_one(delivery.id) is True
    db_session.refresh(delivery)
    assert delivery.status == "sent"
    assert sent["options"] == {"idempotency_key": f"welcome:{user.id}"}
    assert sent["params"]["reply_to"] == "genxinbox@genx.vortech.markets"
    assert "https://wa.me/243832082287" in sent["params"]["html"]
    assert "tel:+243986417909" in sent["params"]["html"]

    second_user = create_user(db_session, "second-subscriber@example.test", opted_in=True)
    newsletter._queue_delivery(
        db_session,
        user_id=second_user.id,
        campaign_type="welcome",
        dedupe_key=f"welcome:{second_user.id}",
    )
    db_session.commit()
    second_delivery = db_session.query(NewsletterDelivery).filter(
        NewsletterDelivery.user_id == second_user.id
    ).one()
    preference = db_session.query(NewsletterPreference).filter(
        NewsletterPreference.user_id == second_user.id
    ).one()
    preference.opted_in = False
    preference.unsubscribed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.commit()
    assert newsletter._send_one(second_delivery.id) is False
    db_session.refresh(second_delivery)
    assert second_delivery.status == "suppressed"

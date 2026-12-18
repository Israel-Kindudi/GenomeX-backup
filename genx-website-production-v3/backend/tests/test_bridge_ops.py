from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import bridge_ops
from app.database import Base
from app.models import Plan, User


@pytest.fixture
def db_session(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    test_session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(bridge_ops, "SessionLocal", test_session)
    session = test_session()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def create_user(db, email: str, *, verified: bool, role: str = "user") -> User:
    plan = db.query(Plan).filter(Plan.code == "bridge-test").first()
    if plan is None:
        plan = Plan(code="bridge-test", name="Bridge test")
        db.add(plan)
        db.flush()
    user = User(
        email=email,
        full_name=email,
        role=role,
        is_active=True,
        email_verified=verified,
        plan_id=plan.id,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def test_bridge_operator_requires_active_verified_admin(db_session):
    admin = create_user(db_session, "operator@example.test", verified=True, role="admin")
    assert bridge_ops.require_bridge_operator(admin) is admin

    unverified_admin = create_user(
        db_session, "unverified-operator@example.test", verified=False, role="admin"
    )
    with pytest.raises(HTTPException) as unverified:
        bridge_ops.require_bridge_operator(unverified_admin)
    assert unverified.value.status_code == 403

    admin.is_active = False
    with pytest.raises(HTTPException) as disabled:
        bridge_ops.require_bridge_operator(admin)
    assert disabled.value.status_code == 403


def test_engine_allowlist_supports_canonical_synthetic_symbols(db_session):
    assert "GainX 400" in bridge_ops.engine_symbols(
        create_user(db_session, "symbol-admin@example.test", verified=True, role="admin")
    )
    assert bridge_ops._normalized_symbols(["gainx 400", "xauusd"]) == ["GainX 400", "XAUUSD"]

    with pytest.raises(HTTPException) as error:
        bridge_ops._normalized_symbols(["UNSUPPORTED"])
    assert error.value.status_code == 422


def test_synthetic_symbol_mapping_counts_as_authorized_delivery():
    client = SimpleNamespace(metadata={
        "symbol_whitelist": ["GainX 400"],
        "symbol_mappings": {"GainX 400": "GainX 400.a"},
    })

    assert bridge_ops._client_allows_symbol(client, "GAINX 400")
    assert not bridge_ops._client_allows_symbol(client, "GainX 600")


def test_license_issuance_sends_formatted_resend_email(db_session, monkeypatch):
    admin = create_user(db_session, "email-admin@example.test", verified=True, role="admin")
    user = create_user(db_session, "email-trader@example.test", verified=True)
    user.full_name = "<Trader>"
    sent = {}
    monkeypatch.setattr(bridge_ops.settings, "resend_api_key", "re_test_key")
    monkeypatch.setattr(bridge_ops.resend, "api_key", "")
    monkeypatch.setattr(bridge_ops.resend.Emails, "send", lambda payload: sent.update(payload))

    issued = bridge_ops.issue_user_license(
        user.id,
        bridge_ops.LicenseIssueIn(symbols=["GainX 400", "EURUSD"]),
        admin,
        db_session,
    )

    assert issued["email_status"] == "sent"
    assert sent["to"] == user.email
    assert issued["license_key"] in sent["html"]
    assert "&lt;Trader&gt;" in sent["html"]
    assert "GainX 400, EURUSD" in sent["html"]


def test_issued_key_is_hashed_and_binds_to_one_verified_device_and_mt5_account(db_session):
    admin = create_user(db_session, "operator@example.test", verified=True, role="admin")
    user = create_user(db_session, "trader@example.test", verified=True)

    issued = bridge_ops.issue_user_license(
        user.id,
        bridge_ops.LicenseIssueIn(symbols=["EURUSD", "xauusd"]),
        admin,
        db_session,
    )
    assert issued["license_key"].startswith(bridge_ops.LICENSE_PREFIX)

    row = db_session.query(bridge_ops.BridgeLicense).filter_by(user_id=user.id).one()
    assert row.key_hash == bridge_ops._key_hash(issued["license_key"])
    assert issued["license_key"] not in row.key_hash
    assert row.status == "active"

    auth = bridge_ops.WebsiteBridgeAuth()
    result = auth.authenticate("", "", issued["license_key"], "a" * 64)
    assert result.ok
    assert result.username == user.email
    assert result.symbol_whitelist == ["EURUSD", "XAUUSD"]

    bound = auth.bind_session(
        result=result,
        license_key=issued["license_key"],
        hw_fingerprint="a" * 64,
        mt5_account=12345,
        mt5_server="Demo-Server",
    )
    assert bound.ok
    db_session.refresh(row)
    assert row.device_binding_hash == bridge_ops._key_hash("a" * 64)
    assert row.account_binding_hash == bridge_ops._key_hash("demo-server|12345")

    other_device = auth.bind_session(
        result=result,
        license_key=issued["license_key"],
        hw_fingerprint="b" * 64,
        mt5_account=12345,
        mt5_server="Demo-Server",
    )
    other_account = auth.bind_session(
        result=result,
        license_key=issued["license_key"],
        hw_fingerprint="a" * 64,
        mt5_account=98765,
        mt5_server="Demo-Server",
    )
    assert other_device.reason == "device_mismatch"
    assert other_account.reason == "account_mismatch"


def test_license_stores_explicit_broker_symbol_mappings(db_session):
    admin = create_user(db_session, "operator@example.test", verified=True, role="admin")
    user = create_user(db_session, "trader@example.test", verified=True)

    issued = bridge_ops.issue_user_license(
        user.id,
        bridge_ops.LicenseIssueIn(
            symbols=["EURUSD", "XAUUSD"],
            symbol_mappings={"EURUSD": "EURUSD.a", "XAUUSD": "GOLD"},
        ),
        admin,
        db_session,
    )
    result = bridge_ops.WebsiteBridgeAuth().authenticate(
        "", "", issued["license_key"], "a" * 64
    )

    assert result.symbol_whitelist == ["EURUSD", "XAUUSD"]
    assert result.symbol_mappings == {
        "EURUSD": "EURUSD.a",
        "XAUUSD": "GOLD",
    }
    operator_user = next(
        entry for entry in bridge_ops.operator_users(admin, db_session)
        if entry["id"] == user.id
    )
    assert operator_user["license"]["symbol_mappings"] == result.symbol_mappings


def test_license_rejects_mapping_outside_allowlist(db_session):
    admin = create_user(db_session, "operator@example.test", verified=True, role="admin")
    user = create_user(db_session, "trader@example.test", verified=True)

    with pytest.raises(HTTPException) as error:
        bridge_ops.issue_user_license(
            user.id,
            bridge_ops.LicenseIssueIn(
                symbols=["EURUSD"],
                symbol_mappings={"GBPUSD": "GBPUSD.a"},
            ),
            admin,
            db_session,
        )

    assert error.value.status_code == 422


def test_license_rejects_case_colliding_symbol_mappings(db_session):
    admin = create_user(db_session, "operator@example.test", verified=True, role="admin")
    user = create_user(db_session, "trader@example.test", verified=True)

    with pytest.raises(HTTPException) as error:
        bridge_ops.issue_user_license(
            user.id,
            bridge_ops.LicenseIssueIn(
                symbols=["EURUSD"],
                symbol_mappings={
                    "eurusd": "EURUSD.a",
                    "EURUSD": "EURUSD.pro",
                },
            ),
            admin,
            db_session,
        )

    assert error.value.status_code == 422


def test_operator_can_update_persisted_risk_limits_and_auth_returns_them(db_session, monkeypatch):
    admin = create_user(db_session, "risk-admin@example.test", verified=True, role="admin")
    user = create_user(db_session, "risk-trader@example.test", verified=True)
    issued = bridge_ops.issue_user_license(
        user.id,
        bridge_ops.LicenseIssueIn(symbols=["EURUSD"]),
        admin,
        db_session,
    )
    async def close_sessions(stack, user_id):
        return 0

    monkeypatch.setattr(bridge_ops, "_close_user_sessions", close_sessions)
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(bridge_stack=object()))
    )

    updated = asyncio.run(bridge_ops.update_license_risk_settings(
        issued["license_id"],
        bridge_ops.LicenseRiskSettingsIn(
            risk_per_trade_pct=0.5,
            daily_loss_stop_pct=2.5,
        ),
        request,
        admin,
        db_session,
    ))

    result = bridge_ops.WebsiteBridgeAuth().authenticate(
        "", "", issued["license_key"], "a" * 64
    )
    operator_user = next(
        entry for entry in bridge_ops.operator_users(admin, db_session)
        if entry["id"] == user.id
    )
    assert updated["disconnected_sessions"] == 0
    assert result.risk_per_trade_pct == 0.5
    assert result.daily_loss_stop_pct == 2.5
    assert operator_user["license"]["risk_per_trade_pct"] == 0.5
    assert operator_user["license"]["daily_loss_stop_pct"] == 2.5


def test_license_issuance_requires_verified_active_user_and_one_key_per_user(db_session):
    admin = create_user(db_session, "operator@example.test", verified=True, role="admin")
    unverified = create_user(db_session, "unverified@example.test", verified=False)
    with pytest.raises(HTTPException) as error:
        bridge_ops.issue_user_license(
            unverified.id,
            bridge_ops.LicenseIssueIn(symbols=["EURUSD"]),
            admin,
            db_session,
        )
    assert error.value.status_code == 409

    verified = create_user(db_session, "verified@example.test", verified=True)
    bridge_ops.issue_user_license(
        verified.id,
        bridge_ops.LicenseIssueIn(symbols=["EURUSD"]),
        admin,
        db_session,
    )
    with pytest.raises(HTTPException) as duplicate:
        bridge_ops.issue_user_license(
            verified.id,
            bridge_ops.LicenseIssueIn(symbols=["EURUSD"]),
            admin,
            db_session,
        )
    assert duplicate.value.status_code == 409


def test_delivery_events_store_metadata_and_ack_latency(db_session):
    admin = create_user(db_session, "operator@example.test", verified=True, role="admin")
    user = create_user(db_session, "trader@example.test", verified=True)
    client = SimpleNamespace(
        client_id=str(user.id),
        session_id="session-1",
        metadata={"user_id": str(user.id)},
    )
    message = SimpleNamespace(id="signal-1", symbol="EURUSD")
    auth = bridge_ops.WebsiteBridgeAuth()

    auth.record_delivery(client, message, "sent")
    auth.record_ack(
        session_id=client.session_id,
        user_id=client.client_id,
        signal_id=message.id,
        status="filled",
    )

    row = db_session.query(bridge_ops.BridgeSignalDelivery).one()
    assert row.user_id == user.id
    assert row.signal_id == "signal-1"
    assert row.symbol == "EURUSD"
    assert row.status == "filled"
    assert row.sent_at is not None
    assert row.acknowledged_at is not None
    assert row.latency_ms is not None and row.latency_ms >= 0
    assert not hasattr(row, "payload")


def test_bridge_activity_records_fanout_delivery_and_execution_details(db_session):
    user = create_user(db_session, "activity-trader@example.test", verified=True)
    auth = bridge_ops.WebsiteBridgeAuth()
    order = SimpleNamespace(
        kind="open",
        symbol="EURUSD",
        action="BUY",
        risk_pct=2.5,
        sl_points=30.0,
        tp_points=60.0,
        entry_price=1.1,
        volume=0.2,
        position_ticket=12345,
    )
    auth.record_publisher_message(
        publisher_id="operator-1",
        message_id="message-1",
        signal_id="signal-1",
        payload_json='{"sensitive":"must not be copied"}',
        order=order,
    )
    auth.complete_publisher_message(
        publisher_id="operator-1",
        message_id="message-1",
        delivery_count=0,
        order=order,
    )
    client = SimpleNamespace(
        client_id=str(user.id),
        session_id="session-1",
        tier="firm_xl",
    )
    message = SimpleNamespace(
        id="signal-1",
        symbol="EURUSD",
        action=SimpleNamespace(value="BUY"),
    )
    auth.record_delivery(client, message, "sent", order)
    auth.record_ack(
        session_id="session-1",
        user_id=str(user.id),
        signal_id="signal-1",
        status="filled",
        ticket=789,
        price=1.101,
        volume=0.1,
        reason=None,
    )

    events = db_session.query(bridge_ops.BridgeSignalEvent).order_by(
        bridge_ops.BridgeSignalEvent.id
    ).all()
    assert [event.event_type for event in events] == [
        "publisher_received",
        "fanout_completed",
        "client_delivery",
        "client_ack",
    ]
    assert events[0].details_json.find("sensitive") == -1
    assert events[0].symbol == "EURUSD"
    assert events[1].status == "no_recipients"
    assert '"recipient_count":0' in events[1].details_json
    assert events[2].user_id == user.id
    assert events[3].status == "filled"
    assert '"client_ticket":789' in events[3].details_json
    assert '"fill_volume":0.1' in events[3].details_json


def test_client_exit_history_is_idempotent_and_includes_realized_result(db_session):
    user = create_user(db_session, "exit-trader@example.test", verified=True)
    auth = bridge_ops.WebsiteBridgeAuth()
    exit_event = {
        "session_id": "session-1",
        "user_id": str(user.id),
        "signal_id": "client-exit:123456:789",
        "master_ticket": 123,
        "ticket": 456,
        "symbol": "EURUSD",
        "action": "BUY",
        "volume": 0.1,
        "price": 1.105,
        "profit": 5.0,
        "commission": -0.2,
        "swap": 0.0,
        "reason": "take_profit",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }

    auth.record_client_exit(**exit_event)
    auth.record_client_exit(**exit_event)

    rows = db_session.query(bridge_ops.BridgeSignalEvent).filter_by(
        event_type="client_exit"
    ).all()
    assert len(rows) == 1
    assert rows[0].status == "closed"
    assert rows[0].symbol == "EURUSD"
    assert rows[0].action == "BUY"
    assert '"close_reason":"take_profit"' in rows[0].details_json
    assert '"profit":5.0' in rows[0].details_json


def test_activity_endpoint_paginates_and_prunes_only_expired_audit_data(db_session):
    from datetime import timedelta

    admin = create_user(db_session, "activity-admin@example.test", verified=True, role="admin")
    user = create_user(db_session, "activity-user@example.test", verified=True)
    now = bridge_ops._utcnow()
    db_session.add_all([
        bridge_ops.BridgeSignalEvent(
            event_type="publisher_received",
            status="received",
            signal_id=f"signal-{index}",
            user_id=user.id,
            created_at=now - timedelta(minutes=index),
        )
        for index in (1, 2)
    ])
    db_session.add(bridge_ops.BridgeSignalEvent(
        event_type="publisher_received",
        status="received",
        signal_id="expired-signal",
        user_id=user.id,
        created_at=now - timedelta(days=31),
    ))
    db_session.add(bridge_ops.BridgeSignalDelivery(
        session_id="expired-session",
        user_id=user.id,
        signal_id="expired-signal",
        symbol="EURUSD",
        status="sent",
        created_at=now - timedelta(days=31),
    ))
    db_session.add(bridge_ops.BridgePublisherMessage(
        publisher_id="operator-1",
        message_id="expired-message",
        signal_id="expired-signal",
        payload_json="{}",
        received_at=now - timedelta(days=31),
    ))
    db_session.commit()

    first_page = bridge_ops.operator_events(
        admin, db_session, limit=1, before_id=None
    )
    assert len(first_page["events"]) == 1
    assert first_page["has_more"] is True
    second_page = bridge_ops.operator_events(
        admin,
        db_session,
        limit=1,
        before_id=first_page["next_before_id"],
    )
    assert len(second_page["events"]) == 1
    assert second_page["events"][0]["id"] != first_page["events"][0]["id"]
    assert second_page["has_more"] is False
    assert db_session.query(bridge_ops.BridgeSignalEvent).filter_by(
        signal_id="expired-signal"
    ).count() == 0
    assert db_session.query(bridge_ops.BridgeSignalDelivery).filter_by(
        signal_id="expired-signal"
    ).count() == 0
    assert db_session.query(bridge_ops.BridgePublisherMessage).filter_by(
        message_id="expired-message"
    ).count() == 1


def test_publisher_message_ack_replay_requires_completed_fanout(db_session):
    auth = bridge_ops.WebsiteBridgeAuth()
    payload = '{"type":"engine_order","message_id":"message-1"}'
    first = auth.record_publisher_message(
        publisher_id="operator-1",
        message_id="message-1",
        signal_id="signal-1",
        payload_json=payload,
    )
    assert first["completed"] is False
    assert first["duplicate"] is False

    pending_duplicate = auth.record_publisher_message(
        publisher_id="operator-1",
        message_id="message-1",
        signal_id="signal-1",
        payload_json=payload,
    )
    assert pending_duplicate["duplicate"] is True
    assert pending_duplicate["completed"] is False

    auth.complete_publisher_message(
        publisher_id="operator-1",
        message_id="message-1",
        delivery_count=2,
    )
    completed_duplicate = auth.record_publisher_message(
        publisher_id="operator-1",
        message_id="message-1",
        signal_id="signal-1",
        payload_json=payload,
    )
    assert completed_duplicate["completed"] is True
    assert completed_duplicate["delivery_count"] == 2

    with pytest.raises(ValueError, match="different payload"):
        auth.record_publisher_message(
            publisher_id="operator-1",
            message_id="message-1",
            signal_id="different-signal",
            payload_json='{"type":"different"}',
        )


def test_user_bridge_status_uses_authenticated_session_and_client_state(db_session):
    user = create_user(db_session, "connected@example.test", verified=True)
    issued = bridge_ops.issue_user_license(
        user.id,
        bridge_ops.LicenseIssueIn(symbols=["EURUSD"]),
        create_user(db_session, "status-admin@example.test", verified=True, role="admin"),
        db_session,
    )
    license_row = db_session.query(bridge_ops.BridgeLicense).filter_by(
        user_id=user.id
    ).one()
    db_session.add(bridge_ops.BridgeLicenseRiskSettings(
        license_id=license_row.id,
        risk_per_trade_pct=0.5,
        daily_loss_stop_pct=3,
    ))
    db_session.commit()
    session = SimpleNamespace(
        client_id=str(user.id),
        metadata={
            "mt5_account": 123456,
            "mt5_server": "Demo-Server",
            "mt5_connected": True,
            "configured": True,
            "auto_trading": True,
            "auto_trading_blocked": None,
            "is_demo": True,
            "trade_allowed": True,
            "last_heartbeat": "2026-11-20T18:00:00+00:00",
            "account": {
                "currency": "USD",
                "balance": 1000,
                "equity": 1010,
                "margin_free": 900,
                "margin_level": 0,
                "open_positions": 2,
            },
        },
    )
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        bridge_stack=SimpleNamespace(
            registry=SimpleNamespace(all_sessions=lambda: [session])
        )
    )))

    status = bridge_ops.client_bridge_status(request, user, db_session)
    assert status["available"] is True
    assert status["connected"] is True
    assert status["autoTrading"] is True
    assert status["account"]["login"] == 123456
    assert status["account"]["server"] == "Demo-Server"
    assert status["account"]["equity"] == 1010
    assert status["risk"]["riskPerTradeCapPct"] == 0.5
    assert status["risk"]["dailyLossStopPct"] == 3


def test_bridge_publisher_schema_migration_adds_completion_status():
    from sqlalchemy import create_engine, inspect, text

    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE bridge_publisher_messages "
            "(id INTEGER PRIMARY KEY, message_id VARCHAR(128))"
        ))

    bridge_ops.ensure_bridge_publisher_schema(engine)
    bridge_ops.ensure_bridge_publisher_schema(engine)
    columns = {
        column["name"]
        for column in inspect(engine).get_columns("bridge_publisher_messages")
    }
    assert "status" in columns
    engine.dispose()


def test_publisher_order_ack_follows_committed_delivery_and_duplicate_replays_ack(db_session):
    from genx.protocol_engine import EngineSignalAckMsg, parse_engine_message

    events = []
    real_auth = bridge_ops.WebsiteBridgeAuth()

    class RecordingAuth:
        def record_publisher_message(self, **kwargs):
            result = real_auth.record_publisher_message(**kwargs)
            events.append("publisher_record_committed")
            return result

        def complete_publisher_message(self, **kwargs):
            real_auth.complete_publisher_message(**kwargs)
            events.append("publisher_completion_committed")

    class Consumer:
        async def _dispatch_order(self, order, *, strict_delivery):
            assert order.id == "signal-1"
            assert strict_delivery is True
            events.append("delivery_rows_committed")
            return 1

    class Socket:
        sent = []

        async def send_text(self, text):
            events.append("ack_sent")
            self.sent.append(text)

    websocket = Socket()
    stack = SimpleNamespace(consumer=Consumer())
    auth = RecordingAuth()
    message = SimpleNamespace(
        message_id="message-1",
        order=SimpleNamespace(id="signal-1"),
    )
    raw = '{"type":"engine_order","message_id":"message-1"}'

    asyncio.run(bridge_ops._process_publisher_order(
        websocket, stack, auth, "operator-1", message, raw
    ))
    ack = parse_engine_message(websocket.sent[-1])
    assert isinstance(ack, EngineSignalAckMsg)
    assert events == [
        "publisher_record_committed",
        "delivery_rows_committed",
        "publisher_completion_committed",
        "ack_sent",
    ]

    events.clear()
    asyncio.run(bridge_ops._process_publisher_order(
        websocket, stack, auth, "operator-1", message, raw
    ))
    replayed_ack = parse_engine_message(websocket.sent[-1])
    assert isinstance(replayed_ack, EngineSignalAckMsg)
    assert events == ["publisher_record_committed", "ack_sent"]

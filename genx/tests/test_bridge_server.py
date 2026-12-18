# FILE: C:\Users\PC\GenomeX\genx\tests\test_bridge_server.py
# --- BEGIN FILE ---
"""Step 12b probe — bridge/bridge_server.py.

Proves:
  * bridge_server imports (transitively exercising auth_service + client_protocol),
  * the /ws handshake round-trips: valid AuthMsg -> AckMsg(FILLED) + session registered,
  * reject path: bad auth -> ErrorMsg + session NOT registered,
  * parse-fail path: malformed frame -> ErrorMsg, no crash,
  * tier is AuthResult.plan (the §3.1 decision recorded at kickoff),
  * disconnect unregisters AND closes the transport (Fix-2=B),
  * transport.send_raw always receives str (Fix-3=B serialization seam),
  * end-to-end: BUS -> BusConsumer -> serialized JSON on client transport.

Contract note (amended at 15b close, supersedes the 12b O2 note):
  bus_consumer emits `client_protocol.SignalMsg` (amended at 15a-1, O2-C).
  `client_protocol` is the canonical bridge→client wire; `protocol_client`
  is deprecated and untouched. This probe validates bus output against
  `client_protocol.SignalMsg` and bridge_server's own ack output against
  `client_protocol.AckMsg`.

All auth calls use FakeAuthService. No SQLite. No MT5.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from genx import protocol_client as pc
from genx.bridge import bridge_server as bs
from genx.bridge import bus_consumer as bc
from genx.bridge import client_protocol as cp
from genx.bridge import client_registry as cr
from genx.vps_guard import assert_no_mt5_imports


# ---------------- fakes -----------------------------------------------------

class FakeTransport:
    def __init__(self) -> None:
        self.sent: list = []  # must always hold str after Fix-3=B
        self.closed = False
        self.raise_on_send: Optional[Exception] = None

    async def send_raw(self, text) -> None:
        if self.raise_on_send is not None:
            raise self.raise_on_send
        # Fix-3=B invariant: the seam must deliver str.
        assert isinstance(text, str), (
            f"transport.send_raw received {type(text).__name__}, expected str"
        )
        self.sent.append(text)

    async def close(self) -> None:
        self.closed = True


@dataclass
class FakeAuthResult:
    ok: bool
    reason: str = ""
    user_id: str = ""
    username: str = ""
    plan: str = ""
    license_key: str = ""
    expires_at: str = ""
    max_positions: int = 7
    risk_per_trade_pct: float = 0.25
    daily_loss_stop_pct: float = 1.0
    symbol_whitelist: list = field(default_factory=lambda: ["EURUSD"])
    symbol_mappings: dict = field(default_factory=dict)


class FakeAuthService:
    def __init__(self, result: FakeAuthResult) -> None:
        self._result = result
        self.calls: list[dict] = []
        self.ack_calls: list[dict] = []
        self.exit_calls: list[dict] = []

    def authenticate(self, username, sha256_password, license_key, hw_fingerprint):
        self.calls.append(dict(
            username=username, sha256_password=sha256_password,
            license_key=license_key, hw_fingerprint=hw_fingerprint,
        ))
        return self._result

    def record_ack(self, **kwargs):
        self.ack_calls.append(kwargs)

    def record_client_exit(self, **kwargs):
        self.exit_calls.append(kwargs)


def _make_server(
    auth_result: FakeAuthResult,
    transport: FakeTransport,
    *,
    session_id: str = "sid-1",
    registry: Optional[cr.ClientRegistry] = None,
):
    reg = registry if registry is not None else cr.ClientRegistry()
    auth = FakeAuthService(auth_result)
    server = bs.BridgeServer(
        registry=reg,
        auth=auth,
        transport_factory=lambda sid: transport,
        session_id_factory=lambda: session_id,
    )
    return server, reg, auth


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _auth_frame(**over) -> str:
    base = dict(
        type="auth",
        username="alice",
        password_hash="a" * 64,
        license="LIC-KEY",
        mt5_account=123456,
        hw_fingerprint="fp-1",
    )
    base.update(over)
    return cp.AuthMsg(**base).model_dump_json()


# ---------------- guard -----------------------------------------------------

def test_bridge_server_passes_vps_guard():
    root = Path(bs.__file__).resolve().parent.parent
    assert_no_mt5_imports([root / "bridge", root / "client"])


def test_bridge_server_module_imports_no_mt5_or_operator():
    src = inspect.getsource(bs)
    assert "MetaTrader5" not in src
    assert "money_management" not in src
    assert "operator_pc" not in src


# ---------------- happy path -----------------------------------------------

def test_happy_path_auth_registers_session_and_acks():
    async def go():
        transport = FakeTransport()
        result = FakeAuthResult(
            ok=True, user_id="u1", username="alice", plan="pro",
            license_key="LIC-KEY", expires_at="2030-01-01",
            max_positions=7, symbol_whitelist=["EURUSD", "XAUUSD"],
            risk_per_trade_pct=0.5, daily_loss_stop_pct=2.5,
        )
        server, reg, auth = _make_server(result, transport)
        sid = server.accept()

        returned = await server.handle_frame(sid, _auth_frame())

        assert returned is not None
        session = reg.get(sid)
        assert session is not None
        assert session.tier == "pro"
        assert session.client_id == "u1"
        assert session.metadata["plan"] == "pro"
        assert session.metadata["mt5_account"] == 123456
        assert session.metadata["mt5_server"] == ""
        assert "license_key" not in session.metadata

        assert len(auth.calls) == 1
        call = auth.calls[0]
        assert call["username"] == "alice"
        assert call["sha256_password"] == "a" * 64
        assert call["license_key"] == "LIC-KEY"
        assert call["hw_fingerprint"] == "fp-1"

        messages = [cp.parse_message(frame) for frame in transport.sent]
        assert isinstance(messages[0], cp.HelloMsg)
        assert messages[0].session_id == sid
        assert isinstance(messages[1], cp.ConfigMsg)
        assert messages[1].symbols_allowed == ["EURUSD", "XAUUSD"]
        assert messages[1].max_positions == 7
        assert messages[1].max_per_symbol == 7
        assert messages[1].risk_per_trade_pct == 0.5
        assert messages[1].daily_loss_stop_pct == 2.5
        ack = messages[-1]
        assert isinstance(ack, cp.AckMsg)
        assert ack.id == sid
        assert ack.status is cp.AckStatus.FILLED  # FILLED, not OK

    _run(go())


def test_client_heartbeat_updates_account_and_automation_metadata():
    async def go():
        transport = FakeTransport()
        result = FakeAuthResult(
            ok=True, user_id="u1", username="alice", plan="pro",
            license_key="LIC-KEY",
        )
        server, registry, _ = _make_server(result, transport)
        sid = server.accept()
        await server.handle_frame(sid, _auth_frame(
            mt5_account=123456,
            mt5_server="Demo-Server",
        ))
        heartbeat = cp.ClientHeartbeatMsg(
            mt5_connected=True,
            auto_trading=True,
            configured=True,
            mt5_account=123456,
            mt5_server="Demo-Server",
            currency="USD",
            balance=1000,
            equity=1010,
            margin_free=900,
            margin_level=0,
            open_positions=2,
            trade_allowed=True,
            is_demo=True,
        )
        await server.handle_frame(sid, heartbeat.model_dump_json())
        return registry.get(sid).metadata

    metadata = _run(go())
    assert metadata["auto_trading"] is True
    assert metadata["configured"] is True
    assert metadata["mt5_account"] == 123456
    assert metadata["mt5_server"] == "Demo-Server"
    assert metadata["is_demo"] is True
    assert metadata["account"]["equity"] == 1010
    assert metadata["account"]["open_positions"] == 2


def test_execution_ack_details_are_forwarded_to_audit_recorder():
    async def go():
        transport = FakeTransport()
        server, _, auth = _make_server(
            FakeAuthResult(ok=True, user_id="u1", username="alice", plan="pro"),
            transport,
        )
        sid = server.accept()
        await server.handle_frame(sid, _auth_frame())
        ack = cp.AckMsg(
            id="ord_123",
            status=cp.AckStatus.FILLED,
            ticket=456,
            price=1.101,
            volume=0.25,
        )
        await server.handle_frame(sid, ack.model_dump_json())
        return auth.ack_calls

    calls = _run(go())
    assert calls == [{
        "session_id": "sid-1",
        "user_id": "u1",
        "signal_id": "ord_123",
        "status": "filled",
        "ticket": 456,
        "price": 1.101,
        "volume": 0.25,
        "new_sl": None,
        "reason": None,
    }]


def test_client_exit_is_persisted_before_receiving_idempotent_ack():
    async def go():
        transport = FakeTransport()
        server, _, auth = _make_server(
            FakeAuthResult(ok=True, user_id="u1", username="alice", plan="pro"),
            transport,
        )
        sid = server.accept()
        await server.handle_frame(sid, _auth_frame())
        transport.sent.clear()
        message = cp.TradeExitMsg(
            id="client-exit:123456:789",
            master_ticket=123,
            ticket=456,
            symbol="EURUSD",
            action=cp.Action.BUY,
            volume=0.1,
            price=1.105,
            profit=5.0,
            commission=-0.2,
            swap=0,
            reason="take_profit",
            occurred_at="2027-01-01T00:00:00+00:00",
        )
        await server.handle_frame(sid, message.model_dump_json())
        return auth.exit_calls, cp.parse_message(transport.sent[-1])

    calls, response = _run(go())
    assert calls == [{
        "session_id": "sid-1",
        "user_id": "u1",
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
        "occurred_at": "2027-01-01T00:00:00+00:00",
    }]
    assert isinstance(response, cp.TradeExitAckMsg)
    assert response.id == "client-exit:123456:789"


def test_auth_config_uses_client_broker_symbol_mappings():
    async def go():
        transport = FakeTransport()
        result = FakeAuthResult(
            ok=True,
            user_id="u1",
            username="alice",
            plan="pro",
            max_positions=3,
            symbol_whitelist=["EURUSD"],
            symbol_mappings={"EURUSD": "EURUSD.a"},
        )
        server, registry, _ = _make_server(result, transport)
        sid = server.accept()
        await server.handle_frame(sid, _auth_frame())

        config = cp.parse_message(transport.sent[1])
        assert isinstance(config, cp.ConfigMsg)
        assert config.symbols_allowed == ["EURUSD.a"]
        assert config.symbol_mappings == {"EURUSD": "EURUSD.a"}
        assert registry.get(sid).metadata["symbol_mappings"] == {
            "EURUSD": "EURUSD.a"
        }

    _run(go())


# ---------------- reject path ----------------------------------------------

def test_auth_reject_sends_error_and_does_not_register():
    async def go():
        transport = FakeTransport()
        result = FakeAuthResult(ok=False, reason="bad password")
        server, reg, _ = _make_server(result, transport)
        sid = server.accept()

        out = await server.handle_frame(sid, _auth_frame())

        assert out is None
        assert reg.get(sid) is None
        assert len(reg) == 0
        err = cp.parse_message(transport.sent[-1])
        assert isinstance(err, cp.ErrorMsg)
        assert "bad password" in err.msg

    _run(go())


def test_parse_failure_sends_error_and_does_not_register():
    async def go():
        transport = FakeTransport()
        result = FakeAuthResult(
            ok=True,
            user_id="u1",
            username="alice",
            plan="pro",
            symbol_whitelist=["EURUSD"],
        )
        server, reg, _ = _make_server(result, transport)
        sid = server.accept()

        out = await server.handle_frame(sid, "{not json")

        assert out is None
        assert reg.get(sid) is None
        err = cp.parse_message(transport.sent[-1])
        assert isinstance(err, cp.ErrorMsg)

    _run(go())


# ---------------- pre-auth gate --------------------------------------------

def test_non_auth_frame_before_auth_is_rejected():
    async def go():
        transport = FakeTransport()
        server, reg, _ = _make_server(FakeAuthResult(ok=True), transport)
        sid = server.accept()

        out = await server.handle_frame(sid, cp.HeartbeatMsg().model_dump_json())
        assert out is None
        assert reg.get(sid) is None
        err = cp.parse_message(transport.sent[-1])
        assert isinstance(err, cp.ErrorMsg)
        assert "not authenticated" in err.msg

    _run(go())


# ---------------- disconnect ----------------------------------------------

def test_disconnect_unregisters_and_closes_transport():
    async def go():
        transport = FakeTransport()
        result = FakeAuthResult(
            ok=True,
            user_id="u1",
            username="alice",
            plan="pro",
            symbol_whitelist=["EURUSD"],
        )
        server, reg, _ = _make_server(result, transport)
        sid = server.accept()
        await server.handle_frame(sid, _auth_frame())
        assert reg.get(sid) is not None

        await server.disconnect(sid)
        assert reg.get(sid) is None
        assert transport.closed is True  # Fix-2=B: transport closes

        # second disconnect is a no-op
        await server.disconnect(sid)
        assert transport.closed is True

    _run(go())


# ---------------- end-to-end: step 11 + 12a + 12b interlock -------------

def test_bus_consumer_dispatches_to_bridge_server_registered_session():
    """An Order on BUS reaches the client, serialized as JSON text.

    Amended at 15b close: bus_consumer emits client_protocol.SignalMsg
    (15a-1, O2-C). We validate the wire output against
    client_protocol.SignalMsg — the canonical bridge→client wire.
    protocol_client is deprecated and untouched.
    """
    from datetime import datetime, timezone
    from genx import signal_bus as sb

    async def go():
        transport = FakeTransport()
        result = FakeAuthResult(ok=True, user_id="u1", username="alice", plan="pro")
        server, reg, _ = _make_server(result, transport)
        sid = server.accept()
        await server.handle_frame(sid, _auth_frame())
        transport.sent.clear()  # drop the ack; we only want the signal

        order = sb.Order(
            kind="open", symbol="EURUSD", tier="pro", id="o1",
            created_at=datetime.now(timezone.utc), comment="hi",
            risk_pct=1.0, sl_points=20.0, tp_points=40.0,
            entry_price=1.10, action="BUY", position_ticket=12345,
        )
        consumer = bc.BusConsumer(registry=reg, bus=None)
        await consumer._dispatch_order(order)

        assert len(transport.sent) == 1
        # Fix-3=B: transport.send_raw must receive str, always.
        assert isinstance(transport.sent[0], str), (
            f"expected serialized str on the wire; "
            f"got {type(transport.sent[0]).__name__}"
        )
        # Sanity: it's JSON of a signal frame.
        payload = json.loads(transport.sent[0])
        assert payload["type"] == "signal"
        assert payload["symbol"] == "EURUSD"
        assert payload["tier"] == "pro"
        # 15a-1/O2-C: validate against the *producing* side's contract.
        sig = cp.SignalMsg.model_validate_json(transport.sent[0])
        assert isinstance(sig, cp.SignalMsg)
        assert sig.symbol == "EURUSD"
        assert sig.action is cp.Action.BUY
        assert sig.master_ticket == 12345

    _run(go())


# ---------------- cross-check: AckMsg/AuthMsg shape ---------------------

def test_auth_msg_fields_match_authenticate_signature():
    fields = cp.AuthMsg.model_fields
    for name in ("username", "password_hash", "license", "hw_fingerprint"):
        assert name in fields, name


# --- END FILE ---
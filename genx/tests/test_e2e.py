# FILE: C:\Users\PC\GenomeX\genx\tests\test_e2e.py
# --- BEGIN FILE ---
"""Step 17 probe — end-to-end acceptance across the rebuilt seams.

Proves the full chain with every external boundary faked:

    operator Order (signal_bus)
      -> BusConsumer._dispatch_order            [step 11 / 15a-1]
      -> client_protocol.SignalMsg on the wire  [step 11, O2-C]
      -> FakeWebSocket (transport)              [step 15a-2 shape]
      -> BridgeClient.handle_frame              [step 15b]
      -> FakeMT5.order_send (R3 shape)          [step 15b]
      -> AckMsg(FILLED) back up the wire        [step 15b]
      -> BridgeServer.handle_frame parses it    [step 12b]

Scope note (recorded at 17 kickoff): this does NOT drive run_all.serve_ws
end-to-end. Each seam's *transport* was proven at its own step (15c proved
the ws accept loop with an injected ws_serve). Step 17 proves the seams
*compose* — wire compatibility, field names, ack round-trip. Deployment
(real FastAPI entry, real MT5, real websockets, process management) is out
of scope per the original handoff's closing line.

The ack-ingress assertion is parse-only by design: it proves the VPS accepts
the client's AckMsg without crashing. Asserting _pending_acks matching would
require reading BridgeServer.handle_frame's internals; recorded as a
follow-up, not required to close the rebuild.

No real MT5. No real websockets. No SQLite. No filesystem writes.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

from genx import signal_bus as sb
from genx.bridge import bridge_server as bs
from genx.bridge import bus_consumer as bc
from genx.bridge import client_protocol as cp
from genx.bridge import client_registry as cr
from genx.client_pc import bridge_client as bcpc
from genx.vps_guard import assert_no_mt5_imports


# ---------------- fakes -----------------------------------------------------

class FakeWebSocket:
    """Duplex-ish fake: collects str sends; can be primed with incoming frames.

    Shape matches the `websockets` connection subset that WebSocketTransport
    duck-types (.send(str) / .close()) and that BridgeClient's wire callable
    targets (wire: Callable[[str], Awaitable[None]]).
    """
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.closed = False

    async def send(self, message: str) -> None:
        assert isinstance(message, str), (
            f"FakeWebSocket.send got {type(message).__name__}, expected str"
        )
        self.sent.append(message)

    async def close(self) -> None:
        self.closed = True


class FakeMT5:
    """Duck-types the MT5 public surface BridgeClient uses (R3 shapes).

    Records every order_send request; returns retcode 10009 (DONE) so
    BridgeClient emits AckMsg(status=FILLED).

    Constants mirror MetaTrader5's; ORDER_TIME_GTC was added after 17's first
    attempt (BridgeClient reads it; the probe fake must supply it).
    """
    # MT5 constants BridgeClient references.
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = 6
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_TIME_GTC = 0
    ORDER_FILLING_IOC = 1
    TRADE_RETCODE_DONE = 10009

    def __init__(self) -> None:
        self.sent_requests: list[dict] = []
        self.positions: list = []

    def order_send(self, request: dict):
        self.sent_requests.append(request)

        class _Ret:
            retcode = FakeMT5.TRADE_RETCODE_DONE
            order = 111
            deal = 222
            comment = "ok"
        return _Ret()

    def positions_get(self, **kwargs):
        return list(self.positions)


class FakeAuthResult:
    ok = True
    reason = ""
    user_id = "u1"
    username = "alice"
    plan = "pro"
    license_key = "LIC-KEY"
    expires_at = "2030-01-01"
    max_positions = 7
    symbol_whitelist = ["EURUSD"]


class FakeAuthService:
    def authenticate(self, username, sha256_password, license_key, hw_fingerprint):
        return FakeAuthResult()


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _auth_frame() -> str:
    return cp.AuthMsg(
        type="auth",
        username="alice",
        password_hash="a" * 64,
        license="LIC-KEY",
        mt5_account=123456,
        hw_fingerprint="fp-1",
    ).model_dump_json()


# ---------------- guard -----------------------------------------------------

def test_e2e_passes_vps_guard():
    import genx.bridge as _b
    root = __import__("pathlib").Path(_b.__file__).resolve().parent.parent
    assert_no_mt5_imports([root / "bridge", root / "client"])


# ---------------- the chain -------------------------------------------------

def test_e2e_order_to_client_to_mt5_to_ack_to_vps():
    """The whole rebuilt pipeline, once, with every boundary faked."""

    async def go():
        # --- VPS side: registry + server + consumer on the same bus -------
        registry = cr.ClientRegistry()
        server = bs.BridgeServer(
            registry=registry,
            auth=FakeAuthService(),
            transport_factory=lambda sid: (_ for _ in ()).throw(
                AssertionError("e2e uses accept(transport=...); factory must not fire")
            ),
            session_id_factory=lambda: "sid-e2e-1",
        )
        bus = sb.SignalBus()
        consumer = bc.BusConsumer(registry=registry, bus=bus)

        # --- client transport: the ws the client will talk over -----------
        client_ws = FakeWebSocket()

        # --- VPS transport: server-side wrapper on the SAME ws ------------
        # Server sends go through WebSocketTransport(client_ws); client sends
        # go through its `wire` callable, which also targets client_ws.
        from genx.bridge import bridge_transport as bt
        server_transport = bt.WebSocketTransport(client_ws)
        sid = server.accept(transport=server_transport)
        assert sid == "sid-e2e-1"

        # --- client-side: BridgeClient driving FakeMT5 ---------------------
        mt5 = FakeMT5()
        async def _wire(text: str) -> None:
            await client_ws.send(text)
        client = bcpc.BridgeClient(mt5, _wire)

        # --- auth the session so the registry has it ----------------------
        # The consumer iterates registry.iter_clients_for_tier, so auth must
        # have registered the session before dispatch.
        await server.handle_frame(sid, _auth_frame())
        assert registry.get(sid) is not None
        assert registry.get(sid).tier == "pro"
        # Drain the auth ack so we can look only at signal/ack traffic later.
        client_ws.sent.clear()

        # --- operator side: one Order onto the bus ------------------------
        order = sb.Order(
            kind="open", symbol="EURUSD", tier="pro", id="o-e2e-1",
            created_at=datetime.now(timezone.utc), comment="e2e",
            risk_pct=1.0, sl_points=20.0, tp_points=40.0,
            entry_price=1.10, action="BUY",
        )
        await consumer._dispatch_order(order)  # noqa: SLF001 — the seams' seam

        # --- assert: exactly one signal frame on the wire, as str ---------
        assert len(client_ws.sent) == 1, (
            f"expected one signal frame on the wire, got {len(client_ws.sent)}: "
            f"{client_ws.sent!r}"
        )
        raw_signal = client_ws.sent[0]
        assert isinstance(raw_signal, str)
        sig = cp.SignalMsg.model_validate_json(raw_signal)
        assert sig.id == "o-e2e-1"
        assert sig.symbol == "EURUSD"
        assert sig.action is cp.Action.BUY
        assert sig.tier == "pro"

        # --- deliver the signal to the client -----------------------------
        await client.handle_frame(raw_signal)

        # --- assert: FakeMT5 saw exactly one open, R3-shaped --------------
        assert len(mt5.sent_requests) == 1, (
            f"expected one MT5 order_send, got {len(mt5.sent_requests)}"
        )
        req = mt5.sent_requests[0]
        assert req["action"] == FakeMT5.TRADE_ACTION_DEAL
        assert req["type"] == FakeMT5.ORDER_TYPE_BUY
        assert req["symbol"] == "EURUSD"
        assert req["volume"] > 0
        # sl/tp computed client-side from points + entry (spec: no fabrication)
        assert "sl" in req and "tp" in req
        assert req["sl"] < req["tp"], "BUY: sl must be below tp"

        # --- assert: client emitted an AckMsg(FILLED) back up the wire ----
        ack_frames = [
            m for m in client_ws.sent
            if isinstance(m, str) and json.loads(m).get("type") == "ack"
        ]
        assert len(ack_frames) == 1, (
            f"expected exactly one ack frame, got {ack_frames!r}"
        )
        ack = cp.parse_message(ack_frames[0])
        assert isinstance(ack, cp.AckMsg)
        assert ack.status is cp.AckStatus.FILLED
        assert ack.id == "o-e2e-1"

        # --- VPS side: the ack comes back in without crashing -------------
        # Parse-only by design (see module docstring). If this ever needs to
        # assert _pending_acks matching, that is a separate amendment.
        out = await server.handle_frame(sid, ack_frames[0])
        # handle_frame may or may not return something for an AckMsg; the
        # contract we assert is: no exception, session still alive.
        assert registry.get(sid) is not None

        # --- cleanup idempotency: disconnect closes the transport ---------
        await server.disconnect(sid)
        assert client_ws.closed is True
        assert registry.get(sid) is None
        # BusConsumer.stop() must be safe even if run() never started.
        await consumer.stop()

    _run(go())


# ---------------- negative path: rejected ack -----------------------------

def test_e2e_mt5_reject_produces_rejected_ack():
    """A non-DONE retcode from MT5 surfaces as AckMsg(REJECTED), not a crash."""

    async def go():
        registry = cr.ClientRegistry()
        server = bs.BridgeServer(
            registry=registry,
            auth=FakeAuthService(),
            transport_factory=lambda sid: (_ for _ in ()).throw(
                AssertionError("must use accept(transport=...)")
            ),
            session_id_factory=lambda: "sid-e2e-2",
        )
        bus = sb.SignalBus()
        consumer = bc.BusConsumer(registry=registry, bus=bus)

        client_ws = FakeWebSocket()
        from genx.bridge import bridge_transport as bt
        sid = server.accept(transport=bt.WebSocketTransport(client_ws))
        await server.handle_frame(sid, _auth_frame())
        client_ws.sent.clear()

        class _RejectMT5(FakeMT5):
            def order_send(self, request):
                self.sent_requests.append(request)
                class _Ret:
                    retcode = 10004  # REQUOTE — not DONE
                    order = 0
                    deal = 0
                    comment = "requote"
                return _Ret()

        mt5 = _RejectMT5()
        async def _wire(text: str) -> None:
            await client_ws.send(text)
        client = bcpc.BridgeClient(mt5, _wire)

        order = sb.Order(
            kind="open", symbol="EURUSD", tier="pro", id="o-e2e-2",
            created_at=datetime.now(timezone.utc), comment="e2e-reject",
            risk_pct=1.0, sl_points=20.0, tp_points=40.0,
            entry_price=1.10, action="BUY",
        )
        await consumer._dispatch_order(order)  # noqa: SLF001

        raw_signal = client_ws.sent[0]
        await client.handle_frame(raw_signal)

        ack_frames = [
            m for m in client_ws.sent
            if isinstance(m, str) and json.loads(m).get("type") == "ack"
        ]
        assert len(ack_frames) == 1
        ack = cp.parse_message(ack_frames[0])
        assert isinstance(ack, cp.AckMsg)
        assert ack.status is cp.AckStatus.REJECTED

        await server.disconnect(sid)
        await consumer.stop()

    _run(go())


# --- END FILE ---
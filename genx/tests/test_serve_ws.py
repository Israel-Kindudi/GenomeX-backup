# FILE: C:\Users\PC\GenomeX\genx\tests\test_serve_ws.py
# --- BEGIN FILE ---
"""Step 15c probe — bridge/run_all.py serve_ws (real websockets path).

Proves:
  * serve_ws lazy-imports websockets (no module-load import) by accepting
    an injected ws_serve,
  * the handler allocates a session via server.accept(), wraps the ws in
    WebSocketTransport, attaches it (Fix-2=B map), feeds frames through
    handle_frame, and disconnects on ws close,
  * auth frame -> AckMsg(FILLED) on the wire, session registered,
  * attach_transport places the transport where disconnect() finds it,
  * run_all.main(serve_ws_mode=True) starts serve_ws and returns the stack.

No real websockets. No SQLite. No MT5.
"""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path

from genx import signal_bus as sb
from genx.bridge import client_protocol as cp
from genx.bridge import run_all as ra
from genx.vps_guard import assert_no_mt5_imports


# ---------------- fakes -----------------------------------------------------

class FakeWebSocket:
    """Duck-types the websockets connection: async send/close + async iteration."""
    def __init__(self, incoming: list[str]) -> None:
        self._incoming = list(incoming)
        self.sent: list[str] = []
        self.closed = False

    async def send(self, message: str) -> None:
        assert isinstance(message, str), (
            f"FakeWebSocket.send got {type(message).__name__}, expected str"
        )
        self.sent.append(message)

    async def close(self) -> None:
        self.closed = True

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._incoming:
            raise StopAsyncIteration
        return self._incoming.pop(0)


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


class FakeWebsocketsServer:
    """The object ws_serve returns. We only need to know it round-trips."""
    def __init__(self, handler):
        self.handler = handler


def _auth_frame() -> str:
    return cp.AuthMsg(
        type="auth",
        username="alice",
        password_hash="a" * 64,
        license="LIC-KEY",
        mt5_account=123456,
        hw_fingerprint="fp-1",
    ).model_dump_json()


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ---------------- guard -----------------------------------------------------

def test_run_all_has_no_module_load_websockets_import():
    """serve_ws must lazy-import websockets; module load must not import it."""
    src = inspect.getsource(ra)
    tree = __import__("ast").parse(src)
    toplevel_imports: set[str] = set()
    for node in tree.body:
        if isinstance(node, __import__("ast").ImportFrom) and node.module:
            toplevel_imports.add(node.module)
        if isinstance(node, __import__("ast").Import):
            for alias in node.names:
                toplevel_imports.add(alias.name)
    assert "websockets" not in toplevel_imports, (
        "run_all imports websockets at module load; must be lazy inside serve_ws"
    )


def test_run_all_passes_vps_guard():
    root = Path(ra.__file__).resolve().parent.parent
    assert_no_mt5_imports([root / "bridge", root / "client"])


# ---------------- serve_ws handler behaviour -------------------------------

def test_serve_ws_handler_auths_and_acks_on_wire():
    async def go():
        stack = ra.build_stack(auth=FakeAuthService(), bus=sb.SignalBus())
        ws = FakeWebSocket(incoming=[_auth_frame()])
        captured = {}

        async def fake_ws_serve(handler, host, port):
            captured["handler"] = handler
            captured["host"] = host
            captured["port"] = port
            return FakeWebsocketsServer(handler)

        server = await ra.serve_ws("127.0.0.1", 9000, stack, ws_serve=fake_ws_serve)
        assert isinstance(server, FakeWebsocketsServer)
        assert captured["host"] == "127.0.0.1"
        assert captured["port"] == 9000

        await captured["handler"](ws)

        # Session was registered then unregistered (ws exhausted -> finally).
        assert len(stack.registry) == 0
        # At least the auth ack was emitted, as str.
        assert ws.sent, "expected an outbound frame on the ws"
        assert all(isinstance(m, str) for m in ws.sent)
        ack = cp.parse_message(ws.sent[-1])
        assert isinstance(ack, cp.AckMsg)
        assert ack.status is cp.AckStatus.FILLED

    _run(go())


def test_serve_ws_attach_transport_then_disconnect_closes_it():
    async def go():
        stack = ra.build_stack(auth=FakeAuthService(), bus=sb.SignalBus())
        ws = FakeWebSocket(incoming=[_auth_frame()])
        captured = {}

        async def fake_ws_serve(handler, host, port):
            captured["handler"] = handler
            return FakeWebsocketsServer(handler)

        await ra.serve_ws("127.0.0.1", 9000, stack, ws_serve=fake_ws_serve)
        await captured["handler"](ws)

        # After handler returns, the ws must have been closed by disconnect().
        assert ws.closed is True

    _run(go())


def test_serve_ws_bad_frame_sends_error_then_closes():
    async def go():
        stack = ra.build_stack(auth=FakeAuthService(), bus=sb.SignalBus())
        ws = FakeWebSocket(incoming=["{not json"])
        captured = {}

        async def fake_ws_serve(handler, host, port):
            captured["handler"] = handler
            return FakeWebsocketsServer(handler)

        await ra.serve_ws("127.0.0.1", 9000, stack, ws_serve=fake_ws_serve)
        await captured["handler"](ws)

        assert ws.sent, "expected an ErrorMsg for malformed frame"
        err = cp.parse_message(ws.sent[-1])
        assert isinstance(err, cp.ErrorMsg)
        assert ws.closed is True
        assert len(stack.registry) == 0

    _run(go())


def test_serve_ws_multiple_frames_on_one_connection():
    async def go():
        stack = ra.build_stack(auth=FakeAuthService(), bus=sb.SignalBus())
        ws = FakeWebSocket(incoming=[_auth_frame(), cp.HeartbeatMsg().model_dump_json()])
        captured = {}

        async def fake_ws_serve(handler, host, port):
            captured["handler"] = handler
            return FakeWebsocketsServer(handler)

        await ra.serve_ws("127.0.0.1", 9000, stack, ws_serve=fake_ws_serve)
        await captured["handler"](ws)

        # auth ack + at least one heartbeat-related outbound or none; key: no crash,
        # ws closed, session cleaned up.
        assert ws.closed is True
        assert len(stack.registry) == 0

    _run(go())


# ---------------- main(serve_ws_mode=True) --------------------------------

def test_main_serve_ws_mode_starts_serve_ws_and_returns_stack():
    async def go():
        stack_out = {}

        async def fake_ws_serve(handler, host, port):
            # Do not invoke handler; we're only proving main wired serve_ws.
            stack_out["started"] = True
            return FakeWebsocketsServer(handler)

        stack = await ra.main(
            auth=FakeAuthService(),
            bus=sb.SignalBus(),
            serve_ws_mode=True,
            ws_host="127.0.0.1",
            ws_port=9001,
            ws_serve=fake_ws_serve,
        )
        assert isinstance(stack, ra.WiredStack)
        assert stack_out.get("started") is True

    _run(go())


def test_main_without_serve_ws_mode_still_requires_injected_deps():
    async def go():
        try:
            await ra.main(
                auth=FakeAuthService(),
                bus=sb.SignalBus(),
            )
        except NotImplementedError:
            return
        raise AssertionError("expected NotImplementedError without injected deps")

    _run(go())


# --- END FILE ---
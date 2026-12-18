# FILE: C:\Users\PC\GenomeX\genx\tests\test_run_all.py
# --- BEGIN FILE ---
"""Step 14 probe — bridge/run_all.py (VPS-side composition root, complete).

Proves:
  * build_stack() wires the SAME registry (BridgeServer <-> BusConsumer) and
    SAME bus (EngineEndpoint <-> BusConsumer) and SAME sinks
    (EngineEndpoint <-> TerminalDashboard).
  * EngineEndpoint is constructed only when engine_auth_token is provided.
  * TerminalDashboard reflects live consumer dispatch after a BUS order.
  * AdminDashboard reads auth + registry.
  * Sinks written by EngineEndpoint.handle_frame are visible in the terminal
    dashboard's snapshot (writer <-> reader seam).
  * serve() drives accept loop through server.handle_frame, runs consumer,
    disconnects last session on exit.
  * End-to-end via main(): auth handshake + BUS order reaches the client
    transport; registry empty after; transport closed.
  * No MT5 / no operator / no FastAPI in run_all.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Optional

import pytest

from genx import protocol_client as pc
from genx import signal_bus as sb
from genx.bridge import bridge_server as bs
from genx.bridge import client_protocol as cp
from genx.bridge import client_registry as cr
from genx.bridge import run_all
from genx.vps_guard import assert_no_mt5_imports


# ---------------- fakes -----------------------------------------------------

class FakeTransport:
    def __init__(self) -> None:
        self.sent: list = []
        self.closed = False

    async def send_raw(self, text) -> None:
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
    symbol_whitelist: list = field(default_factory=lambda: ["EURUSD"])


class FakeAuthService:
    def __init__(self, result: FakeAuthResult) -> None:
        self._result = result
        self.calls: list[dict] = []
        self._users: list[Any] = []

    def authenticate(self, username, sha256_password, license_key, hw_fingerprint):
        self.calls.append(dict(
            username=username, sha256_password=sha256_password,
            license_key=license_key, hw_fingerprint=hw_fingerprint,
        ))
        return self._result

    def list_users(self) -> list[Any]:
        return list(self._users)

    def list_licenses_for_user(self, user_id: str) -> list[Any]:
        return []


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


def _make_accept_loop(frames: list[str]):
    """Yields (session_id, raw) tuples. Calls server.accept() FIRST."""
    async def _loop(server):
        session_id = server.accept()
        for raw in frames:
            yield session_id, raw
    return _loop


def _open_order() -> sb.Order:
    return sb.Order(
        kind="open", symbol="EURUSD", tier="pro", id="o1",
        created_at=datetime.now(timezone.utc), comment="hi",
        risk_pct=1.0, sl_points=20.0, tp_points=40.0,
        entry_price=1.10, action="BUY",
    )


# ---------------- guard -----------------------------------------------------

def test_run_all_passes_vps_guard():
    root = Path(run_all.__file__).resolve().parent.parent
    assert_no_mt5_imports([root / "bridge", root / "client"])


def test_run_all_imports_no_mt5_or_operator_or_fastapi():
    src = inspect.getsource(run_all)
    import ast
    tree = ast.parse(src)
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mods.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                mods.add(node.module.split(".")[0])
    for forbidden in ("MetaTrader5", "money_management_alpha",
                      "money_management_pro_v3", "live_trading_edgefilter_alpha",
                      "live_trading_ml_gate_v2",
                      "operator_pc", "fastapi", "uvicorn", "starlette"):
        assert forbidden not in mods, f"forbidden import: {forbidden}"


# ---------------- wiring identity (step 12c + 14) -------------------------

def test_build_stack_shares_registry_bus_sinks():
    bus = sb.SignalBus()
    auth = FakeAuthService(FakeAuthResult(ok=True, plan="pro"))
    sinks = {"hello": {}, "account": {}, "positions": {}}
    stack = run_all.build_stack(
        auth=auth,
        bus=bus,
        engine_auth_token="tok",
        transport_factory=lambda sid: FakeTransport(),
        sinks=sinks,
    )
    # Registry shared between server and consumer.
    assert stack.registry is stack.server._registry  # noqa: SLF001
    assert stack.consumer.registry is stack.registry
    # Bus shared between consumer and endpoint.
    assert stack.consumer.bus is bus
    assert stack.endpoint is not None
    # Dashboards read from the same registry / stats / sinks.
    assert stack.terminal.registry is stack.registry
    assert stack.terminal.consumer_stats is stack.consumer._stats  # noqa: SLF001
    assert stack.terminal.sinks is sinks
    assert stack.admin.registry is stack.registry
    assert stack.admin.auth is auth
    # Sinks dict is populated.
    assert set(stack.sinks.keys()) == {"hello", "account", "positions"}


def test_build_stack_no_engine_token_means_no_endpoint():
    stack = run_all.build_stack(
        auth=FakeAuthService(FakeAuthResult(ok=True, plan="pro")),
        bus=sb.SignalBus(),
        engine_auth_token="",
        transport_factory=lambda sid: FakeTransport(),
    )
    assert stack.endpoint is None
    # But the dashboards are still constructed and functional.
    assert stack.terminal is not None
    assert stack.admin is not None


# ---------------- sink writer <-> terminal dashboard reader --------------

def test_endpoint_sink_writes_are_visible_to_terminal_dashboard():
    async def go():
        stack = run_all.build_stack(
            auth=FakeAuthService(FakeAuthResult(ok=True, plan="pro")),
            bus=sb.SignalBus(),
            engine_auth_token="tok",
            transport_factory=lambda sid: FakeTransport(),
        )
        # Write directly into the sink (bypassing EngineEndpoint.handle_frame's
        # Pydantic frame decoding — that's step 10's tested surface).
        stack.sinks["hello"]["status"] = "online"
        stack.sinks["account"]["balance"] = 1000.0

        snap = stack.terminal.snapshot()
        assert snap["engine"]["hello"]["wired"] is True
        assert snap["engine"]["hello"]["items"] == 1
        assert snap["engine"]["hello"]["data"] == {"status": "online"}
        assert snap["engine"]["account"]["wired"] is True
        assert snap["engine"]["positions"]["wired"] is True
        assert snap["engine"]["positions"]["items"] == 0

    _run(go())


# ---------------- terminal reflects live consumer dispatch ---------------

def test_terminal_dashboard_reflects_consumer_stats_after_dispatch():
    async def go():
        transport = FakeTransport()
        auth = FakeAuthService(FakeAuthResult(
            ok=True, user_id="u1", username="alice", plan="pro",
        ))
        stack = run_all.build_stack(
            auth=auth,
            bus=sb.SignalBus(),
            engine_auth_token="tok",
            transport_factory=lambda sid: transport,
            session_id_factory=lambda: "sid-1",
        )
        # Accept and auth a session.
        sid = stack.server.accept()
        await stack.server.handle_frame(sid, _auth_frame())
        # Dispatch one order.
        await stack.consumer._dispatch_order(_open_order())  # noqa: SLF001

        snap = stack.terminal.snapshot()
        assert snap["sessions"]["total"] == 1
        assert snap["sessions"]["by_tier"] == {"pro": 1}
        assert snap["consumer"]["popped"] == 1
        assert snap["consumer"]["dispatched"] == 1

    _run(go())


# ---------------- admin dashboard reads auth + registry -----------------

def test_admin_dashboard_reflects_registered_session():
    async def go():
        auth = FakeAuthService(FakeAuthResult(
            ok=True, user_id="u1", username="alice", plan="pro",
        ))
        stack = run_all.build_stack(
            auth=auth,
            bus=sb.SignalBus(),
            engine_auth_token="tok",
            transport_factory=lambda sid: FakeTransport(),
            session_id_factory=lambda: "sid-1",
        )
        sid = stack.server.accept()
        await stack.server.handle_frame(sid, _auth_frame())

        rows = stack.admin.session_summary()
        assert len(rows) == 1
        assert rows[0]["session_id"] == "sid-1"
        assert rows[0]["tier"] == "pro"
        assert rows[0]["username"] == "alice"

    _run(go())


# ---------------- serve() behavior --------------------------------------

def test_serve_drives_frames_and_disconnects_on_exit():
    async def go():
        transport = FakeTransport()
        auth = FakeAuthService(FakeAuthResult(ok=True, plan="pro"))
        stack = run_all.build_stack(
            auth=auth,
            bus=sb.SignalBus(),
            engine_auth_token="tok",
            transport_factory=lambda sid: transport,
            session_id_factory=lambda: "sid-1",
        )
        await run_all.serve(stack, _make_accept_loop([_auth_frame()]))
        types = [json.loads(t)["type"] for t in transport.sent]
        assert "ack" in types
        assert stack.registry.get("sid-1") is None
        assert transport.closed is True

    _run(go())


def test_serve_stops_on_stop_event():
    async def go():
        transport = FakeTransport()
        auth = FakeAuthService(FakeAuthResult(ok=True, plan="pro"))
        stack = run_all.build_stack(
            auth=auth,
            bus=sb.SignalBus(),
            engine_auth_token="tok",
            transport_factory=lambda sid: transport,
            session_id_factory=lambda: "sid-1",
        )
        stop = asyncio.Event()
        stop.set()

        async def loop(server):
            sid = server.accept()
            yield sid, _auth_frame()

        await run_all.serve(stack, loop, stop_event=stop)
        assert transport.closed is True

    _run(go())


def test_serve_runs_bus_consumer_concurrently():
    async def go():
        transport = FakeTransport()
        auth = FakeAuthService(FakeAuthResult(ok=True, plan="pro"))
        bus = sb.SignalBus()
        stack = run_all.build_stack(
            auth=auth,
            bus=bus,
            engine_auth_token="tok",
            transport_factory=lambda sid: transport,
            session_id_factory=lambda: "sid-1",
        )

        async def loop(server):
            sid = server.accept()
            yield sid, _auth_frame()
            await bus.push(_open_order())
            for _ in range(20):
                await asyncio.sleep(0)

        await run_all.serve(stack, loop)
        types = [json.loads(t)["type"] for t in transport.sent]
        assert "ack" in types
        assert "signal" in types

    _run(go())


# ---------------- end-to-end via main() -----------------------------------

def test_main_end_to_end_auth_and_signal():
    async def go():
        transport = FakeTransport()
        auth = FakeAuthService(FakeAuthResult(
            ok=True, user_id="u1", username="alice", plan="pro",
        ))
        bus = sb.SignalBus()

        async def loop(server):
            sid = server.accept()
            yield sid, _auth_frame()
            await bus.push(_open_order())
            for _ in range(20):
                await asyncio.sleep(0)

        stack = await run_all.main(
            auth=auth,
            bus=bus,
            transport_factory=lambda sid: transport,
            session_id_factory=lambda: "sid-1",
            accept_loop=loop,
            engine_auth_token="tok",
        )
        assert stack.registry.get("sid-1") is None
        assert transport.closed is True
        types = [json.loads(t)["type"] for t in transport.sent]
        assert "ack" in types
        assert "signal" in types
        # Dashboards are present on the returned stack after run.
        assert stack.terminal is not None
        assert stack.admin is not None
        assert stack.endpoint is not None

    _run(go())


def test_main_requires_injected_transport_and_accept_loop():
    async def go():
        with pytest.raises(NotImplementedError):
            await run_all.main(
                auth=FakeAuthService(FakeAuthResult(ok=True, plan="pro")),
                bus=sb.SignalBus(),
                engine_auth_token="tok",
            )
    _run(go())


# --- END FILE ---
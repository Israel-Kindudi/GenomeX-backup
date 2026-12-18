# FILE: C:\Users\PC\GenomeX\genx\tests\test_bridge_transport.py
# --- BEGIN FILE ---
"""Step 15a-2 probe — bridge/bridge_transport.py.

Proves WebSocketTransport satisfies the Transport protocol (send_raw + close)
and passes the VPS guard. No real websockets — a fake with the same shape.
"""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from typing import Any

from genx.bridge import bridge_transport as bt
from genx.vps_guard import assert_no_mt5_imports


# ---------------- fakes -----------------------------------------------------

class FakeWebSocket:
    """The subset of `websockets`' connection object WebSocketTransport uses."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.closed = False
        self.raise_on_send: Exception | None = None

    async def send(self, message: str) -> None:
        if self.raise_on_send is not None:
            raise self.raise_on_send
        assert isinstance(message, str), (
            f"ws.send received {type(message).__name__}, expected str"
        )
        self.sent.append(message)

    async def close(self) -> None:
        self.closed = True


# ---------------- guard -----------------------------------------------------

def test_bridge_transport_passes_vps_guard():
    root = Path(bt.__file__).resolve().parent.parent
    assert_no_mt5_imports([root / "bridge", root / "client"])


def test_bridge_transport_imports_no_mt5_or_operator():
    src = inspect.getsource(bt)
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
                      "money_management_pro_v3", "live_trading_ml_gate_v2",
                      "operator_pc"):
        assert forbidden not in mods, f"forbidden import: {forbidden}"


# ---------------- transport protocol --------------------------------------

def test_send_raw_forwards_str_to_ws():
    async def go():
        ws = FakeWebSocket()
        t = bt.WebSocketTransport(ws)
        await t.send_raw("hello")
        assert ws.sent == ["hello"]

    asyncio.new_event_loop().run_until_complete(go())


def test_close_forwards_to_ws_close():
    async def go():
        ws = FakeWebSocket()
        t = bt.WebSocketTransport(ws)
        await t.close()
        assert ws.closed is True

    asyncio.new_event_loop().run_until_complete(go())


def test_transport_satisfies_bridge_server_protocol():
    """bridge_server declares Transport as send_raw(str) + close(). We match."""
    t = bt.WebSocketTransport(FakeWebSocket())
    assert hasattr(t, "send_raw")
    assert hasattr(t, "close")
    assert inspect.iscoroutinefunction(t.send_raw)
    assert inspect.iscoroutinefunction(t.close)


def test_send_raw_propagates_ws_errors():
    async def go():
        ws = FakeWebSocket()
        ws.raise_on_send = RuntimeError("boom")
        t = bt.WebSocketTransport(ws)
        try:
            await t.send_raw("x")
        except RuntimeError as exc:
            assert "boom" in str(exc)
        else:
            raise AssertionError("expected RuntimeError")

    asyncio.new_event_loop().run_until_complete(go())


def test_make_factory_wraps_ws_factory():
    ws = FakeWebSocket()
    factory = bt.make_factory(lambda sid: ws)
    transport = factory("sid-1")
    assert isinstance(transport, bt.WebSocketTransport)


# --- END FILE ---
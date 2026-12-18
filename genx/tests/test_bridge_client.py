# FILE: C:\Users\PC\GenomeX\genx\tests\test_bridge_client.py
# --- BEGIN FILE ---
"""Step 15b probe — client_pc/bridge_client.py + client_pc/run_client.py (build/drive).

Uses FakeMT5 + FakeWire. No real MT5, no real websockets. All paths:
auth-msg builder, drive() loop, open/close/sl_move execution, ack statuses,
rejected-on-mt5-error, unknown-frame ignore, and §7.1 boundary check.
"""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import pytest

from genx.bridge import client_protocol as cp
from genx.client_pc import bridge_client as bc_mod
from genx.client_pc import run_client as rc_mod
from genx.vps_guard import assert_no_mt5_imports


# ---------------- fakes -----------------------------------------------------

@dataclass
class MT5Result:
    retcode: int = 10009  # TRADE_RETCODE_DONE
    order: Optional[int] = 555001
    price: Optional[float] = 1.1005
    comment: str = ""


@dataclass
class MT5Position:
    ticket: int = 987654
    symbol: str = "EURUSD"
    volume: float = 0.01
    type: int = 0  # ORDER_TYPE_BUY == 0 in real MT5
    price_current: float = 1.10
    tp: float = 1.11


class FakeMT5:
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = 6
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_TIME_GTC = 0
    ORDER_FILLING_IOC = 1
    TRADE_RETCODE_DONE = 10009

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.positions: dict[int, MT5Position] = {}
        self.next_result: Optional[MT5Result] = None

    def order_send(self, request: dict) -> Any:
        self.requests.append(request)
        return self.next_result or MT5Result()

    def positions_get(self, ticket: int = 0):
        p = self.positions.get(ticket)
        return (p,) if p else None


class FakeWire:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, text: str) -> None:
        assert isinstance(text, str)
        self.sent.append(text)


# ---------------- guard: 15b excludes client_pc from the VPS walk -------

def test_guard_does_not_walk_client_pc():
    """§7.2 amendment (15b kickoff): client_pc is the MT5-legal tree."""
    root = Path(bc_mod.__file__).resolve().parent.parent
    # The guard walks bridge and client; both are VPS-side. client_pc is not
    # passed, so MT5 imports in client_pc are not flagged.
    assert_no_mt5_imports([root / "bridge", root / "client"])


def test_client_pc_package_does_import_mt5_in_bridge_client():
    """Sanity: bridge_client.py mentions MetaTrader5 in its docstring only."""
    src = inspect.getsource(bc_mod)
    assert "MetaTrader5" in src  # docstring reference
    # But it must NOT actually import it: run_client.py is the only importer.
    import ast
    mods: set[str] = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            for a in node.names:
                mods.add(a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    assert "MetaTrader5" not in mods


def test_client_pc_run_client_import_is_lazy():
    """run_client.py imports MetaTrader5 only inside main(), never at module load."""
    src = inspect.getsource(rc_mod)
    import ast
    tree = ast.parse(src)
    top_level_mods: set[str] = set()
    for node in tree.body:  # top-level only — inside function bodies excluded
        if isinstance(node, ast.Import):
            for a in node.names:
                top_level_mods.add(a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            top_level_mods.add(node.module.split(".")[0])
    assert "MetaTrader5" not in top_level_mods
    assert "websockets" not in top_level_mods


# ---------------- run_client.build_auth_msg ------------------------------

def test_build_auth_msg_shape():
    raw = rc_mod.build_auth_msg(
        username="alice", password_hash="a" * 64,
        license_key="LIC", hw_fingerprint="fp-1", mt5_account=42,
    )
    msg = cp.parse_message(raw)
    assert isinstance(msg, cp.AuthMsg)
    assert msg.username == "alice"
    assert msg.password_hash == "a" * 64
    assert msg.license == "LIC"
    assert msg.hw_fingerprint == "fp-1"
    assert msg.mt5_account == 42


# ---------------- BridgeClient: open ---------------------------------------

def test_handle_frame_signal_sends_order_and_acks_filled():
    async def go():
        mt5 = FakeMT5()
        wire = FakeWire()
        client = bc_mod.BridgeClient(mt5=mt5, wire=wire.send)
        raw = cp.SignalMsg(
            id="sig-1", action=cp.Action.BUY, symbol="EURUSD",
            sl_points=20.0, tp_points=40.0, risk_pct=1.0,
            entry_price=1.1000, comment="go", tier="pro",
            server_volume=0.02,
        ).model_dump_json()
        await client.handle_frame(raw)

        # MT5 got one order_send
        assert len(mt5.requests) == 1
        req = mt5.requests[0]
        assert req["action"] == FakeMT5.TRADE_ACTION_DEAL
        assert req["symbol"] == "EURUSD"
        assert req["type"] == FakeMT5.ORDER_TYPE_BUY
        assert req["volume"] == 0.02

        # wire got one ack
        assert len(wire.sent) == 1
        ack = cp.parse_message(wire.sent[0])
        assert isinstance(ack, cp.AckMsg)
        assert ack.id == "sig-1"
        assert ack.status is cp.AckStatus.FILLED
        assert ack.ticket == 555001

    asyncio.new_event_loop().run_until_complete(go())


def test_handle_frame_signal_sell_uses_order_type_sell():
    async def go():
        mt5 = FakeMT5()
        wire = FakeWire()
        client = bc_mod.BridgeClient(mt5=mt5, wire=wire.send)
        raw = cp.SignalMsg(
            id="sig-2", action=cp.Action.SELL, symbol="EURUSD",
            sl_points=10.0, tp_points=20.0, risk_pct=1.0,
            entry_price=1.1000, comment="short", tier="pro",
            server_volume=0.01,
        ).model_dump_json()
        await client.handle_frame(raw)
        assert mt5.requests[0]["type"] == FakeMT5.ORDER_TYPE_SELL

    asyncio.new_event_loop().run_until_complete(go())


# ---------------- BridgeClient: close -------------------------------------

def test_handle_frame_close_closes_by_position_ticket():
    async def go():
        mt5 = FakeMT5()
        mt5.positions[987654] = MT5Position(ticket=987654)
        wire = FakeWire()
        client = bc_mod.BridgeClient(mt5=mt5, wire=wire.send)
        raw = cp.CloseMsg(
            id="sig-3", position_ticket=987654, signal_id="sig-3",
            reason=cp.CloseReason.TARGET_HIT, tier="pro",
        ).model_dump_json()
        await client.handle_frame(raw)
        assert len(mt5.requests) == 1
        req = mt5.requests[0]
        assert req["position"] == 987654
        # closing BUY uses SELL
        assert req["type"] == FakeMT5.ORDER_TYPE_SELL

        ack = cp.parse_message(wire.sent[0])
        assert ack.status is cp.AckStatus.FILLED

    asyncio.new_event_loop().run_until_complete(go())


def test_handle_frame_close_unknown_ticket_rejects():
    async def go():
        mt5 = FakeMT5()  # no positions
        wire = FakeWire()
        client = bc_mod.BridgeClient(mt5=mt5, wire=wire.send)
        raw = cp.CloseMsg(
            id="sig-4", position_ticket=111111,
            reason=cp.CloseReason.SIGNAL, tier="pro",
        ).model_dump_json()
        await client.handle_frame(raw)
        assert len(mt5.requests) == 0
        ack = cp.parse_message(wire.sent[0])
        assert ack.status is cp.AckStatus.REJECTED
        assert "no such position" in (ack.reason or "")

    asyncio.new_event_loop().run_until_complete(go())


# ---------------- BridgeClient: sl_move -----------------------------------

def test_handle_frame_sl_move_modifies_position():
    async def go():
        mt5 = FakeMT5()
        mt5.positions[987654] = MT5Position(ticket=987654, tp=1.11)
        wire = FakeWire()
        client = bc_mod.BridgeClient(mt5=mt5, wire=wire.send)
        raw = cp.SLMoveMsg(
            id="sig-5", position_ticket=987654, new_sl=1.105, tier="pro",
        ).model_dump_json()
        await client.handle_frame(raw)
        assert len(mt5.requests) == 1
        req = mt5.requests[0]
        assert req["action"] == FakeMT5.TRADE_ACTION_SLTP
        assert req["position"] == 987654
        assert req["sl"] == 1.105
        assert req["tp"] == 1.11  # preserved

        ack = cp.parse_message(wire.sent[0])
        assert ack.status is cp.AckStatus.FILLED

    asyncio.new_event_loop().run_until_complete(go())


# ---------------- BridgeClient: MT5 error path ---------------------------

def test_mt5_rejected_result_becomes_rejected_ack():
    async def go():
        mt5 = FakeMT5()
        mt5.next_result = MT5Result(retcode=10006, comment="invalid volume")  # not DONE
        wire = FakeWire()
        client = bc_mod.BridgeClient(mt5=mt5, wire=wire.send)
        raw = cp.SignalMsg(
            id="sig-6", action=cp.Action.BUY, symbol="EURUSD",
            sl_points=20.0, tp_points=40.0, risk_pct=1.0,
            entry_price=1.10, comment="go", tier="pro", server_volume=0.01,
        ).model_dump_json()
        await client.handle_frame(raw)
        ack = cp.parse_message(wire.sent[0])
        assert ack.status is cp.AckStatus.REJECTED
        assert "invalid volume" in (ack.reason or "")

    asyncio.new_event_loop().run_until_complete(go())


# ---------------- BridgeClient: unknown frame ignored -------------------

def test_unknown_frame_is_ignored_no_ack():
    async def go():
        mt5 = FakeMT5()
        wire = FakeWire()
        client = bc_mod.BridgeClient(mt5=mt5, wire=wire.send)
        # A heartbeat is valid but not this file's concern in 15b.
        await client.handle_frame(cp.HeartbeatMsg().model_dump_json())
        assert mt5.requests == []
        assert wire.sent == []

        # Malformed: also no ack.
        await client.handle_frame("{not json")
        assert mt5.requests == []
        assert wire.sent == []

    asyncio.new_event_loop().run_until_complete(go())


# ---------------- run_client.drive() loop ------------------------------

def test_drive_sends_auth_and_processes_one_signal_then_stops():
    """drive() sends the auth frame, processes a signal, stops on ErrorMsg."""
    async def go():
        mt5 = FakeMT5()
        incoming = [
            cp.SignalMsg(
                id="sig-x", action=cp.Action.BUY, symbol="EURUSD",
                sl_points=10.0, tp_points=20.0, risk_pct=1.0,
                entry_price=1.10, comment="go", tier="pro", server_volume=0.01,
            ).model_dump_json(),
            cp.ErrorMsg(msg="stop").model_dump_json(),
        ]
        sent: list[str] = []

        async def _recv() -> str:
            return incoming.pop(0)

        async def _send(text: str) -> None:
            sent.append(text)

        auth = rc_mod.build_auth_msg(
            username="alice", password_hash="a" * 64,
            license_key="LIC", hw_fingerprint="fp-1", mt5_account=42,
        )
        await rc_mod.drive(
            wire_recv=_recv, wire_send=_send,
            mt5=mt5, auth_msg=auth, magic=0,
        )
        # First send is auth.
        assert len(sent) >= 1
        first = cp.parse_message(sent[0])
        assert isinstance(first, cp.AuthMsg)
        # MT5 got one order_send from the signal.
        assert len(mt5.requests) == 1
        # The ack for the signal is also on the wire.
        acks = [cp.parse_message(s) for s in sent[1:]]
        assert any(isinstance(a, cp.AckMsg) and a.id == "sig-x" for a in acks)

    asyncio.new_event_loop().run_until_complete(go())


# --- END FILE ---
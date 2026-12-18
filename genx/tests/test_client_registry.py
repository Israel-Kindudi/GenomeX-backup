# FILE: C:\Users\PC\GenomeX\genx\tests\test_client_registry.py
# --- BEGIN FILE ---
"""Step 12a probe — bridge/client_registry.py.

Proves the concrete ClientRegistry/ClientSession satisfy the step-11 protocol
exactly, then exercises register / unregister / tier filtering / replacement.
"""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path

import pytest

from genx.bridge import bus_consumer as bc
from genx.bridge import client_registry as cr
from genx.vps_guard import assert_no_mt5_imports


# ---------------- fakes -----------------------------------------------------

async def _noop_send(msg):
    return None


class _Recorder:
    """Injected `send` callable that records what it received."""
    def __init__(self):
        self.sent = []
        self.raise_on_send = None

    async def __call__(self, msg):
        if self.raise_on_send is not None:
            raise self.raise_on_send
        self.sent.append(msg)


def _session(session_id: str, tier: str) -> cr.ClientSession:
    return cr.ClientSession(session_id=session_id, tier=tier, send=_noop_send)


# ---------------- guard -----------------------------------------------------

def test_client_registry_passes_vps_guard():
    root = Path(cr.__file__).resolve().parent.parent
    assert_no_mt5_imports([root / "bridge", root / "client"])


def test_client_registry_imports_no_mt5_or_operator():
    src = inspect.getsource(cr)
    assert "MetaTrader5" not in src
    assert "money_management" not in src
    assert "operator_pc" not in src


# ---------------- registration ---------------------------------------------

def test_register_then_get_returns_same_session():
    reg = cr.ClientRegistry()
    s = _session("s1", "pro")
    prev = reg.register(s)
    assert prev is None
    assert reg.get("s1") is s
    assert len(reg) == 1


def test_register_replaces_existing_and_returns_previous():
    reg = cr.ClientRegistry()
    s1 = _session("s1", "pro")
    s2 = _session("s1", "pro")
    reg.register(s1)
    prev = reg.register(s2)
    assert prev is s1
    assert reg.get("s1") is s2
    assert len(reg) == 1


def test_unregister_removes_and_returns_session():
    reg = cr.ClientRegistry()
    s = _session("s1", "pro")
    reg.register(s)
    out = reg.unregister("s1")
    assert out is s
    assert reg.get("s1") is None
    assert len(reg) == 0


def test_unregister_unknown_is_noop():
    reg = cr.ClientRegistry()
    assert reg.unregister("nope") is None
    assert len(reg) == 0


# ---------------- tier filtering -------------------------------------------

def test_iter_for_tier_returns_only_matching_sessions():
    reg = cr.ClientRegistry()
    reg.register(_session("p1", "pro"))
    reg.register(_session("p2", "pro"))
    reg.register(_session("b1", "basic"))
    pro = reg.iter_clients_for_tier("pro")
    basic = reg.iter_clients_for_tier("basic")
    assert {s.session_id for s in pro} == {"p1", "p2"}
    assert {s.session_id for s in basic} == {"b1"}


def test_iter_for_unknown_tier_returns_empty():
    reg = cr.ClientRegistry()
    reg.register(_session("p1", "pro"))
    assert reg.iter_clients_for_tier("enterprise") == []


def test_iter_for_empty_tier_is_not_a_wildcard():
    # §3.1: tiers are non-empty strings. "" is a producer bug, not a wildcard.
    reg = cr.ClientRegistry()
    reg.register(_session("p1", "pro"))
    assert reg.iter_clients_for_tier("") == []


def test_iter_returns_snapshot_not_live_view():
    reg = cr.ClientRegistry()
    s1 = _session("s1", "pro")
    reg.register(s1)
    snap = reg.iter_clients_for_tier("pro")
    reg.register(_session("s2", "pro"))  # mutate after snapshot
    assert {s.session_id for s in snap} == {"s1"}


# ---------------- protocol conformance -------------------------------------

def test_client_session_satisfies_step11_protocol():
    s = _session("s1", "pro")
    # Structural: the attrs step 11's ClientSession Protocol declares.
    assert isinstance(s.session_id, str)
    assert isinstance(s.tier, str)
    assert isinstance(s.pending_acks, dict)
    # send_client_msg must exist and be an async function.
    send_meth = getattr(s, "send_client_msg", None)
    assert send_meth is not None
    assert inspect.iscoroutinefunction(send_meth)


def test_client_registry_satisfies_step11_registry_protocol():
    reg = cr.ClientRegistry()
    meth = getattr(reg, "iter_clients_for_tier", None)
    assert meth is not None
    out = reg.iter_clients_for_tier("pro")
    assert isinstance(out, list)


def test_send_client_msg_forwards_to_injected_send():
    async def go():
        rec = _Recorder()
        s = cr.ClientSession(session_id="s1", tier="pro", send=rec)
        await s.send_client_msg({"type": "x"})
        assert rec.sent == [{"type": "x"}]

    asyncio.new_event_loop().run_until_complete(go())


# ---------------- end-to-end with bus_consumer ----------------------------

def test_bus_consumer_accepts_concrete_registry_and_dispatches():
    """Step 11's protocol + step 12a's concrete class must interlock.

    Amended at 15b close: bus_consumer emits client_protocol.SignalMsg
    (15a-1, O2-C). We validate against client_protocol, not the deprecated
    protocol_client.
    """
    from genx.bridge import client_protocol as cp

    async def go():
        rec = _Recorder()
        reg = cr.ClientRegistry()
        reg.register(cr.ClientSession(
            session_id="p1",
            tier="pro",
            send=rec,
            metadata={"symbol_whitelist": ["EURUSD"]},
        ))

        from datetime import datetime, timezone
        from genx import signal_bus as sb
        order = sb.Order(
            kind="open", symbol="EURUSD", tier="pro", id="o1",
            created_at=datetime.now(timezone.utc), comment="hi",
            risk_pct=1.0, sl_points=20.0, tp_points=40.0,
            entry_price=1.10, action="BUY",
        )
        consumer = bc.BusConsumer(registry=reg, bus=None)
        await consumer._dispatch_order(order)
        assert len(rec.sent) == 1
        assert isinstance(rec.sent[0], cp.SignalMsg)
        assert rec.sent[0].tier == "pro"

    asyncio.new_event_loop().run_until_complete(go())


# --- END FILE ---
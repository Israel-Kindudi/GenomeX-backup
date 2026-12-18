# FILE: C:\Users\PC\GenomeX\genx\tests\test_bus_consumer.py
# --- BEGIN FILE ---
"""Step 11 probe — bridge/bus_consumer.py (amended 15a-1 for O2-C).

Proves the consumer emits client_protocol.SignalMsg / CloseMsg / SLMoveMsg —
the canonical bridge→client wire — not the deprecated protocol_client shapes.
"""

from __future__ import annotations

import asyncio
import inspect
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

import pytest

from genx.bridge import bus_consumer as bc
from genx.bridge import client_protocol as cp
from genx import signal_bus as sb
from genx.shared import action_vocab
from genx.vps_guard import assert_no_mt5_imports


# ---------------- fakes -----------------------------------------------------

class FakeSession:
    def __init__(self, session_id: str, tier: str) -> None:
        self.session_id = session_id
        self.tier = tier
        self.pending_acks: dict = {}
        self.metadata = {"symbol_whitelist": ["EURUSD"]}
        self.sent: list[Any] = []
        self.raise_on_send: Optional[Exception] = None

    async def send_client_msg(self, msg: Any) -> None:
        if self.raise_on_send is not None:
            raise self.raise_on_send
        self.sent.append(msg)


class FakeRegistry:
    def __init__(self, sessions: Iterable[FakeSession]) -> None:
        self._sessions = list(sessions)
        self.iter_calls: list[str] = []

    def iter_clients_for_tier(self, tier: str) -> Iterable[FakeSession]:
        self.iter_calls.append(tier)
        return [s for s in self._sessions if s.tier == tier]


class FakeBus:
    def __init__(self, orders: Optional[list[Any]] = None) -> None:
        self._queue: list[Any] = list(orders or [])
        self.pop_calls = 0
        self.touched_attrs: set[str] = set()

    def pop(self) -> Optional[Any]:
        self.pop_calls += 1
        if self._queue:
            return self._queue.pop(0)
        return None

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        self.touched_attrs.add(name)
        raise AttributeError(name)


# ---------------- helpers ---------------------------------------------------

def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _open_order(kind: str = "open", tier: str = "pro", **over) -> sb.Order:
    base = dict(
        kind=kind, symbol="EURUSD", tier=tier, id="sig-1", created_at=_now(),
        comment="hello", risk_pct=1.0, sl_points=20.0, tp_points=40.0,
        entry_price=1.10, action="BUY",
    )
    base.update(over)
    return sb.Order(**base)


def _close_order(tier: str = "pro", reason: str = "target_hit", **over) -> sb.Order:
    base = dict(
        kind="close", symbol="EURUSD", tier=tier, id="sig-2", created_at=_now(),
        comment="bye", risk_pct=1.0, sl_points=20.0, tp_points=40.0,
        entry_price=1.10, close_reason=reason, position_ticket=987654,
        signal_id="entry-1",
    )
    base.update(over)
    return sb.Order(**base)


def _sl_move_order(tier: str = "pro", **over) -> sb.Order:
    base = dict(
        kind="sl_move", symbol="EURUSD", tier=tier, id="sig-3", created_at=_now(),
        comment="trail", risk_pct=1.0, sl_points=20.0, tp_points=40.0,
        entry_price=1.10, new_sl=1.105, position_ticket=987654,
        signal_id="entry-1",
    )
    base.update(over)
    return sb.Order(**base)


# ---------------- guard -----------------------------------------------------

def test_bus_consumer_passes_vps_guard():
    root = Path(bc.__file__).resolve().parent.parent
    assert_no_mt5_imports([root / "bridge", root / "client"])


def test_bus_consumer_imports_no_mt5_or_operator():
    src = inspect.getsource(bc)
    assert "MetaTrader5" not in src
    assert "money_management" not in src
    assert "operator_pc" not in src


def test_bus_consumer_does_not_import_protocol_client():
    """O2-C: protocol_client.py is deprecated; bus_consumer must not use it."""
    src = inspect.getsource(bc)
    import ast
    tree = ast.parse(src)
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mods.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                mods.add(node.module)
            for alias in node.names:
                mods.add(alias.name)
    assert not any("protocol_client" in m for m in mods), mods


# ---------------- translation ----------------------------------------------

def test_open_order_translates_to_cp_signal_msg_buy():
    c = bc.BusConsumer(registry=FakeRegistry([]), bus=FakeBus())
    msg = c._order_to_client_msg(_open_order(action="BUY"))
    assert isinstance(msg, cp.SignalMsg)
    assert msg.action is cp.Action.BUY
    assert msg.id == "sig-1"
    assert msg.symbol == "EURUSD"
    assert msg.tier == "pro"
    assert msg.risk_pct == 1.0
    assert msg.sl_points == 20.0
    assert msg.tp_points == 40.0
    assert msg.entry_price == 1.10
    assert msg.comment == "hello"
    assert msg.sl == 0.0
    assert msg.tp == 0.0
    assert msg.server_volume == 0.0


def test_open_reverse_order_translates_to_cp_signal_msg_sell():
    c = bc.BusConsumer(registry=FakeRegistry([]), bus=FakeBus())
    msg = c._order_to_client_msg(_open_order(kind="open_reverse", action="SELL"))
    assert isinstance(msg, cp.SignalMsg)
    assert msg.action is cp.Action.SELL


def test_close_order_uses_action_vocab_mapping():
    c = bc.BusConsumer(registry=FakeRegistry([]), bus=FakeBus())
    msg = c._order_to_client_msg(_close_order(reason="target_hit"))
    assert isinstance(msg, cp.CloseMsg)
    assert msg.reason is cp.CloseReason.TARGET_HIT
    assert msg.id == "sig-2"
    assert msg.position_ticket == 987654
    assert msg.signal_id == "entry-1"
    assert msg.tier == "pro"
    name = action_vocab.client_close_reason("target_hit")
    assert msg.reason is cp.CloseReason[name]


def test_close_order_unknown_reason_falls_back_to_signal():
    c = bc.BusConsumer(registry=FakeRegistry([]), bus=FakeBus())
    msg = c._order_to_client_msg(_close_order(reason="something_new"))
    assert msg.reason is cp.CloseReason.SIGNAL


def test_sl_move_order_translates_to_cp_sl_move_msg():
    c = bc.BusConsumer(registry=FakeRegistry([]), bus=FakeBus())
    msg = c._order_to_client_msg(_sl_move_order())
    assert isinstance(msg, cp.SLMoveMsg)
    assert msg.id == "sig-3"
    assert msg.position_ticket == 987654
    assert msg.signal_id == "entry-1"
    assert msg.new_sl == 1.105
    assert msg.tier == "pro"


def test_unknown_kind_raises_from_action_vocab():
    c = bc.BusConsumer(registry=FakeRegistry([]), bus=FakeBus())
    bad = _open_order()
    object.__setattr__(bad, "kind", "who_knows")
    with pytest.raises(ValueError):
        c._order_to_client_msg(bad)


# ---------------- dispatch + tier filtering --------------------------------

def test_dispatch_fans_out_only_to_matching_tier():
    pro = FakeSession("s-pro", "pro")
    basic = FakeSession("s-basic", "basic")
    reg = FakeRegistry([pro, basic])
    c = bc.BusConsumer(registry=reg, bus=FakeBus())
    _run(c._dispatch_order(_open_order(tier="pro")))
    assert len(pro.sent) == 1
    assert len(basic.sent) == 0
    assert reg.iter_calls == ["pro"]
    assert c._stats.popped == 1
    assert c._stats.dispatched == 1
    assert c._stats.skipped_no_clients == 0


def test_dispatch_fans_out_to_all_sessions_on_the_tier():
    a = FakeSession("a", "pro")
    b = FakeSession("b", "pro")
    c = FakeSession("c", "basic")
    reg = FakeRegistry([a, b, c])
    consumer = bc.BusConsumer(registry=reg, bus=FakeBus())
    _run(consumer._dispatch_order(_open_order(tier="pro")))
    assert len(a.sent) == 1 and len(b.sent) == 1 and len(c.sent) == 0
    assert consumer._stats.dispatched == 2


def test_dispatch_applies_client_broker_symbol_mapping():
    client = FakeSession("mapped", "pro")
    client.metadata = {
        "symbol_whitelist": ["EURUSD"],
        "symbol_mappings": {"EURUSD": "EURUSD.a"},
    }
    consumer = bc.BusConsumer(registry=FakeRegistry([client]), bus=FakeBus())

    _run(consumer._dispatch_order(_open_order(tier="pro")))

    assert len(client.sent) == 1
    assert client.sent[0].symbol == "EURUSD.a"


def test_dispatch_does_not_send_symbols_outside_client_allowlist():
    client = FakeSession("restricted", "pro")
    client.metadata = {"symbol_whitelist": ["GBPUSD"]}
    deliveries = []
    consumer = bc.BusConsumer(
        registry=FakeRegistry([client]),
        bus=FakeBus(),
        on_delivery=lambda _client, _msg, status, _order: deliveries.append(status),
    )

    _run(consumer._dispatch_order(_open_order(tier="pro")))

    assert client.sent == []
    assert deliveries == ["symbol_denied"]
    assert consumer._stats.skipped_unauthorized_symbol == 1


def test_dispatch_counts_only_eligible_clients_and_can_require_delivery_commit():
    allowed = FakeSession("allowed", "pro")
    denied = FakeSession("denied", "pro")
    denied.metadata = {"symbol_whitelist": ["GBPUSD"]}
    deliveries = []
    consumer = bc.BusConsumer(
        registry=FakeRegistry([allowed, denied]),
        bus=FakeBus(),
        on_delivery=lambda _client, _msg, status, _order: deliveries.append(status),
    )

    delivered = _run(
        consumer._dispatch_order(_open_order(tier="pro"), strict_delivery=True)
    )
    assert delivered == 1
    assert sorted(deliveries) == ["sent", "symbol_denied"]

    failing = bc.BusConsumer(
        registry=FakeRegistry([allowed]),
        bus=FakeBus(),
        on_delivery=lambda *_args: (_ for _ in ()).throw(RuntimeError("db down")),
    )
    with pytest.raises(RuntimeError, match="db down"):
        _run(failing._dispatch_order(
            _open_order(tier="pro", id="strict"),
            strict_delivery=True,
        ))


def test_dispatch_no_clients_counts_and_does_not_raise():
    reg = FakeRegistry([FakeSession("a", "basic")])
    c = bc.BusConsumer(registry=reg, bus=FakeBus())
    _run(c._dispatch_order(_open_order(tier="pro")))
    assert c._stats.dispatched == 0
    assert c._stats.skipped_no_clients == 1


def test_send_error_counts_and_does_not_break_other_clients():
    bad = FakeSession("bad", "pro"); bad.raise_on_send = RuntimeError("boom")
    good = FakeSession("good", "pro")
    reg = FakeRegistry([bad, good])
    c = bc.BusConsumer(registry=reg, bus=FakeBus())
    _run(c._dispatch_order(_open_order(tier="pro")))
    assert c._stats.dispatched == 1
    assert c._stats.send_errors == 1


# ---------------- BUS access discipline -----------------------------------

def test_consumer_only_calls_bus_pop():
    reg = FakeRegistry([FakeSession("a", "pro")])
    bus = FakeBus([_open_order(tier="pro")])
    c = bc.BusConsumer(registry=reg, bus=bus)
    _run(c._dispatch_order(bus.pop()))
    assert bus.touched_attrs == set(), bus.touched_attrs
    assert bus.pop_calls == 1


# ---------------- lifecycle -----------------------------------------------

def test_start_is_idempotent_and_stop_is_clean():
    async def go():
        c = bc.BusConsumer(registry=FakeRegistry([]), bus=FakeBus())
        t1 = c.start()
        t2 = c.start()
        assert t1 is t2
        await c.stop()
        assert c._consumer_task is None
        await c.stop()

    _run(go())


def test_run_drains_queue_then_stops():
    async def go():
        pro = FakeSession("p", "pro")
        reg = FakeRegistry([pro])
        bus = FakeBus([
            _open_order(tier="pro", id="o1"),
            _close_order(tier="pro", id="o2", reason="target_hit"),
            _sl_move_order(tier="pro", id="o3"),
        ])
        c = bc.BusConsumer(registry=reg, bus=bus)
        c.start()
        for _ in range(10):
            await asyncio.sleep(0)
        await c.stop()
        assert [type(m).__name__ for m in pro.sent] == [
            "SignalMsg", "CloseMsg", "SLMoveMsg",
        ]

    _run(go())


# ---------------- schema shape checks -------------------------------------

def test_signal_msg_accepts_extra_fields():
    """client_protocol.SignalMsg's Message base accepts extra fields silently
    (extra="ignore") and drops them. Unlike protocol_client.SignalMsg which
    forbade them (extra="forbid"). The test asserts the actual behavior:
    construction succeeds, field is not retained. If strictness is later
    wanted, that's a §7.2 amendment to client_protocol.py, not a test change.
    """
    m = cp.SignalMsg(
        id="x", action=cp.Action.BUY, symbol="EURUSD",
        sl_points=20.0, tp_points=40.0, risk_pct=1.0,
        comment="x", extra_field="nope",  # type: ignore[call-arg]
    )
    assert not hasattr(m, "extra_field")


def test_close_reason_names_match_action_vocab_values():
    for name in action_vocab.CLOSE_REASON_MAP.values():
        assert name in cp.CloseReason.__members__, name


def test_kind_is_open_used_for_branching():
    c = bc.BusConsumer(registry=FakeRegistry([]), bus=FakeBus())
    assert isinstance(c._order_to_client_msg(_open_order(kind="open")), cp.SignalMsg)
    assert isinstance(c._order_to_client_msg(_open_order(kind="open_reverse")), cp.SignalMsg)
    assert not isinstance(c._order_to_client_msg(_close_order()), cp.SignalMsg)
    assert not isinstance(c._order_to_client_msg(_sl_move_order()), cp.SignalMsg)


# --- END FILE ---
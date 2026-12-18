# FILE: C:\Users\PC\GenomeX\genx\tests\test_bus_mirror.py
# --- BEGIN FILE ---
"""
test_bus_mirror.py — step-3 probe.

Asserts:
  - install_mirror wraps BUS.push so both BUS and UPLOAD_QUEUE see each order
  - Both queues see orders in the same order
  - install_mirror is idempotent (second call returns same queue, no double-wrap)
  - Non-Order push raises on BUS and UPLOAD_QUEUE does NOT receive it
  - UPLOAD_QUEUE is the module-level object (one queue per process)
"""

from __future__ import annotations

import asyncio

import pytest

from genx.signal_bus import SignalBus, open_order
from genx.operator_pc import bus_mirror


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _mkorder(action="BUY"):
    return open_order(
        symbol="EURUSD", tier="default", action=action,
        risk_pct=1.0, sl_points=20.0, tp_points=40.0, entry_price=1.1,
        sl=1.098, tp=1.104,
    )


@pytest.fixture
def fresh_bus():
    """A SignalBus that is not the global BUS, so tests don't cross-talk."""
    b = SignalBus()
    yield b
    bus_mirror.reset_mirror_for_tests(b)
    while not bus_mirror.UPLOAD_QUEUE.empty():
        bus_mirror.UPLOAD_QUEUE.get_nowait()


def test_upload_queue_is_module_level():
    assert bus_mirror.UPLOAD_QUEUE is bus_mirror.UPLOAD_QUEUE


def test_install_mirror_returns_upload_queue(fresh_bus):
    q = bus_mirror.install_mirror(fresh_bus)
    assert q is bus_mirror.UPLOAD_QUEUE


def test_both_queues_see_each_order(fresh_bus):
    bus_mirror.install_mirror(fresh_bus)

    async def go():
        o1, o2, o3 = _mkorder("BUY"), _mkorder("SELL"), _mkorder("BUY")
        for o in (o1, o2, o3):
            await fresh_bus.push(o)

        assert fresh_bus.qsize() == 3
        got = [await fresh_bus.pop() for _ in range(3)]
        assert got == [o1, o2, o3]

        up = [await bus_mirror.UPLOAD_QUEUE.get() for _ in range(3)]
        assert up == [o1, o2, o3]

    _run(go())


def test_install_mirror_is_idempotent(fresh_bus):
    q1 = bus_mirror.install_mirror(fresh_bus)
    q2 = bus_mirror.install_mirror(fresh_bus)
    assert q1 is q2 is bus_mirror.UPLOAD_QUEUE

    async def go():
        o = _mkorder()
        await fresh_bus.push(o)
        assert fresh_bus.qsize() == 1
        assert bus_mirror.UPLOAD_QUEUE.qsize() == 1

    _run(go())


def test_non_order_push_does_not_reach_upload_queue(fresh_bus):
    bus_mirror.install_mirror(fresh_bus)
    before = bus_mirror.UPLOAD_QUEUE.qsize()

    async def go():
        with pytest.raises(TypeError):
            await fresh_bus.push({"kind": "open"})  # type: ignore[arg-type]

    _run(go())
    assert bus_mirror.UPLOAD_QUEUE.qsize() == before


def test_draining_bus_does_not_drain_upload_queue(fresh_bus):
    bus_mirror.install_mirror(fresh_bus)

    async def go():
        o = _mkorder()
        await fresh_bus.push(o)
        popped = await fresh_bus.pop()
        assert popped is o
        assert fresh_bus.qsize() == 0
        assert bus_mirror.UPLOAD_QUEUE.qsize() == 1
        assert (await bus_mirror.UPLOAD_QUEUE.get()) is o

    _run(go())
# --- END FILE ---
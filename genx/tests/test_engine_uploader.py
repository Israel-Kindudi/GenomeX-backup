# FILE: C:\Users\PC\GenomeX\genx\tests\test_engine_uploader.py
# --- BEGIN FILE ---
"""
test_engine_uploader.py — step-7 probe. Replaces U1-U5.

Asserts:
  - Uploader requires GENX_ENGINE_TOKEN when no transport is injected.
  - drain_once sends each queued order as a single frame.
  - Each frame decodes as EngineOrderMsg with the correct order.
  - A send failure requeues the order and does not drop it.
  - Successful send resets backoff.
  - Backoff grows on repeated failure, capped.

Uses a fake transport — no network, no websockets import.
"""

from __future__ import annotations

import asyncio
import json
import os

import pytest

from genx.signal_bus import SignalBus, open_order, close_order
from genx.protocol_engine import (
    EngineOrderMsg,
    EngineSignalAckMsg,
    EngineSignalNackMsg,
    dumps as engine_dumps,
    parse_engine_message,
)
from genx.operator_pc import engine_uploader, bus_mirror
from genx.operator_pc.publisher_outbox import PublisherOutbox


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _mkorder(action="BUY"):
    return open_order(
        symbol="EURUSD", tier="default", action=action,
        risk_pct=1.0, sl_points=20.0, tp_points=40.0, entry_price=1.1,
        sl=1.098, tp=1.104,
    )


class FakeTransport:
    def __init__(self):
        self.sent: list[str] = []
        self.fail_next: int = 0       # count of sends to fail
        self.closed = False

    async def send(self, text: str) -> None:
        if self.fail_next > 0:
            self.fail_next -= 1
            raise ConnectionError("simulated transport failure")
        self.sent.append(text)

    async def close(self) -> None:
        self.closed = True


class FakeAckTransport(FakeTransport):
    def __init__(self):
        super().__init__()
        self.incoming = asyncio.Queue()

    async def receive(self) -> str:
        return await self.incoming.get()


@pytest.fixture
def transport():
    return FakeTransport()


@pytest.fixture
def queue():
    return asyncio.Queue()


@pytest.fixture(autouse=True)
def _reset_backoff_after_test():
    # Each Uploader gets its own backoff; no cross-test state.
    yield


def _mk_uploader(transport, queue):
    return engine_uploader.Uploader(transport=transport, queue=queue)


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------

def test_requires_token_without_transport(monkeypatch):
    monkeypatch.delenv("GENX_ENGINE_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="GENX_ENGINE_TOKEN"):
        engine_uploader.Uploader()


def test_production_uploader_requires_durable_outbox(monkeypatch):
    monkeypatch.setenv("GENX_ENGINE_TOKEN", "test-token")
    with pytest.raises(RuntimeError, match="PublisherOutbox"):
        engine_uploader.Uploader()


def test_accepts_injected_transport_without_token(monkeypatch, transport, queue):
    monkeypatch.delenv("GENX_ENGINE_TOKEN", raising=False)
    # Injected transport => no env check.
    up = _mk_uploader(transport, queue)
    assert up is not None


# ---------------------------------------------------------------------------
# Drain
# ---------------------------------------------------------------------------

def test_drain_empty_queue_returns_zero(transport, queue):
    up = _mk_uploader(transport, queue)
    sent = _run(up.drain_once())
    assert sent == 0
    assert transport.sent == []


def test_drain_sends_each_order_as_one_frame(transport, queue):
    up = _mk_uploader(transport, queue)
    o1, o2 = _mkorder("BUY"), _mkorder("SELL")

    async def go():
        await queue.put(o1)
        await queue.put(o2)
        n = await up.drain_once()
        return n

    n = _run(go())
    assert n == 2
    assert len(transport.sent) == 2
    # Each frame decodes to one EngineOrderMsg whose order is a tier Order.
    for frame, expected in zip(transport.sent, [o1, o2]):
        parsed = parse_engine_message(frame)
        assert isinstance(parsed, EngineOrderMsg)
        assert parsed.order.id == expected.id
        assert parsed.order.kind == expected.kind
        assert parsed.order_schema_version == 1


def test_drain_frame_is_engine_order_msg(transport, queue):
    up = _mk_uploader(transport, queue)

    async def go():
        await queue.put(_mkorder())
        await up.drain_once()

    _run(go())
    raw = transport.sent[0]
    data = json.loads(raw)
    assert data["type"] == "engine_order"
    assert data["order_schema_version"] == 1
    assert "order" in data


# ---------------------------------------------------------------------------
# Failure & requeue
# ---------------------------------------------------------------------------

def test_send_failure_requeues_order(transport, queue):
    up = _mk_uploader(transport, queue)
    transport.fail_next = 1
    o = _mkorder()

    async def go():
        await queue.put(o)
        n = await up.drain_once()
        return n

    n = _run(go())
    assert n == 0                     # nothing sent this pass
    assert queue.qsize() == 1         # order requeued
    # Second pass succeeds.
    async def go2():
        n2 = await up.drain_once()
        return n2
    n2 = _run(go2())
    assert n2 == 1
    assert len(transport.sent) == 1


def test_send_failure_increases_backoff(transport, queue):
    up = _mk_uploader(transport, queue)
    transport.fail_next = 1

    initial = up._backoff

    async def go():
        await queue.put(_mkorder())
        await up.drain_once()

    _run(go())
    # Backoff has grown (doubled), capped at _BACKOFF_MAX.
    assert up._backoff > initial
    assert up._backoff <= engine_uploader._BACKOFF_MAX


def test_successful_send_resets_backoff(transport, queue):
    up = _mk_uploader(transport, queue)
    # Force backoff into a grown state first.
    up._backoff = 8.0

    async def go():
        await queue.put(_mkorder())
        await up.drain_once()

    _run(go())
    assert up._backoff == engine_uploader._BACKOFF_MIN


# ---------------------------------------------------------------------------
# Uses the module-level UPLOAD_QUEUE by default
# ---------------------------------------------------------------------------

def test_default_queue_is_bus_mirror_upload_queue(monkeypatch, transport):
    monkeypatch.delenv("GENX_ENGINE_TOKEN", raising=False)
    # Drain the module-level queue so leftover from another test doesn't leak.
    while not bus_mirror.UPLOAD_QUEUE.empty():
        bus_mirror.UPLOAD_QUEUE.get_nowait()

    up = engine_uploader.Uploader(transport=transport)
    assert up._queue is bus_mirror.UPLOAD_QUEUE


def test_outbox_retries_same_message_until_ack_and_stops_on_nack(tmp_path):
    outbox = PublisherOutbox(tmp_path / "outbox.db")
    order = _mkorder()
    message_id = str(order.id)
    payload = engine_dumps(EngineOrderMsg(order=order, message_id=message_id))
    outbox.put(message_id=message_id, payload=payload, signal_id=message_id)
    transport = FakeAckTransport()
    uploader = engine_uploader.Uploader(
        transport=transport,
        queue=asyncio.Queue(),
        outbox=outbox,
    )

    async def send_and_ack():
        await uploader._replay_pending()
        assert transport.sent == [payload]
        outbox._connection.execute(
            "UPDATE publisher_outbox SET last_attempt_at = ? WHERE message_id = ?",
            ("2000-01-01T00:00:00+00:00", message_id),
        )
        outbox._connection.commit()
        await uploader._retry_due_outbox()
        assert transport.sent == [payload, payload]

        receiver = asyncio.create_task(uploader._receive_ack_loop())
        await transport.incoming.put(engine_dumps(EngineSignalAckMsg(
            message_id=message_id,
            signal_id=message_id,
            delivery_count=1,
        )))
        await asyncio.sleep(0)
        receiver.cancel()
        with pytest.raises(asyncio.CancelledError):
            await receiver
        assert outbox.pending() == []

    _run(send_and_ack())

    failed_id = "permanent-failure"
    outbox.put(
        message_id=failed_id,
        payload='{"type":"engine_order"}',
        signal_id="order-failed",
    )

    async def nack():
        receiver = asyncio.create_task(uploader._receive_ack_loop())
        await transport.incoming.put(engine_dumps(EngineSignalNackMsg(
            message_id=failed_id,
            reason="invalid action",
            retriable=False,
        )))
        await asyncio.sleep(0)
        receiver.cancel()
        with pytest.raises(asyncio.CancelledError):
            await receiver

    _run(nack())
    assert outbox.pending() == []
    outbox.close()
# --- END FILE ---
# FILE: C:\Users\PC\GenomeX\genx\operator_pc\engine_uploader.py
# --- BEGIN FILE ---
"""
engine_uploader.py — drains UPLOAD_QUEUE -> /ws/engine (handoff §4, §5).

The uploader runs in the same process as the runner (A1 supervisor). It sends
each Order from UPLOAD_QUEUE (which bus_mirror wired to BUS.push) to the VPS
as an EngineOrderMsg. The SQLite outbox is the durable source of truth until
the VPS acknowledges committed fanout; pending rows are retried with the same
message_id after a timeout or restart.

Invariants:
  - The adapter commits each confirmed MT5 order to the SQLite outbox before
    placing it on UPLOAD_QUEUE.
  - An outbox row is not retired until a matching server acknowledgement.
    Send failures keep the order queued; missing acknowledgements replay the
    persisted frame with the same message_id.
  - The uploader does NOT install the mirror. The runner does that before
    starting the uploader. If the mirror isn't installed, UPLOAD_QUEUE stays
    empty forever — the uploader sends nothing, which is observable (not a
    silent bug), and the runner's tests catch it.
  - One Order per frame. Not batched. The VPS parses each frame independently.

Transport:
  Production uses `websockets`. Tests inject a fake transport with the same
  shape (async send, async close). This lets step-7 tests run anywhere with
  no network, and lets a future transport (HTTP POST, gRPC) be swapped
  without touching the drain logic.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Optional, Protocol

from ..signal_bus import Order
from ..protocol_engine import EngineOrderMsg, dumps as engine_dumps
from ..protocol_engine import EngineSignalAckMsg, EngineSignalNackMsg, parse_engine_message
from . import bus_mirror
from .publisher_outbox import PublisherOutbox


log = logging.getLogger(__name__)


_ENV_TOKEN = "GENX_ENGINE_TOKEN"
_ENV_URL = "GENX_ENGINE_URL"
_DEFAULT_URL = "wss://genx.vortech.markets/ws/engine"

# Backoff params. Reconnect delay doubles from _BACKOFF_MIN to _BACKOFF_MAX.
_BACKOFF_MIN = 1.0
_BACKOFF_MAX = 30.0

# How long to wait when the queue is empty before checking again.
_IDLE_SLEEP = 0.25
_ACK_RETRY_MIN = 2.0
_ACK_RETRY_MAX = 30.0


class _Transport(Protocol):
    async def send(self, text: str) -> None: ...
    async def close(self) -> None: ...
    async def receive(self) -> str: ...


class _WebsocketsTransport:
    """Production transport. Lazy-imports `websockets` so tests don't need it."""

    def __init__(self, url: str, token: str) -> None:
        self._url = url
        self._token = token
        self._ws: Optional[Any] = None
        self._connect_lock = asyncio.Lock()

    async def _ensure_connected(self) -> None:
        if self._ws is not None:
            return
        async with self._connect_lock:
            if self._ws is None:
                import websockets
                headers = {"Authorization": f"Bearer {self._token}"}
                self._ws = await websockets.connect(
                    self._url, additional_headers=headers,
                )

    async def send(self, text: str) -> None:
        await self._ensure_connected()
        await self._ws.send(text)

    async def receive(self) -> str:
        await self._ensure_connected()
        return await self._ws.recv()

    async def close(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            finally:
                self._ws = None


class Uploader:
    """
    Drain UPLOAD_QUEUE -> /ws/engine.

    Constructor requires GENX_ENGINE_TOKEN unless a transport is injected.
    Tests inject transport and get no env requirement.
    """

    def __init__(
        self,
        *,
        transport: Optional[_Transport] = None,
        queue: Optional[asyncio.Queue[Order]] = None,
        outbox: Optional[PublisherOutbox] = None,
    ) -> None:
        if transport is None:
            token = os.environ.get(_ENV_TOKEN)
            if not token:
                raise RuntimeError(
                    f"[uploader] {_ENV_TOKEN} not set — cannot open "
                    f"authenticated connection to /ws/engine"
                )
            if outbox is None:
                raise RuntimeError(
                    "[uploader] a durable PublisherOutbox is required for "
                    "the production transport"
                )
            url = os.environ.get(_ENV_URL, _DEFAULT_URL)
            transport = _WebsocketsTransport(url, token)

        self._transport = transport
        # Default to the module-level UPLOAD_QUEUE. Tests can pass their own.
        self._queue: asyncio.Queue[Order] = (
            queue if queue is not None else bus_mirror.UPLOAD_QUEUE
        )
        self._outbox = outbox
        self._backoff = _BACKOFF_MIN
        self._sent_since_start: set[str] = set()

    async def drain_once(self) -> int:
        """
        Send every order currently queued. Return how many were sent.
        Non-blocking with respect to future orders: only what's in the queue
        right now. Orders remain in the durable outbox after the queue drains.
        """
        sent = 0
        while not self._queue.empty():
            try:
                order = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break

            message_id = str(order.id)
            if self._outbox is not None:
                frame_order = engine_dumps(EngineOrderMsg(order=order, message_id=message_id))
                self._outbox.put(
                    message_id=message_id,
                    payload=frame_order,
                    signal_id=str(order.id),
                )
                if message_id in self._sent_since_start:
                    continue
                if not self._outbox.is_pending(message_id):
                    continue
            else:
                frame_order = engine_dumps(EngineOrderMsg(order=order, message_id=message_id))
            frame = frame_order
            try:
                if self._outbox is not None:
                    self._outbox.mark_attempt(message_id)
                await self._transport.send(frame)
            except Exception as e:
                if self._outbox is not None:
                    self._outbox.record_error(message_id, str(e))
                log.warning(
                    "[uploader] send failed for order %s: %s — requeueing",
                    order.id, e,
                )
                # Requeue at the front? asyncio.Queue is FIFO; putting it
                # back sends it last. For strict ordering, we'd need a
                # custom queue. For now: requeue at back, log the order id,
                # and reconnect with backoff. Ordering across a reconnect
                # is best-effort; the VPS orders by received_at anyway.
                await self._queue.put(order)
                # Reconnect and back off.
                await self._reconnect()
                return sent
            if self._outbox is not None:
                self._sent_since_start.add(message_id)
            sent += 1
            self._backoff = _BACKOFF_MIN  # successful send resets backoff

        return sent

    async def _reconnect(self) -> None:
        try:
            await self._transport.close()
        except Exception:
            pass
        delay = self._backoff
        self._backoff = min(self._backoff * 2, _BACKOFF_MAX)
        log.info("[uploader] reconnecting in %.1fs", delay)
        await asyncio.sleep(delay)

    async def run(self) -> None:
        """Infinite loop. Callable from the runner as one of its tasks."""
        try:
            receive_task = None
            if self._outbox is not None and hasattr(self._transport, "receive"):
                receive_task = asyncio.create_task(self._receive_ack_loop())
            if self._outbox is not None:
                await self._replay_pending()
            while True:
                sent = await self.drain_once()
                await self._retry_due_outbox()
                if sent == 0:
                    await asyncio.sleep(_IDLE_SLEEP)
        finally:
            if "receive_task" in locals() and receive_task is not None:
                receive_task.cancel()
                try:
                    await receive_task
                except (asyncio.CancelledError, Exception):
                    pass
            try:
                await self._transport.close()
            except Exception:
                pass

    async def _receive_ack_loop(self) -> None:
        while True:
            try:
                raw = await self._transport.receive()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("[uploader] acknowledgement connection failed: %s", exc)
                try:
                    await self._transport.close()
                except Exception:
                    pass
                await asyncio.sleep(1)
                continue

            try:
                msg = parse_engine_message(raw)
            except ValueError as exc:
                log.warning("[uploader] invalid acknowledgement frame: %s", exc)
                continue
            if isinstance(msg, EngineSignalAckMsg) and self._outbox is not None:
                self._outbox.mark_acked(msg.message_id)
                self._sent_since_start.discard(msg.message_id)
            elif isinstance(msg, EngineSignalNackMsg) and self._outbox is not None:
                reason = (
                    f"nack retriable={str(msg.retriable).lower()}: {msg.reason}"
                )
                if msg.retriable:
                    self._outbox.record_error(msg.message_id, reason)
                else:
                    self._outbox.mark_failed(msg.message_id, reason)
                    self._sent_since_start.discard(msg.message_id)
                    log.error(
                        "[uploader] signal %s permanently rejected: %s",
                        msg.message_id,
                        msg.reason,
                    )

    async def _send_outbox_entry(
        self,
        message_id: str,
        payload: str,
    ) -> bool:
        if self._outbox is None or not self._outbox.is_pending(message_id):
            return True
        self._outbox.mark_attempt(message_id)
        try:
            await self._transport.send(payload)
        except Exception as exc:
            self._outbox.record_error(message_id, str(exc))
            log.warning(
                "[uploader] outbox send failed for message %s: %s",
                message_id,
                exc,
            )
            await self._reconnect()
            return False
        self._sent_since_start.add(message_id)
        self._backoff = _BACKOFF_MIN
        return True

    async def _replay_pending(self) -> None:
        if self._outbox is None:
            return
        for message_id, payload, signal_id, attempts in self._outbox.pending():
            del signal_id
            del attempts
            if not await self._send_outbox_entry(message_id, payload):
                return

    async def _retry_due_outbox(self) -> None:
        if self._outbox is None:
            return
        for message_id, payload, signal_id, attempts in self._outbox.pending_due(
            base_retry_seconds=_ACK_RETRY_MIN,
            max_retry_seconds=_ACK_RETRY_MAX,
        ):
            del signal_id
            del attempts
            if not await self._send_outbox_entry(message_id, payload):
                return


# ---------------------------------------------------------------------------
# Sync test helper
# ---------------------------------------------------------------------------

def reset_backoff_for_tests(uploader: Uploader) -> None:
    uploader._backoff = _BACKOFF_MIN
# --- END FILE ---
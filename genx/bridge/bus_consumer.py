# FILE: C:\Users\PC\GenomeX\genx\bridge\bus_consumer.py
# --- BEGIN FILE ---
"""
bus_consumer.py — VPS-side bridge consumer of the operator's signal_bus.

Reads Order objects from BUS, translates to client-wire messages via
client_protocol (the canonical bridge→client wire — Q-O2 resolved at step 15),
and fans out to connected clients filtered by order.tier.

Amendments:
  * 12c-A: run() no longer resets `_stopping` on entry; stop() before run()
    takes effect immediately.
  * 15a-1 (O2-C): emits client_protocol.{SignalMsg,CloseMsg,SLMoveMsg}
    instead of protocol_client.{...}. protocol_client.py is DEPRECATED; no
    new code imports it.
  * 15a-1 fix: use `cp.CloseReason[name]` inline with a SIGNAL fallback,
    rather than a `cp.get_close_reason` helper (which exists in
    protocol_client.py, not client_protocol.py).

Design invariants (§3.5, §5.6, §7):
  * Uses BUS.pop() only.
  * Uses shared.action_vocab for kind→msg and close_reason→enum-name.
  * Injected ClientRegistry, injected BUS.
  * No fabrication of missing fields (§7.10).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional, Protocol

from genx.bridge import client_protocol as cp
from genx.shared import action_vocab
from genx.vps_guard import guard_vps_import

# §7.1: safe to call anywhere. No-op unless GENX_ROLE=vps.
guard_vps_import()

log = logging.getLogger(__name__)


class ClientRegistry(Protocol):
    """Step 12 owns the real implementation. Step 11 needs only this surface."""
    def iter_clients_for_tier(self, tier: str) -> Iterable["ClientSession"]: ...


class ClientSession(Protocol):
    """Duck-typed; tests use a fake that satisfies these attrs."""
    session_id: str
    tier: str
    pending_acks: dict


@dataclass
class ConsumedStats:
    popped: int = 0
    dispatched: int = 0
    skipped_no_clients: int = 0
    skipped_unauthorized_symbol: int = 0
    send_errors: int = 0


def _pt(order: Any) -> int:
    """position_ticket from an Order; 0 when absent/None (wire default)."""
    v = getattr(order, "position_ticket", None)
    return int(v) if v is not None else 0


def _close_reason(engine_reason: Optional[str]) -> "cp.CloseReason":
    """Map an engine close_reason to a cp.CloseReason member; unknown -> SIGNAL."""
    name = action_vocab.client_close_reason(engine_reason)
    try:
        return cp.CloseReason[name]
    except KeyError:
        return cp.CloseReason.SIGNAL


@dataclass
class BusConsumer:
    registry: ClientRegistry
    bus: Any  # SignalBus singleton (or test fake) — only .pop() is used
    on_delivery: Optional[Callable[[Any, Any, str, Any], None]] = None
    _stats: ConsumedStats = field(default_factory=ConsumedStats)
    _consumer_task: Optional[asyncio.Task] = None
    _stopping: bool = False

    # ---- translation (pure) ------------------------------------------------

    def _order_to_client_msg(self, order: Any, *, symbol: Optional[str] = None) -> Any:
        """Order → one of cp.SignalMsg / cp.CloseMsg / cp.SLMoveMsg.

        Raises ValueError on unknown kind.
        """
        kind = order.kind
        if action_vocab.kind_is_open(kind):
            return cp.SignalMsg(
                id=str(order.id),
                action=cp.Action(order.action),
                symbol=symbol or order.symbol,
                sl=0.0,  # price not known at emit; Order has points, not prices
                tp=0.0,
                entry_price=float(order.entry_price or 0.0),
                risk_pct=float(order.risk_pct),
                sl_points=float(order.sl_points),
                tp_points=float(order.tp_points),
                server_volume=0.0,  # client sizes; Order has no lot field
                comment=order.comment,
                tier=order.tier,
                master_ticket=order.position_ticket,
            )

        if kind == "close":
            return cp.CloseMsg(
                id=str(order.id),
                position_ticket=_pt(order),
                signal_id=getattr(order, "signal_id", None),
                reason=_close_reason(order.close_reason),
                tier=order.tier,
            )

        if kind == "sl_move":
            return cp.SLMoveMsg(
                id=str(order.id),
                position_ticket=_pt(order),
                signal_id=getattr(order, "signal_id", None),
                new_sl=float(order.new_sl),
                tier=order.tier,
            )

        raise ValueError(f"unmapped OrderKind {kind!r}")

    # ---- dispatch ----------------------------------------------------------

    async def _dispatch_order(
        self,
        order: Any,
        *,
        strict_delivery: bool = False,
    ) -> int:
        self._stats.popped += 1

        try:
            default_msg = self._order_to_client_msg(order)
        except ValueError:
            self._stats.send_errors += 1
            return 0

        clients = list(self.registry.iter_clients_for_tier(order.tier))
        target_session = getattr(order, "target_session", None)
        if target_session:
            clients = [
                client for client in clients
                if client.session_id == target_session
            ]
        if not clients:
            self._stats.skipped_no_clients += 1
            return 0

        def record_delivery(client: Any, msg: Any, status: str) -> None:
            if self.on_delivery is None:
                return
            try:
                self.on_delivery(client, msg, status, order)
            except Exception as exc:
                if strict_delivery:
                    raise
                log.error("bridge delivery event recording failed (%s)", type(exc).__name__)

        delivery_count = 0
        for client in clients:
            msg = default_msg
            if action_vocab.kind_is_open(order.kind):
                metadata = getattr(client, "metadata", {}) or {}
                mappings = metadata.get("symbol_mappings", {})
                normalized_mappings = {
                    str(source).strip().upper(): target
                    for source, target in mappings.items()
                    if isinstance(source, str) and isinstance(target, str)
                } if isinstance(mappings, dict) else {}
                canonical_symbol = str(order.symbol).strip().upper()
                client_symbol = normalized_mappings.get(canonical_symbol)
                if client_symbol is None:
                    allowed_symbols = {
                        str(value).strip().upper()
                        for value in (metadata.get("symbol_whitelist") or [])
                        if isinstance(value, str)
                    }
                    if canonical_symbol in allowed_symbols:
                        client_symbol = order.symbol
                if not client_symbol:
                    self._stats.skipped_unauthorized_symbol += 1
                    record_delivery(client, msg, "symbol_denied")
                    continue
                msg = self._order_to_client_msg(order, symbol=client_symbol)

            delivery_count += 1
            status = "sent"
            try:
                await client.send_client_msg(msg)
                self._stats.dispatched += 1
            except Exception as exc:
                self._stats.send_errors += 1
                status = "send_error"
                log.warning("bridge signal send failed (%s)", type(exc).__name__)
            record_delivery(client, msg, status)
        return delivery_count

    # ---- lifecycle ---------------------------------------------------------

    async def run(self) -> None:
        """Drain loop. `_stopping` honored as-is (12c-A)."""
        while not self._stopping:
            order = self.bus.pop()
            if asyncio.iscoroutine(order):
                order = await order
            if order is None:
                await asyncio.sleep(0.01)
                continue
            await self._dispatch_order(order)

    def start(self) -> asyncio.Task:
        if self._consumer_task is None or self._consumer_task.done():
            self._consumer_task = asyncio.create_task(self.run())
        return self._consumer_task

    async def stop(self) -> None:
        self._stopping = True
        task = self._consumer_task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(task, timeout=1.0)
            except asyncio.TimeoutError:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        self._consumer_task = None

    # ---- test hook ---------------------------------------------------------

    def _reset_for_tests(self) -> None:
        self._stats = ConsumedStats()
        self._consumer_task = None
        self._stopping = False


# --- END FILE ---
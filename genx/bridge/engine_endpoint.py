# FILE: C:\Users\PC\GenomeX\genx\bridge\engine_endpoint.py
# --- BEGIN FILE ---
"""
engine_endpoint.py — receive /ws/engine frames from the operator PC.

Framework-agnostic. Step 12 (bridge_server.py) wires it into FastAPI:

    endpoint = EngineEndpoint(bus=BUS, auth_token=...)
    @app.websocket("/ws/engine")
    async def ws_engine(ws):
        await ws.accept()
        token = EngineEndpoint.token_from_headers(ws.headers)
        if not endpoint.authorize(token):
            await ws.close(code=4401)
            return
        try:
            async for raw in ws:
                await endpoint.handle_frame(raw)
        finally:
            endpoint.handle_close()

Handoff §5, §11:
  - /ws/engine carries EngineHelloMsg / EngineOrderMsg / EngineAccountMsg /
    EnginePositionsMsg / EngineShutdownMsg.
  - EngineOrderMsg is decoded with parse_engine_message and the decoded Order
    is pushed onto BUS (the same BUS the bus_consumer reads).
  - Non-order messages are stored in sinks (hello/account/positions) for the
    dashboards (step 13) to consume.

§7.1: this module MUST NOT import MetaTrader5 or genx.operator_pc.*. It calls
vps_guard.guard_vps_import() at module load so that, when GENX_ROLE=vps, the
runtime blocker is installed before any further VPS-side code runs.
"""

from __future__ import annotations

import hmac
import logging
from typing import Any, Dict, Optional

from .. import vps_guard
from ..signal_bus import BUS, Order, SignalBus
from ..protocol_engine import (
    EngineHelloMsg,
    EngineOrderMsg,
    EngineAccountMsg,
    EnginePositionsMsg,
    EngineShutdownMsg,
    parse_engine_message,
)


log = logging.getLogger(__name__)


# Install the runtime MT5 blocker if this process is the VPS.
vps_guard.guard_vps_import()


# WebSocket close codes (application-defined range).
CLOSE_UNAUTHORIZED = 4401
CLOSE_PROTOCOL = 4400
CLOSE_SHUTDOWN = 4402


class EngineEndpoint:
    """
    Handles frames on one /ws/engine connection.

    Injected deps:
      bus:              SignalBus — orders are pushed here.
      auth_token:       str — the expected Bearer token (GENX_ENGINE_TOKEN).
      hello_sink:       dict — latest EngineHelloMsg (step 13 reads).
      account_sink:     dict — latest EngineAccountMsg (step 13 reads).
      positions_sink:   dict — latest EnginePositionsMsg (step 13 reads).

    Test-friendly: `authorize()` and `handle_frame()` take plain data, no
    WebSocket object. `handle_close()` is called from the framework's finally.
    """

    def __init__(
        self,
        *,
        bus: SignalBus = BUS,
        auth_token: str,
        hello_sink: Optional[Dict[str, Any]] = None,
        account_sink: Optional[Dict[str, Any]] = None,
        positions_sink: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._bus = bus
        self._auth_token = auth_token
        self._hello_sink = hello_sink if hello_sink is not None else {}
        self._account_sink = account_sink if account_sink is not None else {}
        self._positions_sink = (
            positions_sink if positions_sink is not None else {}
        )
        self._seen_order_ids: set[str] = set()
        self._shutdown_reason: Optional[str] = None

        # Read-only views for step 13's dashboards.
        self.hello_sink = self._hello_sink
        self.account_sink = self._account_sink
        self.positions_sink = self._positions_sink

    # ------------------------------------------------------------------
    # Auth
    # ------------------------------------------------------------------

    @staticmethod
    def token_from_headers(headers: Any) -> Optional[str]:
        """
        Extract the bearer token from a headers-like object.

        `headers` can be:
          - a dict (case-insensitive keys not guaranteed; we handle both cases),
          - a Starlette Headers (has .get() and is case-insensitive),
          - any object with .get("authorization") / .get("Authorization").
        """
        if headers is None:
            return None
        # Try common header spellings. Starlette Headers is case-insensitive,
        # so `.get("authorization")` and `.get("Authorization")` both work;
        # plain dicts need both.
        for key in ("authorization", "Authorization"):
            try:
                value = headers.get(key)
            except Exception:
                value = None
            if value:
                break
        else:
            return None

        parts = value.strip().split(maxsplit=1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return None
        return parts[1]

    def authorize(self, token: Optional[str]) -> bool:
        """Constant-time bearer comparison. Returns False if token is None."""
        if not token:
            return False
        return hmac.compare_digest(token, self._auth_token)

    # ------------------------------------------------------------------
    # Frame handling
    # ------------------------------------------------------------------

    async def handle_frame(self, raw: str) -> None:
        """
        Decode and dispatch one frame. Raises on malformed frames; caller
        (bridge_server.py) is expected to close the connection with
        CLOSE_PROTOCOL on exception.
        """
        msg = parse_engine_message(raw)

        if isinstance(msg, EngineHelloMsg):
            self._hello_sink.clear()
            self._hello_sink.update({
                "operator_id": msg.operator_id,
                "engine_version": msg.engine_version,
                "mt5_login": msg.mt5_login,
                "mt5_server": msg.mt5_server,
                "started_at": msg.started_at,
            })
            log.info(
                "[engine_endpoint] hello operator=%s version=%s login=%s",
                msg.operator_id, msg.engine_version, msg.mt5_login,
            )
            return

        if isinstance(msg, EngineOrderMsg):
            order: Order = msg.order
            if order.id in self._seen_order_ids:
                log.info(
                    "[engine_endpoint] duplicate order id=%s (dropped)",
                    order.id,
                )
                return
            self._seen_order_ids.add(order.id)
            await self._bus.push(order)
            log.info(
                "[engine_endpoint] order kind=%s symbol=%s tier=%s id=%s",
                order.kind, order.symbol, order.tier, order.id,
            )
            return

        if isinstance(msg, EngineAccountMsg):
            self._account_sink.clear()
            self._account_sink.update({
                "balance": msg.balance,
                "equity": msg.equity,
                "margin": msg.margin,
                "free_margin": msg.free_margin,
                "daily_pnl": msg.daily_pnl,
                "drawdown_pct": msg.drawdown_pct,
                "currency": msg.currency,
                "captured_at": msg.captured_at,
            })
            return

        if isinstance(msg, EnginePositionsMsg):
            self._positions_sink.clear()
            self._positions_sink.update({
                "positions": [p for p in msg.positions],
                "captured_at": msg.captured_at,
            })
            return

        if isinstance(msg, EngineShutdownMsg):
            self._shutdown_reason = msg.reason
            log.warning(
                "[engine_endpoint] engine shutdown reason=%s", msg.reason,
            )
            # The framework wrapper should close the WS after this frame.
            raise EngineShutdownSignal(msg.reason)

        # parse_engine_message only returns the five types; unreachable.
        raise RuntimeError(f"unhandled message {type(msg).__name__}")

    def handle_close(self) -> None:
        """Called from the framework's finally on WS close."""
        if self._shutdown_reason:
            log.warning(
                "[engine_endpoint] connection closed after engine_shutdown: %s",
                self._shutdown_reason,
            )
        else:
            log.info("[engine_endpoint] connection closed")


class EngineShutdownSignal(Exception):
    """
    Raised by handle_frame when an EngineShutdownMsg arrives. The framework
    wrapper should catch this, close the WS with CLOSE_SHUTDOWN, and NOT
    log it as an unexpected error.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(f"engine_shutdown: {reason}")
        self.reason = reason
# --- END FILE ---
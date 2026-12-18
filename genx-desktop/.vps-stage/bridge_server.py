# FILE: C:\Users\PC\GenomeX\genx\bridge\bridge_server.py
# --- BEGIN FILE ---
"""
bridge_server.py — the VPS-side /ws server: handshake, session registry, dispatch (step 12b).

Owns:
  * the transport accept loop (injected; step 15's client side is the caller),
  * the auth handshake (via client_protocol.parse_message + auth_service.authenticate),
  * registration of successful sessions into a ClientRegistry (step 12a),
  * disconnect handling (unregister + transport close).

Does NOT own:
  * the bus_consumer (step 11) — run separately; the consumer drains BUS and fans
    out via the same ClientRegistry. Composition lives in run_all.py (step 12c).
  * MT5, MM, operator imports (§7.1).

Dependency injection (§5.1):
  * `registry` — ClientRegistry (step 12a). Injected.
  * `auth`     — anything with `authenticate(username, sha256_password, license_key,
                 hw_fingerprint) -> AuthResult`. Injected.
  * `transport_factory` — callable(session_id) -> Transport. Injected. Transport is
                 anything with `async send_raw(str)` and `async close()`.
  * `session_id_factory` — callable() -> str. Injected; production uses uuid4().hex.

Serialization seam (step 12b Fix-3=B):
  * bus_consumer (step 11) emits Pydantic `protocol_client` models to
    `session.send_client_msg(msg)`, which forwards to `session.send(msg)`.
  * The `send` we inject is a wrapper that serializes any Pydantic model via
    `.model_dump_json()` before handing raw text to `transport.send_raw`.
  * bridge_server's own `_send_ack` / `_send_error` already produce JSON text and
    call `transport.send_raw` directly. They do not go through `session.send`.
  * Therefore `transport.send_raw` is guaranteed to receive `str`, always.

Close-handle fix (step 12b Fix-2=B):
  * `_transports` holds session_id -> Transport for every accepted connection,
    pending or post-auth. `disconnect` pops and closes it. This resolves the
    "ClientSession exposes send but not close" gap that step 12a left open.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional, Protocol

from genx.bridge import client_protocol as cp
from genx.bridge import client_registry as cr
from genx.vps_guard import guard_vps_import

# §7.1: no-op unless GENX_ROLE=vps; safe to call at import.
guard_vps_import()


# ---- transport contract ----------------------------------------------------

class Transport(Protocol):
    """What bridge_server needs from a connected client."""
    async def send_raw(self, text: str) -> None: ...
    async def close(self) -> None: ...


# ---- auth contract ---------------------------------------------------------

class AuthService(Protocol):
    """Structural match for bridge.auth_service.authenticate."""
    def authenticate(
        self,
        username: str,
        sha256_password: str,
        license_key: str,
        hw_fingerprint: str,
    ) -> Any: ...  # AuthResult — duck-typed (ok, reason, user_id, plan, ...)


# ---- server ----------------------------------------------------------------

@dataclass
class _PendingSession:
    """A connection that has been accepted but not yet authenticated."""
    session_id: str
    transport: Transport


def _serializing_send(transport: Transport) -> Callable[[Any], Awaitable[None]]:
    """Wrap transport.send_raw so Pydantic models are JSON-encoded first.

    Step 11's bus_consumer emits protocol_client Pydantic models; the raw
    transport (step 15's websocket) speaks str. This wrapper is the boundary.
    Anything that isn't a Pydantic model is passed through unchanged, so
    callers may also send pre-serialized text through `session.send` if
    they want. `bridge_server`'s own `_send_ack`/`_send_error` do NOT use
    this wrapper — they call `transport.send_raw` directly on already-serialized
    `model_dump_json()` output.
    """
    async def _send(msg: Any) -> None:
        text = msg.model_dump_json() if hasattr(msg, "model_dump_json") else msg
        if not isinstance(text, str):
            text = str(text)
        await transport.send_raw(text)
    return _send


class BridgeServer:
    """One BridgeServer per VPS process. Single asyncio loop (A1, §3.4)."""

    def __init__(
        self,
        registry: cr.ClientRegistry,
        auth: AuthService,
        transport_factory: Callable[[str], Transport],
        session_id_factory: Callable[[], str],
    ) -> None:
        self._registry = registry
        self._auth = auth
        self._transport_factory = transport_factory
        self._session_id_factory = session_id_factory
        # Pre-auth connections (not yet in registry).
        self._pending: dict[str, _PendingSession] = {}
        # All accepted transports, pending or post-auth. Popped + closed at disconnect.
        self._transports: dict[str, Transport] = {}

    # ---- inbound frame handler (single entry point) ------------------------

    async def handle_frame(self, session_id: str, raw: str) -> Optional[cr.ClientSession]:
        """Route one inbound text frame from session_id.

        Returns:
          * the registered ClientSession on successful auth,
          * None on pre-auth frames that don't complete auth (e.g. hello/heartbeat),
          * None on auth failure (ErrorMsg already sent, transport close is caller's job).

        Side effects:
          * registers into self._registry on auth success,
          * writes to session.metadata from AuthMsg on success,
          * sends ErrorMsg on auth failure or parse failure,
          * sends AckMsg on auth success.
        """
        try:
            msg = cp.parse_message(raw)
        except ValueError as exc:
            await self._send_error(session_id, str(exc))
            return None

        if isinstance(msg, cp.AuthMsg):
            return await self._handle_auth(session_id, msg)

        # Non-auth frames before auth: reject, do not register.
        # ClientRegistry has no __contains__; use get() explicitly.
        if self._registry.get(session_id) is None:
            await self._send_error(session_id, "not authenticated")
            return None

        # Post-auth, non-auth frame: no-op for step 12b's scope.
        return self._registry.get(session_id)

    # ---- auth --------------------------------------------------------------

    async def _handle_auth(self, session_id: str, msg: cp.AuthMsg) -> Optional[cr.ClientSession]:
        try:
            result = self._auth.authenticate(
                username=msg.username,
                sha256_password=msg.password_hash,
                license_key=msg.license,
                hw_fingerprint=msg.hw_fingerprint,
            )
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:
            await self._send_error(session_id, f"auth error: {exc}")
            return None

        if not getattr(result, "ok", False):
            reason = getattr(result, "reason", "") or "auth failed"
            await self._send_error(session_id, reason)
            return None

        transport = self._transports.get(session_id)
        if transport is None:
            # Frame arrived for an unknown session — drop, do not register.
            return None

        session = cr.ClientSession(
            session_id=session_id,
            tier=result.plan,  # AuthResult.plan IS the tier (§3.1 model)
            send=_serializing_send(transport),  # Fix-3=B: serialize at injection
            client_id=getattr(result, "user_id", None),
            metadata={
                "username": result.username,
                "user_id": result.user_id,
                "plan": result.plan,
                "license_key": result.license_key,
                "expires_at": result.expires_at,
                "max_positions": result.max_positions,
                "symbol_whitelist": result.symbol_whitelist,
                "mt5_account": msg.mt5_account,
                "balance": msg.balance,
                "equity": msg.equity,
                "currency": msg.currency,
                "leverage": msg.leverage,
                "margin_free": msg.margin_free,
                "requested_tier": msg.requested_tier,
            },
        )
        previous = self._registry.register(session)
        self._pending.pop(session_id, None)
        if previous is not None:
            # Reconnect with same session_id — close the previous transport.
            try:
                await self._close_transport_of_session(session_id)
            except Exception:
                pass

        # AckStatus.FILLED is the "request completed" member; there is no OK.
        await self._send_ack(session_id, status=cp.AckStatus.FILLED, ticket=None)
        return session

    # ---- connection lifecycle ----------------------------------------------

    def accept(self, transport: Optional["Transport"] = None) -> str:
        """Create a fresh session id. Use given transport or build from factory.

        Amended 15c: the websockets path already has the transport in hand
        (ws arrives before sid), so it passes it in directly instead of
        relying on _transport_factory.
        """
        session_id = self._session_id_factory()
        if transport is None:
            transport = self._transport_factory(session_id)
        self._transports[session_id] = transport
        self._pending[session_id] = _PendingSession(
            session_id=session_id, transport=transport
        )
        return session_id

    async def disconnect(self, session_id: str) -> None:
        """Remove from registry, drop pending, close the transport. Idempotent."""
        self._registry.unregister(session_id)
        self._pending.pop(session_id, None)
        transport = self._transports.pop(session_id, None)
        if transport is not None:
            try:
                await transport.close()
            except Exception:
                pass

    # ---- helpers -----------------------------------------------------------

    def _transport_for(self, session_id: str) -> Optional[Transport]:
        return self._transports.get(session_id)

    async def _close_transport_of_session(self, session_id: str) -> None:
        transport = self._transports.pop(session_id, None)
        if transport is not None:
            try:
                await transport.close()
            except Exception:
                pass

    async def _send_error(self, session_id: str, msg: str) -> None:
        transport = self._transports.get(session_id)
        if transport is None:
            return
        try:
            payload = cp.ErrorMsg(msg=msg)
            await transport.send_raw(payload.model_dump_json())
        except Exception:
            pass

    async def _send_ack(
        self,
        session_id: str,
        status: "cp.AckStatus",
        ticket: Optional[int] = None,
    ) -> None:
        transport = self._transports.get(session_id)
        if transport is None:
            return
        try:
            payload = cp.AckMsg(id=session_id, status=status, ticket=ticket)
            await transport.send_raw(payload.model_dump_json())
        except Exception:
            pass


# --- END FILE ---
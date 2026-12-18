# FILE: C:\Users\PC\GenomeX\genx\bridge\bridge_transport.py
# --- BEGIN FILE ---
"""
bridge_transport.py — the concrete websocket Transport for bridge_server (step 15a-2).

Wraps a `websockets` connection (either the server-side `WebSocketServerProtocol`
or the client-side `WebSocketClientProtocol` — both implement the same
`send`/`close` shape used here) into the `Transport` protocol that
`bridge_server.BridgeServer` expects:

    async def send_raw(self, text: str) -> None
    async def close(self) -> None

Design notes:
  * One class, thin. All policy is in bridge_server; this only ferries bytes.
  * `send_raw` takes `str`, encodes nothing — `websockets` accepts `str` and
    UTF-8 encodes it. That matches the §3.5 serialization seam: bridge_server
    guarantees `str` (Fix-3=B); this class does not re-serialize.
  * `close` is idempotent — callable from `bridge_server.disconnect` and from
    the framework's `finally`, no double-close errors. `websockets` treats
    a second close as a no-op already; we don't wrap it in try/except because
    a real exception there is a bug, not a "not yet connected" state.
  * No import of `websockets` at module load — the class is duck-typed against
    `.send()` and `.close()`. That keeps `assert_no_mt5_imports` trivially
    satisfied, and lets tests use an in-memory fake with the same shape
    without installing `websockets` just to run the probe.

§7.1: no MT5, no operator imports.
"""

from __future__ import annotations

from typing import Any, Protocol

from genx.vps_guard import guard_vps_import

# §7.1: no-op unless GENX_ROLE=vps; safe to call at import.
guard_vps_import()


class _SupportsSendClose(Protocol):
    """The subset of `websockets`' connection object we use."""
    async def send(self, message: str) -> None: ...
    async def close(self) -> None: ...


class WebSocketTransport:
    """Transport protocol over a `websockets` (or compatible) connection."""

    def __init__(self, ws: _SupportsSendClose) -> None:
        self._ws = ws

    async def send_raw(self, text: str) -> None:
        await self._ws.send(text)

    async def close(self) -> None:
        await self._ws.close()


def make_factory(ws_factory: Any) -> Any:
    """Turn an `async def ws_factory(session_id) -> ws` into a transport_factory.

    `bridge_server` calls `transport_factory(session_id) -> Transport`. In a real
    websockets accept loop, the ws is already in hand before the session_id is
    known; this helper exists for the inverse case (where session_id drives the
    ws creation) — rarely needed in practice. Provided for symmetry with the
    `session_id_factory` injection pattern (§5.1).
    """
    def _factory(session_id: str) -> WebSocketTransport:
        return WebSocketTransport(ws_factory(session_id))
    return _factory


# --- END FILE ---
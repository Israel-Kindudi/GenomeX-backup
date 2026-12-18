# FILE: C:\Users\PC\GenomeX\genx\bridge\run_all.py
# --- BEGIN FILE ---
"""
run_all.py — VPS-side composition root (step 12c + step 14 + step 15c).

Wires:
    ClientRegistry (12a) + BridgeServer (12b) + BusConsumer (11)   [step 12c]
    EngineEndpoint (10) + TerminalDashboard (13a) + AdminDashboard (13b)  [step 14]

on the SAME asyncio loop, sharing:
  * the same ClientRegistry between BridgeServer and BusConsumer;
  * the same BUS between EngineEndpoint (writer) and BusConsumer (reader);
  * the same three sink dicts between EngineEndpoint (writer) and
    TerminalDashboard (reader).

Step 14 scope (S14-A, recorded at kickoff):
  * `run_all` exposes the dashboards as objects on `WiredStack`. No polling
    loop, no stdout printing, no HTTP framework. The caller decides when to
    call `.render()` / `.snapshot()`.
  * EngineEndpoint is constructed with `auth_token` from `GENX_ENGINE_TOKEN`
    (env var). If the env var is empty, `WiredStack.endpoint` is None.

Step 15c scope (recorded at kickoff):
  * `serve_ws(host, port, stack, *, ws_serve=None)` is the real-websockets
    sibling of `serve()`. It shares `stack`, owns its own accept path, and
    never routes through `serve()`.
  * `ws_serve` is injected for tests; production default is a LAZY
    `import websockets; websockets.serve` inside `serve_ws`. No
    module-load import of `websockets` — preserves bridge_transport.py's
    invariant.
  * The websockets path calls `BridgeServer.accept(transport=...)` with the
    already-in-hand transport (amended 15c). `accept()` then seeds both
    `_transports` (Fix-2=B close path) and `_pending`.
  * `main(serve_ws_mode=True)` starts `serve_ws` instead of demanding injected
    `transport_factory` + `accept_loop`. Deployment remains out of scope.

§7.1: no MT5, no operator imports. Passes assert_no_mt5_imports.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Optional, Protocol

from genx import signal_bus as sb
from genx.bridge import admin_dashboard as ad
from genx.bridge import bridge_server as bs
from genx.bridge import bridge_transport as bt
from genx.bridge import bus_consumer as bc
from genx.bridge import client_registry as cr
from genx.bridge import engine_endpoint as ee
from genx.bridge import terminal_dashboard as td
from genx.vps_guard import guard_vps_import

# §7.1: no-op unless GENX_ROLE=vps; safe to call at import.
guard_vps_import()


# ---- accept-loop contract --------------------------------------------------

class AcceptLoop(Protocol):
    """Yields (session_id, raw_frame) tuples until the connection/loop ends."""
    def __call__(
        self, server: bs.BridgeServer
    ) -> AsyncIterator[tuple[str, str]]: ...


# ---- wired stack handle ----------------------------------------------------

@dataclass
class WiredStack:
    """The wired VPS-side pieces, step 14 complete; step 15c reuses accept(transport=)."""
    registry: cr.ClientRegistry
    server: bs.BridgeServer
    consumer: bc.BusConsumer
    bus: sb.SignalBus
    endpoint: Optional[ee.EngineEndpoint]
    terminal: td.TerminalDashboard
    admin: ad.AdminDashboard
    sinks: dict[str, dict] = field(default_factory=dict)


# ---- composition root ------------------------------------------------------

def _default_session_id_factory() -> str:
    return uuid.uuid4().hex


def _default_transport_factory(session_id: str) -> bs.Transport:
    raise NotImplementedError(
        "real websocket transport: use serve_ws() (step 15c) or inject "
        "a transport_factory for the injected-transport path (step 14)"
    )


def _fresh_sinks() -> dict[str, dict]:
    """Three fresh dicts with shared lifetime (EngineEndpoint writes, TerminalDashboard reads)."""
    return {"hello": {}, "account": {}, "positions": {}}


def build_stack(
    *,
    auth: "bs.AuthService",
    bus: sb.SignalBus,
    engine_auth_token: str = "",
    transport_factory: Callable[[str], bs.Transport] = _default_transport_factory,
    session_id_factory: Callable[[], str] = _default_session_id_factory,
    sinks: Optional[dict[str, dict]] = None,
) -> WiredStack:
    """Construct the wired stack (client + engine sides, dashboards included)."""
    if sinks is None:
        sinks = _fresh_sinks()

    registry = cr.ClientRegistry()
    server = bs.BridgeServer(
        registry=registry,
        auth=auth,
        transport_factory=transport_factory,
        session_id_factory=session_id_factory,
    )
    consumer = bc.BusConsumer(registry=registry, bus=bus)

    endpoint: Optional[ee.EngineEndpoint] = None
    if engine_auth_token:
        endpoint = ee.EngineEndpoint(
            bus=bus,
            auth_token=engine_auth_token,
            hello_sink=sinks["hello"],
            account_sink=sinks["account"],
            positions_sink=sinks["positions"],
        )

    terminal = td.TerminalDashboard(
        registry=registry,
        consumer_stats=consumer._stats,  # noqa: SLF001 — ._stats is the live counters
        sinks=sinks,
    )
    admin = ad.AdminDashboard(auth=auth, registry=registry)

    return WiredStack(
        registry=registry,
        server=server,
        consumer=consumer,
        bus=bus,
        endpoint=endpoint,
        terminal=terminal,
        admin=admin,
        sinks=sinks,
    )


async def serve(
    stack: WiredStack,
    accept_loop: AcceptLoop,
    stop_event: Optional[asyncio.Event] = None,
) -> None:
    """Drive the accept loop through `stack.server.handle_frame`, disconnect on exit.

    Step 14 (S14-A) contract: caller drives dashboards and endpoint.
    """
    stack.consumer.start()
    last_session_id: Optional[str] = None
    try:
        async for session_id, raw in accept_loop(stack.server):
            last_session_id = session_id
            if stop_event is not None and stop_event.is_set():
                break
            try:
                await stack.server.handle_frame(session_id, raw)
            except Exception:
                pass
    finally:
        await stack.consumer.stop()
        if last_session_id is not None:
            try:
                await stack.server.disconnect(last_session_id)
            except Exception:
                pass


async def serve_ws(
    host: str,
    port: int,
    stack: WiredStack,
    *,
    ws_serve: Optional[Callable[..., Any]] = None,
) -> Any:
    """Real-websockets sibling of serve(). Returns the websockets server object.

    For each accepted websocket:
      * wraps the ws in WebSocketTransport,
      * calls stack.server.accept(transport=transport) — seeds _transports + _pending,
      * feeds every received frame through stack.server.handle_frame(sid, raw),
      * disconnects the session when the ws closes.

    ws_serve is injected for tests. Default is a lazy `websockets.serve`.
    """
    if ws_serve is None:
        import websockets  # lazy — no module-load import (bridge_transport invariant)
        ws_serve = websockets.serve

    async def handler(ws) -> None:
        transport = bt.WebSocketTransport(ws)
        sid = stack.server.accept(transport=transport)
        try:
            async for raw in ws:
                try:
                    await stack.server.handle_frame(sid, raw)
                except Exception:
                    pass
        finally:
            try:
                await stack.server.disconnect(sid)
            except Exception:
                pass

    server = await ws_serve(handler, host, port)
    return server


# ---- production composition ------------------------------------------------

async def main(
    *,
    auth: Optional["bs.AuthService"] = None,
    bus: Optional[sb.SignalBus] = None,
    transport_factory: Optional[Callable[[str], bs.Transport]] = None,
    session_id_factory: Optional[Callable[[], str]] = None,
    accept_loop: Optional[AcceptLoop] = None,
    stop_event: Optional[asyncio.Event] = None,
    engine_auth_token: Optional[str] = None,
    sinks: Optional[dict[str, dict]] = None,
    serve_ws_mode: bool = False,
    ws_host: Optional[str] = None,
    ws_port: Optional[int] = None,
    ws_serve: Optional[Callable[..., Any]] = None,
) -> WiredStack:
    """Compose and run. Returns the wired stack for inspection by the caller.

    If serve_ws_mode=True, starts serve_ws(ws_host, ws_port, stack) instead of
    demanding injected transport_factory + accept_loop. ws_host/ws_port default
    to GENX_BRIDGE_HOST / GENX_BRIDGE_PORT env vars.

    Otherwise (step 14 path), transport_factory + accept_loop are required.
    """
    if auth is None:
        from genx.bridge import auth_service as _auth
        auth = _auth
    if bus is None:
        bus = sb.BUS
    if session_id_factory is None:
        session_id_factory = _default_session_id_factory
    if engine_auth_token is None:
        engine_auth_token = os.environ.get("GENX_ENGINE_TOKEN", "")

    if serve_ws_mode:
        if ws_host is None:
            ws_host = os.environ.get("GENX_BRIDGE_HOST", "")
        if ws_port is None:
            _p = os.environ.get("GENX_BRIDGE_PORT", "")
            ws_port = int(_p) if _p else 0
        if not ws_host or not ws_port:
            raise ValueError(
                "serve_ws_mode requires ws_host and ws_port (or GENX_BRIDGE_HOST/GENX_BRIDGE_PORT)"
            )
        stack = build_stack(
            auth=auth,
            bus=bus,
            engine_auth_token=engine_auth_token,
            transport_factory=transport_factory or _default_transport_factory,
            session_id_factory=session_id_factory,
            sinks=sinks,
        )
        await serve_ws(ws_host, ws_port, stack, ws_serve=ws_serve)
        return stack

    if transport_factory is None or accept_loop is None:
        raise NotImplementedError(
            "step 14 requires injected transport_factory and accept_loop; "
            "use serve_ws_mode=True for the real websockets path (step 15c)"
        )

    stack = build_stack(
        auth=auth,
        bus=bus,
        engine_auth_token=engine_auth_token,
        transport_factory=transport_factory,
        session_id_factory=session_id_factory,
        sinks=sinks,
    )
    await serve(stack, accept_loop, stop_event=stop_event)
    return stack


# ---- __main__: refuse to run without step-15's transport ------------------

if __name__ == "__main__":
    _missing = []
    if not os.environ.get("GENX_BRIDGE_HOST"):
        _missing.append("GENX_BRIDGE_HOST")
    if not os.environ.get("GENX_BRIDGE_PORT"):
        _missing.append("GENX_BRIDGE_PORT")
    if _missing:
        raise SystemExit(
            "step 15c: run_all is a wiring proof, not the production entry "
            f"point. Missing env: {', '.join(_missing)}. "
            "Deployment is out of scope; the rebuild proves the seams."
        )
    raise SystemExit(
        "step 15c: serve_ws() is available for tests and embedding; "
        "the process entry point (FastAPI/asyncio.run) is out of scope."
    )


# --- END FILE ---
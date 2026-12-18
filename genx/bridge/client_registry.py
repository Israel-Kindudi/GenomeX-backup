# FILE: C:\Users\PC\GenomeX\genx\bridge\client_registry.py
# --- BEGIN FILE ---
"""
client_registry.py — the VPS-side registry of connected client sessions (step 12a).

Concrete implementation of the ClientRegistry / ClientSession protocols that
step 11's bus_consumer.BusConsumer(registry, bus) requires. In-memory only.
No I/O, no framework, no MT5, no operator-only imports.

Design notes (§5.6, §7):
  * Pure in-memory dict. The bridge_server (step 12b) owns the lifecycle
    (accept, auth, close); this module only stores what bridge_server hands it.
  * Tier filtering is exact-match, case-sensitive. The explicit "*" tier is
    the operator broadcast to all currently authenticated sessions; "" still
    yields nothing.
  * Re-registering an existing session_id REPLACES the previous session and
    returns the previous one to the caller so bridge_server can close it
    cleanly (e.g. a reconnect with the same token). The replaced session is
    NOT yielded after that — the registry holds only the current session per id.
  * iter_clients_for_tier returns a fresh list (snapshot). The caller may
    iterate without holding a lock; the consumer's dispatch is I/O-bound and
    we do not want registry mutations mid-iteration to corrupt the fanout.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class ClientSession:
    """Concrete ClientSession. Matches the step-11 protocol exactly.

    Step 11 (bus_consumer) declares ClientSession as a Protocol with:
        session_id: str
        tier: str
        pending_acks: dict
        async def send_client_msg(self, msg) -> None
    We satisfy it structurally.

    `send` is the transport callable (websocket send, queue put, whatever
    step 12b's bridge_server injects). It must be callable with a single
    protocol_client message and return an awaitable. `send_client_msg` awaits it.
    """
    session_id: str
    tier: str
    send: Any  # callable(msg) -> Awaitable[None]   (injected by bridge_server)
    pending_acks: dict = field(default_factory=dict)
    client_id: Optional[str] = None  # set by auth_service (step 12b); None today
    metadata: dict = field(default_factory=dict)  # for step 13 dashboards

    async def send_client_msg(self, msg: Any) -> None:
        await self.send(msg)


class ClientRegistry:
    """Concrete ClientRegistry — matches the step-11 protocol exactly.

    Threading / concurrency: single asyncio loop (A1, §3.4). No locks needed;
    all register/unregister/iter calls happen on the loop thread.
    """

    def __init__(self) -> None:
        self._by_id: dict[str, ClientSession] = {}

    # ---- registration ------------------------------------------------------

    def register(self, session: ClientSession) -> Optional[ClientSession]:
        """Add or replace a session by session_id.

        Returns the replaced session if one existed (so the caller can close
        its transport), else None. Replacement is by session_id only — two
        sessions with different ids but the same tier coexist.
        """
        previous = self._by_id.get(session.session_id)
        self._by_id[session.session_id] = session
        return previous

    def unregister(self, session_id: str) -> Optional[ClientSession]:
        """Remove and return the session by id. Unknown id -> None (no-op)."""
        return self._by_id.pop(session_id, None)

    # ---- lookup ------------------------------------------------------------

    def get(self, session_id: str) -> Optional[ClientSession]:
        return self._by_id.get(session_id)

    def iter_clients_for_tier(self, tier: str) -> list[ClientSession]:
        """Snapshot of sessions matching `tier` exactly.

        "*" broadcasts to all authenticated sessions; empty tier yields none.
        """
        if tier == "*":
            return self.all_sessions()
        if not tier:
            return []
        return [s for s in self._by_id.values() if s.tier == tier]

    def all_sessions(self) -> list[ClientSession]:
        """Snapshot of every session. Step 13 dashboards use this."""
        return list(self._by_id.values())

    def __len__(self) -> int:
        return len(self._by_id)


# --- END FILE ---
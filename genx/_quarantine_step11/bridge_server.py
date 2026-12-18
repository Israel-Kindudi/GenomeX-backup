# FILE: C:\Users\PC\GenomeX\genx\bridge\bridge_server.py
# --- BEGIN FILE ---
"""
bridge_server.py — the VPS process (handoff §1, §11).

FastAPI app with two WebSocket routes and four REST endpoints:

  /ws/engine     operator PC -> VPS. EngineHelloMsg / EngineOrderMsg /
                 EngineAccountMsg / EnginePositionsMsg / EngineShutdownMsg.
                 Bearer auth via GENX_ENGINE_TOKEN. Handled by EngineEndpoint
                 (step 10). Orders decoded there go onto BUS.

  /ws            client PC -> VPS. AuthMsg auth via auth_service. Once
                 authenticated, the connection is a ClientHandle for
                 BusConsumer (step 11), which fans out Orders from BUS.
                 Client sends AckMsg / PositionUpdateMsg / AccountUpdateMsg.

  /health        JSON status (bus qsize, client count, tiers, mode)
  /clients       JSON list of connected clients (session_id, tier, equity, ...)
  /tiers         JSON list of configured tiers

§7.1: this module MUST NOT import MetaTrader5 or any genx.operator_pc.*.
Enforced by tests/test_vps_guard.py (runs against genx/bridge).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect

# Importing engine_endpoint installs vps_guard.guard_vps_import() at module
# load when GENX_ROLE=vps. This is deliberate and load-bearing.
from genx.bridge import engine_endpoint
from genx.bridge import auth_service
from genx.bridge.bus_consumer import BusConsumer, ClientHandle
from genx.bridge.client_protocol import (
    AuthMsg, AckMsg, PositionUpdateMsg, AccountUpdateMsg, ClientHeartbeatMsg,
    ConfigMsg, ErrorMsg, HeartbeatMsg, HelloMsg, ShutdownMsg,
    AckStatus, parse_message,
)
from genx.signal_bus import BUS


log = logging.getLogger(__name__)


HEARTBEAT_INTERVAL = 30
MARGIN_PAUSE_SECONDS = 60


# ---------------------------------------------------------------------------
# Per-session state (the "_ClientSession" class)
# ---------------------------------------------------------------------------

class _ClientSession:
    """
    Session state for one authenticated client. The FastAPI WebSocket handler
    owns one of these; the ClientHandle adapter delegates to it.
    """

    def __init__(self, session_id: str):
        self.session_id = session_id
        self.username: Optional[str] = None
        self.user_id: str = ""
        self.plan: str = ""
        self.license_key: str = ""
        self.mt5_account: Optional[int] = None
        self.connected_at = datetime.now(timezone.utc)
        self.last_heartbeat = datetime.now(timezone.utc)

        self.positions: Dict[int, dict] = {}
        self.pending_acks: Dict[str, float] = {}

        self.equity: float = 0.0
        self.balance: float = 0.0
        self.margin_free: float = 0.0
        self.margin_level: float = 0.0
        self.leverage: int = 0
        self.currency: str = ""

        self.max_concurrent_positions: int = 7
        self.margin_paused_until: float = 0.0
        self.equity_blocked: bool = False
        self.consecutive_margin_rejects: int = 0

        self.tier: str = "default"
        self.allowed_symbols_override: list = []

    def effective_cap(self) -> int:
        cap = self.max_concurrent_positions
        if self.equity > 0:
            equity_cap = max(1, int(self.equity / 200))
            cap = min(cap, equity_cap)
        return max(1, cap)

    def is_available_for_signal(self, now: float) -> tuple[bool, str]:
        if self.username is None:
            return False, "not_authenticated"
        if self.equity_blocked:
            return False, "equity_too_small"
        if now < self.margin_paused_until:
            remaining = int(self.margin_paused_until - now)
            return False, f"margin_paused_{remaining}s"
        if len(self.positions) >= self.max_concurrent_positions:
            return False, f"at_cap_{len(self.positions)}/{self.max_concurrent_positions}"
        return True, "ok"


class _FastAPIHandle:
    """
    Adapts FastAPI's WebSocket + _ClientSession to bus_consumer.ClientHandle.

    send_text parses the outbound frame to record pending_acks[id] at send
    time, so latency measurements on AckMsg are accurate.
    """

    def __init__(self, ws: WebSocket, session: _ClientSession):
        self._ws = ws
        self._session = session
        self.session_id = session.session_id

    @property
    def tier(self) -> str:
        return self._session.tier

    def is_available_for_signal(self, now: float) -> tuple[bool, str]:
        return self._session.is_available_for_signal(now)

    async def send_text(self, text: str) -> None:
        try:
            data = json.loads(text)
            msg_id = data.get("id")
            if msg_id:
                self._session.pending_acks[msg_id] = time.time()
        except Exception:
            pass
        await self._ws.send_text(text)


# ---------------------------------------------------------------------------
# Tiers (from bridge_config.json; simple defaults for step 12)
# ---------------------------------------------------------------------------

BRIDGE_CONFIG: dict = {
    "default_symbols": [
        "GainX 400", "GainX 800", "PainX 600", "BreakX 600", "EURUSD",
    ],
    "tiers": {
        "default": {
            "min_equity": 0, "max_equity": 0, "engine_balance": 0.0,
            "symbols_allowed": [], "max_positions": 7,
            "description": "Single-tier fallback",
        },
    },
}


def tier_for_equity(equity: float) -> str:
    for name, spec in BRIDGE_CONFIG.get("tiers", {}).items():
        lo = spec.get("min_equity", 0) or 0
        hi = spec.get("max_equity", 0) or 0
        if equity >= lo and (hi == 0 or equity < hi):
            return name
    return "default"


def tier_spec(tier: str) -> dict:
    return BRIDGE_CONFIG.get("tiers", {}).get(tier, {})


def tier_symbols(tier: str) -> list:
    spec = tier_spec(tier)
    syms = spec.get("symbols_allowed") or []
    if syms:
        return syms
    return BRIDGE_CONFIG.get("default_symbols", [])


def tier_balance(tier: str) -> float:
    return float(tier_spec(tier).get("engine_balance", 0.0) or 0.0)


def tier_max_positions(tier: str) -> int:
    return int(tier_spec(tier).get("max_positions", 7) or 7)


# ---------------------------------------------------------------------------
# App state
# ---------------------------------------------------------------------------

class _State:
    def __init__(self):
        self.consumer = BusConsumer(bus=BUS)
        self.engine_ep: Optional[engine_endpoint.EngineEndpoint] = None
        self.engine_hello: dict = {}
        self.engine_account: dict = {}
        self.engine_positions: dict = {}
        self.tasks: list[asyncio.Task] = []


_state = _State()


def _get_engine_endpoint() -> engine_endpoint.EngineEndpoint:
    if _state.engine_ep is None:
        token = os.environ.get("GENX_ENGINE_TOKEN")
        if not token:
            raise RuntimeError(
                "GENX_ENGINE_TOKEN not set — cannot start /ws/engine. "
                "Set it before starting the bridge server."
            )
        _state.engine_ep = engine_endpoint.EngineEndpoint(
            bus=BUS,
            auth_token=token,
            hello_sink=_state.engine_hello,
            account_sink=_state.engine_account,
            positions_sink=_state.engine_positions,
        )
    return _state.engine_ep


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    print("[SERVER] GenX Bridge Server (v2) starting...")
    print(f"[SERVER] GENX_ROLE = {os.environ.get('GENX_ROLE', '(unset)')}")
    print(f"[SERVER] Tiers: {', '.join(BRIDGE_CONFIG.get('tiers', {}).keys())}")

    # Bus consumer task.
    bus_task = asyncio.create_task(_state.consumer.run(), name="genx-bus")
    _state.tasks.append(bus_task)
    print("[SERVER] bus_consumer started")
    print("[SERVER] Ready.")
    yield
    print("[SERVER] Shutting down...")
    for t in _state.tasks:
        t.cancel()
    for t in _state.tasks:
        try:
            await t
        except (asyncio.CancelledError, Exception):
            pass
    _state.tasks.clear()
    print("[SERVER] Shutdown complete.")


app = FastAPI(title="GenX Bridge Server", version="2.0.0", lifespan=lifespan)


# ---------------------------------------------------------------------------
# REST
# ---------------------------------------------------------------------------

@app.get("/health")
async def health():
    tier_counts: dict[str, int] = {}
    for h in _state.consumer._handles.values():
        tier_counts[h.tier] = tier_counts.get(h.tier, 0) + 1
    return {
        "status": "ok",
        "clients": _state.consumer.client_count(),
        "bus_qsize": BUS.qsize(),
        "tiers": list(BRIDGE_CONFIG.get("tiers", {}).keys()),
        "clients_by_tier": tier_counts,
        "engine_hello": _state.engine_hello,
        "engine_account": _state.engine_account,
        "engine_positions_count": len(
            _state.engine_positions.get("positions", [])
        ),
        "time": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/clients")
async def list_clients():
    now = time.time()
    out = []
    for handle in _state.consumer._handles.values():
        sess = handle._session  # _FastAPIHandle
        available, reason = sess.is_available_for_signal(now)
        out.append({
            "session_id": sess.session_id,
            "username": sess.username,
            "plan": sess.plan,
            "mt5_account": sess.mt5_account,
            "tier": sess.tier,
            "equity": sess.equity,
            "balance": sess.balance,
            "currency": sess.currency,
            "positions": len(sess.positions),
            "cap": sess.effective_cap(),
            "available": available,
            "reason": reason,
            "connected_at": sess.connected_at.isoformat(),
        })
    return {"count": len(out), "clients": out}


@app.get("/tiers")
async def list_tiers():
    out = []
    for name, spec in BRIDGE_CONFIG.get("tiers", {}).items():
        out.append({
            "tier": name,
            "min_equity": spec.get("min_equity", 0),
            "max_equity": spec.get("max_equity", 0),
            "engine_balance": spec.get("engine_balance", 0.0),
            "max_positions": spec.get("max_positions", 7),
            "symbols": tier_symbols(name),
            "description": spec.get("description", ""),
            "clients": sum(
                1 for h in _state.consumer._handles.values()
                if h.tier == name
            ),
        })
    return {"tiers": out, "count": len(out)}


# ---------------------------------------------------------------------------
# /ws/engine
# ---------------------------------------------------------------------------

@app.websocket("/ws/
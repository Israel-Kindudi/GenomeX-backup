"""
bridge_server.py — Central GenX Bridge Server.

WebSocket server + bus consumer + real GenX engine + money manager.
Runs the MM headless in a background thread.
"""

from __future__ import annotations

import os
import sys

# ------------------------------------------------------------------
# PATH WIRING
# ------------------------------------------------------------------
_PRODUCTION_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.dirname(_PRODUCTION_DIR)
_CYCLES_DIR = os.path.join(_PROJECT_ROOT, "cycles")

for _p in (_PRODUCTION_DIR, _PROJECT_ROOT, _CYCLES_DIR):
    if _p and _p not in sys.path:
        sys.path.insert(0, _p)
# ------------------------------------------------------------------

import argparse
import asyncio
import json
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict

from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from protocol import (
    HelloMsg, SignalMsg, CloseMsg, SLMoveMsg, HeartbeatMsg, ShutdownMsg, ConfigMsg,
    AuthMsg, AckMsg, PositionUpdateMsg, AccountUpdateMsg, ClientHeartbeatMsg, ErrorMsg,
    Action, AckStatus, CloseReason, parse_message,
)
from signal_bus import BUS, Order


# ============================================================
# CONFIG
# ============================================================
HOST = "0.0.0.0"
PORT = 8765
HEARTBEAT_INTERVAL = 30
LOG_DIR = Path(__file__).resolve().parent / "bridge_logs"
LOG_DIR.mkdir(exist_ok=True)

DEFAULT_SYMBOLS_FOR_CLIENT = [
    "GainX 400", "GainX 800", "PainX 600", "BreakX 600", "EURUSD",
]

# How long to pause a client after a margin rejection
MARGIN_PAUSE_SECONDS = 60

RUN_MODE = "bus"


# ============================================================
# CLIENT SESSION
# ============================================================
class ClientSession:
    def __init__(self, ws: WebSocket, session_id: str):
        self.ws = ws
        self.session_id = session_id
        self.username: str | None = None
        self.mt5_account: int | None = None
        self.connected_at = datetime.now(timezone.utc)
        self.last_heartbeat = datetime.now(timezone.utc)
        self.positions: Dict[int, dict] = {}
        self.pending_acks: Dict[str, float] = {}
        self.signal_to_local_ticket: Dict[str, int] = {}

        # ----- Account metadata (from AuthMsg + AccountUpdateMsg) -----
        self.equity: float = 0.0
        self.balance: float = 0.0
        self.margin_free: float = 0.0
        self.margin_level: float = 0.0
        self.leverage: int = 0
        self.currency: str = ""

        # ----- Cap + pause state -----
        self.max_concurrent_positions: int = 7     # set by client on auth
        self.margin_paused_until: float = 0.0      # unix ts; skip signals before this
        self.equity_blocked: bool = False          # client flagged as too small
        self.consecutive_margin_rejects: int = 0

    # ---------------- helpers ----------------
    def is_available_for_signal(self, now: float) -> tuple[bool, str]:
        """Return (available, reason). Reason is used for logging."""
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

    def effective_cap(self) -> int:
        """Recompute cap from equity if we have enough info."""
        # If the client sent us a value, respect it as a ceiling
        cap = self.max_concurrent_positions
        # Equity-based safety: never allow more than 1 position per $200
        if self.equity > 0:
            equity_cap = max(1, int(self.equity / 200))
            cap = min(cap, equity_cap)
        return max(1, cap)


CLIENTS: Dict[str, ClientSession] = {}


# ============================================================
# LOGGING
# ============================================================
def log_event(session_id: str, event: str, data: dict):
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    path = LOG_DIR / f"events_{day}.jsonl"
    row = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "session_id": session_id,
        "event": event,
        "data": data,
    }
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=str) + "\n")


# ============================================================
# HEADLESS MONEY MANAGER LOOP
# ============================================================
def _mm_headless_loop():
    try:
        import money_management_alpha as mm
    except Exception as e:
        print(f"[MM] ❌ Could not import money_management_alpha: {e}")
        return

    try:
        from mm_bus_adapter import patch_mm_module
        patch_mm_module(mm)
    except Exception as e:
        print(f"[MM] ❌ Could not apply bus adapter: {e}")
        return

    try:
        if hasattr(mm, "resolve_config"):
            cfg, src = mm.resolve_config(None)
            if cfg:
                mm.apply_config(cfg)
                print(f"[MM] Loaded config: {src}")
            else:
                print("[MM] No config file found; using module defaults.")
        else:
            print("[MM] resolve_config not found; using module defaults.")
    except Exception as e:
        print(f"[MM] Config load failed: {e}; using defaults.")

    if not mm.mt5_init():
        print("[MM] ❌ MT5 not available. MM loop will idle.")
        return

    try:
        mm.load_analytics()
    except Exception as e:
        print(f"[MM] load_analytics failed: {e}")

    print("[MM] money_management_alpha running (headless bridge mode)")

    check_interval = mm.CONFIG.get("CHECK_INTERVAL_SECONDS", 2)

    while True:
        try:
            mm.update_state()
            mm.detect_sl_tp_exits()

            for pos in mm.STATE["positions"]:
                if pos.ticket not in mm.STATE["captured_entries"]:
                    try:
                        mm.ml_entry_snapshot(pos)
                    except Exception as e:
                        print(f"[MM] entry snapshot failed: {e}")
                    mm.STATE["captured_entries"].add(pos.ticket)

            mm.manage_all_positions_sl()
            mm.check_symbol_profit_locks()
            mm.check_and_reverse()

            target = mm.STATE["target_amount"]
            native, _ = mm.split_positions()
            native_pnl = sum(p.profit for p in native)
            if target > 0 and native_pnl >= target and native:
                print(f"[MM] 🎯 Target hit: native PnL {native_pnl:+,.2f} ≥ {target:,.2f}")
                mm.close_all_positions(native_only=True)

        except Exception as e:
            print(f"[MM] loop error: {e}")

        time.sleep(check_interval)


# ============================================================
# LIFESPAN
# ============================================================
@asynccontextmanager
async def lifespan(app: FastAPI):
    print("[SERVER] GenX Bridge Server starting...")
    print(f"[SERVER] REST:      http://{HOST}:{PORT}/health")
    print(f"[SERVER] WebSocket: ws://{HOST}:{PORT}/ws")
    print(f"[SERVER] Logs:      {LOG_DIR}")
    print(f"[SERVER] Mode:      {RUN_MODE}")

    try:
        import MetaTrader5 as mt5
        if mt5.terminal_info() is None:
            if mt5.initialize():
                print(f"[SERVER] ✔ MT5 pre-initialized: {mt5.terminal_info().path}")
            else:
                print(f"[SERVER] ⚠ MT5 pre-init failed: {mt5.last_error()}")
        else:
            print(f"[SERVER] MT5 already initialized")
    except Exception as e:
        print(f"[SERVER] ⚠ MT5 pre-init raised: {e}")

    bus_task = asyncio.create_task(bus_consumer())
    engine_task = None
    mm_thread = None

    if RUN_MODE == "mock":
        from genx_engine_adapter import run_mock_engine
        engine_task = asyncio.create_task(run_mock_engine())
        print("[SERVER] Mock signal loop started (no MM).")
    else:
        from genx_engine_adapter import run_strategy_loop
        engine_task = asyncio.create_task(
            run_strategy_loop(use_real=True, interval=60)
        )

        mm_thread = threading.Thread(
            target=_mm_headless_loop,
            daemon=True,
            name="mm-thread",
        )
        mm_thread.start()
        print("[SERVER] MM thread started.")

    # Periodic unpause sweeper — resumes clients whose pause expired
    sweeper_task = asyncio.create_task(_unpause_sweeper())

    print("[SERVER] Ready.")
    yield

    print("[SERVER] Shutting down...")
    for task in (bus_task, engine_task, sweeper_task):
        if task:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
    print("[SERVER] Shutdown complete.")


async def _unpause_sweeper():
    """Every 10s, log any clients whose margin pause just expired."""
    while True:
        await asyncio.sleep(10)
        now = time.time()
        for s in CLIENTS.values():
            if s.username and s.margin_paused_until and now >= s.margin_paused_until:
                print(f"[SERVER] {s.username} margin pause expired — resuming signals")
                s.margin_paused_until = 0.0
                s.consecutive_margin_rejects = 0


# ============================================================
# APP
# ============================================================
app = FastAPI(title="GenX Bridge Server", version="0.3.0", lifespan=lifespan)


# ============================================================
# REST
# ============================================================
@app.get("/health")
async def health():
    return {
        "status": "ok",
        "clients": len(CLIENTS),
        "bus_qsize": BUS.qsize(),
        "mode": RUN_MODE,
        "time": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/clients")
async def list_clients():
    now = time.time()
    out = []
    for c in CLIENTS.values():
        available, reason = c.is_available_for_signal(now)
        out.append({
            "session_id": c.session_id,
            "username": c.username,
            "mt5_account": c.mt5_account,
            "equity": c.equity,
            "positions": len(c.positions),
            "cap": c.effective_cap(),
            "available": available,
            "reason": reason,
        })
    return {"count": len(CLIENTS), "clients": out}


# ============================================================
# WEBSOCKET
# ============================================================
@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    session_id = f"s_{uuid.uuid4().hex[:12]}"
    session = ClientSession(ws, session_id)
    CLIENTS[session_id] = session
    print(f"[SERVER] Client connected: {session_id}")
    log_event(session_id, "connect", {})

    try:
        hello = HelloMsg(
            session_id=session_id,
            server_time=datetime.now(timezone.utc),
            heartbeat_interval=HEARTBEAT_INTERVAL,
        )
        await ws.send_text(hello.model_dump_json())

        hb_task = asyncio.create_task(_heartbeat_loop(session))
        try:
            while True:
                raw = await ws.receive_text()
                await _handle_client_message(session, raw)
        finally:
            hb_task.cancel()

    except WebSocketDisconnect:
        print(f"[SERVER] Client disconnected: {session_id}")
        log_event(session_id, "disconnect", {})
    except Exception as e:
        print(f"[SERVER] Error in session {session_id}: {e}")
        log_event(session_id, "error", {"msg": str(e)})
    finally:
        CLIENTS.pop(session_id, None)


# ============================================================
# MESSAGE HANDLING
# ============================================================
async def _handle_client_message(session: ClientSession, raw: str):
    try:
        msg = parse_message(raw)
    except Exception as e:
        await _send(session, ErrorMsg(msg=f"Bad message: {e}"))
        return

    log_event(session.session_id, f"recv_{msg.type}", msg.model_dump(mode="json"))

    # ---------------- AUTH ----------------
    if isinstance(msg, AuthMsg):
        session.username = msg.username
        session.mt5_account = msg.mt5_account
        session.balance = msg.balance
        session.equity = msg.equity
        session.currency = msg.currency
        session.leverage = msg.leverage
        session.margin_free = msg.margin_free
        if msg.max_concurrent_positions > 0:
            session.max_concurrent_positions = msg.max_concurrent_positions

        print(f"[SERVER] {session.session_id} authenticated as {msg.username} "
              f"(MT5: {msg.mt5_account}, equity={msg.equity:.2f} {msg.currency}, "
              f"cap={session.effective_cap()})")

        cfg = ConfigMsg(
            max_positions=session.effective_cap(),
            max_per_symbol=1,
            symbols_allowed=DEFAULT_SYMBOLS_FOR_CLIENT,
        )
        await _send(session, cfg)

    # ---------------- ACK ----------------
    elif isinstance(msg, AckMsg):
        sent_at = session.pending_acks.pop(msg.id, None)
        latency = (time.time() - sent_at) * 1000 if sent_at else None
        print(f"[SERVER] {session.session_id} ACK {msg.id}: {msg.status.value} "
              f"({msg.reason or 'ok'}{f', {latency:.0f}ms' if latency else ''})")

        if msg.status == AckStatus.FILLED and msg.ticket:
            session.signal_to_local_ticket[msg.id] = msg.ticket
            session.positions[msg.ticket] = {
                "symbol": "?", "profit": 0.0, "sl": 0.0, "tp": 0.0, "volume": 0.0,
            }
            # Fresh fill clears the pause
            session.margin_paused_until = 0.0
            session.consecutive_margin_rejects = 0

        if msg.status == AckStatus.CLOSED and msg.ticket:
            session.positions.pop(msg.ticket, None)
            for sig, tkt in list(session.signal_to_local_ticket.items()):
                if tkt == msg.ticket:
                    session.signal_to_local_ticket.pop(sig, None)
            # Any close frees margin — clear the pause
            session.margin_paused_until = 0.0
            session.consecutive_margin_rejects = 0

        # ---------------- REJECT HANDLING ----------------
        if msg.status in (AckStatus.REJECTED, AckStatus.ERROR):
            reason = (msg.reason or "").lower()

            if "equity_too_small" in reason:
                session.equity_blocked = True
                print(f"[SERVER] ⛔ {session.username} flagged as EQUITY TOO SMALL "
                      f"— no more signals until equity grows")

            elif "10019" in reason or "no money" in reason:
                session.consecutive_margin_rejects += 1
                session.margin_paused_until = time.time() + MARGIN_PAUSE_SECONDS
                print(f"[SERVER] ⚠ {session.username} margin hit "
                      f"(#{session.consecutive_margin_rejects}) — "
                      f"pausing {MARGIN_PAUSE_SECONDS}s")

    # ---------------- POSITION UPDATE ----------------
    elif isinstance(msg, PositionUpdateMsg):
        session.positions[msg.ticket] = {
            "symbol": msg.symbol,
            "profit": msg.profit,
            "sl": msg.sl,
            "tp": msg.tp,
            "volume": msg.volume,
        }

    # ---------------- ACCOUNT UPDATE ----------------
    elif isinstance(msg, AccountUpdateMsg):
        session.equity = msg.equity
        session.balance = msg.balance
        session.margin_free = msg.margin_free
        session.margin_level = msg.margin_level

        # If the client's equity has grown enough, unblock it
        if session.equity_blocked and session.equity > 500:
            session.equity_blocked = False
            print(f"[SERVER] ✔ {session.username} equity recovered "
                  f"({session.equity:.2f}) — signals resumed")

    elif isinstance(msg, ClientHeartbeatMsg):
        session.last_heartbeat = datetime.now(timezone.utc)


async def _send(session: ClientSession, msg):
    try:
        await session.ws.send_text(msg.model_dump_json())
        log_event(session.session_id, f"send_{msg.type}", msg.model_dump(mode="json"))
    except Exception as e:
        print(f"[SERVER] Failed to send to {session.session_id}: {e}")


# ============================================================
# HEARTBEAT
# ============================================================
async def _heartbeat_loop(session: ClientSession):
    try:
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL)
            await _send(session, HeartbeatMsg())
    except asyncio.CancelledError:
        return


# ============================================================
# BUS → CLIENTS
# ============================================================
async def bus_consumer():
    print("[SERVER] Signal bus consumer started.")
    while True:
        try:
            order: Order = await BUS.pop()
        except asyncio.CancelledError:
            return
        except Exception as e:
            print(f"[SERVER] bus consumer error: {e}")
            continue

        try:
            if order.kind == "signal":
                await _dispatch_signal(order)
            elif order.kind == "close":
                await _dispatch_close(order)
            elif order.kind == "sl_move":
                await _dispatch_sl_move(order)
            else:
                print(f"[SERVER] Unknown order kind: {order.kind}")
        except Exception as e:
            print(f"[SERVER] order dispatch error: {e}")


async def _dispatch_signal(order: Order):
    now = time.time()
    all_clients = [s for s in CLIENTS.values() if s.username is not None]

    if not all_clients:
        print(f"[SERVER] no clients; signal {order.id} dropped")
        return

    # Filter by availability
    targets = []
    skipped = []
    for s in all_clients:
        available, reason = s.is_available_for_signal(now)
        if available:
            targets.append(s)
        else:
            skipped.append(f"{s.username}({reason})")

    if skipped:
        print(f"[SERVER] signal {order.id}: skipped {', '.join(skipped)}")

    if not targets:
        print(f"[SERVER] signal {order.id}: no eligible clients")
        return

    sig = SignalMsg(
        id=order.id,
        action=Action(order.action),
        symbol=order.symbol,
        risk_pct=order.risk_pct,
        sl_points=order.sl_points,
        tp_points=order.tp_points,
        entry_price=order.entry_price,
        server_volume=order.volume or 0.0,
        server_sl=order.sl or 0.0,
        server_tp=order.tp or 0.0,
        comment=order.comment,
    )
    for s in targets:
        s.pending_acks[order.id] = time.time()
        await _send(s, sig)
    print(f"[SERVER] bus → broadcast signal {order.id} "
          f"({order.action} {order.symbol}, risk={order.risk_pct:.2f}%) "
          f"to {len(targets)} client(s)")


async def _dispatch_close(order: Order):
    """
    Close is a margin-liberating action — always send, never pause.
    """
    targets = [s for s in CLIENTS.values() if s.username is not None]
    if not targets:
        return
    sent = 0
    for s in targets:
        msg = CloseMsg(
            id=f"{order.id}_{s.session_id[-4:]}",
            position_ticket=order.server_ticket or order.position_ticket or 0,
            signal_id=order.signal_id,
            reason=_close_reason_enum(order.close_reason),
        )
        s.pending_acks[msg.id] = time.time()
        await _send(s, msg)
        sent += 1
    print(f"[SERVER] bus → broadcast close sig={order.signal_id} to {sent} client(s)")


async def _dispatch_sl_move(order: Order):
    """
    SL moves are protective — always send, never pause.
    """
    targets = [s for s in CLIENTS.values() if s.username is not None]
    if not targets:
        return
    msg = SLMoveMsg(
        id=order.id,
        position_ticket=order.server_ticket or order.position_ticket or 0,
        signal_id=order.signal_id,
        new_sl=order.new_sl or 0.0,
    )
    for s in targets:
        s.pending_acks[msg.id] = time.time()
        await _send(s, msg)
    print(f"[SERVER] bus → broadcast sl_move sig={order.signal_id} → {order.new_sl} "
          f"to {len(targets)} client(s)")


def _close_reason_enum(raw: str) -> CloseReason:
    mapping = {
        "signal": CloseReason.SIGNAL,
        "target_hit": CloseReason.TARGET_HIT,
        "sl_hit": CloseReason.SL_HIT,
        "tp_hit": CloseReason.TP_HIT,
        "reverse_triggered": CloseReason.REVERSE_TRIGGERED,
        "symbol_profit_lock": CloseReason.SYMBOL_PROFIT_LOCK,
        "admin": CloseReason.ADMIN,
        "license_expired": CloseReason.LICENSE_EXPIRED,
        "shutdown": CloseReason.SHUTDOWN,
    }
    return mapping.get(raw, CloseReason.SIGNAL)


# ============================================================
# ENTRY
# ============================================================
if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--mock", action="store_true",
                   help="Use mock signal loop instead of real engine adapter (no MM)")
    args = p.parse_args()

    RUN_MODE = "mock" if args.mock else "bus"

    import uvicorn
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
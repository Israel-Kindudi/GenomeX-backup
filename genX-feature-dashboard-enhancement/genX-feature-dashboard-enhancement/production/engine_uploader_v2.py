"""
engine_uploader.py — Operator-PC → VPS uploader for the GenX engine.

Drains the local BUS and streams master account / positions to the VPS over
a single WSS connection to `/ws/engine`. Runs alongside `genx_engine_runner.py`
on the operator PC. Never imports MetaTrader5 directly (it reads from
MASTER_STATE, which the runner populates).

Design constraints (see STEP_HANDOFF_v1.md):
  §2.1  dials OUT only; VPS never dials the operator PC
  §4.Q7 static env-var token, no JWT/HMAC-per-message
  §4.Q5 ship Order verbatim (never SignalMsg) via EngineOrderMsg
  §7.6  exactly one /ws/engine connection per operator
  §7.2  BUS / bus_consumer / _dispatch_* are FROZEN — drain only, never mutate

Step 2 scope: connection will fail (endpoint ships in Step 3). Correct
behavior is exponential-backoff retry and offline buffering. No production
impact until Step 3 wires /ws/engine.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import signal
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Deque, Optional

import websockets
from websockets.exceptions import ConnectionClosed, WebSocketException

# Step 1 modules — additive, do not alter their shape here.
from order_codec import OrderCodecError
from protocol_engine import (
    EngineAccountMsg,
    EngineHelloMsg,
    EngineOrderMsg,
    EnginePositionsMsg,
    EnginePosition,
    EngineShutdownMsg,
    ProtocolEngineError,
)
from signal_bus import BUS, Order  # type: ignore[attr-defined]

log = logging.getLogger("engine_uploader")

# --------------------------------------------------------------------------- #
# Configuration (env vars; sensible defaults for operator PC)
# --------------------------------------------------------------------------- #
VPS_WSS_URL: str = os.environ.get(
    "GENX_ENGINE_URL", "wss://genx.vortech.markets/ws/engine"
)
GENX_ENGINE_TOKEN: str = os.environ.get("GENX_ENGINE_TOKEN", "")
OPERATOR_ID: str = os.environ.get("GENX_OPERATOR_ID", "operator-default")
ENGINE_VERSION: str = os.environ.get("GENX_ENGINE_VERSION", "1.0.0")

# Intervals per §5 Step 2 ("upload account every 5s, upload positions every 5s")
ACCOUNT_INTERVAL_S: float = 5.0
POSITIONS_INTERVAL_S: float = 5.0

# Backoff (§5 Step 2: "exponential backoff")
BACKOFF_BASE_S: float = 1.0
BACKOFF_MAX_S: float = 60.0
BACKOFF_JITTER_S: float = 0.5

# Offline buffer (§5 Step 2: "local file-queue for offline buffering")
QUEUE_DIR: Path = Path(os.environ.get("GENX_UPLOADER_QUEUE_DIR", ".uploader_queue"))
QUEUE_FILE: Path = QUEUE_DIR / "pending_orders.jsonl"
QUEUE_MAX: int = 100_000  # hard cap so disk can't fill on a long outage


# --------------------------------------------------------------------------- #
# Master-state shim
# --------------------------------------------------------------------------- #
# The runner (genx_engine_runner.py, Step 2 rewrite) is the sole writer of
# MASTER_STATE. We only READ it. In Step 2 there is no runner change yet, so
# this is a defensive shim that tolerates absence. §7.2: we never touch BUS
# internals — only `BUS.get_nowait()` / `BUS.qsize()`.
try:
    from bridge_server import MASTER_STATE  # type: ignore
except Exception:  # pragma: no cover — Step 2 pre-wiring
    MASTER_STATE: dict[str, Any] = {}


def _snapshot_account() -> EngineAccountMsg:
    """Build an EngineAccountMsg from MASTER_STATE (populated by the runner)."""
    now = datetime.now(timezone.utc)
    return EngineAccountMsg(
        balance=float(MASTER_STATE.get("balance", 0.0)),
        equity=float(MASTER_STATE.get("equity", 0.0)),
        margin=float(MASTER_STATE.get("margin", 0.0)),
        free_margin=float(MASTER_STATE.get("free_margin", 0.0)),
        daily_pnl=float(MASTER_STATE.get("daily_pnl", 0.0)),
        drawdown_pct=float(MASTER_STATE.get("drawdown_pct", 0.0)),
        currency=str(MASTER_STATE.get("currency", "USD")),
        captured_at=now,
    )


def _snapshot_positions() -> EnginePositionsMsg:
    """Build an EnginePositionsMsg from MASTER_STATE['positions']."""
    now = datetime.now(timezone.utc)
    raw = MASTER_STATE.get("positions", []) or []
    positions: list[EnginePosition] = []
    for p in raw:
        opened_at = p.get("opened_at")
        if not isinstance(opened_at, datetime):
            opened_at = now
        elif opened_at.tzinfo is None:
            opened_at = opened_at.replace(tzinfo=timezone.utc)
        positions.append(
            EnginePosition(
                ticket=int(p["ticket"]),
                symbol=str(p["symbol"]),
                side=str(p["side"]),
                volume=float(p["volume"]),
                open_price=float(p["open_price"]),
                current_price=float(p["current_price"]),
                sl=float(p.get("sl", 0.0)),
                tp=float(p.get("tp", 0.0)),
                profit=float(p.get("profit", 0.0)),
                swap=float(p.get("swap", 0.0)),
                commission=float(p.get("commission", 0.0)),
                magic=int(p.get("magic", 0)),
                opened_at=opened_at,
            )
        )
    return EnginePositionsMsg(positions=positions, captured_at=now)


def _snapshot_hello() -> EngineHelloMsg:
    return EngineHelloMsg(
        operator_id=OPERATOR_ID,
        engine_version=ENGINE_VERSION,
        mt5_login=int(MASTER_STATE.get("mt5_login", 0)),
        mt5_server=str(MASTER_STATE.get("mt5_server", "unknown")),
        started_at=datetime.now(timezone.utc),
    )


# --------------------------------------------------------------------------- #
# Offline file-queue (JSONL, append + rotate-from-head)
# --------------------------------------------------------------------------- #
class OfflineQueue:
    """Append-only JSONL spool for Orders that couldn't be sent live.

    We append on failure and replay on reconnect. The file is truncated only
    after a successful reconnect + flush, so a crash mid-flush is recoverable.
    """

    def __init__(self, path: Path, max_items: int) -> None:
        self.path = path
        self.max_items = max_items
        self._mem: Deque[dict[str, Any]] = deque()
        self._load()

    def _load(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            return
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        self._mem.append(json.loads(line))
                    except json.JSONDecodeError:
                        log.warning("dropping corrupt queue line: %r", line[:80])
        except OSError as exc:
            log.error("failed to load offline queue %s: %s", self.path, exc)

    def push(self, payload: dict[str, Any]) -> None:
        self._mem.append(payload)
        if len(self._mem) > self.max_items:
            # Drop oldest — better to lose history than fill the disk.
            dropped = self._mem.popleft()
            log.warning("offline queue overflow; dropped oldest id=%s",
                        dropped.get("order", {}).get("id"))
        try:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, separators=(",", ":")) + "\n")
        except OSError as exc:
            log.error("failed to persist offline queue: %s", exc)

    def drain(self) -> list[dict[str, Any]]:
        items = list(self._mem)
        self._mem.clear()
        return items

    def truncate(self) -> None:
        try:
            self.path.write_text("", encoding="utf-8")
        except OSError as exc:
            log.error("failed to truncate offline queue: %s", exc)

    def __len__(self) -> int:
        return len(self._mem)


# --------------------------------------------------------------------------- #
# Uploader
# --------------------------------------------------------------------------- #
class EngineUploader:
    def __init__(self, url: str, token: str) -> None:
        self.url = url
        self.token = token
        self.queue = OfflineQueue(QUEUE_FILE, QUEUE_MAX)
        self._ws: Optional[Any] = None
        self._stop = asyncio.Event()

    async def run(self) -> None:
        """Main loop: connect, run sub-tasks, reconnect with backoff."""
        attempt = 0
        while not self._stop.is_set():
            try:
                log.info("connecting to %s", self.url)
                async with websockets.connect(
                    self.url,
                    additional_headers={"Authorization": f"Bearer {self.token}"},
                    ping_interval=20,
                    ping_timeout=20,
                    max_queue=None,   # unbounded internal buffer; we control pacing
                ) as ws:
                    self._ws = ws
                    attempt = 0
                    log.info("connected")
                    await self._on_connected(ws)
            except (ConnectionClosed, WebSocketException, OSError) as exc:
                log.warning("connection lost: %s", exc)
            except Exception as exc:  # pragma: no cover — never crash the PC
                log.exception("unexpected uploader error: %s", exc)
            finally:
                self._ws = None

            if self._stop.is_set():
                break
            delay = min(BACKOFF_MAX_S, BACKOFF_BASE_S * (2 ** attempt))
            delay += random.uniform(0, BACKOFF_JITTER_S)
            attempt += 1
            log.info("reconnect in %.1fs (attempt %d)", delay, attempt)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    async def _on_connected(self, ws: Any) -> None:
        # §7.6: exactly one /ws/engine connection. Same socket for all traffic.
        await ws.send(json.dumps(_snapshot_hello().to_dict()))

        # Flush any buffered orders BEFORE starting live tasks so ordering
        # within a connection is preserved (§2.2).
        await self._flush_offline(ws)

        tasks = [
            asyncio.create_task(self._drain_bus(ws), name="drain_bus"),
            asyncio.create_task(self._upload_account(ws), name="upload_account"),
            asyncio.create_task(self._upload_positions(ws), name="upload_positions"),
        ]
        try:
            done, pending = await asyncio.wait(
                tasks, return_when=asyncio.FIRST_EXCEPTION
            )
            for t in pending:
                t.cancel()
            for t in done:
                exc = t.exception()
                if exc is not None:
                    raise exc
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()

    async def _flush_offline(self, ws: Any) -> None:
        items = self.queue.drain()
        if not items:
            return
        log.info("flushing %d buffered orders", len(items))
        sent_ok = 0
        for payload in items:
            try:
                await ws.send(json.dumps(payload))
                sent_ok += 1
            except (ConnectionClosed, WebSocketException) as exc:
                log.warning("flush interrupted after %d/%d: %s",
                            sent_ok, len(items), exc)
                # Re-buffer remainder and bail; reconnect will retry.
                for remaining in items[sent_ok:]:
                    self.queue.push(remaining)
                raise
        self.queue.truncate()
        log.info("flush complete: %d orders sent", sent_ok)

    # ---- task (a): drain local BUS -------------------------------------- #
    async def _drain_bus(self, ws: Any) -> None:
        while not self._stop.is_set():
            try:
                order: Order = BUS.get_nowait()
            except Exception:
                await asyncio.sleep(0.05)
                continue

            # §4.Q5: ship Order verbatim.
            try:
                payload = EngineOrderMsg(order=order).to_dict()
            except (OrderCodecError, ProtocolEngineError) as exc:
                log.error("dropping unencodable order id=%s: %s",
                          getattr(order, "id", "?"), exc)
                continue

            try:
                await ws.send(json.dumps(payload))
            except (ConnectionClosed, WebSocketException) as exc:
                log.warning("send failed; buffering order id=%s: %s",
                            order.id, exc)
                self.queue.push(payload)
                raise

    # ---- task (b): account snapshot every 5s ---------------------------- #
    async def _upload_account(self, ws: Any) -> None:
        while not self._stop.is_set():
            try:
                msg = _snapshot_account().to_dict()
                await ws.send(json.dumps(msg))
            except (ConnectionClosed, WebSocketException):
                raise
            except Exception as exc:
                log.error("account snapshot failed: %s", exc)
            await asyncio.sleep(ACCOUNT_INTERVAL_S)

    # ---- task (c): positions snapshot every 5s -------------------------- #
    async def _upload_positions(self, ws: Any) -> None:
        while not self._stop.is_set():
            try:
                msg = _snapshot_positions().to_dict()
                await ws.send(json.dumps(msg))
            except (ConnectionClosed, WebSocketException):
                raise
            except Exception as exc:
                log.error("positions snapshot failed: %s", exc)
            await asyncio.sleep(POSITIONS_INTERVAL_S)

    async def shutdown(self, reason: str = "operator shutdown") -> None:
        self._stop.set()
        if self._ws is not None:
            try:
                await self._ws.send(
                    json.dumps(
                        EngineShutdownMsg(
                            reason=reason,
                            at=datetime.now(timezone.utc),
                        ).to_dict()
                    )
                )
            except Exception:
                pass


# --------------------------------------------------------------------------- #
# Entrypoint
# --------------------------------------------------------------------------- #
async def _main_async() -> int:
    if not GENX_ENGINE_TOKEN:
        log.error("GENX_ENGINE_TOKEN is not set; refusing to start")
        return 2

    uploader = EngineUploader(VPS_WSS_URL, GENX_ENGINE_TOKEN)

    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    def _signal_handler() -> None:
        log.info("shutdown signal received")
        stop_event.set()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, _signal_handler)
            except NotImplementedError:  # Windows: only SIGINT
                signal.signal(sig, lambda *_: _signal_handler())

    runner = asyncio.create_task(uploader.run(), name="uploader")
    stopper = asyncio.create_task(stop_event.wait(), name="stop_event")

    done, pending = await asyncio.wait(
        {runner, stopper}, return_when=asyncio.FIRST_COMPLETED
    )
    for t in pending:
        t.cancel()
    await uploader.shutdown()
    try:
        await runner
    except asyncio.CancelledError:
        pass
    return 0


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("GENX_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        return asyncio.run(_main_async())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
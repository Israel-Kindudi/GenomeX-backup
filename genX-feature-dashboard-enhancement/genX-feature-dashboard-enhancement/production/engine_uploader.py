"""
engine_uploader.py — Operator-PC → VPS relay. D1/A1, Path T.

Hosted by genx_engine_runner.py (single process, one event loop). Drains
UPLOAD_QUEUE (mirrored from BUS), relays to the VPS over /ws/engine, and
periodically uploads master account + positions. No engine, no MM, no MT5
order logic.

Path T: BUS is tier_production.signal_bus (SignalBus with push/pop/qsize).
The Order carried by each EngineOrderMsg is the 19-field tier Order.
protocol_engine.py is untouched (§6/§7.4 frozen); no flat→tier translation
needed because flat is not used by this pipeline.

Standalone `python engine_uploader.py` is still possible for debugging but
is NOT the production launch path. Production entry: genx_engine_runner.py.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import random
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import websockets
from websockets.exceptions import ConnectionClosed, WebSocketException

from order_codec import OrderCodecError, encode_order  # noqa: F401 (parity)
from protocol_engine import (
    EngineAccountMsg,
    EngineHelloMsg,
    EngineOrderMsg,
    EnginePosition,
    EnginePositionsMsg,
    EngineShutdownMsg,
    ProtocolEngineError,
)
from bus_mirror import UPLOAD_QUEUE
from tier_production.signal_bus import Order

log = logging.getLogger("engine_uploader")

# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
VPS_WSS_URL = os.environ.get("GENX_ENGINE_URL", "wss://genx.vortech.markets/ws/engine")
GENX_ENGINE_TOKEN = os.environ.get("GENX_ENGINE_TOKEN", "")
OPERATOR_ID = os.environ.get("GENX_OPERATOR_ID", platform.node() or "operator")
ENGINE_VERSION = os.environ.get("GENX_ENGINE_VERSION", "1.0.0")

ACCOUNT_INTERVAL_S = 5.0
POSITIONS_INTERVAL_S = 5.0
BACKOFF_BASE_S = 1.0
BACKOFF_MAX_S = 60.0
BACKOFF_JITTER_S = 0.5
SPOOL_DIR = Path(os.environ.get("GENX_UPLOADER_SPOOL_DIR", "."))
SPOOL_FILE = SPOOL_DIR / "bus_spool.jsonl"
SPOOL_TTL_S = 300
SPOOL_MAX = 100_000


# --------------------------------------------------------------------------- #
# MT5-side read helpers (operator PC only; §7.1)
# --------------------------------------------------------------------------- #
def _read_account() -> Optional[EngineAccountMsg]:
    try:
        import MetaTrader5 as mt5
        acc = mt5.account_info()
        if acc is None:
            return None
        return EngineAccountMsg(
            balance=float(acc.balance),
            equity=float(acc.equity),
            margin=float(acc.margin),
            free_margin=float(acc.margin_free),
            daily_pnl=0.0,          # STEP-4 LIMITATION: deferred (see session log)
            drawdown_pct=0.0,       # STEP-4 LIMITATION: deferred (see session log)
            currency=str(acc.currency or "USD"),
            captured_at=datetime.now(timezone.utc),
        )
    except Exception as exc:
        log.warning("read_account failed: %s", exc)
        return None


def _read_positions() -> EnginePositionsMsg:
    try:
        import MetaTrader5 as mt5
        positions = []
        for p in (mt5.positions_get() or []):
            positions.append(EnginePosition(
                ticket=int(p.ticket),
                symbol=p.symbol,
                side="buy" if p.type == mt5.ORDER_TYPE_BUY else "sell",
                volume=float(p.volume),
                open_price=float(p.price_open),
                current_price=float(p.price_current),
                sl=float(p.sl),
                tp=float(p.tp),
                profit=float(p.profit),
                swap=float(p.swap),
                commission=0.0,
                magic=int(p.magic or 0),
                opened_at=datetime.fromtimestamp(p.time, tz=timezone.utc),
            ))
        return EnginePositionsMsg(positions=positions,
                                  captured_at=datetime.now(timezone.utc))
    except Exception as exc:
        log.warning("read_positions failed: %s", exc)
        return EnginePositionsMsg(positions=[], captured_at=datetime.now(timezone.utc))


def _read_hello() -> EngineHelloMsg:
    login = 0
    server = "unknown"
    try:
        import MetaTrader5 as mt5
        acc = mt5.account_info()
        term = mt5.terminal_info()
        if acc is not None:
            login = int(acc.login or 0)
            server = str(acc.server or "unknown")
        elif term is not None:
            server = str(getattr(term, "company", "unknown"))
    except Exception:
        pass
    return EngineHelloMsg(
        operator_id=OPERATOR_ID,
        engine_version=ENGINE_VERSION,
        mt5_login=login,
        mt5_server=server,
        started_at=datetime.now(timezone.utc),
    )


# --------------------------------------------------------------------------- #
# Spool — fallback only. Used while socket is down; flushed on reconnect.
# --------------------------------------------------------------------------- #
class Spool:
    def __init__(self, path: Path, ttl_s: int, max_items: int) -> None:
        self.path = path
        self.ttl_s = ttl_s
        self.max_items = max_items
        self._mem: deque[dict[str, Any]] = deque()
        self._load()

    def _load(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            return
        now = datetime.now(timezone.utc)
        dropped = 0
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        payload = json.loads(line)
                        created = datetime.fromisoformat(payload["order"]["created_at"])
                        if (now - created).total_seconds() > self.ttl_s:
                            dropped += 1
                            continue
                        self._mem.append(payload)
                    except Exception:
                        log.warning("dropping corrupt spool line")
            self.path.write_text("", encoding="utf-8")
            if self._mem:
                log.info("spool: reloaded %d orders", len(self._mem))
            if dropped:
                log.info("spool: dropped %d stale orders", dropped)
        except OSError as exc:
            log.error("spool load failed: %s", exc)

    def push(self, payload: dict[str, Any]) -> None:
        self._mem.append(payload)
        if len(self._mem) > self.max_items:
            self._mem.popleft()
        try:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, separators=(",", ":")) + "\n")
        except OSError as exc:
            log.error("spool write failed: %s", exc)

    def drain(self) -> list[dict[str, Any]]:
        items = list(self._mem)
        self._mem.clear()
        return items

    def truncate(self) -> None:
        try:
            self.path.write_text("", encoding="utf-8")
        except OSError as exc:
            log.error("spool truncate failed: %s", exc)


# --------------------------------------------------------------------------- #
# Uploader
# --------------------------------------------------------------------------- #
class Uploader:
    def __init__(self, url: str, token: str) -> None:
        self.url = url
        self.token = token
        self.spool = Spool(SPOOL_FILE, SPOOL_TTL_S, SPOOL_MAX)
        self._stop = asyncio.Event()

    async def run(self) -> None:
        attempt = 0
        while not self._stop.is_set():
            try:
                log.info("connecting to %s", self.url)
                async with websockets.connect(
                    self.url,
                    additional_headers={"Authorization": f"Bearer {self.token}"},
                    ping_interval=20, ping_timeout=20,
                ) as ws:
                    attempt = 0
                    log.info("connected")
                    await self._on_connected(ws)
            except (ConnectionClosed, WebSocketException, OSError) as exc:
                log.warning("connection lost: %s", exc)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("uploader error")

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

    async def _on_connected(self, ws) -> None:
        await ws.send(json.dumps(_read_hello().to_dict()))
        await self._flush_spool(ws)
        tasks = [
            asyncio.create_task(self._drain_upload_queue(ws), name="drain"),
            asyncio.create_task(self._push_account(ws),        name="account"),
            asyncio.create_task(self._push_positions(ws),      name="positions"),
        ]
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for d in done:
                exc = d.exception()
                if exc is not None:
                    raise exc
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _flush_spool(self, ws) -> None:
        items = self.spool.drain()
        if not items:
            return
        log.info("flushing %d spooled orders", len(items))
        sent = 0
        for payload in items:
            try:
                await ws.send(json.dumps(payload))
                sent += 1
            except (ConnectionClosed, WebSocketException) as exc:
                log.warning("flush interrupted after %d/%d: %s", sent, len(items), exc)
                for remaining in items[sent:]:
                    self.spool.push(remaining)
                raise
        self.spool.truncate()

    async def _drain_upload_queue(self, ws) -> None:
        while not self._stop.is_set():
            try:
                order: Order = await UPLOAD_QUEUE.get()
            except asyncio.CancelledError:
                raise

            try:
                payload = EngineOrderMsg(order=order).to_dict()
            except (OrderCodecError, ProtocolEngineError) as exc:
                log.error("dropping unencodable order id=%s: %s",
                          getattr(order, "id", "?"), exc)
                continue

            try:
                await ws.send(json.dumps(payload))
            except (ConnectionClosed, WebSocketException) as exc:
                log.warning("send failed; spooling order id=%s: %s",
                            getattr(order, "id", "?"), exc)
                self.spool.push(payload)
                raise

    async def _push_account(self, ws) -> None:
        while not self._stop.is_set():
            msg = _read_account()
            if msg is not None:
                try:
                    await ws.send(json.dumps(msg.to_dict()))
                except (ConnectionClosed, WebSocketException):
                    raise
                except Exception as exc:
                    log.error("account push failed: %s", exc)
            await asyncio.sleep(ACCOUNT_INTERVAL_S)

    async def _push_positions(self, ws) -> None:
        while not self._stop.is_set():
            msg = _read_positions()
            try:
                await ws.send(json.dumps(msg.to_dict()))
            except (ConnectionClosed, WebSocketException):
                raise
            except Exception as exc:
                log.error("positions push failed: %s", exc)
            await asyncio.sleep(POSITIONS_INTERVAL_S)

    async def shutdown(self, reason: str = "operator shutdown") -> None:
        self._stop.set()


# --------------------------------------------------------------------------- #
# Standalone entrypoint — debug only. Production launch is the runner.
# --------------------------------------------------------------------------- #
def _standalone_main() -> int:
    logging.basicConfig(
        level=os.environ.get("GENX_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if not GENX_ENGINE_TOKEN:
        log.error("GENX_ENGINE_TOKEN is not set; refusing to start")
        return 2
    up = Uploader(VPS_WSS_URL, GENX_ENGINE_TOKEN)
    try:
        asyncio.run(up.run())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    if os.environ.get("GENX_UPLOADER_STANDALONE") != "1":
        print(
            "engine_uploader is hosted by genx_engine_runner.py in production.\n"
            "Standalone mode is for debugging only; set GENX_UPLOADER_STANDALONE=1 to bypass.",
            file=sys.stderr,
        )
        sys.exit(2)
    raise SystemExit(_standalone_main())
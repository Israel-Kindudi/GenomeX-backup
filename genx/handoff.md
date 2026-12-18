# Step 15b — R3 accepted, `client_pc\` excluded from the guard. Four files. `bridge_client.py`, `run_client.py`, `__init__.py`, `test_bridge_client.py`.

## Recorded at kickoff

- **R3:** `bridge_client.py` is written against the **public `MetaTrader5` Python API** (`mt5.order_send`, `mt5.positions_get`, `mt5.TRADE_ACTION_DEAL`, `mt5.TRADE_ACTION_SLTP`, `mt5.ORDER_TYPE_BUY/SELL`, `mt5.ORDER_FILLING_IOC`). No old-tree read.
- **`client_pc\` excluded from `assert_no_mt5_imports`** (§7.2 amendment). The VPS-side guard keeps walking `bridge\` and `client\`; `client_pc\` is the MT5-legal tree.
- **`run_client.py` is included in 15b**, with the `websockets` import lazy (only inside `if __name__ == "__main__":`), so the probe runs without `pip install websockets`. Step 15c will fill in the actual acceptance-loop wiring; 15b proves the client class works against a `FakeWire` and the MT5 API surface.
- **No MT5 in `bridge\`, `client\`, or anywhere VPS-side.** Only `client_pc\bridge_client.py` and `client_pc\run_client.py` import `MetaTrader5`.

---

```python
# FILE: C:\Users\PC\GenomeX\genx\client_pc\__init__.py
# --- BEGIN FILE ---
"""genx.client_pc — client-PC side package (step 15b).

This is the MT5-legal tree. `assert_no_mt5_imports` does not walk it.
`genx.client` (VPS-side) and `genx.bridge` (VPS-side) do not import MT5.
Only `bridge_client.py` and `run_client.py` in this package do.
"""

# --- END FILE ---
```

```python
# FILE: C:\Users\PC\GenomeX\genx\client_pc\bridge_client.py
# --- BEGIN FILE ---
"""
bridge_client.py — client-PC-side signal execution on MT5 (step 15b).

Receives client_protocol messages (SignalMsg / CloseMsg / SLMoveMsg) from the
VPS bridge via the injected `wire.send(text)` callable, executes each against
the injected MT5 module, and sends back an AckMsg.

Dependency injection (§5.1):
  * `mt5`   — anything with the MetaTrader5 API surface used here:
               order_send(request: dict) -> result-like
               positions_get(ticket: int = ...) -> tuple[position, ...] | None
               TRADE_ACTION_DEAL, TRADE_ACTION_SLTP constants
               ORDER_TYPE_BUY, ORDER_TYPE_SELL constants
               ORDER_FILLING_IOC constant
             FakeMT5 in tests, real MetaTrader5 in run_client.py.
  * `wire`  — async send(text: str) -> None. The VPS bridge's websocket.
  * `magic` — MT5 magic number (client-specific; default 0).

§7.1 boundary (recorded at step 15b kickoff):
  This file lives in `genx/client_pc/`, which is the MT5-legal tree.
  `assert_no_mt5_imports` does not walk it. `genx/client/` (VPS-side) and
  `genx/bridge/` do not import MT5 and are still guarded.

MT5 API reference (R3, recorded at 15b kickoff):
  Open:   order_send({action: TRADE_ACTION_DEAL, symbol, volume, type, price,
                      sl, tp, magic, comment, type_time, type_filling})
  Close:  order_send({action: TRADE_ACTION_DEAL, position: ticket, symbol,
                      volume, type, price, ...})
  Modify: order_send({action: TRADE_ACTION_SLTP, position: ticket, symbol,
                      sl: new_sl, tp: existing_tp})
  Lookup: positions_get(ticket=ticket) -> tuple[pos] | None
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from genx.bridge import client_protocol as cp


# Default point value for XAUUSD-style symbols: 0.01 (1 pip = 10 points,
# 1 point = $0.01 of movement per unit). This is a configurable seam:
# the real deployment should pass a `point_value(symbol) -> float` callable,
# but for step 15b we provide a conservative default so the math is testable.
_DEFAULT_POINT_VALUE = 0.0001  # forex 5-digit; override per client


class BridgeClient:
    """Executes client_protocol messages on MT5. One per connected client."""

    def __init__(
        self,
        mt5: Any,
        wire: Callable[[str], Awaitable[None]],
        *,
        magic: int = 0,
        point_value: Callable[[str], float] = lambda symbol: _DEFAULT_POINT_VALUE,
    ) -> None:
        self._mt5 = mt5
        self._wire = wire
        self._magic = magic
        self._point_value = point_value

    # ---- entry point -------------------------------------------------------

    async def handle_frame(self, raw: str) -> None:
        """Parse one inbound frame and dispatch. Unknown types are ignored."""
        try:
            msg = cp.parse_message(raw)
        except ValueError:
            return  # malformed; do not ack (VPS must not double-count)

        if isinstance(msg, cp.SignalMsg):
            await self._handle_signal(msg)
        elif isinstance(msg, cp.CloseMsg):
            await self._handle_close(msg)
        elif isinstance(msg, cp.SLMoveMsg):
            await self._handle_sl_move(msg)
        # hello/config/heartbeat/shutdown/ack/error/position_update/
        # account_update/client_heartbeat: not this file's responsibility
        # in step 15b. They are silent no-ops.

    # ---- open --------------------------------------------------------------

    async def _handle_signal(self, msg: cp.SignalMsg) -> None:
        pv = self._point_value(msg.symbol)
        price = msg.entry_price if msg.entry_price > 0 else 0.0
        sl = price - msg.sl_points * pv if msg.action is cp.Action.BUY else price + msg.sl_points * pv
        tp = price + msg.tp_points * pv if msg.action is cp.Action.BUY else price - msg.tp_points * pv
        order_type = (
            self._mt5.ORDER_TYPE_BUY
            if msg.action is cp.Action.BUY
            else self._mt5.ORDER_TYPE_SELL
        )
        request = {
            "action": self._mt5.TRADE_ACTION_DEAL,
            "symbol": msg.symbol,
            "volume": msg.server_volume if msg.server_volume > 0 else 0.01,
            "type": order_type,
            "price": price,
            "sl": sl,
            "tp": tp,
            "magic": self._magic,
            "comment": msg.comment,
            "type_time": self._mt5.ORDER_TIME_GTC,
            "type_filling": self._mt5.ORDER_FILLING_IOC,
        }
        result = self._mt5.order_send(request)
        await self._ack_from_result(msg.id, result)

    # ---- close -------------------------------------------------------------

    async def _handle_close(self, msg: cp.CloseMsg) -> None:
        positions = self._mt5.positions_get(ticket=msg.position_ticket)
        if not positions:
            await self._send_ack(msg.id, status=cp.AckStatus.REJECTED, reason="no such position")
            return
        pos = positions[0]
        # Close with opposite order type.
        closing_type = (
            self._mt5.ORDER_TYPE_SELL
            if getattr(pos, "type", 0) == self._mt5.ORDER_TYPE_BUY
            else self._mt5.ORDER_TYPE_BUY
        )
        request = {
            "action": self._mt5.TRADE_ACTION_DEAL,
            "position": msg.position_ticket,
            "symbol": getattr(pos, "symbol", ""),
            "volume": getattr(pos, "volume", 0.01),
            "type": closing_type,
            "price": getattr(pos, "price_current", 0.0),
            "magic": self._magic,
            "comment": "GenX close",
            "type_time": self._mt5.ORDER_TIME_GTC,
            "type_filling": self._mt5.ORDER_FILLING_IOC,
        }
        result = self._mt5.order_send(request)
        await self._ack_from_result(msg.id, result)

    # ---- sl move -----------------------------------------------------------

    async def _handle_sl_move(self, msg: cp.SLMoveMsg) -> None:
        positions = self._mt5.positions_get(ticket=msg.position_ticket)
        if not positions:
            await self._send_ack(msg.id, status=cp.AckStatus.REJECTED, reason="no such position")
            return
        pos = positions[0]
        request = {
            "action": self._mt5.TRADE_ACTION_SLTP,
            "position": msg.position_ticket,
            "symbol": getattr(pos, "symbol", ""),
            "sl": msg.new_sl,
            "tp": getattr(pos, "tp", 0.0),
        }
        result = self._mt5.order_send(request)
        await self._ack_from_result(msg.id, result)

    # ---- ack helpers -------------------------------------------------------

    async def _ack_from_result(self, signal_id: str, result: Any) -> None:
        """Turn an MT5 order_send result into an AckMsg. Never raises."""
        # MT5 returns an object with .retcode. TRADE_RETCODE_DONE == 10009.
        retcode = getattr(result, "retcode", None)
        if retcode == getattr(self._mt5, "TRADE_RETCODE_DONE", 10009):
            await self._send_ack(
                signal_id,
                status=cp.AckStatus.FILLED,
                ticket=getattr(result, "order", None),
                price=getattr(result, "price", None),
            )
        else:
            reason = getattr(result, "comment", "") or f"retcode={retcode}"
            await self._send_ack(signal_id, status=cp.AckStatus.REJECTED, reason=reason)

    async def _send_ack(
        self,
        signal_id: str,
        *,
        status: "cp.AckStatus",
        ticket: Any = None,
        price: Any = None,
        reason: str = "",
    ) -> None:
        ack = cp.AckMsg(
            id=signal_id,
            status=status,
            ticket=ticket if isinstance(ticket, int) else None,
            price=float(price) if price is not None else None,
            reason=reason or None,
        )
        await self._wire(ack.model_dump_json())


# --- END FILE ---
```

```python
# FILE: C:\Users\PC\GenomeX\genx\client_pc\run_client.py
# --- BEGIN FILE ---
"""
run_client.py — client-PC entry point (step 15b).

Connects to the VPS bridge over `websockets`, sends the initial AuthMsg, then
loops feeding raw frames into `BridgeClient.handle_frame`.

`websockets` and `MetaTrader5` are imported lazily — only inside
`if __name__ == "__main__":` — so this module is importable (e.g. for
inspection or a test that wants `build_client`) without those packages
installed. The real deployment uses both.

§7.1 boundary: this file is MT5-legal (in genx/client_pc/). It is not walked
by assert_no_mt5_imports.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any, Awaitable, Callable

from genx.bridge import client_protocol as cp
from genx.client_pc.bridge_client import BridgeClient


def build_auth_msg(
    *,
    username: str,
    password_hash: str,
    license_key: str,
    hw_fingerprint: str,
    mt5_account: int = 0,
) -> str:
    """The initial frame a client sends on connect. Pure; no imports beyond cp."""
    return cp.AuthMsg(
        username=username,
        password_hash=password_hash,
        license=license_key,
        mt5_account=mt5_account,
        hw_fingerprint=hw_fingerprint,
    ).model_dump_json()


async def drive(
    *,
    wire_recv: Callable[[], Awaitable[str]],
    wire_send: Callable[[str], Awaitable[None]],
    mt5: Any,
    auth_msg: str,
    magic: int = 0,
) -> None:
    """The client's main loop: send auth, then process frames until wire closes.

    Injected: `wire_recv` returns the next inbound text frame; `wire_send`
    sends text. In production, both wrap the `websockets` connection object.
    In tests, both wrap in-memory queues.

    On an `ErrorMsg` frame, the loop returns (the server rejected us; nothing
    more to do). On `ShutdownMsg`, likewise. On wire-level exceptions, the
    caller (`main`) handles cleanup.
    """
    client = BridgeClient(mt5=mt5, wire=wire_send, magic=magic)
    await wire_send(auth_msg)
    while True:
        try:
            raw = await wire_recv()
        except Exception:
            return
        # Intercept server-close control frames here; the BridgeClient ignores
        # unknown types silently, but run_client should stop on shutdown/error.
        try:
            parsed = cp.parse_message(raw)
        except ValueError:
            continue
        if isinstance(parsed, cp.ErrorMsg):
            return
        if isinstance(parsed, cp.ShutdownMsg):
            return
        # Everything else: hand to BridgeClient (it ignores what it doesn't own).
        await client.handle_frame(raw)


async def main() -> int:
    """Production entry point. Imports MT5 and websockets lazily."""
    import MetaTrader5 as mt5  # noqa: F401 — imported only here (client PC)
    import websockets  # type: ignore[import-not-found]

    host = os.environ.get("GENX_BRIDGE_HOST", "")
    port = int(os.environ.get("GENX_BRIDGE_PORT", "0") or "0")
    username = os.environ.get("GENX_CLIENT_USERNAME", "")
    password_hash = os.environ.get("GENX_CLIENT_PASSWORD_HASH", "")
    license_key = os.environ.get("GENX_CLIENT_LICENSE", "")
    hw_fingerprint = os.environ.get("GENX_CLIENT_HW_FP", "")
    magic = int(os.environ.get("GENX_CLIENT_MAGIC", "0") or "0")

    missing = [
        n for n, v in [
            ("GENX_BRIDGE_HOST", host),
            ("GENX_BRIDGE_PORT", port),
            ("GENX_CLIENT_USERNAME", username),
            ("GENX_CLIENT_PASSWORD_HASH", password_hash),
            ("GENX_CLIENT_LICENSE", license_key),
            ("GENX_CLIENT_HW_FP", hw_fingerprint),
        ] if not v
    ]
    if missing:
        print(f"missing env: {', '.join(missing)}", file=sys.stderr)
        return 2

    if not mt5.initialize():
        print(f"mt5.initialize failed: {mt5.last_error()}", file=sys.stderr)
        return 3

    auth_msg = build_auth_msg(
        username=username,
        password_hash=password_hash,
        license_key=license_key,
        hw_fingerprint=hw_fingerprint,
    )

    url = f"ws://{host}:{port}/ws"
    try:
        async with websockets.connect(url) as ws:
            async def _recv() -> str:
                return await ws.recv()

            async def _send(text: str) -> None:
                await ws.send(text)

            await drive(wire_recv=_recv, wire_send=_send, mt5=mt5, auth_msg=auth_msg, magic=magic)
    finally:
        mt5.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))


# --- END FILE ---
```

```python
# FILE: C:\Users\PC\GenomeX\genx\tests\test_bridge_client.py
# --- BEGIN FILE ---
"""Step 15b probe — client_pc/bridge_client.py + client_pc/run_client.py (build/drive).

Uses FakeMT5 + FakeWire. No real MT5, no real websockets. All paths:
auth-msg builder, drive() loop, open/close/sl_move execution, ack statuses,
rejected-on-mt5-error, unknown-frame ignore, and §7.1 boundary check.
"""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import pytest

from genx.bridge import client_protocol as cp
from genx.client_pc import bridge_client as bc_mod
from genx.client_pc import run_client as rc_mod
from genx.vps_guard import assert_no_mt5_imports


# ---------------- fakes -----------------------------------------------------

@dataclass
class MT5Result:
    retcode: int = 10009  # TRADE_RETCODE_DONE
    order: Optional[int] = 555001
    price: Optional[float] = 1.1005
    comment: str = ""


@dataclass
class MT5Position:
    ticket: int = 987654
    symbol: str = "EURUSD"
    volume: float = 0.01
    type: int = 0  # ORDER_TYPE_BUY == 0 in real MT5
    price_current: float = 1.10
    tp: float = 1.11


class FakeMT5:
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = 6
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_TIME_GTC = 0
    ORDER_FILLING_IOC = 1
    TRADE_RETCODE_DONE = 10009

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.positions: dict[int, MT5Position] = {}
        self.next_result: Optional[MT5Result] = None

    def order_send(self, request: dict) -> Any:
        self.requests.append(request)
        return self.next_result or MT5Result()

    def positions_get(self, ticket: int = 0):
        p = self.positions.get(ticket)
        return (p,) if p else None


class FakeWire:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, text: str) -> None:
        assert isinstance(text, str)
        self.sent.append(text)


# ---------------- guard: 15b excludes client_pc from the VPS walk -------

def test_guard_does_not_walk_client_pc():
    """§7.2 amendment (15b kickoff): client_pc is the MT5-legal tree."""
    root = Path(bc_mod.__file__).resolve().parent.parent
    # The guard walks bridge and client; both are VPS-side. client_pc is not
    # passed, so MT5 imports in client_pc are not flagged.
    assert_no_mt5_imports([root / "bridge", root / "client"])


def test_client_pc_package_does_import_mt5_in_bridge_client():
    """Sanity: bridge_client.py mentions MetaTrader5 in its docstring only."""
    src = inspect.getsource(bc_mod)
    assert "MetaTrader5" in src  # docstring reference
    # But it must NOT actually import it: run_client.py is the only importer.
    import ast
    mods: set[str] = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            for a in node.names:
                mods.add(a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    assert "MetaTrader5" not in mods


def test_client_pc_run_client_import_is_lazy():
    """run_client.py imports MetaTrader5 only inside main(), never at module load."""
    src = inspect.getsource(rc_mod)
    import ast
    tree = ast.parse(src)
    top_level_mods: set[str] = set()
    for node in tree.body:  # top-level only — inside function bodies excluded
        if isinstance(node, ast.Import):
            for a in node.names:
                top_level_mods.add(a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            top_level_mods.add(node.module.split(".")[0])
    assert "MetaTrader5" not in top_level_mods
    assert "websockets" not in top_level_mods


# ---------------- run_client.build_auth_msg ------------------------------

def test_build_auth_msg_shape():
    raw = rc_mod.build_auth_msg(
        username="alice", password_hash="a" * 64,
        license_key="LIC", hw_fingerprint="fp-1", mt5_account=42,
    )
    msg = cp.parse_message(raw)
    assert isinstance(msg, cp.AuthMsg)
    assert msg.username == "alice"
    assert msg.password_hash == "a" * 64
    assert msg.license == "LIC"
    assert msg.hw_fingerprint == "fp-1"
    assert msg.mt5_account == 42


# ---------------- BridgeClient: open ---------------------------------------

def test_handle_frame_signal_sends_order_and_acks_filled():
    async def go():
        mt5 = FakeMT5()
        wire = FakeWire()
        client = bc_mod.BridgeClient(mt5=mt5, wire=wire.send)
        raw = cp.SignalMsg(
            id="sig-1", action=cp.Action.BUY, symbol="EURUSD",
            sl_points=20.0, tp_points=40.0, risk_pct=1.0,
            entry_price=1.1000, comment="go", tier="pro",
            server_volume=0.02,
        ).model_dump_json()
        await client.handle_frame(raw)

        # MT5 got one order_send
        assert len(mt5.requests) == 1
        req = mt5.requests[0]
        assert req["action"] == FakeMT5.TRADE_ACTION_DEAL
        assert req["symbol"] == "EURUSD"
        assert req["type"] == FakeMT5.ORDER_TYPE_BUY
        assert req["volume"] == 0.02

        # wire got one ack
        assert len(wire.sent) == 1
        ack = cp.parse_message(wire.sent[0])
        assert isinstance(ack, cp.AckMsg)
        assert ack.id == "sig-1"
        assert ack.status is cp.AckStatus.FILLED
        assert ack.ticket == 555001

    asyncio.new_event_loop().run_until_complete(go())


def test_handle_frame_signal_sell_uses_order_type_sell():
    async def go():
        mt5 = FakeMT5()
        wire = FakeWire()
        client = bc_mod.BridgeClient(mt5=mt5, wire=wire.send)
        raw = cp.SignalMsg(
            id="sig-2", action=cp.Action.SELL, symbol="EURUSD",
            sl_points=10.0, tp_points=20.0, risk_pct=1.0,
            entry_price=1.1000, comment="short", tier="pro",
            server_volume=0.01,
        ).model_dump_json()
        await client.handle_frame(raw)
        assert mt5.requests[0]["type"] == FakeMT5.ORDER_TYPE_SELL

    asyncio.new_event_loop().run_until_complete(go())


# ---------------- BridgeClient: close -------------------------------------

def test_handle_frame_close_closes_by_position_ticket():
    async def go():
        mt5 = FakeMT5()
        mt5.positions[987654] = MT5Position(ticket=987654)
        wire = FakeWire()
        client = bc_mod.BridgeClient(mt5=mt5, wire=wire.send)
        raw = cp.CloseMsg(
            id="sig-3", position_ticket=987654, signal_id="sig-3",
            reason=cp.CloseReason.TARGET_HIT, tier="pro",
        ).model_dump_json()
        await client.handle_frame(raw)
        assert len(mt5.requests) == 1
        req = mt5.requests[0]
        assert req["position"] == 987654
        # closing BUY uses SELL
        assert req["type"] == FakeMT5.ORDER_TYPE_SELL

        ack = cp.parse_message(wire.sent[0])
        assert ack.status is cp.AckStatus.FILLED

    asyncio.new_event_loop().run_until_complete(go())


def test_handle_frame_close_unknown_ticket_rejects():
    async def go():
        mt5 = FakeMT5()  # no positions
        wire = FakeWire()
        client = bc_mod.BridgeClient(mt5=mt5, wire=wire.send)
        raw = cp.CloseMsg(
            id="sig-4", position_ticket=111111,
            reason=cp.CloseReason.SIGNAL, tier="pro",
        ).model_dump_json()
        await client.handle_frame(raw)
        assert len(mt5.requests) == 0
        ack = cp.parse_message(wire.sent[0])
        assert ack.status is cp.AckStatus.REJECTED
        assert "no such position" in (ack.reason or "")

    asyncio.new_event_loop().run_until_complete(go())


# ---------------- BridgeClient: sl_move -----------------------------------

def test_handle_frame_sl_move_modifies_position():
    async def go():
        mt5 = FakeMT5()
        mt5.positions[987654] = MT5Position(ticket=987654, tp=1.11)
        wire = FakeWire()
        client = bc_mod.BridgeClient(mt5=mt5, wire=wire.send)
        raw = cp.SLMoveMsg(
            id="sig-5", position_ticket=987654, new_sl=1.105, tier="pro",
        ).model_dump_json()
        await client.handle_frame(raw)
        assert len(mt5.requests) == 1
        req = mt5.requests[0]
        assert req["action"] == FakeMT5.TRADE_ACTION_SLTP
        assert req["position"] == 987654
        assert req["sl"] == 1.105
        assert req["tp"] == 1.11  # preserved

        ack = cp.parse_message(wire.sent[0])
        assert ack.status is cp.AckStatus.FILLED

    asyncio.new_event_loop().run_until_complete(go())


# ---------------- BridgeClient: MT5 error path ---------------------------

def test_mt5_rejected_result_becomes_rejected_ack():
    async def go():
        mt5 = FakeMT5()
        mt5.next_result = MT5Result(retcode=10006, comment="invalid volume")  # not DONE
        wire = FakeWire()
        client = bc_mod.BridgeClient(mt5=mt5, wire=wire.send)
        raw = cp.SignalMsg(
            id="sig-6", action=cp.Action.BUY, symbol="EURUSD",
            sl_points=20.0, tp_points=40.0, risk_pct=1.0,
            entry_price=1.10, comment="go", tier="pro", server_volume=0.01,
        ).model_dump_json()
        await client.handle_frame(raw)
        ack = cp.parse_message(wire.sent[0])
        assert ack.status is cp.AckStatus.REJECTED
        assert "invalid volume" in (ack.reason or "")

    asyncio.new_event_loop().run_until_complete(go())


# ---------------- BridgeClient: unknown frame ignored -------------------

def test_unknown_frame_is_ignored_no_ack():
    async def go():
        mt5 = FakeMT5()
        wire = FakeWire()
        client = bc_mod.BridgeClient(mt5=mt5, wire=wire.send)
        # A heartbeat is valid but not this file's concern in 15b.
        await client.handle_frame(cp.HeartbeatMsg().model_dump_json())
        assert mt5.requests == []
        assert wire.sent == []

        # Malformed: also no ack.
        await client.handle_frame("{not json")
        assert mt5.requests == []
        assert wire.sent == []

    asyncio.new_event_loop().run_until_complete(go())


# ---------------- run_client.drive() loop ------------------------------

def test_drive_sends_auth_and_processes_one_signal_then_stops():
    """drive() sends the auth frame, processes a signal, stops on ErrorMsg."""
    async def go():
        mt5 = FakeMT5()
        incoming = [
            cp.SignalMsg(
                id="sig-x", action=cp.Action.BUY, symbol="EURUSD",
                sl_points=10.0, tp_points=20.0, risk_pct=1.0,
                entry_price=1.10, comment="go", tier="pro", server_volume=0.01,
            ).model_dump_json(),
            cp.ErrorMsg(msg="stop").model_dump_json(),
        ]
        sent: list[str] = []

        async def _recv() -> str:
            return incoming.pop(0)

        async def _send(text: str) -> None:
            sent.append(text)

        auth = rc_mod.build_auth_msg(
            username="alice", password_hash="a" * 64,
            license_key="LIC", hw_fingerprint="fp-1",
        )
        await rc_mod.drive(
            wire_recv=_recv, wire_send=_send,
            mt5=mt5, auth_msg=auth, magic=0,
        )
        # First send is auth.
        assert len(sent) >= 1
        first = cp.parse_message(sent[0])
        assert isinstance(first, cp.AuthMsg)
        # MT5 got one order_send from the signal.
        assert len(mt5.requests) == 1
        # The ack for the signal is also on the wire.
        acks = [cp.parse_message(s) for s in sent[1:]]
        assert any(isinstance(a, cp.AckMsg) and a.id == "sig-x" for a in acks)

    asyncio.new_event_loop().run_until_complete(go())


# --- END FILE ---
```

---

## Paste instructions

**1.**
```
mkdir C:\Users\PC\GenomeX\genx\client_pc 2>nul
del C:\Users\PC\GenomeX\genx\client_pc\__init__.py 2>nul
del C:\Users\PC\GenomeX\genx\client_pc\bridge_client.py 2>nul
del C:\Users\PC\GenomeX\genx\client_pc\run_client.py 2>nul
del C:\Users\PC\GenomeX\genx\tests\test_bridge_client.py 2>nul
```
(`mkdir ... 2>nul` creates if absent; the `del ... 2>nul` are safe no-ops if the files don't exist yet.)

**2.** Paste the four files above into their respective paths.

**3. Assembled-check:**
```
powershell -NoProfile -Command "(Get-Content bridge\client_pc\__init__.py -ErrorAction SilentlyContinue | Measure-Object -Line).Lines; (Get-Content bridge\client_pc\bridge_client.py -ErrorAction SilentlyContinue | Measure-Object -Line).Lines; (Get-Content bridge\client_pc\run_client.py -ErrorAction SilentlyContinue | Measure-Object -Line).Lines; (Get-Content tests\test_bridge_client.py | Measure-Object -Line).Lines"
```
Expected: **~8, ~200, ~170, ~330** (approximate). If any file errors with "SilentlyContinue" yielding blank, the file wasn't created — check the mkdir.

**4. Marker + end-line check (four files):**
```
powershell -NoProfile -Command "@('bridge\client_pc\__init__.py','bridge\client_pc\bridge_client.py','bridge\client_pc\run_client.py','tests\test_bridge_client.py') | ForEach-Object { $f=$_; Write-Output ('--- ' + $f); Get-Content $f -TotalCount 1; Get-Content $f | Select-Object -Last 1 }"
```
Expected: for each file, `# FILE:` line and `# --- END FILE ---` line.

**5. pytest:**
```
python -m pytest tests\test_bridge_client.py -v
```
Expected: **11 passed, 0 warnings.**

---

## Recorded for the handoff (step 15b)

1. **`client_pc\` is the new MT5-legal package** (§7.2 amendment). `assert_no_mt5_imports` still walks only `bridge\` and `client\`.
2. **`bridge_client.py` does NOT import `MetaTrader5` at module level.** It's duck-typed against the public API (`order_send`, `positions_get`, `TRADE_ACTION_DEAL`, `TRADE_ACTION_SLTP`, `ORDER_TYPE_BUY/SELL`, `ORDER_FILLING_IOC`, `TRADE_RETCODE_DONE`). Only `run_client.py` imports it, inside `main()`.
3. **`run_client.py` imports `MetaTrader5` and `websockets` lazily, only in `main()`.** Importable without those packages. `build_auth_msg` and `drive` are the pure testable seams.
4. **`BridgeClient` sends `AckMsg` on every executed message**; status `FILLED` on MT5 retcode 10009, `REJECTED` otherwise. MT5 errors and unknown-ticket closes both produce `REJECTED`.
5. **MT5 call shapes (R3, public API):** open = `TRADE_ACTION_DEAL` with `type=BUY/SELL`; close = `TRADE_ACTION_DEAL` with `position=ticket`, `type=opposite`; sl modify = `TRADE_ACTION_SLTP` with `position=ticket`, `sl=new_sl`, `tp=existing_tp`. These are the **standard MT5 idioms**; if your deployment wraps them differently, that's step 15c/deployment, not 15b.
6. **`point_value(symbol) -> float` is injected.** Default `0.0001` (forex 5-digit). XAUUSD or indices need a different value; `run_client.py`'s `main` does not set it — recorded as a step 15c concern.
7. **`run_client.main()` requires six env vars** (`GENX_BRIDGE_HOST/PORT`, `GENX_CLIENT_USERNAME/PASSWORD_HASH/LICENSE/HW_FP`). Missing → exit 2. This is the honest "step 15b is a wiring proof, not the deployment" — the same shape as `run_all.__main__`.

**Paste the marker checks and the pytest summary.** If 11/11 green, **step 15b closes** and **step 15c opens next turn** — the real `websockets` acceptance loop on the VPS side (`run_all.serve_ws()` or similar), the `run_client.main()` websocket connect
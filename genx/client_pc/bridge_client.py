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
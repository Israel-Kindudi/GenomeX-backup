"""
bridge_client.py — GenX Bridge Client.

Connects to the bridge server, executes signals on the local MT5 with
risk-relative position sizing, and mirrors state back.

Run:
    cd production
    python bridge_client.py ^
        --user alice --password secret ^
        --license "GENX-..." ^
        --terminal "C:\\Program Files\\MetaTrader 5\\terminal64.exe" ^
        --tier default ^
        --preselect
"""

from __future__ import annotations

import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import argparse
import asyncio
import hashlib
import json
import platform
import socket
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import websockets
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.align import Align
from rich import box

import MetaTrader5 as mt5

from protocol import (
    HelloMsg, SignalMsg, CloseMsg, SLMoveMsg, HeartbeatMsg, ShutdownMsg, ConfigMsg,
    AuthMsg, AckMsg, PositionUpdateMsg, AccountUpdateMsg, ClientHeartbeatMsg, ErrorMsg,
    Action, AckStatus, CloseReason, parse_message,
)

console = Console()

TRADE_RETCODE_UNSUPPORTED_FILLING_MODE = 10030
TRADE_RETCODE_NO_MONEY = 10019
TRADE_RETCODE_INVALID_STOPS = 10016
TRADE_RETCODE_INVALID_VOLUME = 10014


DEFAULT_SYMBOLS_TO_SELECT = [
    "GainX 400", "GainX 600", "GainX 800", "GainX 1200", "GainX 1800",
    "PainX 400", "PainX 600", "PainX 800", "PainX 1200", "PainX 1800",
    "BreakX 600", "BreakX 1200", "BreakX 1800",
    "SwitchX 600", "SwitchX 1200", "SwitchX 1800",
    "TrendX 600", "TrendX 1200", "TrendX 1800",
    "FlipX 10", "FlipX 20", "FlipX 50",
    "FX Vol 20", "FX Vol 50", "FX Vol 75", "FX Vol 99",
    "SFX Vol 20", "SFX Vol 50", "SFX Vol 75", "SFX Vol 99",
    "EURUSD", "GBPUSD", "USDJPY",
]


SYMBOL_ALIASES = {
    "EURUSD": ["EURUSD_i", "EURUSDm", "EURUSD.pro"],
    "GBPUSD": ["GBPUSD_i", "GBPUSDm", "GBPUSD.pro"],
    "USDJPY": ["USDJPY_i", "USDJPYm", "USDJPY.pro"],
    "AUDUSD": ["AUDUSD_i", "AUDUSDm", "AUDUSD.pro"],
    "USDCAD": ["USDCAD_i", "USDCADm", "USDCAD.pro"],
    "NZDUSD": ["NZDUSD_i", "NZDUSDm", "NZDUSD.pro"],
    "USDCHF": ["USDCHF_i", "USDCHFm", "USDCHF.pro"],
    "XAUUSD": ["XAUUSD_i", "XAUUSDm", "XAUUSD.pro", "GOLD"],
}


# ============================================================
# STATE
# ============================================================
class ClientState:
    def __init__(self):
        self.ws_connected = False
        self.mt5_connected = False
        self.session_id: Optional[str] = None
        self.username: Optional[str] = None
        self.tier: str = "default"
        self.plan: str = ""
        self.mt5_account: Optional[int] = None
        self.mt5_terminal_path: Optional[str] = None
        self.positions: dict[int, dict] = {}
        self.signal_to_local: dict[str, int] = {}
        self.local_to_signal: dict[int, str] = {}
        self.events: list[str] = []
        self.last_heartbeat: Optional[datetime] = None
        self.signals_received = 0
        self.signals_filled = 0
        self.signals_rejected = 0
        self.close_received = 0
        self.sl_moves_received = 0
        self.start_time = datetime.now(timezone.utc)
        self.latency_ms: Optional[float] = None
        self.allowed_symbols: list[str] = []
        self.last_account_equity: float = 0.0
        self.last_account_balance: float = 0.0
        self.last_margin_free: float = 0.0
        self.tier_balance: float = 0.0


STATE = ClientState()


def log(msg: str, tag: str = "INFO"):
    ts = datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] [{tag}] {msg}"
    STATE.events.append(line)
    STATE.events = STATE.events[-40:]


def _norm_path(p: Optional[str]) -> str:
    if not p:
        return ""
    return os.path.normcase(os.path.normpath(p))


# ============================================================
# FINGERPRINT
# ============================================================
def hw_fingerprint() -> str:
    parts = [platform.node(), platform.machine(), str(uuid.getnode()), socket.gethostname()]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]


# ============================================================
# MT5 SETUP
# ============================================================
def mt5_init(login, password, server, terminal_path) -> bool:
    if terminal_path:
        if not os.path.exists(terminal_path):
            log(f"Terminal path does not exist: {terminal_path}", "ERROR")
            return False
        log(f"Requesting terminal: {terminal_path}", "MT5")
        try:
            ok = mt5.initialize(terminal_path)
        except Exception as e:
            log(f"mt5.initialize() raised: {e}", "ERROR")
            return False
    else:
        log("Requesting default terminal", "MT5")
        try:
            ok = mt5.initialize()
        except Exception as e:
            log(f"mt5.initialize() raised: {e}", "ERROR")
            return False

    if not ok:
        log(f"MT5 initialize() failed: {mt5.last_error()}", "ERROR")
        return False

    ti = mt5.terminal_info()
    if ti is None:
        log("terminal_info() returned None", "ERROR")
        mt5.shutdown()
        return False

    actual_path = ti.path
    log(f"Terminal path:      {actual_path}", "MT5")
    log(f"Connected:          {ti.connected}", "MT5")
    log(f"Trade allowed:      {ti.trade_allowed}", "MT5")
    log(f"TradeAPI disabled:  {ti.tradeapi_disabled}", "MT5")

    if terminal_path:
        req_dir = _norm_path(os.path.dirname(terminal_path))
        got_dir = _norm_path(actual_path or "")
        if req_dir != got_dir:
            log("❌ Attached to the WRONG terminal!", "ERROR")
            log(f"   Requested: {req_dir}", "ERROR")
            log(f"   Actual:    {got_dir}", "ERROR")
            mt5.shutdown()
            return False
        log("✔ Attached to the requested terminal.", "MT5")

    if not ti.trade_allowed:
        log("❌ Algo Trading disabled in terminal", "ERROR")
        mt5.shutdown()
        return False
    if ti.tradeapi_disabled:
        log("❌ Trade API disabled in terminal", "ERROR")
        mt5.shutdown()
        return False

    if login and password and server:
        if not mt5.login(login, password, server):
            log(f"MT5 login failed: {mt5.last_error()}", "WARN")

    acc = mt5.account_info()
    if acc is None:
        log("No MT5 account — log in manually", "ERROR")
        mt5.shutdown()
        return False

    STATE.mt5_connected = True
    STATE.mt5_account = acc.login
    STATE.mt5_terminal_path = actual_path
    STATE.last_account_equity = acc.equity
    STATE.last_account_balance = acc.balance
    STATE.last_margin_free = acc.margin_free
    log(f"MT5 connected: {acc.name} #{acc.login} ({acc.server}) "
        f"balance={acc.balance} {acc.currency}", "MT5")
    return True


# ============================================================
# SYMBOL HELPERS
# ============================================================
def resolve_symbol(symbol: str) -> Optional[str]:
    if mt5.symbol_info(symbol) is not None:
        return symbol
    for alt in SYMBOL_ALIASES.get(symbol, []):
        if mt5.symbol_info(alt) is not None:
            return alt
    return None


def ensure_symbol(symbol: str) -> tuple[bool, str]:
    resolved = resolve_symbol(symbol)
    if resolved is None:
        log(f"Symbol not found: {symbol}", "ERROR")
        return False, symbol
    info = mt5.symbol_info(resolved)
    if not info.visible:
        if not mt5.symbol_select(resolved, True):
            log(f"symbol_select failed for {resolved}", "ERROR")
            return False, resolved
        time.sleep(0.3)
    return True, resolved


def get_filling_mode(symbol: str) -> int:
    info = mt5.symbol_info(symbol)
    if info is None:
        return mt5.ORDER_FILLING_RETURN
    fm = info.filling_mode
    if fm == 0:
        return mt5.ORDER_FILLING_RETURN
    if fm & 2:
        return mt5.ORDER_FILLING_IOC
    if fm & 1:
        return mt5.ORDER_FILLING_FOK
    return mt5.ORDER_FILLING_RETURN


def enforce_stops(info, action: Action, price: float, sl: float, tp: float):
    point = info.point or 0.01
    min_dist = (info.trade_stops_level or 0) * point
    if min_dist <= 0:
        return round(sl, info.digits), round(tp, info.digits)

    if action == Action.BUY:
        if sl > 0 and (price - sl) < min_dist:
            sl = price - min_dist
        if tp > 0 and (tp - price) < min_dist:
            tp = price + min_dist
    else:
        if sl > 0 and (sl - price) < min_dist:
            sl = price + min_dist
        if tp > 0 and (price - tp) < min_dist:
            tp = price - min_dist
    return round(sl, info.digits), round(tp, info.digits)


def preselect_symbols(symbols: list[str]):
    selected = 0
    for sym in symbols:
        try:
            resolved = resolve_symbol(sym)
            if resolved is None:
                continue
            if not mt5.symbol_info(resolved).visible:
                mt5.symbol_select(resolved, True)
            selected += 1
        except Exception:
            continue
    if selected:
        log(f"Pre-selected {selected}/{len(symbols)} symbols", "MT5")


# ============================================================
# RISK-RELATIVE SIZING
# ============================================================
def compute_client_volume(symbol: str, risk_pct: float, sl_points: float,
                          fallback_volume: float) -> float:
    """Compute volume from risk % and SL distance, using the client's own equity."""
    info = mt5.symbol_info(symbol)
    acc = mt5.account_info()
    if info is None or acc is None:
        return fallback_volume

    if risk_pct <= 0 or sl_points <= 0:
        return fallback_volume

    risk_money = acc.equity * (risk_pct / 100.0)
    tick_size = info.trade_tick_size or 0.0
    tick_value = info.trade_tick_value or 0.0
    if tick_size <= 0 or tick_value <= 0:
        return fallback_volume

    ticks = sl_points / tick_size
    money_per_lot = ticks * tick_value
    if money_per_lot <= 0:
        return fallback_volume

    volume = risk_money / money_per_lot
    step = info.volume_step or 0.01
    volume = round(round(volume / step) * step, 4)
    volume = max(info.volume_min, min(info.volume_max, volume))
    return volume


# ============================================================
# ORDER EXECUTION
# ============================================================
def execute_signal(sig: SignalMsg):
    ok, resolved = ensure_symbol(sig.symbol)
    if not ok:
        return AckStatus.REJECTED, None, None, f"symbol unavailable: {sig.symbol}"

    symbol = resolved
    info = mt5.symbol_info(symbol)
    tick = mt5.symbol_info_tick(symbol)
    if info is None or tick is None:
        return AckStatus.REJECTED, None, None, f"no tick for {symbol}"

    acc = mt5.account_info()
    if acc is None:
        return AckStatus.REJECTED, None, None, "no account info"

    order_type = mt5.ORDER_TYPE_BUY if sig.action == Action.BUY else mt5.ORDER_TYPE_SELL
    price = tick.ask if order_type == mt5.ORDER_TYPE_BUY else tick.bid

    # Risk-based volume
    vol = compute_client_volume(
        symbol,
        risk_pct=sig.risk_pct,
        sl_points=sig.sl_points,
        fallback_volume=sig.server_volume or 0.10,
    )
    if vol <= 0:
        return AckStatus.REJECTED, None, None, "computed_volume_zero"

    # Equity sanity check
    if info.trade_tick_value and info.trade_tick_size and sig.sl_points > 0:
        ticks = sig.sl_points / info.trade_tick_size
        min_cost = ticks * info.trade_tick_value * info.volume_min
        if acc.equity < min_cost * 2:
            return (AckStatus.REJECTED, None, None,
                    f"equity_too_small (eq={acc.equity:.2f}, need~{min_cost * 2:.2f})")

    # Use absolute SL/TP levels from the server — identical for everyone on the tier
    sl = sig.sl
    tp = sig.tp
    if sl <= 0 and sig.sl_points > 0:
        sl = price - sig.sl_points if order_type == mt5.ORDER_TYPE_BUY else price + sig.sl_points
    if tp <= 0 and sig.tp_points > 0:
        tp = price + sig.tp_points if order_type == mt5.ORDER_TYPE_BUY else price - sig.tp_points

    sl, tp = enforce_stops(info, sig.action, price, sl, tp)

    comment = f"GenX_{sig.id[:12]}"

    base = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": vol,
        "type": order_type,
        "price": price,
        "sl": sl,
        "tp": tp,
        "deviation": 50,
        "magic": 999999,
        "comment": comment[:31],
        "type_time": mt5.ORDER_TIME_GTC,
    }

    modes = [get_filling_mode(symbol)]
    for m in (mt5.ORDER_FILLING_RETURN, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK):
        if m not in modes:
            modes.append(m)

    last_result = None
    last_none_error = None

    for mode in modes:
        req = dict(base)
        req["type_filling"] = mode
        result = mt5.order_send(req)
        if result is None:
            last_none_error = mt5.last_error()
            continue
        last_result = result
        if result.retcode == mt5.TRADE_RETCODE_DONE:
            ticket = result.order
            STATE.signal_to_local[sig.id] = ticket
            STATE.local_to_signal[ticket] = sig.id
            STATE.positions[ticket] = {
                "ticket": ticket, "symbol": symbol,
                "action": sig.action.value, "volume": vol,
                "entry": result.price, "profit": 0.0,
                "sl": sl, "tp": tp,
            }
            log(f"executed vol={vol} risk={sig.risk_pct:.2f}%", "MT5")
            return AckStatus.FILLED, ticket, result.price, None
        if result.retcode != TRADE_RETCODE_UNSUPPORTED_FILLING_MODE:
            break

    if last_result is None:
        return AckStatus.ERROR, None, None, \
            f"order_send None (last_error={last_none_error})"

    retcode = last_result.retcode
    if retcode == TRADE_RETCODE_NO_MONEY:
        return AckStatus.REJECTED, None, None, "insufficient_margin (10019)"
    if retcode == TRADE_RETCODE_INVALID_STOPS:
        return AckStatus.REJECTED, None, None, "invalid_stops (10016)"
    if retcode == TRADE_RETCODE_INVALID_VOLUME:
        return AckStatus.REJECTED, None, None, "invalid_volume (10014)"
    return AckStatus.REJECTED, None, None, \
        f"{last_result.comment} (code {retcode})"


def _resolve_local_ticket(signal_id: Optional[str], server_ticket: int) -> Optional[int]:
    if signal_id:
        t = STATE.signal_to_local.get(signal_id)
        if t:
            return t
    for t, sig in STATE.local_to_signal.items():
        if signal_id and sig == signal_id:
            return t
    return None


def execute_close(msg: CloseMsg):
    local_ticket = _resolve_local_ticket(msg.signal_id, msg.position_ticket)
    if local_ticket is None:
        return AckStatus.CLOSED, None, "no local ticket for signal"

    positions = mt5.positions_get(ticket=local_ticket)
    if not positions:
        if msg.signal_id and msg.signal_id in STATE.signal_to_local:
            STATE.signal_to_local.pop(msg.signal_id, None)
        STATE.local_to_signal.pop(local_ticket, None)
        return AckStatus.CLOSED, None, "position already closed"

    pos = positions[0]
    ok, resolved = ensure_symbol(pos.symbol)
    if not ok:
        return AckStatus.ERROR, None, f"symbol unavailable: {pos.symbol}"

    info = mt5.symbol_info(resolved)
    tick = mt5.symbol_info_tick(resolved)
    if info is None or tick is None:
        return AckStatus.ERROR, None, "no tick or info"

    close_type = mt5.ORDER_TYPE_SELL if pos.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY
    price = tick.bid if close_type == mt5.ORDER_TYPE_SELL else tick.ask

    modes = [get_filling_mode(resolved)]
    for m in (mt5.ORDER_FILLING_RETURN, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK):
        if m not in modes:
            modes.append(m)

    last_result = None
    for mode in modes:
        req = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": resolved,
            "volume": pos.volume,
            "type": close_type,
            "position": pos.ticket,
            "price": price,
            "deviation": 50,
            "magic": 999999,
            "comment": "GenX_close",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mode,
        }
        result = mt5.order_send(req)
        if result is None:
            continue
        last_result = result
        if result.retcode == mt5.TRADE_RETCODE_DONE:
            STATE.positions.pop(local_ticket, None)
            if msg.signal_id:
                STATE.signal_to_local.pop(msg.signal_id, None)
            STATE.local_to_signal.pop(local_ticket, None)
            return AckStatus.CLOSED, result.price, None
        if result.retcode != TRADE_RETCODE_UNSUPPORTED_FILLING_MODE:
            break

    if last_result is None:
        return AckStatus.ERROR, None, "order_send None"
    return AckStatus.ERROR, None, \
        f"{last_result.comment} (code {last_result.retcode})"


def execute_sl_move(msg: SLMoveMsg):
    local_ticket = _resolve_local_ticket(msg.signal_id, msg.position_ticket)
    if local_ticket is None:
        return AckStatus.ERROR, "no local ticket for signal"

    positions = mt5.positions_get(ticket=local_ticket)
    if not positions:
        return AckStatus.ERROR, "position not found"
    pos = positions[0]

    info = mt5.symbol_info(pos.symbol)
    tick = mt5.symbol_info_tick(pos.symbol)
    if info is None or tick is None:
        return AckStatus.ERROR, "no tick or info"

    point = info.point or 0.01
    min_dist = (info.trade_stops_level or 0) * point
    new_sl = msg.new_sl
    if pos.type == mt5.ORDER_TYPE_BUY:
        if (tick.bid - new_sl) < min_dist:
            new_sl = tick.bid - min_dist
    else:
        if (new_sl - tick.ask) < min_dist:
            new_sl = tick.ask + min_dist
    new_sl = round(new_sl, info.digits)

    req = {
        "action": mt5.TRADE_ACTION_SLTP,
        "position": pos.ticket,
        "sl": new_sl,
        "tp": pos.tp,
    }
    result = mt5.order_send(req)
    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
        if pos.ticket in STATE.positions:
            STATE.positions[pos.ticket]["sl"] = new_sl
        return AckStatus.CLOSED, None
    return AckStatus.ERROR, f"{result.comment if result else 'None'}"


# ============================================================
# BACKGROUND LOOPS
# ============================================================
async def position_report_loop(ws):
    while True:
        await asyncio.sleep(5)
        if not STATE.mt5_connected or not STATE.ws_connected:
            continue
        try:
            mt5_positions = mt5.positions_get() or []
            current_tickets = set()
            for p in mt5_positions:
                current_tickets.add(p.ticket)
                STATE.positions[p.ticket] = {
                    "ticket": p.ticket, "symbol": p.symbol,
                    "action": "BUY" if p.type == mt5.ORDER_TYPE_BUY else "SELL",
                    "volume": p.volume, "entry": p.price_open,
                    "profit": p.profit, "sl": p.sl, "tp": p.tp,
                }
                upd = PositionUpdateMsg(
                    ticket=p.ticket, symbol=p.symbol,
                    profit=p.profit, sl=p.sl, tp=p.tp, volume=p.volume,
                )
                try:
                    await ws.send(upd.model_dump_json())
                except Exception:
                    pass

            for t in list(STATE.positions.keys()):
                if t not in current_tickets:
                    STATE.positions.pop(t, None)
                    sig = STATE.local_to_signal.pop(t, None)
                    if sig:
                        STATE.signal_to_local.pop(sig, None)
        except Exception as e:
            log(f"position report error: {e}", "WARN")


async def account_update_loop(ws):
    while True:
        await asyncio.sleep(10)
        if not STATE.mt5_connected or not STATE.ws_connected:
            continue
        try:
            acc = mt5.account_info()
            if acc is None:
                continue
            STATE.last_account_equity = acc.equity
            STATE.last_account_balance = acc.balance
            STATE.last_margin_free = acc.margin_free
            upd = AccountUpdateMsg(
                equity=acc.equity,
                balance=acc.balance,
                margin_free=acc.margin_free,
                margin_level=(
                    (acc.equity / acc.margin * 100) if acc.margin > 0 else 0.0
                ),
                open_positions=len(STATE.positions),
            )
            await ws.send(upd.model_dump_json())
        except Exception as e:
            log(f"account update failed: {e}", "WARN")


async def client_heartbeat_loop(ws):
    while True:
        await asyncio.sleep(15)
        try:
            hb = ClientHeartbeatMsg(mt5_connected=STATE.mt5_connected)
            await ws.send(hb.model_dump_json())
        except Exception:
            return


# ============================================================
# DASHBOARD
# ============================================================
def build_dashboard() -> Layout:
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="body", ratio=1),
        Layout(name="footer", size=3),
    )
    layout["body"].split_row(
        Layout(name="left", ratio=1),
        Layout(name="right", ratio=2),
    )
    layout["left"].split_column(
        Layout(name="status", ratio=2),
        Layout(name="session", ratio=1),
    )
    layout["right"].split_column(
        Layout(name="positions", ratio=3),
        Layout(name="events", ratio=1),
    )

    elapsed = str(datetime.now(timezone.utc) - STATE.start_time).split(".")[0]
    ws_color = "bright_green" if STATE.ws_connected else "bright_red"
    mt5_color = "bright_green" if STATE.mt5_connected else "bright_red"

    header = Text()
    header.append("◆ GENX BRIDGE CLIENT ◆", style="bold bright_cyan")
    header.append(f"   user: {STATE.username or '—'}", style="white")
    header.append(f"   tier: {STATE.tier}", style="bright_magenta")
    header.append(f"   session: {STATE.session_id or '—'}", style="dim white")
    header.append(f"   uptime: {elapsed}", style="dim white")

    sub = Text()
    sub.append("● WS ", style=ws_color)
    sub.append("connected" if STATE.ws_connected else "down", style=ws_color)
    sub.append("     ")
    sub.append("● MT5 ", style=mt5_color)
    sub.append("connected" if STATE.mt5_connected else "down", style=mt5_color)
    if STATE.latency_ms is not None:
        sub.append(f"     rtt: {STATE.latency_ms:.0f}ms", style="dim cyan")

    layout["header"].update(Panel(
        Align.center(Group(header, sub)),
        border_style="bright_cyan", box=box.DOUBLE,
    ))

    # ----- Status panel -----
    status_txt = Text()
    status_txt.append("MT5 account:  ", style="dim white")
    status_txt.append(f"{STATE.mt5_account or '—'}\n", style="bold white")
    status_txt.append("Plan:         ", style="dim white")
    status_txt.append(f"{STATE.plan or '—'}\n", style="yellow")
    status_txt.append("Equity:       ", style="dim white")
    status_txt.append(f"{STATE.last_account_equity:,.2f}\n", style="bright_green")
    status_txt.append("Balance:      ", style="dim white")
    status_txt.append(f"{STATE.last_account_balance:,.2f}\n", style="white")
    status_txt.append("Free margin:  ", style="dim white")
    status_txt.append(f"{STATE.last_margin_free:,.2f}\n", style="cyan")
    status_txt.append("Tier balance: ", style="dim white")
    status_txt.append(f"{STATE.tier_balance:,.2f}", style="magenta")
    layout["left"]["status"].update(Panel(
        status_txt, title="[bold]Status[/]",
        border_style="bright_blue", box=box.ROUNDED,
    ))

    # ----- Session counters -----
    total = sum(p.get("profit", 0) for p in STATE.positions.values())
    pc = "bright_green" if total >= 0 else "bright_red"

    sess_txt = Text()
    sess_txt.append("Signals:  ", style="dim white")
    sess_txt.append(f"{STATE.signals_received} recv / ", style="white")
    sess_txt.append(f"{STATE.signals_filled} filled / ", style="bright_green")
    sess_txt.append(f"{STATE.signals_rejected} rejected\n", style="bright_red")
    sess_txt.append("Closes:   ", style="dim white")
    sess_txt.append(f"{STATE.close_received}\n", style="bright_red")
    sess_txt.append("SL moves: ", style="dim white")
    sess_txt.append(f"{STATE.sl_moves_received}\n", style="cyan")
    sess_txt.append("Open pos: ", style="dim white")
    sess_txt.append(f"{len(STATE.positions)}   ", style="bold white")
    sess_txt.append("Floating PnL: ", style="dim white")
    sess_txt.append(f"{total:+,.2f}", style=f"bold {pc}")
    layout["left"]["session"].update(Panel(
        sess_txt, title="[bold]Session[/]",
        border_style="bright_blue", box=box.ROUNDED,
    ))

    # ----- Positions table -----
    pos_table = Table(
        box=box.SIMPLE_HEAVY, expand=True,
        header_style="bold bright_white on grey23",
    )
    pos_table.add_column("Ticket", justify="right", style="dim cyan")
    pos_table.add_column("Symbol", style="bold white")
    pos_table.add_column("Side", justify="center")
    pos_table.add_column("Vol", justify="right")
    pos_table.add_column("Entry", justify="right")
    pos_table.add_column("SL", justify="right")
    pos_table.add_column("TP", justify="right")
    pos_table.add_column("PnL", justify="right")

    if not STATE.positions:
        pos_table.add_row("—", "[dim]no positions[/]", "", "", "", "", "", "")
    else:
        for p in sorted(STATE.positions.values(), key=lambda x: -x.get("profit", 0)):
            side = ("[bright_green]BUY[/]" if p["action"] == "BUY"
                    else "[bright_red]SELL[/]")
            pc2 = "bright_green" if p.get("profit", 0) >= 0 else "bright_red"
            pos_table.add_row(
                str(p["ticket"]), p["symbol"], side,
                f"{p['volume']:.2f}",
                f"{p['entry']:.2f}", f"{p['sl']:.2f}", f"{p['tp']:.2f}",
                f"[{pc2}]{p.get('profit', 0):+,.2f}[/]",
            )
    layout["right"]["positions"].update(Panel(
        pos_table, title="[bold]📊 Live Positions[/]",
        border_style="bright_magenta", box=box.ROUNDED,
    ))

    # ----- Events -----
    evt = Text()
    for line in STATE.events[-14:]:
        if "[ERROR]" in line or "[WARN]" in line:
            evt.append(line + "\n", style="bright_red")
        elif "[MT5]" in line:
            evt.append(line + "\n", style="bright_green")
        elif "[SIG]" in line:
            evt.append(line + "\n", style="bright_yellow")
        else:
            evt.append(line + "\n", style="white")
    layout["right"]["events"].update(Panel(
        evt, title="[bold]📜 Events[/]",
        border_style="grey50", box=box.ROUNDED,
    ))

    layout["footer"].update(Panel(
        Align.center(Text(
            f"tier={STATE.tier}   config={len(STATE.allowed_symbols)} symbols   "
            f"Press Ctrl+C to stop",
            style="dim white",
        )),
        border_style="grey50", box=box.ROUNDED,
    ))
    return layout


# ============================================================
# WEBSOCKET LOOP
# ============================================================
async def ws_loop(server_url, username, password, license_key, requested_tier):
    backoff = 1
    while True:
        try:
            log(f"Connecting to {server_url} ...", "WS")
            async with websockets.connect(server_url) as ws:
                STATE.ws_connected = True
                backoff = 1
                log("WebSocket connected", "WS")

                pwd_hash = hashlib.sha256(password.encode()).hexdigest()

                acc = mt5.account_info()
                balance = acc.balance if acc else 0.0
                equity = acc.equity if acc else 0.0
                currency = acc.currency if acc else ""
                leverage = acc.leverage if acc else 0
                margin_free = acc.margin_free if acc else 0.0

                # Client-side cap: 1 position per $200 of equity, max 7
                max_positions = 7
                if equity > 0:
                    max_positions = max(1, min(7, int(equity / 200)))

                auth = AuthMsg(
                    username=username,
                    password_hash=pwd_hash,
                    license=license_key,
                    mt5_account=STATE.mt5_account or 0,
                    hw_fingerprint=hw_fingerprint(),
                    balance=balance,
                    equity=equity,
                    currency=currency,
                    leverage=leverage,
                    margin_free=margin_free,
                    max_concurrent_positions=max_positions,
                    requested_tier=requested_tier,
                )
                await ws.send(auth.model_dump_json())

                tasks = [
                    asyncio.create_task(position_report_loop(ws)),
                    asyncio.create_task(client_heartbeat_loop(ws)),
                    asyncio.create_task(account_update_loop(ws)),
                ]
                try:
                    async for raw in ws:
                        await handle_server_message(ws, raw)
                finally:
                    for t in tasks:
                        t.cancel()

        except Exception as e:
            STATE.ws_connected = False
            log(f"WS error: {e} — reconnecting in {backoff}s", "ERROR")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)


async def handle_server_message(ws, raw: str):
    try:
        msg = parse_message(raw)
    except Exception as e:
        log(f"Bad message: {e}", "WARN")
        return

    if isinstance(msg, HelloMsg):
        STATE.session_id = msg.session_id
        log(f"Hello: session {msg.session_id}", "WS")

    elif isinstance(msg, ConfigMsg):
        STATE.allowed_symbols = msg.symbols_allowed
        STATE.tier = msg.tier
        STATE.tier_balance = msg.tier_balance
        log(f"Config: tier={msg.tier} cap={msg.max_positions} "
            f"tier_balance={msg.tier_balance:,.2f} "
            f"symbols={len(msg.symbols_allowed)}", "WS")
        preselect_symbols(msg.symbols_allowed)

    elif isinstance(msg, HeartbeatMsg):
        STATE.last_heartbeat = datetime.now(timezone.utc)

    elif isinstance(msg, SignalMsg):
        STATE.signals_received += 1
        log(f"SIGNAL {msg.action.value} {msg.symbol} "
            f"risk={msg.risk_pct:.2f}% SL={msg.sl} TP={msg.tp}", "SIG")
        status, ticket, price, err = execute_signal(msg)
        if status == AckStatus.FILLED:
            STATE.signals_filled += 1
            log(f"Filled #{ticket} @ {price}", "MT5")
        else:
            STATE.signals_rejected += 1
            log(f"Rejected: {err}", "ERROR")
        ack = AckMsg(id=msg.id, status=status, ticket=ticket, price=price, reason=err)
        await ws.send(ack.model_dump_json())

    elif isinstance(msg, CloseMsg):
        STATE.close_received += 1
        log(f"CLOSE sig={msg.signal_id} ({msg.reason.value})", "SIG")
        status, price, err = execute_close(msg)
        ack = AckMsg(
            id=msg.id, status=status, price=price, reason=err,
            ticket=STATE.signal_to_local.get(msg.signal_id or "", 0) or None,
        )
        await ws.send(ack.model_dump_json())

    elif isinstance(msg, SLMoveMsg):
        STATE.sl_moves_received += 1
        log(f"SL_MOVE sig={msg.signal_id} → {msg.new_sl}", "SIG")
        status, err = execute_sl_move(msg)
        ack = AckMsg(
            id=msg.id, status=status, reason=err,
            ticket=STATE.signal_to_local.get(msg.signal_id or "", 0) or None,
        )
        await ws.send(ack.model_dump_json())

    elif isinstance(msg, ShutdownMsg):
        log(f"SHUTDOWN: {msg.reason}", "ERROR")

    elif isinstance(msg, ErrorMsg):
        log(f"SERVER ERROR: {msg.msg}", "ERROR")
        if msg.msg.startswith("auth_failed"):
            log("Auth failed — check username / password / license.", "ERROR")


# ============================================================
# MAIN
# ============================================================
def parse_args():
    p = argparse.ArgumentParser(description="GenX Bridge Client")
    p.add_argument("--server", default="ws://localhost:8765/ws")
    p.add_argument("--user", required=True)
    p.add_argument("--password", required=True)
    p.add_argument("--license", default="GENX-DEMO-0000-0000-0000")
    p.add_argument("--mt5-login", type=int)
    p.add_argument("--mt5-password")
    p.add_argument("--mt5-server")
    p.add_argument("--terminal")
    p.add_argument("--tier", default="",
                   help="Tier to subscribe to (empty = server auto-assigns)")
    p.add_argument("--preselect", action="store_true",
                   help="Pre-select fallback symbol list at startup")
    return p.parse_args()


async def main_async(args):
    if not mt5_init(args.mt5_login, args.mt5_password, args.mt5_server, args.terminal):
        console.print("[bold red]Cannot start: MT5 unavailable[/]")
        return

    if args.preselect:
        preselect_symbols(DEFAULT_SYMBOLS_TO_SELECT)

    STATE.username = args.user

    ws_task = asyncio.create_task(
        ws_loop(args.server, args.user, args.password, args.license, args.tier)
    )

    with Live(build_dashboard(), console=console, refresh_per_second=4, screen=True) as live:
        try:
            while True:
                live.update(build_dashboard())
                await asyncio.sleep(0.25)
        except (KeyboardInterrupt, asyncio.CancelledError):
            pass
        finally:
            ws_task.cancel()
            mt5.shutdown()
            console.print("\n[bold cyan]✔ Client stopped[/]")


def main():
    args = parse_args()
    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
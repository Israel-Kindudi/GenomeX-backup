import asyncio
import hashlib
import json
import math
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone

BRIDGE_URL = "wss://genx.vortech.markets/bridge/"
MAX_FRAME_SIZE = 1_048_576
LOCAL_MAX_POSITIONS = 3


def emit(event, **details):
    print(json.dumps({"event": event, **details}, separators=(",", ":")), flush=True)


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def machine_fingerprint():
    if sys.platform != "win32":
        raise RuntimeError("The MT5 bridge client requires Windows")
    import winreg

    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
        machine_guid, _ = winreg.QueryValueEx(key, "MachineGuid")
    return hashlib.sha256(f"com.vortech.genx:{machine_guid}".encode()).hexdigest()


def find_terminal_path(configured_path):
    if configured_path:
        if os.path.isfile(configured_path):
            return configured_path
        raise RuntimeError(f"Configured MT5 terminal path does not exist: {configured_path}")

    candidates = [
        os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "MetaTrader 5", "terminal64.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), "MetaTrader 5", "terminal64.exe"),
    ]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return ""


def mt5_initialize(mt5, configured_path):
    terminal_path = find_terminal_path(configured_path)
    if terminal_path:
        initialized = mt5.initialize(path=terminal_path)
    else:
        initialized = mt5.initialize()
    if not initialized:
        raise RuntimeError(f"MT5 initialization failed: {mt5.last_error()}")
    return terminal_path


def account_snapshot(mt5):
    account = mt5.account_info()
    terminal = mt5.terminal_info()
    if account is None or terminal is None:
        raise RuntimeError(f"MT5 account is unavailable: {mt5.last_error()}")
    positions = mt5.positions_get()
    if positions is None:
        raise RuntimeError(f"MT5 positions are unavailable: {mt5.last_error()}")
    return {
        "login": int(account.login),
        "server": str(account.server),
        "currency": str(account.currency),
        "balance": float(account.balance),
        "equity": float(account.equity),
        "leverage": int(account.leverage),
        "margin_free": float(account.margin_free),
        "margin_level": float(account.margin_level or 0.0),
        "connected": bool(terminal.connected),
        "trade_allowed": bool(terminal.trade_allowed),
        "is_demo": int(account.trade_mode) == int(mt5.ACCOUNT_TRADE_MODE_DEMO),
        "open_positions": len(positions),
    }


def read_initial_config():
    raw = sys.stdin.readline()
    if not raw:
        raise RuntimeError("No bridge client settings were provided")
    return json.loads(raw)


async def probe(config):
    import MetaTrader5 as mt5

    path = mt5_initialize(mt5, config.get("mt5Path", ""))
    try:
        account = account_snapshot(mt5)
        emit("mt5_account", **account, terminal_path=path)
    finally:
        mt5.shutdown()


def stdin_reader(loop, queue):
    while True:
        line = sys.stdin.readline()
        try:
            loop.call_soon_threadsafe(queue.put_nowait, line)
        except RuntimeError:
            return
        if not line:
            return


async def read_commands(stop_event, control_state):
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()
    threading.Thread(target=stdin_reader, args=(loop, queue), daemon=True).start()
    while True:
        line = await queue.get()
        if not line:
            return
        try:
            command = json.loads(line)
        except json.JSONDecodeError:
            emit("error", message="Invalid local control command")
            continue
        if command.get("command") == "stop":
            stop_event.set()
            return
        if command.get("command") == "auto_trading":
            enabled = command.get("enabled")
            if not isinstance(enabled, bool):
                emit("error", message="Automatic trading command must contain a boolean enabled field")
                continue
            control_state["auto_trading"] = enabled
            if not enabled:
                control_state["blocked"] = None
            emit("auto_trading", enabled=enabled, blocked=control_state.get("blocked"))


def make_auth(config, account):
    return {
        "type": "auth",
        "timestamp": utc_now(),
        "username": config["username"],
        "password_hash": config["passwordHash"],
        "license": config["license"],
        "mt5_account": account["login"],
        "hw_fingerprint": machine_fingerprint(),
        "balance": account["balance"],
        "equity": account["equity"],
        "currency": account["currency"],
        "leverage": account["leverage"],
        "margin_free": account["margin_free"],
        "max_concurrent_positions": LOCAL_MAX_POSITIONS,
        "requested_tier": "",
    }


async def send_json(websocket, message):
    await websocket.send(json.dumps(message, separators=(",", ":")))


def verify_bound_account(mt5, account):
    current = account_snapshot(mt5)
    if current["login"] != account["login"] or current["server"] != account["server"]:
        raise RuntimeError("MT5 account changed while the bridge was connected; disconnecting")
    return current


class ClientState:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS processed ("
            "signal_id TEXT PRIMARY KEY, status TEXT NOT NULL, ticket INTEGER, "
            "price REAL, reason TEXT)"
        )
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS mirrored_positions ("
            "master_ticket TEXT PRIMARY KEY, client_ticket INTEGER NOT NULL, "
            "symbol TEXT NOT NULL, tag TEXT NOT NULL)"
        )
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS daily_equity ("
            "account_key TEXT PRIMARY KEY, day TEXT NOT NULL, starting_equity REAL NOT NULL)"
        )
        self.connection.commit()

    def get_ack(self, signal_id):
        row = self.connection.execute(
            "SELECT status, ticket, price, reason FROM processed WHERE signal_id = ?",
            (signal_id,),
        ).fetchone()
        return row

    def reserve_signal(self, signal_id):
        try:
            self.connection.execute(
                "INSERT INTO processed (signal_id, status, reason) VALUES (?, 'processing', 'reserved before execution')",
                (signal_id,),
            )
            self.connection.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def save_ack(self, signal_id, status, ticket=None, price=None, reason=None):
        self.connection.execute(
            "INSERT INTO processed (signal_id, status, ticket, price, reason) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(signal_id) DO UPDATE SET "
            "status=excluded.status, ticket=excluded.ticket, price=excluded.price, reason=excluded.reason",
            (signal_id, status, ticket, price, reason),
        )
        self.connection.commit()

    def save_position(self, master_ticket, client_ticket, symbol, tag):
        self.connection.execute(
            "INSERT INTO mirrored_positions (master_ticket, client_ticket, symbol, tag) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(master_ticket) DO UPDATE SET "
            "client_ticket=excluded.client_ticket, symbol=excluded.symbol, tag=excluded.tag",
            (master_ticket, client_ticket, symbol, tag),
        )
        self.connection.commit()

    def get_position(self, master_ticket):
        return self.connection.execute(
            "SELECT client_ticket, symbol, tag FROM mirrored_positions WHERE master_ticket = ?",
            (master_ticket,),
        ).fetchone()

    def remove_position(self, master_ticket):
        self.connection.execute(
            "DELETE FROM mirrored_positions WHERE master_ticket = ?",
            (master_ticket,),
        )
        self.connection.commit()

    def get_daily_start(self, account, equity):
        day = datetime.now().astimezone().date().isoformat()
        key = f"{account['login']}:{account['server']}"
        row = self.connection.execute(
            "SELECT day, starting_equity FROM daily_equity WHERE account_key = ?",
            (key,),
        ).fetchone()
        if row is None or row[0] != day:
            self.connection.execute(
                "INSERT INTO daily_equity (account_key, day, starting_equity) VALUES (?, ?, ?) "
                "ON CONFLICT(account_key) DO UPDATE SET day=excluded.day, starting_equity=excluded.starting_equity",
                (key, day, equity),
            )
            self.connection.commit()
            return equity
        return float(row[1])

    def close(self):
        self.connection.close()


def master_ticket_from_signal(message):
    parts = str(message.get("id", "")).split(":")
    if len(parts) != 3 or parts[0] != "master" or not parts[1].isdigit():
        raise ValueError("signal id does not contain a valid master ticket")
    return parts[1]


def position_tag(master_ticket):
    return "GX" + hashlib.sha256(master_ticket.encode("utf-8")).hexdigest()[:10]


async def send_ack(websocket, state, signal_id, status, *, ticket=None, price=None, reason=None):
    state.save_ack(signal_id, status, ticket, price, reason)
    await send_json(websocket, {
        "type": "ack",
        "timestamp": utc_now(),
        "id": signal_id,
        "status": status,
        "ticket": ticket,
        "price": price,
        "reason": reason,
    })


def find_mirrored_position(mt5, mapping):
    client_ticket, symbol, tag = mapping
    position = mt5.positions_get(ticket=client_ticket)
    if position and position[0].symbol == symbol and position[0].comment == tag:
        return position[0]
    positions = mt5.positions_get(symbol=symbol)
    if positions:
        matches = [item for item in positions if item.comment == tag]
        if len(matches) == 1:
            return matches[0]
    return None


def current_tick_price(mt5, symbol, action):
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        raise ValueError(f"No live quote for {symbol}")
    price = float(tick.ask if action == "BUY" else tick.bid)
    if not math.isfinite(price) or price <= 0:
        raise ValueError(f"Invalid live quote for {symbol}")
    return price


def size_volume(mt5, symbol_info, entry, stop, equity, signal_risk_pct, cap_pct):
    if not all(math.isfinite(value) for value in (entry, stop, equity, signal_risk_pct, cap_pct)):
        raise ValueError("Non-finite risk or price value")
    if equity <= 0 or signal_risk_pct <= 0 or cap_pct <= 0:
        raise ValueError("Account equity and risk limits must be positive")

    tick_size = float(symbol_info.trade_tick_size or 0)
    tick_value = float(symbol_info.trade_tick_value_loss or symbol_info.trade_tick_value or 0)
    if tick_size <= 0 or tick_value <= 0:
        raise ValueError(f"MT5 has no reliable loss tick-value data for {symbol_info.name}")
    loss_per_lot = abs(entry - stop) / tick_size * tick_value
    if not math.isfinite(loss_per_lot) or loss_per_lot <= 0:
        raise ValueError(f"Could not calculate stop-loss exposure for {symbol_info.name}")

    risk_pct = min(signal_risk_pct, cap_pct)
    volume_step = float(symbol_info.volume_step or 0)
    volume_min = float(symbol_info.volume_min or 0)
    volume_max = float(symbol_info.volume_max or 0)
    if volume_step <= 0 or volume_min <= 0 or volume_max < volume_min:
        raise ValueError(f"MT5 returned invalid volume limits for {symbol_info.name}")
    raw_volume = equity * (risk_pct / 100) / loss_per_lot
    volume = math.floor((raw_volume + 1e-12) / volume_step) * volume_step
    if volume < volume_min:
        raise ValueError("Risk-sized volume is below this symbol's minimum lot; trade rejected")
    volume = min(volume, volume_max)
    precision = max(0, min(8, len(f"{volume_step:.8f}".rstrip("0").split(".")[-1])))
    return round(volume, precision), risk_pct


async def execute_open(websocket, mt5, state, account, message, bridge_config, config_state, control_state):
    signal_id = str(message.get("id", ""))
    if not signal_id or not state.reserve_signal(signal_id):
        previous = state.get_ack(signal_id)
        if previous and previous[0] != "processing":
            await send_json(websocket, {
                "type": "ack", "timestamp": utc_now(), "id": signal_id,
                "status": previous[0], "ticket": previous[1], "price": previous[2], "reason": previous[3],
            })
        else:
            await send_json(websocket, {
                "type": "ack", "timestamp": utc_now(), "id": signal_id,
                "status": "rejected", "reason": "duplicate_or_unresolved_signal",
            })
        return

    try:
        master_ticket = master_ticket_from_signal(message)
        symbol = str(message.get("symbol", ""))
        action = str(message.get("action", ""))
        if not control_state["auto_trading"]:
            raise ValueError("automatic trading is off")
        if not account["trade_allowed"]:
            raise ValueError("MT5 terminal does not permit trading")
        if not config_state.get("configured") or symbol not in config_state["symbols"]:
            raise ValueError("symbol is not in the authenticated bridge allowlist")
        positions = mt5.positions_get()
        if positions is None:
            raise ValueError(f"Could not inspect current MT5 positions: {mt5.last_error()}")
        local_cap = int(bridge_config["riskLimits"]["maxOpenPositions"])
        if local_cap <= 0 or len(positions) >= min(local_cap, config_state["max_positions"]):
            raise ValueError("maximum open position limit reached")
        per_symbol = sum(1 for position in positions if position.symbol == symbol)
        symbol_cap = min(config_state["max_per_symbol"], local_cap)
        if symbol_cap <= 0 or per_symbol >= symbol_cap:
            raise ValueError(f"maximum positions for {symbol} reached")

        current_account = account_snapshot(mt5)
        daily_start = state.get_daily_start(account, current_account["equity"])
        daily_loss_pct = max(0.0, (daily_start - current_account["equity"]) / daily_start * 100)
        daily_stop = float(bridge_config["riskLimits"]["dailyLossStopPct"])
        if daily_stop <= 0 or daily_loss_pct >= daily_stop:
            control_state["blocked"] = f"daily equity loss stop reached ({daily_loss_pct:.2f}%)"
            emit("auto_trading", enabled=control_state["auto_trading"], blocked=control_state["blocked"])
            raise ValueError(control_state["blocked"])

        if action not in ("BUY", "SELL"):
            raise ValueError("unsupported trade action")
        if not mt5.symbol_select(symbol, True):
            raise ValueError(f"Could not select MT5 symbol {symbol}: {mt5.last_error()}")
        symbol_info = mt5.symbol_info(symbol)
        if symbol_info is None or float(symbol_info.point or 0) <= 0:
            raise ValueError(f"MT5 has no valid symbol metadata for {symbol}")

        entry = current_tick_price(mt5, symbol, action)
        sl_points = float(message.get("sl_points", 0))
        tp_points = float(message.get("tp_points", 0))
        point = float(symbol_info.point)
        if not math.isfinite(sl_points) or sl_points <= 0:
            raise ValueError("signal has no valid stop-loss distance")
        stop = float(message.get("sl", 0) or 0)
        if stop <= 0:
            stop = entry - sl_points * point if action == "BUY" else entry + sl_points * point
        take_profit = float(message.get("tp", 0) or 0)
        if take_profit <= 0 and tp_points > 0:
            take_profit = entry + tp_points * point if action == "BUY" else entry - tp_points * point
        if (action == "BUY" and not stop < entry) or (action == "SELL" and not stop > entry):
            raise ValueError("stop loss is on the wrong side of the current market price")
        if take_profit > 0 and (
            (action == "BUY" and not take_profit > entry) or
            (action == "SELL" and not take_profit < entry)
        ):
            raise ValueError("take profit is on the wrong side of the current market price")
        min_stop = float(symbol_info.trade_stops_level or 0) * point
        if min_stop > 0 and (abs(entry - stop) < min_stop or
                             (take_profit > 0 and abs(entry - take_profit) < min_stop)):
            raise ValueError("signal stop distance is below the broker's minimum")

        requested_risk = float(message.get("risk_pct", 0))
        volume, applied_risk = size_volume(
            mt5, symbol_info, entry, stop, current_account["equity"],
            requested_risk, float(bridge_config["riskLimits"]["maxRiskPerTradePct"]),
        )
        tag = position_tag(master_ticket)
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": volume,
            "type": mt5.ORDER_TYPE_BUY if action == "BUY" else mt5.ORDER_TYPE_SELL,
            "price": entry,
            "sl": stop,
            "tp": take_profit,
            "deviation": 20,
            "magic": 260516,
            "comment": tag,
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        result = mt5.order_send(request)
        retcode = getattr(result, "retcode", None)
        if retcode != mt5.TRADE_RETCODE_DONE:
            raise ValueError(getattr(result, "comment", "") or f"MT5 rejected the order (retcode={retcode})")

        client_positions = mt5.positions_get(symbol=symbol) or ()
        matching = [position for position in client_positions if position.comment == tag]
        client_ticket = int(matching[0].ticket) if len(matching) == 1 else int(getattr(result, "order", 0) or 0)
        if client_ticket > 0:
            state.save_position(master_ticket, client_ticket, symbol, tag)
        emit(
            "trade_executed",
            signalId=signal_id,
            symbol=symbol,
            action=action,
            volume=volume,
            riskPct=applied_risk,
            ticket=client_ticket,
        )
        await send_ack(websocket, state, signal_id, "filled", ticket=client_ticket,
                       price=float(getattr(result, "price", entry)))
    except Exception as error:
        await send_ack(websocket, state, signal_id, "rejected", reason=str(error))


async def execute_position_command(websocket, mt5, state, message, kind):
    signal_id = str(message.get("id", ""))
    if not signal_id or not state.reserve_signal(signal_id):
        previous = state.get_ack(signal_id)
        if previous and previous[0] != "processing":
            await send_json(websocket, {
                "type": "ack", "timestamp": utc_now(), "id": signal_id,
                "status": previous[0], "ticket": previous[1], "price": previous[2], "reason": previous[3],
            })
        else:
            await send_json(websocket, {
                "type": "ack", "timestamp": utc_now(), "id": signal_id,
                "status": "rejected", "reason": "duplicate_or_unresolved_signal",
            })
        return

    try:
        master_ticket = str(int(message.get("position_ticket", 0)))
        mapping = state.get_position(master_ticket)
        if not mapping:
            raise ValueError("no locally mirrored position matches the master ticket")
        position = find_mirrored_position(mt5, mapping)
        if position is None:
            raise ValueError("mirrored MT5 position is no longer open")
        if not account_snapshot(mt5)["trade_allowed"]:
            raise ValueError("MT5 terminal does not permit position management")

        if kind == "close":
            tick = mt5.symbol_info_tick(position.symbol)
            if tick is None:
                raise ValueError(f"No live quote for {position.symbol}")
            close_type = mt5.ORDER_TYPE_SELL if position.type == mt5.POSITION_TYPE_BUY else mt5.ORDER_TYPE_BUY
            price = float(tick.bid if close_type == mt5.ORDER_TYPE_SELL else tick.ask)
            request = {
                "action": mt5.TRADE_ACTION_DEAL,
                "position": int(position.ticket),
                "symbol": position.symbol,
                "volume": float(position.volume),
                "type": close_type,
                "price": price,
                "deviation": 20,
                "magic": 260516,
                "comment": mapping[2],
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": mt5.ORDER_FILLING_IOC,
            }
        else:
            new_sl = float(message.get("new_sl", 0))
            if not math.isfinite(new_sl) or new_sl <= 0:
                raise ValueError("invalid requested stop-loss price")
            if position.type == mt5.POSITION_TYPE_BUY and new_sl >= position.price_current:
                raise ValueError("requested stop loss is invalid for the open buy position")
            if position.type == mt5.POSITION_TYPE_SELL and new_sl <= position.price_current:
                raise ValueError("requested stop loss is invalid for the open sell position")
            request = {
                "action": mt5.TRADE_ACTION_SLTP,
                "position": int(position.ticket),
                "symbol": position.symbol,
                "sl": new_sl,
                "tp": float(position.tp),
            }

        result = mt5.order_send(request)
        if getattr(result, "retcode", None) != mt5.TRADE_RETCODE_DONE:
            raise ValueError(getattr(result, "comment", "") or f"MT5 rejected position management (retcode={getattr(result, 'retcode', None)})")
        if kind == "close":
            state.remove_position(master_ticket)
        await send_ack(websocket, state, signal_id, "closed" if kind == "close" else "filled",
                       ticket=int(position.ticket), price=float(getattr(result, "price", 0) or 0))
    except Exception as error:
        await send_ack(websocket, state, signal_id, "rejected", reason=str(error))


async def handle_server_message(websocket, mt5, state, account, bridge_config, message, config_state, control_state):
    kind = message.get("type")
    if kind == "hello":
        config_state["heartbeat_interval"] = max(5, min(300, int(message.get("heartbeat_interval", 30))))
        emit("authenticated", session_id=message.get("session_id", ""))
        return False
    if kind == "config":
        symbols = message.get("symbols_allowed")
        if not isinstance(symbols, list) or not all(isinstance(item, str) for item in symbols):
            emit("error", message="Bridge sent an invalid symbol allowlist; ignoring signal payloads")
            config_state["symbols"] = set()
        else:
            config_state["symbols"] = set(symbols)
        config_state["max_positions"] = min(
            LOCAL_MAX_POSITIONS,
            max(0, int(message.get("max_positions", 0))),
        )
        config_state["max_per_symbol"] = max(0, int(message.get("max_per_symbol", 0)))
        config_state["configured"] = True
        emit(
            "configured",
            symbols=sorted(config_state["symbols"]),
            max_positions=config_state["max_positions"],
            max_per_symbol=config_state["max_per_symbol"],
            symbolPolicy="Authenticated bridge allowlist",
        )
        return False
    if kind == "signal":
        if control_state["auto_trading"]:
            await execute_open(websocket, mt5, state, account, message, bridge_config, config_state, control_state)
        else:
            emit("signal_preview", kind=kind, payload=message)
            await send_ack(websocket, state, str(message.get("id", "")), "rejected", reason="automatic_trading_off")
        return False
    if kind in {"close", "sl_move"}:
        await execute_position_command(websocket, mt5, state, message, kind)
        return False
    if kind == "error":
        emit("auth_error", message=str(message.get("msg", "Bridge rejected authentication")))
        return True
    if kind == "shutdown":
        emit("disconnected", message=str(message.get("reason", "Server requested shutdown")))
        return True
    if kind == "heartbeat":
        emit("heartbeat")
    return False


async def connect_loop(config, mt5, account, stop_event, control_state, state):
    import websockets

    config_state = {
        "symbols": set(),
        "max_positions": 0,
        "max_per_symbol": 0,
        "heartbeat_interval": 30,
        "configured": False,
    }
    retry_delay = 2
    while not stop_event.is_set():
        try:
            emit("connecting", bridge_url=BRIDGE_URL, execution_mode="dry-run")
            async with websockets.connect(
                BRIDGE_URL,
                open_timeout=10,
                close_timeout=3,
                ping_interval=20,
                max_size=MAX_FRAME_SIZE,
            ) as websocket:
                await send_json(websocket, make_auth(config, account))
                retry_delay = 2
                last_account_check = 0.0
                while not stop_event.is_set():
                    now = time.monotonic()
                    if now - last_account_check >= 5:
                        latest_account = verify_bound_account(mt5, account)
                        emit("mt5_account", **latest_account)
                        last_account_check = now
                    try:
                        raw = await asyncio.wait_for(websocket.recv(), timeout=1)
                    except asyncio.TimeoutError:
                        continue
                    if not isinstance(raw, str) or len(raw) > MAX_FRAME_SIZE:
                        emit("error", message="Bridge sent an invalid or oversized frame")
                        continue
                    try:
                        message = json.loads(raw)
                    except json.JSONDecodeError:
                        emit("error", message="Bridge sent invalid JSON")
                        continue
                    if not isinstance(message, dict):
                        emit("error", message="Bridge sent a non-object message")
                        continue
                    if await handle_server_message(
                        websocket, mt5, state, account, config, message, config_state, control_state
                    ):
                        control_state["auto_trading"] = False
                        emit("auto_trading", enabled=False, blocked=None)
                        return
        except Exception as error:
            if stop_event.is_set():
                break
            if control_state["auto_trading"]:
                control_state["auto_trading"] = False
                control_state["blocked"] = "bridge disconnected; automation disabled pending reconnection"
                emit("auto_trading", enabled=False, blocked=control_state["blocked"])
            if "account changed while the bridge was connected" in str(error):
                emit("error", message=str(error))
                return
            emit("connection_error", message=f"{type(error).__name__}: {error}")
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=retry_delay)
            except asyncio.TimeoutError:
                retry_delay = min(retry_delay * 2, 30)
    emit("disconnected", message="Client stopped")


async def run():
    config = read_initial_config()
    mode = sys.argv[1] if len(sys.argv) > 1 else "probe"
    if mode == "probe":
        await probe(config)
        return 0
    if mode != "dry-run":
        raise ValueError(f"Unsupported execution mode: {mode}")

    required = ("username", "passwordHash", "license")
    missing = [key for key in required if not config.get(key)]
    if missing:
        raise RuntimeError(f"Missing saved bridge settings: {', '.join(missing)}")

    import MetaTrader5 as mt5

    path = mt5_initialize(mt5, config.get("mt5Path", ""))
    stop_event = asyncio.Event()
    control_state = {"auto_trading": False, "blocked": None}
    control_task = asyncio.create_task(read_commands(stop_event, control_state))
    state = ClientState(config["statePath"])
    try:
        account = account_snapshot(mt5)
        emit("mt5_account", **account, terminal_path=path)
        await connect_loop(config, mt5, account, stop_event, control_state, state)
    finally:
        stop_event.set()
        control_task.cancel()
        state.close()
        mt5.shutdown()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(run()))
    except Exception as error:
        emit("error", message=f"{type(error).__name__}: {error}")
        sys.exit(1)

import asyncio
import hashlib
import importlib
import json
import math
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

BRIDGE_URL = "wss://genx.vortech.markets/bridge/"
MAX_FRAME_SIZE = 1_048_576
LOCAL_MAX_POSITIONS = 3
LOCAL_MAX_RISK_PER_TRADE_PCT = 2.0
LOCAL_MAX_DAILY_LOSS_STOP_PCT = 20.0
CLIENT_HISTORY_DAYS = 3650
CLIENT_ANALYTICS_INTERVAL = 900
EXIT_EVENT_HISTORY_DAYS = 30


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
    if not configured_path:
        return ""
    if os.path.isfile(configured_path):
        return configured_path
    raise RuntimeError(f"Configured MT5 terminal path does not exist: {configured_path}")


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
        "positions": [
            {
                "ticket": int(position.ticket),
                "symbol": str(position.symbol),
                "side": "BUY" if int(position.type) == int(mt5.POSITION_TYPE_BUY) else "SELL",
                "volume": float(position.volume),
                "price_open": float(position.price_open),
                "price_current": float(position.price_current),
                "stop_loss": float(position.sl),
                "take_profit": float(position.tp),
                "profit": float(position.profit),
            }
            for position in positions
        ],
    }


def _deal_timestamp(deal):
    milliseconds = int(getattr(deal, "time_msc", 0) or 0)
    seconds = milliseconds / 1000 if milliseconds else int(getattr(deal, "time", 0))
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def _deal_position_id(deal):
    return int(getattr(deal, "position_id", 0) or getattr(deal, "position", 0) or 0)


def _deal_net_amount(deal):
    return sum(
        float(getattr(deal, field, 0.0) or 0.0)
        for field in ("profit", "commission", "swap", "fee")
    )


def build_client_analytics(mt5, account, now=None):
    """Reconstruct a flow-adjusted daily balance curve and metrics from MT5 deals."""
    end = now or datetime.now(timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    start = end - timedelta(days=CLIENT_HISTORY_DAYS)
    deals = mt5.history_deals_get(start, end)
    if deals is None:
        raise RuntimeError(f"MT5 history_deals_get failed: {mt5.last_error()}")

    ordered = sorted(
        deals,
        key=lambda deal: (
            int(getattr(deal, "time_msc", 0) or 0),
            int(getattr(deal, "time", 0) or 0),
        ),
    )
    buy = getattr(mt5, "DEAL_TYPE_BUY", 0)
    sell = getattr(mt5, "DEAL_TYPE_SELL", 1)
    entry_out = getattr(mt5, "DEAL_ENTRY_OUT", 1)
    entry_out_by = getattr(mt5, "DEAL_ENTRY_OUT_BY", 3)
    entry_inout = getattr(mt5, "DEAL_ENTRY_INOUT", 2)
    cashflow_types = {
        getattr(mt5, name)
        for name in (
            "DEAL_TYPE_BALANCE",
            "DEAL_TYPE_CREDIT",
            "DEAL_TYPE_CHARGE",
            "DEAL_TYPE_CORRECTION",
            "DEAL_TYPE_BONUS",
            "DEAL_TYPE_INTEREST",
            "DEAL_TYPE_DIVIDEND",
            "DEAL_TYPE_DIVIDEND_FRANKED",
            "DEAL_TYPE_TAX",
        )
        if hasattr(mt5, name)
    }

    groups = {}
    current_positions = mt5.positions_get()
    if current_positions is None:
        raise RuntimeError(f"MT5 positions_get failed: {mt5.last_error()}")
    active_ids = {
        int(getattr(position, "identifier", 0) or position.ticket)
        for position in current_positions
    }
    all_amount = 0.0
    cashflow_amount = 0.0
    daily_deltas = {}
    for deal in ordered:
        amount = _deal_net_amount(deal)
        if not math.isfinite(amount):
            raise RuntimeError("MT5 returned a non-finite deal amount")
        all_amount += amount
        is_cashflow = getattr(deal, "type", None) in cashflow_types
        if is_cashflow:
            cashflow_amount += amount
        else:
            timestamp = _deal_timestamp(deal)
            day = timestamp[:10]
            daily_deltas.setdefault(day, [0.0, 0.0])
            daily_deltas[day][0] += amount
            daily_deltas[day][1] += 0.0 if is_cashflow else amount

        position_id = _deal_position_id(deal)
        if position_id:
            groups.setdefault(position_id, []).append(deal)

    closed_pnls = []
    for position_id, position_deals in groups.items():
        has_close = any(
            getattr(deal, "entry", None) in (entry_out, entry_out_by, entry_inout)
            and getattr(deal, "type", None) in (buy, sell)
            for deal in position_deals
        )
        if has_close and position_id not in active_ids:
            net_pnl = sum(_deal_net_amount(deal) for deal in position_deals)
            if math.isfinite(net_pnl):
                closed_pnls.append(net_pnl)

    balance = float(account["balance"]) - all_amount
    adjusted_equity = balance
    initial_capital = adjusted_equity
    if adjusted_equity <= 0 and ordered:
        first_deposit = next(
            (
                _deal_net_amount(deal)
                for deal in ordered
                if getattr(deal, "type", None) in cashflow_types
                and _deal_net_amount(deal) > 0
            ),
            0.0,
        )
        adjusted_equity = first_deposit
        initial_capital = first_deposit

    first_timestamp = (
        _deal_timestamp(ordered[0]) if ordered else end.isoformat()
    )
    first_day = datetime.fromisoformat(first_timestamp.replace("Z", "+00:00")).date()
    end_day = end.astimezone(timezone.utc).date()
    day_count = min(max((end_day - first_day).days, 0), CLIENT_HISTORY_DAYS)
    curve = []
    for offset in range(day_count + 1):
        day = first_day + timedelta(days=offset)
        deltas = daily_deltas.get(day.isoformat(), (0.0, 0.0))
        balance += deltas[0]
        adjusted_equity += deltas[1]
        curve.append({
            "timestamp": datetime(
                day.year, day.month, day.day, 23, 59, 59, tzinfo=timezone.utc
            ).isoformat(),
            "equity": round(adjusted_equity, 8),
            "balance": round(balance, 8),
        })

    latest_equity = float(account["equity"]) - (
        float(account["balance"]) - adjusted_equity
    )
    latest = {
        "timestamp": end.isoformat(),
        "equity": round(latest_equity, 8),
        "balance": float(account["balance"]),
    }
    if curve and curve[-1]["timestamp"][:10] == end.date().isoformat():
        curve[-1] = latest
    else:
        curve.append(latest)
    curve = curve[-(CLIENT_HISTORY_DAYS + 1):]

    positive = [pnl for pnl in closed_pnls if pnl > 0]
    negative = [pnl for pnl in closed_pnls if pnl < 0]
    gross_profit = sum(positive)
    gross_loss = abs(sum(negative))
    daily_returns = [
        (current["equity"] - previous["equity"]) / previous["equity"]
        for previous, current in zip(curve, curve[1:])
        if previous["equity"] > 0
    ]
    mean_return = (
        sum(daily_returns) / len(daily_returns) if daily_returns else 0.0
    )
    variance = (
        sum((value - mean_return) ** 2 for value in daily_returns)
        / (len(daily_returns) - 1)
        if len(daily_returns) > 1
        else 0.0
    )
    deviation = math.sqrt(variance)
    peak = float("-inf")
    max_drawdown = 0.0
    for point in curve:
        peak = max(peak, point["equity"])
        if peak > 0:
            max_drawdown = max(
                max_drawdown,
                (peak - point["equity"]) / peak * 100.0,
            )

    elapsed_days = max(
        (datetime.fromisoformat(curve[-1]["timestamp"].replace("Z", "+00:00"))
         - datetime.fromisoformat(curve[0]["timestamp"].replace("Z", "+00:00")))
        .total_seconds() / 86400,
        0,
    ) if len(curve) > 1 else 0
    annualized_return = (
        (curve[-1]["equity"] / curve[0]["equity"]) ** (365 / elapsed_days) - 1
        if elapsed_days >= 30 and curve[0]["equity"] > 0 and curve[-1]["equity"] > 0
        else None
    )
    average_win = gross_profit / len(positive) if positive else None
    average_loss = gross_loss / len(negative) if negative else None
    return {
        "source": "mt5_history_deals",
        "currency": str(account["currency"]),
        "history_start": first_timestamp,
        "updated_at": end.isoformat(),
        "initial_capital": max(0.0, initial_capital),
        "equity_points": curve,
        "metrics": {
            "realized_pnl": round(sum(closed_pnls), 8),
            "win_rate": round(len(positive) / len(closed_pnls) * 100, 8)
            if closed_pnls else None,
            "max_drawdown": round(max_drawdown, 8) if len(curve) > 1 else None,
            "profit_factor": round(gross_profit / gross_loss, 8)
            if gross_loss > 0 else (None if gross_profit > 0 or not closed_pnls else 0.0),
            "sharpe": round(mean_return / deviation * math.sqrt(252), 8)
            if len(daily_returns) >= 30 and deviation > 0 else None,
            "annualized_return": round(annualized_return, 8)
            if annualized_return is not None else None,
            "calmar": round(annualized_return / (max_drawdown / 100), 8)
            if annualized_return is not None and max_drawdown > 0 else None,
            "realized_rr": round(average_win / average_loss, 8)
            if average_win is not None and average_loss else None,
            "expectancy": round(sum(closed_pnls) / len(closed_pnls), 8)
            if closed_pnls else None,
            "closed_trades": len(closed_pnls),
            "open_trades": len(current_positions),
            "daily_observations": len(daily_returns),
        },
    }


def read_initial_config():
    raw = sys.stdin.readline()
    if not raw:
        raise RuntimeError("No bridge client settings were provided")
    return json.loads(raw)


def configured_bridge_url(config):
    bridge_url = config.get("bridgeUrl") or BRIDGE_URL
    parsed = urlsplit(bridge_url)
    if parsed.scheme != "wss" or not parsed.hostname:
        raise ValueError("Bridge URL must be a secure wss:// endpoint")
    return bridge_url


def verify_bridge_dependencies():
    versions = {}
    for module_name in ("MetaTrader5", "websockets"):
        try:
            module = importlib.import_module(module_name)
        except ImportError as error:
            raise RuntimeError(
                f"Required Python module '{module_name}' is missing from "
                f"{sys.executable} (Python {sys.version.split()[0]}). "
                "Click Install dependencies and wait for verification to finish. "
                f"Import error: {type(error).__name__}: {error}"
            ) from error
        versions[module_name] = str(getattr(module, "__version__", "unknown"))

    emit(
        "runtime_diagnostics",
        python=sys.executable,
        python_version=sys.version.split()[0],
        dependencies=versions,
    )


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


async def read_commands(stop_event, control_state, mt5, account):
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
            blocked_day = control_state.get("blocked_day")
            today = datetime.now().astimezone().date().isoformat()
            if enabled and blocked_day == today:
                control_state["auto_trading"] = False
                emit("auto_trading", enabled=False, blocked=control_state.get("blocked"))
                continue
            if blocked_day and blocked_day != today:
                control_state["blocked"] = None
                control_state["blocked_day"] = None
            if enabled:
                try:
                    current_account = verify_bound_account(mt5, account)
                except RuntimeError as error:
                    control_state["auto_trading"] = False
                    control_state["blocked"] = str(error)
                    emit("error", message=control_state["blocked"])
                    stop_event.set()
                    return
                if not current_account["is_demo"]:
                    control_state["auto_trading"] = False
                    control_state["live_confirmed"] = False
                    control_state["blocked"] = "Live trading is disabled; bridge execution is demo-only"
                    emit("auto_trading", enabled=False, blocked=control_state["blocked"])
                    continue
                control_state["live_confirmed"] = False
            control_state["auto_trading"] = enabled
            if not enabled:
                if control_state.get("blocked_day") != datetime.now().astimezone().date().isoformat():
                    control_state["blocked"] = None
                    control_state["blocked_day"] = None
            emit("auto_trading", enabled=enabled, blocked=control_state.get("blocked"))


def make_auth(config, account):
    return {
        "type": "auth",
        "timestamp": utc_now(),
        "username": "",
        "password_hash": "",
        "license": config["license"],
        "mt5_account": account["login"],
        "mt5_server": account["server"],
        "hw_fingerprint": machine_fingerprint(),
        "balance": account["balance"],
        "equity": account["equity"],
        "currency": account["currency"],
        "leverage": account["leverage"],
        "margin_free": account["margin_free"],
        "max_concurrent_positions": LOCAL_MAX_POSITIONS,
        "requested_tier": "",
    }


def make_client_heartbeat(account, control_state, configured):
    return {
        "type": "client_heartbeat",
        "client_ts": utc_now(),
        "mt5_connected": bool(account["connected"]),
        "auto_trading": bool(control_state["auto_trading"]),
        "auto_trading_blocked": control_state.get("blocked"),
        "configured": bool(configured),
        "mt5_account": account["login"],
        "mt5_server": account["server"],
        "currency": account["currency"],
        "balance": account["balance"],
        "equity": account["equity"],
        "margin_free": account["margin_free"],
        "margin_level": account["margin_level"],
        "open_positions": account["open_positions"],
        "trade_allowed": account["trade_allowed"],
        "is_demo": account["is_demo"],
    }


async def send_json(websocket, message):
    await websocket.send(json.dumps(message, separators=(",", ":")))


def verify_bound_account(mt5, account):
    current = account_snapshot(mt5)
    if current["login"] != account["login"] or current["server"] != account["server"]:
        raise RuntimeError("MT5 account changed while the bridge was connected; disconnecting")
    if current["is_demo"] != account["is_demo"]:
        raise RuntimeError("MT5 account type changed while the bridge was connected; disconnecting")
    return current


class ClientState:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS processed ("
            "signal_id TEXT PRIMARY KEY, status TEXT NOT NULL, ticket INTEGER, "
            "price REAL, reason TEXT, volume REAL, new_sl REAL)"
        )
        columns = {
            str(row[1])
            for row in self.connection.execute("PRAGMA table_info(processed)")
        }
        if "volume" not in columns:
            self.connection.execute("ALTER TABLE processed ADD COLUMN volume REAL")
        if "new_sl" not in columns:
            self.connection.execute("ALTER TABLE processed ADD COLUMN new_sl REAL")
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS mirrored_positions ("
            "master_ticket TEXT PRIMARY KEY, client_ticket INTEGER NOT NULL, "
            "symbol TEXT NOT NULL, tag TEXT NOT NULL, "
            "position_id INTEGER, action TEXT NOT NULL DEFAULT '')"
        )
        position_columns = {
            str(row[1])
            for row in self.connection.execute("PRAGMA table_info(mirrored_positions)")
        }
        if "position_id" not in position_columns:
            self.connection.execute(
                "ALTER TABLE mirrored_positions ADD COLUMN position_id INTEGER"
            )
        if "action" not in position_columns:
            self.connection.execute(
                "ALTER TABLE mirrored_positions ADD COLUMN action TEXT NOT NULL DEFAULT ''"
            )
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS exit_outbox ("
            "event_id TEXT PRIMARY KEY, payload_json TEXT NOT NULL)"
        )
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS exit_scan_state ("
            "account_key TEXT PRIMARY KEY, scanned_through TEXT NOT NULL)"
        )
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS daily_equity ("
            "account_key TEXT PRIMARY KEY, day TEXT NOT NULL, starting_equity REAL NOT NULL)"
        )
        self.connection.commit()

    def get_ack(self, signal_id):
        row = self.connection.execute(
            "SELECT status, ticket, price, reason, volume, new_sl "
            "FROM processed WHERE signal_id = ?",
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

    def save_ack(
        self,
        signal_id,
        status,
        ticket=None,
        price=None,
        reason=None,
        volume=None,
        new_sl=None,
    ):
        self.connection.execute(
            "INSERT INTO processed "
            "(signal_id, status, ticket, price, reason, volume, new_sl) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(signal_id) DO UPDATE SET "
            "status=excluded.status, ticket=excluded.ticket, price=excluded.price, "
            "reason=excluded.reason, volume=excluded.volume, new_sl=excluded.new_sl",
            (signal_id, status, ticket, price, reason, volume, new_sl),
        )
        self.connection.commit()

    def save_position(
        self, master_ticket, client_ticket, symbol, tag, *, position_id=None, action=""
    ):
        self.connection.execute(
            "INSERT INTO mirrored_positions "
            "(master_ticket, client_ticket, symbol, tag, position_id, action) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(master_ticket) DO UPDATE SET "
            "client_ticket=excluded.client_ticket, symbol=excluded.symbol, tag=excluded.tag, "
            "position_id=excluded.position_id, action=excluded.action",
            (
                master_ticket,
                client_ticket,
                symbol,
                tag,
                int(position_id) if position_id else int(client_ticket),
                action,
            ),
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

    def get_mirrored_positions(self):
        return self.connection.execute(
            "SELECT master_ticket, client_ticket, position_id, symbol, tag, action "
            "FROM mirrored_positions"
        ).fetchall()

    def queue_exit_event(self, event):
        cursor = self.connection.execute(
            "INSERT OR IGNORE INTO exit_outbox (event_id, payload_json) VALUES (?, ?)",
            (event["id"], json.dumps(event, separators=(",", ":"))),
        )
        self.connection.commit()
        return cursor.rowcount == 1

    def pending_exit_events(self):
        rows = self.connection.execute(
            "SELECT payload_json FROM exit_outbox ORDER BY rowid"
        ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def acknowledge_exit_event(self, event_id):
        self.connection.execute(
            "DELETE FROM exit_outbox WHERE event_id = ?",
            (event_id,),
        )
        self.connection.commit()

    def exit_scan_start(self, account_key, fallback):
        row = self.connection.execute(
            "SELECT scanned_through FROM exit_scan_state WHERE account_key = ?",
            (account_key,),
        ).fetchone()
        if row is None:
            return fallback
        return datetime.fromisoformat(row[0])

    def advance_exit_scan(self, account_key, scanned_through):
        self.connection.execute(
            "INSERT INTO exit_scan_state (account_key, scanned_through) VALUES (?, ?) "
            "ON CONFLICT(account_key) DO UPDATE SET scanned_through=excluded.scanned_through",
            (account_key, scanned_through.isoformat()),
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


def enforce_daily_loss_stop(state, account, equity, control_state, daily_stop_pct):
    today = datetime.now().astimezone().date().isoformat()
    if (
        not math.isfinite(daily_stop_pct)
        or daily_stop_pct < 0
        or daily_stop_pct > LOCAL_MAX_DAILY_LOSS_STOP_PCT
    ):
        control_state["auto_trading"] = False
        control_state["blocked"] = "invalid daily equity or risk-limit data; refusing new trades"
        control_state["blocked_day"] = today
        emit("auto_trading", enabled=False, blocked=control_state["blocked"])
        return True

    if daily_stop_pct == 0:
        if (control_state.get("blocked_day") == today and
                str(control_state.get("blocked") or "").startswith("daily equity loss stop reached")):
            control_state["blocked"] = None
            control_state["blocked_day"] = None
            emit("auto_trading", enabled=control_state["auto_trading"], blocked=None)
        return False

    daily_start = state.get_daily_start(account, equity)
    if (
        not math.isfinite(daily_start)
        or daily_start <= 0
        or not math.isfinite(equity)
        or equity <= 0
    ):
        control_state["auto_trading"] = False
        control_state["blocked"] = "invalid daily equity or risk-limit data; refusing new trades"
        control_state["blocked_day"] = today
        emit("auto_trading", enabled=False, blocked=control_state["blocked"])
        return True

    daily_loss_pct = max(0.0, (daily_start - equity) / daily_start * 100)

    if control_state.get("blocked_day") and control_state["blocked_day"] != today:
        control_state["blocked"] = None
        control_state["blocked_day"] = None
    if daily_loss_pct >= daily_stop_pct:
        was_blocked_today = control_state.get("blocked_day") == today
        control_state["auto_trading"] = False
        control_state["blocked"] = f"daily equity loss stop reached ({daily_loss_pct:.2f}%)"
        control_state["blocked_day"] = today
        if not was_blocked_today:
            emit("auto_trading", enabled=False, blocked=control_state["blocked"])
        return True
    return False


def master_ticket_from_signal(message):
    master_ticket = message.get("master_ticket")
    if master_ticket is not None:
        if isinstance(master_ticket, bool):
            raise ValueError("signal contains an invalid master position ticket")
        try:
            ticket = int(master_ticket)
        except (TypeError, ValueError):
            raise ValueError("signal contains an invalid master position ticket")
        if ticket <= 0:
            raise ValueError("signal contains an invalid master position ticket")
        return str(ticket)

    parts = str(message.get("id", "")).split(":")
    if len(parts) != 3 or parts[0] != "master" or not parts[1].isdigit():
        raise ValueError("signal id does not contain a valid master ticket")
    return parts[1]


def collect_mirrored_exit_events(mt5, state, account, now=None):
    """Queue history exits for positions previously opened by this bridge."""
    mirrored_positions = state.get_mirrored_positions()
    if not mirrored_positions:
        return 0

    end = now or datetime.now(timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    retention_start = end - timedelta(days=EXIT_EVENT_HISTORY_DAYS)
    account_key = f"{account['login']}:{account['server']}"
    start = state.exit_scan_start(account_key, retention_start)
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    start = max(retention_start, start - timedelta(minutes=5))

    deals = mt5.history_deals_get(start, end)
    if deals is None:
        raise RuntimeError(f"MT5 history_deals_get failed: {mt5.last_error()}")

    by_position_id = {}
    for master_ticket, client_ticket, position_id, symbol, tag, action in mirrored_positions:
        resolved_position_id = int(position_id or client_ticket)
        by_position_id[resolved_position_id] = (
            str(master_ticket),
            int(client_ticket),
            str(symbol),
            str(action or ""),
        )

    exit_entries = {
        getattr(mt5, "DEAL_ENTRY_OUT", 1),
        getattr(mt5, "DEAL_ENTRY_OUT_BY", 3),
        getattr(mt5, "DEAL_ENTRY_INOUT", 2),
    }
    deal_buy = getattr(mt5, "DEAL_TYPE_BUY", 0)
    deal_sell = getattr(mt5, "DEAL_TYPE_SELL", 1)
    queued = 0
    for deal in sorted(
        deals,
        key=lambda item: (
            int(getattr(item, "time_msc", 0) or 0),
            int(getattr(item, "ticket", 0) or 0),
        ),
    ):
        position_id = _deal_position_id(deal)
        mapping = by_position_id.get(position_id)
        if (
            mapping is None
            or getattr(deal, "entry", None) not in exit_entries
            or getattr(deal, "type", None) not in (deal_buy, deal_sell)
        ):
            continue
        master_ticket, client_ticket, fallback_symbol, mapped_action = mapping
        deal_ticket = int(getattr(deal, "ticket", 0) or 0)
        volume = float(getattr(deal, "volume", 0) or 0)
        price = float(getattr(deal, "price", 0) or 0)
        if (
            deal_ticket <= 0
            or not math.isfinite(volume)
            or volume <= 0
            or not math.isfinite(price)
            or price <= 0
        ):
            raise RuntimeError(f"MT5 returned invalid values for exit deal {deal_ticket}")
        profit = float(getattr(deal, "profit", 0) or 0)
        commission = float(getattr(deal, "commission", 0) or 0)
        swap = float(getattr(deal, "swap", 0) or 0)
        if not all(math.isfinite(value) for value in (profit, commission, swap)):
            raise RuntimeError(f"MT5 returned non-finite values for exit deal {deal_ticket}")
        action = mapped_action or ("SELL" if getattr(deal, "type") == deal_buy else "BUY")
        reason_value = getattr(deal, "reason", None)
        reason = "unknown"
        for field_name, label in (
            ("DEAL_REASON_SL", "stop_loss"),
            ("DEAL_REASON_TP", "take_profit"),
            ("DEAL_REASON_SO", "stop_out"),
            ("DEAL_REASON_EXPERT", "expert"),
            ("DEAL_REASON_CLIENT", "manual"),
            ("DEAL_REASON_MOBILE", "manual_mobile"),
            ("DEAL_REASON_WEB", "manual_web"),
        ):
            if hasattr(mt5, field_name) and reason_value == getattr(mt5, field_name):
                reason = label
                break

        event = {
            "type": "trade_exit",
            "id": f"client-exit:{account['login']}:{deal_ticket}",
            "master_ticket": int(master_ticket),
            "ticket": client_ticket,
            "symbol": str(getattr(deal, "symbol", "") or fallback_symbol),
            "action": action,
            "volume": volume,
            "price": price,
            "profit": profit,
            "commission": commission,
            "swap": swap,
            "reason": reason,
            "occurred_at": _deal_timestamp(deal),
        }
        if state.queue_exit_event(event):
            queued += 1

    state.advance_exit_scan(account_key, end)
    return queued


def position_tag(master_ticket):
    return "GX" + hashlib.sha256(master_ticket.encode("utf-8")).hexdigest()[:10]


async def send_ack(
    websocket,
    state,
    signal_id,
    status,
    *,
    ticket=None,
    price=None,
    volume=None,
    new_sl=None,
    reason=None,
):
    state.save_ack(
        signal_id, status, ticket, price, reason, volume=volume, new_sl=new_sl
    )
    emit(
        "ack", id=signal_id, status=status, ticket=ticket, price=price,
        volume=volume, new_sl=new_sl, reason=reason,
    )
    await send_json(websocket, {
        "type": "ack",
        "timestamp": utc_now(),
        "id": signal_id,
        "status": status,
        "ticket": ticket,
        "price": price,
        "volume": volume,
        "new_sl": new_sl,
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
                "status": previous[0], "ticket": previous[1], "price": previous[2],
                "reason": previous[3],
                "volume": previous[4] if len(previous) > 4 else None,
                "new_sl": previous[5] if len(previous) > 5 else None,
            })
        else:
            await send_json(websocket, {
                "type": "ack", "timestamp": utc_now(), "id": signal_id,
                "status": "rejected", "reason": "duplicate_or_unresolved_signal",
            })
        return

    volume = None
    try:
        master_ticket = master_ticket_from_signal(message)
        symbol = str(message.get("symbol", ""))
        action = str(message.get("action", ""))
        if not control_state["auto_trading"]:
            raise ValueError("automatic trading is off")
        current_account = verify_bound_account(mt5, account)
        if not current_account["is_demo"]:
            control_state["auto_trading"] = False
            control_state["live_confirmed"] = False
            control_state["blocked"] = "Live trading is disabled; bridge execution is demo-only"
            emit("auto_trading", enabled=False, blocked=control_state["blocked"])
            raise ValueError(control_state["blocked"])
        if not current_account["trade_allowed"]:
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

        if enforce_daily_loss_stop(
            state,
            account,
            current_account["equity"],
            control_state,
            float(config_state.get(
                "daily_loss_stop_pct",
                bridge_config["riskLimits"]["dailyLossStopPct"],
            )),
        ):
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
            requested_risk,
            min(
                float(config_state.get(
                    "risk_per_trade_pct",
                    bridge_config["riskLimits"]["maxRiskPerTradePct"],
                )),
                LOCAL_MAX_RISK_PER_TRADE_PCT,
            ),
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
            position_id = (
                int(getattr(matching[0], "identifier", 0) or matching[0].ticket)
                if len(matching) == 1
                else client_ticket
            )
            state.save_position(
                master_ticket,
                client_ticket,
                symbol,
                tag,
                position_id=position_id,
                action=action,
            )
        emit(
            "trade_executed",
            signalId=signal_id,
            symbol=symbol,
            action=action,
            volume=volume,
            riskPct=applied_risk,
            ticket=client_ticket,
        )
        await send_ack(
            websocket,
            state,
            signal_id,
            "filled",
            ticket=client_ticket,
            price=float(getattr(result, "price", entry)),
            volume=volume,
        )
    except Exception as error:
        await send_ack(
            websocket, state, signal_id, "rejected",
            volume=volume, reason=str(error),
        )


async def execute_position_command(websocket, mt5, state, account, message, kind, control_state):
    signal_id = str(message.get("id", ""))
    if not signal_id or not state.reserve_signal(signal_id):
        previous = state.get_ack(signal_id)
        if previous and previous[0] != "processing":
            await send_json(websocket, {
                "type": "ack", "timestamp": utc_now(), "id": signal_id,
                "status": previous[0], "ticket": previous[1], "price": previous[2],
                "reason": previous[3],
                "volume": previous[4] if len(previous) > 4 else None,
                "new_sl": previous[5] if len(previous) > 5 else None,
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
        current_account = verify_bound_account(mt5, account)
        if not current_account["is_demo"]:
            raise ValueError("Live position management is disabled; bridge execution is demo-only")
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
        await send_ack(
            websocket,
            state,
            signal_id,
            "closed" if kind == "close" else "filled",
            ticket=int(position.ticket),
            price=float(getattr(result, "price", 0) or 0),
            volume=float(position.volume) if kind == "close" else None,
            new_sl=new_sl if kind == "sl_move" else None,
        )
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
        try:
            risk_per_trade_pct = float(message.get(
                "risk_per_trade_pct",
                bridge_config["riskLimits"]["maxRiskPerTradePct"],
            ))
            server_daily_loss_stop_pct = float(message.get(
                "daily_loss_stop_pct",
                bridge_config["riskLimits"]["dailyLossStopPct"],
            ))
            daily_loss_stop_override_pct = bridge_config.get("dailyLossStopOverridePct")
            daily_loss_stop_pct = (
                server_daily_loss_stop_pct
                if daily_loss_stop_override_pct is None
                else float(daily_loss_stop_override_pct)
            )
        except (TypeError, ValueError):
            risk_per_trade_pct = 0.0
            server_daily_loss_stop_pct = 0.0
            daily_loss_stop_pct = 0.0
        if (
            not math.isfinite(risk_per_trade_pct)
            or not math.isfinite(server_daily_loss_stop_pct)
            or not math.isfinite(daily_loss_stop_pct)
            or risk_per_trade_pct <= 0
            or risk_per_trade_pct > LOCAL_MAX_RISK_PER_TRADE_PCT
            or server_daily_loss_stop_pct <= 0
            or server_daily_loss_stop_pct > LOCAL_MAX_DAILY_LOSS_STOP_PCT
            or daily_loss_stop_pct < 0
            or daily_loss_stop_pct > LOCAL_MAX_DAILY_LOSS_STOP_PCT
        ):
            config_state["configured"] = False
            emit("error", message="Bridge sent invalid risk limits; refusing new trades")
            return False
        config_state["risk_per_trade_pct"] = risk_per_trade_pct
        config_state["daily_loss_stop_pct"] = daily_loss_stop_pct
        config_state["max_positions"] = min(
            LOCAL_MAX_POSITIONS,
            max(0, int(message.get("max_positions", 0))),
        )
        config_state["max_per_symbol"] = max(0, int(message.get("max_per_symbol", 0)))
        config_state["configured"] = True
        enforce_daily_loss_stop(
            state,
            account,
            float(account["equity"]),
            control_state,
            daily_loss_stop_pct,
        )
        emit(
            "auto_trading",
            enabled=control_state["auto_trading"],
            blocked=control_state.get("blocked"),
        )
        emit(
            "configured",
            symbols=sorted(config_state["symbols"]),
            max_positions=config_state["max_positions"],
            max_per_symbol=config_state["max_per_symbol"],
            riskPerTradeCapPct=risk_per_trade_pct,
            dailyLossStopPct=daily_loss_stop_pct,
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
        await execute_position_command(websocket, mt5, state, account, message, kind, control_state)
        return False
    if kind == "error":
        emit("auth_error", message=str(message.get("msg", "Bridge rejected authentication")))
        return True
    if kind == "shutdown":
        emit("disconnected", message=str(message.get("reason", "Server requested shutdown")))
        return True
    if kind == "heartbeat":
        emit("heartbeat")
    if kind == "trade_exit_ack":
        state.acknowledge_exit_event(str(message.get("id", "")))
        emit("trade_exit_recorded", id=str(message.get("id", "")))
    return False


async def connect_loop(config, mt5, account, stop_event, control_state, state):
    import websockets

    bridge_url = configured_bridge_url(config)
    config_state = {
        "symbols": set(),
        "max_positions": 0,
        "max_per_symbol": 0,
        "risk_per_trade_pct": float(config["riskLimits"]["maxRiskPerTradePct"]),
        "daily_loss_stop_pct": float(config["riskLimits"]["dailyLossStopPct"]),
        "heartbeat_interval": 30,
        "configured": False,
    }
    retry_delay = 2
    last_analytics_sync = time.monotonic()
    while not stop_event.is_set():
        try:
            emit("connecting", bridge_url=bridge_url, execution_mode="manual opt-in")
            async with websockets.connect(
                bridge_url,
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
                        if config_state["configured"]:
                            enforce_daily_loss_stop(
                                state,
                                account,
                                latest_account["equity"],
                                control_state,
                                config_state["daily_loss_stop_pct"],
                            )
                        emit("mt5_account", **latest_account)
                        await send_json(
                            websocket,
                            make_client_heartbeat(
                                latest_account,
                                control_state,
                                config_state["configured"],
                            ),
                        )
                        try:
                            queued_exits = collect_mirrored_exit_events(
                                mt5, state, latest_account
                            )
                            if queued_exits:
                                emit("trade_exit_events_queued", count=queued_exits)
                        except Exception as error:
                            emit(
                                "trade_exit_scan_error",
                                message=f"{type(error).__name__}: {error}",
                            )
                        for exit_event in state.pending_exit_events():
                            await send_json(websocket, exit_event)
                        last_account_check = now
                    if now - last_analytics_sync >= CLIENT_ANALYTICS_INTERVAL:
                        try:
                            emit(
                                "client_analytics",
                                analytics=build_client_analytics(mt5, latest_account),
                            )
                        except Exception as error:
                            emit(
                                "client_analytics_error",
                                message=f"{type(error).__name__}: {error}",
                            )
                        last_analytics_sync = now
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
            if "account type changed while the bridge was connected" in str(error):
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
    if mode not in {"probe", "bridge", "dry-run"}:
        raise ValueError(f"Unsupported execution mode: {mode}")

    verify_bridge_dependencies()
    if mode == "probe":
        await probe(config)
        return 0

    required = ("license",)
    missing = [key for key in required if not config.get(key)]
    if missing:
        raise RuntimeError(f"Missing saved bridge settings: {', '.join(missing)}")

    import MetaTrader5 as mt5

    path = mt5_initialize(mt5, config.get("mt5Path", ""))
    stop_event = asyncio.Event()
    control_state = {
        "auto_trading": False,
        "live_confirmed": False,
        "blocked": None,
        "blocked_day": None,
    }
    state = ClientState(config["statePath"])
    control_task = None
    try:
        account = account_snapshot(mt5)
        control_task = asyncio.create_task(read_commands(stop_event, control_state, mt5, account))
        daily_loss_stop_override_pct = config.get("dailyLossStopOverridePct")
        if daily_loss_stop_override_pct is not None:
            if isinstance(daily_loss_stop_override_pct, bool):
                raise ValueError("Daily loss stop override must be a percentage or null")
            try:
                daily_loss_stop_override_pct = float(daily_loss_stop_override_pct)
            except (TypeError, ValueError) as error:
                raise ValueError("Daily loss stop override must be a percentage or null") from error
            if (
                not math.isfinite(daily_loss_stop_override_pct)
                or daily_loss_stop_override_pct < 0
                or daily_loss_stop_override_pct > LOCAL_MAX_DAILY_LOSS_STOP_PCT
            ):
                raise ValueError("Daily loss stop override must be between 0 and 20 percent")
            enforce_daily_loss_stop(
                state,
                account,
                account["equity"],
                control_state,
                daily_loss_stop_override_pct,
            )
        emit("mt5_account", **account, terminal_path=path)
        try:
            emit("client_analytics", analytics=build_client_analytics(mt5, account))
        except Exception as error:
            emit("client_analytics_error", message=f"{type(error).__name__}: {error}")
        await connect_loop(config, mt5, account, stop_event, control_state, state)
    finally:
        stop_event.set()
        if control_task is not None:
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

import MetaTrader5 as mt5
import time
import sys
import os
import json
from datetime import datetime
from pathlib import Path
from collections import defaultdict
from rich.console import Console, Group
from rich.table import Table
from rich.panel import Panel
from rich.layout import Layout
from rich.live import Live
from rich.text import Text
from rich.align import Align
from rich.prompt import Prompt, FloatPrompt, IntPrompt, Confirm
from rich import box

console = Console()


# =================================================
# MT5 TERMINAL OVERRIDE (set from CLI --terminal)
# =================================================
MT5_TERMINAL_PATH: str | None = None


# =================================================
# DEFAULT CONFIGURATION
# =================================================
CONFIG = {
    "TARGET_PROFIT_PERCENT": 1.0,
    "MAX_DRAWDOWN_PERCENT": 10.0,
    "REVERSE_LOSS_PERCENT": 25.0,
    "REVERSE_TP_PERCENT": 25.0,
    "ENABLE_REVERSE": True,
    "CHECK_INTERVAL_SECONDS": 2,
    "MAX_SLIPPAGE_POINTS": 30,
    "CLOSE_AFTER_TARGET": False,
    "SHOW_DIAGNOSTICS": True,
    "ENABLE_BREAKEVEN": True,
    "BREAKEVEN_TRIGGER_PCT": 10.0,
    "BREAKEVEN_OFFSET_POINTS": 2,
    "ENABLE_PROFIT_LOCK": True,
    "PROFIT_LOCK_STEP_PCT": 25.0,
    "PROFIT_LOCK_KEEP_PCT": 50.0,
    "ANALYTICS_FILE": "mm_analytics.json",
    "ML_FEATURES_FILE": "mm_ml_features.jsonl",
    "ML_CAPTURE_AT_ENTRY": True,
    "ML_CAPTURE_AT_EXIT": True,
    "ML_SNAPSHOT_LEVELS": 3,
    "SYMBOL_PROFIT_LOCKS": {},
    "SYMBOL_REVERSE_THRESHOLDS": {},
    "SYMBOL_LOSS_LOCKS": {},
    "POSITION_SL_PERCENT": 0.0,
    "SYMBOL_POSITION_SL_PERCENT": {},
}

CONFIG_SCHEMA = {
    "TARGET_PROFIT_PERCENT": float,
    "MAX_DRAWDOWN_PERCENT": float,
    "REVERSE_LOSS_PERCENT": float,
    "REVERSE_TP_PERCENT": float,
    "ENABLE_REVERSE": bool,
    "CHECK_INTERVAL_SECONDS": int,
    "MAX_SLIPPAGE_POINTS": int,
    "CLOSE_AFTER_TARGET": bool,
    "SHOW_DIAGNOSTICS": bool,
    "ENABLE_BREAKEVEN": bool,
    "BREAKEVEN_TRIGGER_PCT": float,
    "BREAKEVEN_OFFSET_POINTS": int,
    "ENABLE_PROFIT_LOCK": bool,
    "PROFIT_LOCK_STEP_PCT": float,
    "PROFIT_LOCK_KEEP_PCT": float,
    "ANALYTICS_FILE": str,
    "ML_FEATURES_FILE": str,
    "ML_CAPTURE_AT_ENTRY": bool,
    "ML_CAPTURE_AT_EXIT": bool,
    "ML_SNAPSHOT_LEVELS": int,
    "SYMBOL_PROFIT_LOCKS": dict,
    "SYMBOL_REVERSE_THRESHOLDS": dict,
    "SYMBOL_LOSS_LOCKS": dict,
    "POSITION_SL_PERCENT": float,
    "SYMBOL_POSITION_SL_PERCENT": dict,
}

REVERSE_COMMENT = "REVERSED"
DEFAULT_CONFIG_FILENAME = "mm_config.json"


# =================================================
# GLOBAL STATE
# =================================================
STATE = {
    "status": "Initializing...",
    "last_action": "—",
    "last_action_time": "—",
    "positions": [],
    "account": None,
    "total_pnl": 0.0,
    "target_amount": 0.0,
    "start_time": datetime.now(),
    "log": [],
    "peak_equity": 0.0,
    "starting_balance": 0.0,
    "current_dd_pct": 0.0,
    "current_dd_abs": 0.0,
    "wins": 0,
    "losses": 0,
    "reversed_tickets": set(),
    "reversed_count": 0,
    "known_tickets": set(),
    "captured_entries": set(),
    "config_source": None,
    "reverse_magics": set(),
    "locked_symbols_this_session": defaultdict(int),
    "loss_locked_symbols_this_session": defaultdict(int),
}


# =================================================
# MT5 INITIALISATION
# =================================================
def mt5_init(login=None, password=None, server=None) -> bool:
    if MT5_TERMINAL_PATH:
        if not os.path.exists(MT5_TERMINAL_PATH):
            console.print(f"[bold red]✖ Terminal path not found:[/] {MT5_TERMINAL_PATH}")
            return False
        if not os.path.isfile(MT5_TERMINAL_PATH):
            console.print(f"[bold red]✖ Terminal path is not a file:[/] {MT5_TERMINAL_PATH}")
            return False
        console.print(f"[dim]Binding MT5 to:[/] {MT5_TERMINAL_PATH}")
        try:
            ok = mt5.initialize(MT5_TERMINAL_PATH)
        except Exception as e:
            console.print(f"[bold red]✖ mt5.initialize() raised:[/] {e}")
            return False
    else:
        console.print("[dim]Binding MT5 to default terminal[/]")
        try:
            ok = mt5.initialize()
        except Exception as e:
            console.print(f"[bold red]✖ mt5.initialize() raised:[/] {e}")
            return False

    if not ok:
        console.print(f"[bold red]✖ MT5 initialize() failed:[/] {mt5.last_error()}")
        return False

    ti = mt5.terminal_info()
    if ti is None:
        console.print("[bold red]✖ terminal_info() returned None[/]")
        mt5.shutdown()
        return False

    console.print(f"[dim]Terminal path:[/]      {ti.path}")
    console.print(f"[dim]Terminal build:[/]     {ti.build}")
    console.print(f"[dim]Connected:[/]          {ti.connected}")
    console.print(f"[dim]Trade allowed:[/]      {ti.trade_allowed}")
    console.print(f"[dim]TradeAPI disabled:[/]  {ti.tradeapi_disabled}")

    if MT5_TERMINAL_PATH:
        req_dir = os.path.normcase(os.path.normpath(os.path.dirname(MT5_TERMINAL_PATH)))
        got_dir = os.path.normcase(os.path.normpath(ti.path or ""))
        if req_dir != got_dir:
            console.print("[bold red]✖ Attached to the WRONG terminal![/]")
            console.print(f"[dim]   Requested:[/] {req_dir}")
            console.print(f"[dim]   Actual:[/]    {got_dir}")
            console.print("[dim]   Fix: close other MT5 terminals, launch the intended "
                          "one first (optionally with /portable), then re-run.[/]")
            mt5.shutdown()
            return False
        console.print("[bright_green]✔ Attached to the requested terminal.[/]")

    if not ti.trade_allowed:
        console.print("[bold red]✖ ALGO TRADING IS DISABLED in this terminal.[/]")
        console.print("[dim]   Enable via toolbar 'Algo Trading' + Tools → Options → "
                      "Expert Advisors → Allow Algo Trading[/]")
        mt5.shutdown()
        return False

    if ti.tradeapi_disabled:
        console.print("[bold red]✖ Trade API is disabled at the terminal level.[/]")
        console.print("[dim]   Tools → Options → Expert Advisors → uncheck "
                      "'Disable automatic trading via Python API'[/]")
        mt5.shutdown()
        return False

    if login and password and server:
        if not mt5.login(login, password, server):
            console.print(f"[yellow]⚠ MT5 login failed:[/] {mt5.last_error()}")
            console.print("[dim]   Continuing with whatever account the terminal is on...[/]")

    acc = mt5.account_info()
    if acc is None:
        console.print("[bold red]✖ No MT5 account — open the terminal and log in.[/]")
        mt5.shutdown()
        return False

    console.print(f"[bold green]✔ MT5 connected:[/] {acc.name} #{acc.login} "
                  f"({acc.server}) balance={acc.balance} {acc.currency}")
    return True


# =================================================
# CONFIG FILE MANAGEMENT
# =================================================
def load_config_file(path):
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Config file not found: {path}")

    with p.open("r", encoding="utf-8") as f:
        data = json.load(f)

    loaded = {}
    for key, caster in CONFIG_SCHEMA.items():
        if key in data:
            try:
                if caster is dict:
                    loaded[key] = dict(data[key]) if isinstance(data[key], dict) else {}
                else:
                    loaded[key] = caster(data[key])
            except (ValueError, TypeError):
                console.print(f"[yellow]⚠ Invalid value for {key}, using default.[/]")
                loaded[key] = CONFIG[key]
        else:
            loaded[key] = CONFIG[key]
    return loaded, str(p.resolve())


def save_config_file(path, cfg):
    out = {}
    for key in CONFIG_SCHEMA:
        out[key] = cfg.get(key, CONFIG[key])
    p = Path(path)
    with p.open("w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    return str(p.resolve())


def find_config_in_cwd():
    candidates = [
        Path.cwd() / DEFAULT_CONFIG_FILENAME,
        Path(__file__).resolve().parent / DEFAULT_CONFIG_FILENAME,
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return None


def resolve_config(cli_arg=None):
    if cli_arg:
        try:
            cfg, path = load_config_file(cli_arg)
            console.print(f"[bright_green]✔ Loaded config:[/] {path}")
            return cfg, path
        except Exception as e:
            console.print(f"[bold red]✖ Failed to load config '{cli_arg}':[/] {e}")
            sys.exit(1)

    found = find_config_in_cwd()
    if found:
        try:
            cfg, path = load_config_file(found)
            console.print(f"[bright_green]✔ Auto-detected config:[/] {path}")
            return cfg, path
        except Exception as e:
            console.print(f"[yellow]⚠ Config found but unreadable ({e}). Falling back to interactive.[/]")
            return None, None
    return None, None


def apply_config(cfg):
    CONFIG.update(cfg)


# =================================================
# POSITION CLASSIFICATION & THRESHOLDS
# =================================================
def is_reversed_position(pos):
    if pos.comment == REVERSE_COMMENT:
        return True
    return pos.magic in STATE.get("reverse_magics", set())


def split_positions(positions=None):
    if positions is None:
        positions = STATE["positions"]
    native, rev = [], []
    for p in positions:
        (rev if is_reversed_position(p) else native).append(p)
    return native, rev


def get_reverse_threshold_pct(symbol):
    overrides = CONFIG.get("SYMBOL_REVERSE_THRESHOLDS") or {}
    if symbol in overrides:
        try:
            return float(overrides[symbol])
        except (ValueError, TypeError):
            pass
    return CONFIG["REVERSE_LOSS_PERCENT"]


def get_position_sl_percent(symbol):
    """Per-symbol per-ticket SL %, falling back to global POSITION_SL_PERCENT."""
    overrides = CONFIG.get("SYMBOL_POSITION_SL_PERCENT") or {}
    if symbol in overrides:
        try:
            return float(overrides[symbol])
        except (ValueError, TypeError):
            pass
    return float(CONFIG.get("POSITION_SL_PERCENT", 0.0) or 0.0)


# =================================================
# TRADE ANALYTICS
# =================================================
ANALYTICS = {
    "session_start": None,
    "trades": [],
    "totals": {
        "wins": 0,
        "losses": 0,
        "gross_profit": 0.0,
        "gross_loss": 0.0,
        "net_pnl": 0.0,
        "reversed_trades": 0,
        "reversed_wins": 0,
        "breakeven_moves": 0,
        "profit_lock_moves": 0,
        "loss_lock_moves": 0,
        "ticket_sl_moves": 0,
    },
}


def _analytics_path():
    p = Path(CONFIG.get("ANALYTICS_FILE") or "mm_analytics.json")
    if not p.is_absolute():
        p = Path.cwd() / p
    return p


def load_analytics():
    p = _analytics_path()
    if not p.exists():
        ANALYTICS["session_start"] = datetime.now().isoformat()
        return
    try:
        with p.open("r", encoding="utf-8") as f:
            data = json.load(f)
        ANALYTICS["trades"] = data.get("trades", [])
        ANALYTICS["totals"] = {**ANALYTICS["totals"], **data.get("totals", {})}
        ANALYTICS["session_start"] = datetime.now().isoformat()
    except Exception as e:
        console.print(f"[yellow]⚠ Could not read analytics file ({e}); starting fresh.[/]")


def save_analytics():
    p = _analytics_path()
    try:
        payload = {
            "session_start": ANALYTICS["session_start"],
            "last_update": datetime.now().isoformat(),
            "totals": ANALYTICS["totals"],
            "trades": ANALYTICS["trades"][-500:],
        }
        with p.open("w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
    except Exception as e:
        console.print(f"[red]✖ Failed to save analytics: {e}[/]")


# =================================================
# ML FEATURE CAPTURE
# =================================================
def _ml_path():
    p = Path(CONFIG.get("ML_FEATURES_FILE") or "mm_ml_features.jsonl")
    if not p.is_absolute():
        p = Path.cwd() / p
    return p


def _safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


def snapshot_symbol(symbol):
    snap = {"symbol": symbol}
    info = mt5.symbol_info(symbol)
    tick = mt5.symbol_info_tick(symbol)
    if info is None or tick is None:
        return snap

    snap["digits"] = info.digits
    snap["point"] = info.point
    snap["contract_size"] = info.trade_contract_size
    snap["min_volume"] = info.volume_min
    snap["max_volume"] = info.volume_max
    snap["volume_step"] = info.volume_step
    snap["stops_level"] = info.trade_stops_level
    snap["freeze_level"] = info.trade_freeze_level
    snap["spread_points"] = round((tick.ask - tick.bid) / info.point, 1) if info.point else 0
    snap["bid"] = tick.bid
    snap["ask"] = tick.ask
    snap["mid"] = (tick.bid + tick.ask) / 2
    snap["tick_time"] = tick.time

    for tf, tf_name, count in [
        (mt5.TIMEFRAME_M1, "m1", 30),
        (mt5.TIMEFRAME_M5, "m5", 30),
        (mt5.TIMEFRAME_M15, "m15", 30),
        (mt5.TIMEFRAME_H1, "h1", 50),
        (mt5.TIMEFRAME_H4, "h4", 50),
        (mt5.TIMEFRAME_D1, "d1", 30),
    ]:
        rates = mt5.copy_rates_from_pos(symbol, tf, 0, count)
        if rates is None or len(rates) == 0:
            continue

        closes = [float(r["close"]) for r in rates]
        highs = [float(r["high"]) for r in rates]
        lows = [float(r["low"]) for r in rates]
        volumes = [float(r["tick_volume"]) for r in rates]

        snap[f"{tf_name}_last_close"] = closes[-1]
        snap[f"{tf_name}_last_open"] = float(rates[-1]["open"])
        snap[f"{tf_name}_last_high"] = highs[-1]
        snap[f"{tf_name}_last_low"] = lows[-1]
        snap[f"{tf_name}_range"] = highs[-1] - lows[-1]
        snap[f"{tf_name}_body"] = closes[-1] - float(rates[-1]["open"])
        snap[f"{tf_name}_volume"] = volumes[-1]

        if len(closes) >= 20:
            snap[f"{tf_name}_sma_20"] = sum(closes[-20:]) / 20
        if len(closes) >= 50:
            snap[f"{tf_name}_sma_50"] = sum(closes[-50:]) / 50

        if len(closes) >= 10:
            rets = [(closes[i] - closes[i - 1]) / closes[i - 1]
                    for i in range(1, len(closes)) if closes[i - 1] != 0]
            if rets:
                mean_r = sum(rets) / len(rets)
                var = sum((r - mean_r) ** 2 for r in rets) / len(rets)
                snap[f"{tf_name}_vol"] = var ** 0.5

        if len(rates) >= 15:
            trs = []
            for i in range(1, 15):
                h, l, pc = highs[-i], lows[-i], closes[-i - 1]
                trs.append(max(h - l, abs(h - pc), abs(l - pc)))
            snap[f"{tf_name}_atr_14"] = sum(trs) / len(trs)

    if "d1_last_high" in snap and "d1_last_low" in snap:
        mid = snap["mid"]
        snap["dist_to_day_high"] = snap["d1_last_high"] - mid
        snap["dist_to_day_low"] = mid - snap["d1_last_low"]

    utc_hour = datetime.utcnow().hour
    snap["session_asia"] = 0 <= utc_hour < 8
    snap["session_london"] = 7 <= utc_hour < 16
    snap["session_ny"] = 12 <= utc_hour < 21
    snap["session_overlap_london_ny"] = 12 <= utc_hour < 16

    return snap


def account_snapshot():
    acc = mt5.account_info()
    if acc is None:
        return {}

    positions = mt5.positions_get() or ()
    long_exposure = 0.0
    short_exposure = 0.0
    for p in positions:
        info = mt5.symbol_info(p.symbol)
        if info is None:
            continue
        cs = info.trade_contract_size or 1.0
        tick = mt5.symbol_info_tick(p.symbol)
        price = tick.bid if tick else p.price_open
        notional = p.volume * cs * price
        if p.type == mt5.ORDER_TYPE_BUY:
            long_exposure += notional
        else:
            short_exposure += notional

    equity = acc.equity or 1.0
    return {
        "balance": acc.balance,
        "equity": acc.equity,
        "margin": acc.margin,
        "margin_free": acc.margin_free,
        "margin_level": (acc.equity / acc.margin * 100) if acc.margin > 0 else 0.0,
        "profit_floating": acc.profit,
        "leverage": acc.leverage,
        "currency": acc.currency,
        "open_positions": len(positions),
        "long_exposure_notional": long_exposure,
        "short_exposure_notional": short_exposure,
        "net_exposure_notional": long_exposure - short_exposure,
        "gross_exposure_notional": long_exposure + short_exposure,
        "net_exposure_pct_equity": (long_exposure - short_exposure) / equity * 100,
        "gross_exposure_pct_equity": (long_exposure + short_exposure) / equity * 100,
    }


def strategy_state_snapshot():
    return {
        "target_profit_pct": CONFIG["TARGET_PROFIT_PERCENT"],
        "max_dd_pct": CONFIG["MAX_DRAWDOWN_PERCENT"],
        "reverse_loss_pct": CONFIG["REVERSE_LOSS_PERCENT"],
        "reverse_tp_pct": CONFIG["REVERSE_TP_PERCENT"],
        "breakeven_trigger_pct": CONFIG["BREAKEVEN_TRIGGER_PCT"],
        "breakeven_offset_pts": CONFIG["BREAKEVEN_OFFSET_POINTS"],
        "profit_lock_step_pct": CONFIG["PROFIT_LOCK_STEP_PCT"],
        "profit_lock_keep_pct": CONFIG["PROFIT_LOCK_KEEP_PCT"],
        "symbol_profit_locks": dict(CONFIG.get("SYMBOL_PROFIT_LOCKS") or {}),
        "symbol_reverse_thresholds": dict(CONFIG.get("SYMBOL_REVERSE_THRESHOLDS") or {}),
        "symbol_loss_locks": dict(CONFIG.get("SYMBOL_LOSS_LOCKS") or {}),
        "position_sl_percent": CONFIG.get("POSITION_SL_PERCENT", 0.0),
        "symbol_position_sl_percent": dict(CONFIG.get("SYMBOL_POSITION_SL_PERCENT") or {}),
        "session_target_amount": STATE["target_amount"],
        "session_peak_equity": STATE["peak_equity"],
        "session_start_balance": STATE["starting_balance"],
        "session_current_dd_pct": STATE["current_dd_pct"],
        "session_current_dd_abs": STATE["current_dd_abs"],
        "session_wins": STATE["wins"],
        "session_losses": STATE["losses"],
        "session_reversed_count": STATE["reversed_count"],
    }


def append_ml_row(row):
    if not row:
        return
    try:
        p = _ml_path()
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, default=str) + "\n")
    except Exception as e:
        console.print(f"[yellow]⚠ ML row write failed: {e}[/]")


def ml_entry_snapshot(pos):
    if not CONFIG["ML_CAPTURE_AT_ENTRY"]:
        return None
    info = mt5.symbol_info(pos.symbol)
    digits = info.digits if info else 5

    row = {
        "event": "entry",
        "ticket": pos.ticket,
        "timestamp": datetime.utcnow().isoformat(),
        "symbol": pos.symbol,
        "side": "BUY" if pos.type == mt5.ORDER_TYPE_BUY else "SELL",
        "volume": round(pos.volume, 4),
        "entry_price": round(pos.price_open, digits),
        "sl": round(pos.sl, digits) if pos.sl else 0.0,
        "tp": round(pos.tp, digits) if pos.tp else 0.0,
        "comment": pos.comment or "",
        "magic": pos.magic,
        "is_reversed": is_reversed_position(pos),
        "opened_at": datetime.fromtimestamp(pos.time).isoformat() if pos.time else None,
        "market": snapshot_symbol(pos.symbol),
        "account": account_snapshot(),
        "strategy": strategy_state_snapshot(),
    }
    append_ml_row(row)
    return row


def ml_exit_snapshot(trade_record, pos_like):
    if not CONFIG["ML_CAPTURE_AT_EXIT"]:
        return None
    info = mt5.symbol_info(pos_like.symbol)
    digits = info.digits if info else 5

    pnl = trade_record["profit"]
    entry = trade_record["entry_price"]
    exit_price = trade_record["exit_price"]

    captured_move = (exit_price - entry) if pos_like.type == mt5.ORDER_TYPE_BUY else (entry - exit_price)
    planned_move = abs(trade_record["tp"] - entry) if trade_record["tp"] else 0.0
    captured_pct_of_tp = (captured_move / planned_move * 100) if planned_move > 0 else 0.0

    duration_seconds = None
    if trade_record.get("opened_at"):
        try:
            duration_seconds = (datetime.fromisoformat(trade_record["closed_at"]) -
                                datetime.fromisoformat(trade_record["opened_at"])).total_seconds()
        except Exception:
            pass

    row = {
        "event": "exit",
        "ticket": trade_record["ticket"],
        "timestamp": datetime.utcnow().isoformat(),
        "symbol": trade_record["symbol"],
        "side": trade_record["side"],
        "volume": trade_record["volume"],
        "entry_price": entry,
        "exit_price": exit_price,
        "sl": trade_record["sl"],
        "tp": trade_record["tp"],
        "swap": trade_record["swap"],
        "profit": pnl,
        "comment": trade_record["comment"],
        "was_reversed": trade_record["was_reversed"],
        "close_reason": trade_record["close_reason"],
        "opened_at": trade_record["opened_at"],
        "closed_at": trade_record["closed_at"],
        "duration_seconds": duration_seconds,
        "outcome": {
            "is_win": pnl >= 0,
            "pnl": pnl,
            "captured_move": captured_move,
            "planned_move": planned_move,
            "captured_pct_of_tp": captured_pct_of_tp,
            "hit_be": trade_record["sl"] != 0 and
                     ((pos_like.type == mt5.ORDER_TYPE_BUY and trade_record["sl"] >= entry) or
                      (pos_like.type == mt5.ORDER_TYPE_SELL and trade_record["sl"] <= entry)),
        },
        "market": snapshot_symbol(trade_record["symbol"]),
        "account": account_snapshot(),
        "strategy": strategy_state_snapshot(),
    }
    append_ml_row(row)
    return row


# =================================================
# TRADE RECORDER
# =================================================
def record_trade(pos, close_reason, was_reversed=False, pnl_override=None):
    pnl = pnl_override if pnl_override is not None else pos.profit
    entry = pos.price_open
    info = mt5.symbol_info(pos.symbol)
    digits = info.digits if info else 5

    tick = mt5.symbol_info_tick(pos.symbol)
    if tick:
        exit_price = tick.bid if pos.type == mt5.ORDER_TYPE_BUY else tick.ask
    else:
        exit_price = 0.0
    exit_price = round(exit_price, digits)

    trade = {
        "ticket": pos.ticket,
        "symbol": pos.symbol,
        "side": "BUY" if pos.type == mt5.ORDER_TYPE_BUY else "SELL",
        "volume": round(pos.volume, 4),
        "entry_price": round(entry, digits),
        "exit_price": exit_price,
        "sl": round(pos.sl, digits) if pos.sl else 0.0,
        "tp": round(pos.tp, digits) if pos.tp else 0.0,
        "swap": round(pos.swap, 2),
        "commission": 0.0,
        "profit": round(pnl, 2),
        "comment": pos.comment or "",
        "was_reversed": was_reversed,
        "close_reason": close_reason,
        "opened_at": datetime.fromtimestamp(pos.time).isoformat() if pos.time else None,
        "closed_at": datetime.now().isoformat(),
    }

    ANALYTICS["trades"].append(trade)

    t = ANALYTICS["totals"]
    if pnl >= 0:
        t["wins"] += 1
        t["gross_profit"] += pnl
    else:
        t["losses"] += 1
        t["gross_loss"] += abs(pnl)
    t["net_pnl"] += pnl
    if was_reversed:
        t["reversed_trades"] += 1
        if pnl >= 0:
            t["reversed_wins"] += 1
    if close_reason == "symbol_loss_lock":
        t["loss_lock_moves"] += 1
    if close_reason == "ticket_sl_hit":
        t["ticket_sl_moves"] += 1

    save_analytics()

    try:
        ml_exit_snapshot(trade, pos)
    except Exception as e:
        console.print(f"[yellow]⚠ Exit snapshot failed: {e}[/]")


def analytics_summary():
    t = ANALYTICS["totals"]
    total = t["wins"] + t["losses"]
    win_rate = (t["wins"] / total * 100) if total else 0.0
    avg_win = (t["gross_profit"] / t["wins"]) if t["wins"] else 0.0
    avg_loss = (t["gross_loss"] / t["losses"]) if t["losses"] else 0.0
    profit_factor = (t["gross_profit"] / t["gross_loss"]) if t["gross_loss"] > 0 else 0.0
    expectancy = (t["net_pnl"] / total) if total else 0.0
    rev_wr = (t["reversed_wins"] / t["reversed_trades"] * 100) if t["reversed_trades"] else 0.0
    return {
        "trades": total,
        "wins": t["wins"],
        "losses": t["losses"],
        "win_rate": win_rate,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "profit_factor": profit_factor,
        "expectancy": expectancy,
        "net_pnl": t["net_pnl"],
        "gross_profit": t["gross_profit"],
        "gross_loss": t["gross_loss"],
        "reversed_trades": t["reversed_trades"],
        "reversed_wr": rev_wr,
        "be_moves": t["breakeven_moves"],
        "lock_moves": t["profit_lock_moves"],
        "loss_lock_moves": t.get("loss_lock_moves", 0),
        "ticket_sl_moves": t.get("ticket_sl_moves", 0),
    }


# =================================================
# FILLING MODE
# =================================================
def get_filling_mode(symbol):
    info = mt5.symbol_info(symbol)
    if info is None:
        return mt5.ORDER_FILLING_IOC
    fm = info.filling_mode
    if fm & 2:
        return mt5.ORDER_FILLING_IOC
    if fm & 1:
        return mt5.ORDER_FILLING_FOK
    return mt5.ORDER_FILLING_RETURN


# =================================================
# CLOSE POSITION
# =================================================
def close_position(pos, reason="unknown", was_reversed=False, record=True):
    tick = mt5.symbol_info_tick(pos.symbol)
    if tick is None:
        return False, None, "no tick"

    order_type = mt5.ORDER_TYPE_BUY if pos.type == mt5.ORDER_TYPE_SELL else mt5.ORDER_TYPE_SELL
    price = tick.ask if order_type == mt5.ORDER_TYPE_BUY else tick.bid
    filling = get_filling_mode(pos.symbol)

    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": pos.symbol,
        "volume": pos.volume,
        "type": order_type,
        "position": pos.ticket,
        "price": price,
        "deviation": CONFIG["MAX_SLIPPAGE_POINTS"],
        "magic": pos.magic,
        "comment": reason if reason in ("Profit Lock", "symbol_loss_lock", "ticket_sl_hit") else "Profit Lock",
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": filling,
    }

    result = mt5.order_send(request)

    if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
        alt_modes = [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN]
        alt_modes = [m for m in alt_modes if m != filling]
        for alt in alt_modes:
            request["type_filling"] = alt
            result = mt5.order_send(request)
            if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                break

    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
        if record:
            try:
                record_trade(pos, reason, was_reversed=was_reversed)
            except Exception as e:
                console.print(f"[yellow]⚠ Analytics record failed: {e}[/]")
        return True, result.retcode, result.comment

    rc = result.retcode if result else None
    cm = result.comment if result else "no result"
    return False, rc, cm


# =================================================
# OPEN REVERSED POSITION
# =================================================
def open_reversed_position(original_pos):
    symbol = original_pos.symbol
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        return False, "no tick"

    info = mt5.symbol_info(symbol)
    if info is None:
        return False, "no symbol info"

    digits = info.digits
    point = info.point

    new_type = mt5.ORDER_TYPE_SELL if original_pos.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY
    price = tick.bid if new_type == mt5.ORDER_TYPE_SELL else tick.ask

    sl = round(original_pos.price_open, digits)

    target_amount = STATE["target_amount"]
    tp_money = target_amount * (CONFIG["REVERSE_TP_PERCENT"] / 100.0)

    contract_size = info.trade_contract_size or 1.0
    volume = original_pos.volume
    tp_distance = tp_money / (volume * contract_size) if (volume * contract_size) > 0 else 0

    if new_type == mt5.ORDER_TYPE_BUY:
        tp = round(price + tp_distance, digits)
        if sl >= price:
            sl = round(price - 10 * point, digits)
        if tp <= price:
            tp = round(price + 10 * point, digits)
    else:
        tp = round(price - tp_distance, digits)
        if sl <= price:
            sl = round(price + 10 * point, digits)
        if tp >= price:
            tp = round(price - 10 * point, digits)

    new_magic = (original_pos.magic or 0) + 999

    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": volume,
        "type": new_type,
        "price": price,
        "sl": sl,
        "tp": tp,
        "deviation": CONFIG["MAX_SLIPPAGE_POINTS"],
        "magic": new_magic,
        "comment": REVERSE_COMMENT,
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": get_filling_mode(symbol),
    }

    result = mt5.order_send(request)

    if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
        alt_modes = [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN]
        for alt in alt_modes:
            request["type_filling"] = alt
            result = mt5.order_send(request)
            if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                break

    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
        STATE["reversed_count"] += 1
        STATE.setdefault("reverse_magics", set()).add(new_magic)
        side = "BUY" if new_type == mt5.ORDER_TYPE_BUY else "SELL"
        msg = (f"Reversed {symbol}: {side} {volume:.2f} @ {price:.{digits}f} "
               f"SL {sl:.{digits}f} TP {tp:.{digits}f}")
        STATE["log"].append(f"⟲ {msg}")
        console.print(f"[bold bright_magenta]⟲ {msg}[/]")

        effective_pct = get_reverse_threshold_pct(symbol)
        is_override = symbol in (CONFIG.get("SYMBOL_REVERSE_THRESHOLDS") or {})

        try:
            append_ml_row({
                "event": "reverse",
                "timestamp": datetime.utcnow().isoformat(),
                "original_ticket": original_pos.ticket,
                "original_side": "BUY" if original_pos.type == mt5.ORDER_TYPE_BUY else "SELL",
                "original_entry": round(original_pos.price_open, digits),
                "original_profit": round(original_pos.profit, 2),
                "original_loss_pct_of_target":
                    round(abs(original_pos.profit) / STATE["target_amount"] * 100, 2)
                    if STATE["target_amount"] > 0 else 0,
                "reverse_threshold_pct_used": effective_pct,
                "reverse_threshold_is_override": is_override,
                "reverse_side": side,
                "reverse_entry": round(price, digits),
                "reverse_sl": sl,
                "reverse_tp": tp,
                "reverse_tp_amount": round(tp_money, 2),
                "reverse_magic": new_magic,
                "market": snapshot_symbol(symbol),
                "account": account_snapshot(),
                "strategy": strategy_state_snapshot(),
            })
        except Exception as e:
            console.print(f"[yellow]⚠ Reverse snapshot failed: {e}[/]")

        return True, msg

    rc = result.retcode if result else None
    cm = result.comment if result else "no result"
    msg = f"Reverse FAILED for {symbol}: retcode={rc} – {cm}"
    STATE["log"].append(f"✖ {msg}")
    return False, msg


# =================================================
# SL MODIFICATION
# =================================================
def modify_position_sl(pos, new_sl):
    info = mt5.symbol_info(pos.symbol)
    if info is None:
        return False, None, "no symbol info"

    new_sl = round(new_sl, info.digits)

    request = {
        "action": mt5.TRADE_ACTION_SLTP,
        "symbol": pos.symbol,
        "position": pos.ticket,
        "sl": new_sl,
        "tp": pos.tp,
    }

    result = mt5.order_send(request)
    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
        return True, result.retcode, result.comment
    rc = result.retcode if result else None
    cm = result.comment if result else "no result"
    return False, rc, cm


def manage_breakeven_and_lock(pos):
    if not (CONFIG["ENABLE_BREAKEVEN"] or CONFIG["ENABLE_PROFIT_LOCK"]):
        return None
    if pos.tp <= 0:
        return None

    info = mt5.symbol_info(pos.symbol)
    if info is None:
        return None
    tick = mt5.symbol_info_tick(pos.symbol)
    if tick is None:
        return None

    digits = info.digits
    point = info.point
    is_buy = pos.type == mt5.ORDER_TYPE_BUY

    current_price = tick.bid if is_buy else tick.ask
    tp_distance = abs(pos.tp - pos.price_open)
    if tp_distance <= 0:
        return None

    price_move = (current_price - pos.price_open) if is_buy else (pos.price_open - current_price)
    if price_move <= 0:
        return None

    progress_pct = (price_move / tp_distance) * 100
    entry = pos.price_open
    offset = CONFIG["BREAKEVEN_OFFSET_POINTS"] * point

    candidate_sl = None
    reason = None

    if CONFIG["ENABLE_BREAKEVEN"] and progress_pct >= CONFIG["BREAKEVEN_TRIGGER_PCT"]:
        be_sl = entry + offset if is_buy else entry - offset
        if is_buy and (pos.sl == 0 or be_sl > pos.sl):
            candidate_sl = be_sl
            reason = f"BE @ {progress_pct:.1f}%"
        elif not is_buy and (pos.sl == 0 or be_sl < pos.sl):
            candidate_sl = be_sl
            reason = f"BE @ {progress_pct:.1f}%"

    if CONFIG["ENABLE_PROFIT_LOCK"]:
        step = CONFIG["PROFIT_LOCK_STEP_PCT"]
        keep = CONFIG["PROFIT_LOCK_KEEP_PCT"] / 100.0
        steps = int(progress_pct // step)
        if steps >= 1:
            lock_distance = tp_distance * (steps * step / 100.0) * keep
            lock_sl = (current_price - lock_distance) if is_buy else (current_price + lock_distance)
            if is_buy and (pos.sl == 0 or lock_sl > pos.sl) and (candidate_sl is None or lock_sl > candidate_sl):
                candidate_sl = lock_sl
                reason = f"Lock {progress_pct:.1f}%"
            elif not is_buy and (pos.sl == 0 or lock_sl < pos.sl) and (candidate_sl is None or lock_sl < candidate_sl):
                candidate_sl = lock_sl
                reason = f"Lock {progress_pct:.1f}%"

    if candidate_sl is None:
        return None

    if is_buy:
        if candidate_sl >= current_price:
            candidate_sl = current_price - 10 * point
    else:
        if candidate_sl <= current_price:
            candidate_sl = current_price + 10 * point

    ok, rc, cm = modify_position_sl(pos, candidate_sl)
    if ok:
        if "BE" in (reason or ""):
            ANALYTICS["totals"]["breakeven_moves"] += 1
        elif "Lock" in (reason or ""):
            ANALYTICS["totals"]["profit_lock_moves"] += 1
        save_analytics()

        try:
            append_ml_row({
                "event": "sl_move",
                "timestamp": datetime.utcnow().isoformat(),
                "ticket": pos.ticket,
                "symbol": pos.symbol,
                "side": "BUY" if is_buy else "SELL",
                "entry": pos.price_open,
                "old_sl": pos.sl,
                "new_sl": round(candidate_sl, digits),
                "current_price": current_price,
                "progress_pct_of_tp": progress_pct,
                "reason": reason,
                "is_reversed": is_reversed_position(pos),
            })
        except Exception as e:
            console.print(f"[yellow]⚠ SL move snapshot failed: {e}[/]")

        return f"✔ {pos.symbol} #{pos.ticket} SL → {candidate_sl:.{digits}f}  ({reason})"
    return f"✖ SL modify #{pos.ticket}: {rc} – {cm}"


def manage_all_positions_sl():
    moved = 0
    for pos in STATE["positions"]:
        result = manage_breakeven_and_lock(pos)
        if result:
            if result.startswith("✔"):
                moved += 1
            STATE["log"].append(result)
    STATE["log"] = STATE["log"][-15:]
    return moved


# =================================================
# PER-TICKET SL — closes the ticket when threshold is hit
# =================================================
def ensure_position_stop_loss(pos):
    """
    Per-ticket stop. Runs every tick.
    - If POSITION_SL threshold (from SYMBOL_POSITION_SL_PERCENT or global)
      is reached on floating loss → close the ticket now.
    - Else, ensure a broker-side SL exists as a hard backstop.
    Returns the close reason when a close happened, None otherwise.
    """
    pct = get_position_sl_percent(pos.symbol)
    if pct <= 0:
        return None

    acc = STATE["account"]
    if acc is None or acc.balance <= 0:
        return None

    info = mt5.symbol_info(pos.symbol)
    tick = mt5.symbol_info_tick(pos.symbol)
    if info is None or tick is None:
        return None

    # 1) Threshold check: close now if floating loss reaches it
    sl_amount = acc.balance * (pct / 100.0)
    if pos.profit <= -sl_amount:
        ok, rc, cm = close_position(
            pos,
            reason="ticket_sl_hit",
            was_reversed=is_reversed_position(pos),
        )
        if ok:
            STATE["log"].append(
                f"⛔ Ticket SL {pos.symbol} #{pos.ticket} {pos.profit:+.2f} "
                f"(≥ {sl_amount:,.2f} = {pct:.2f}% of balance)"
            )
            return "ticket_sl_hit"
        else:
            STATE["log"].append(
                f"✖ Ticket SL close FAILED {pos.symbol} #{pos.ticket}: {rc} – {cm}"
            )
            return None

    # 2) Backstop: ensure broker SL exists
    if pos.sl > 0:
        return None

    cs = info.trade_contract_size or 1.0
    if pos.volume * cs <= 0:
        return None
    distance = sl_amount / (pos.volume * cs)
    digits, point = info.digits, info.point
    min_dist = max(info.trade_stops_level * point, 10 * point)

    if pos.type == mt5.ORDER_TYPE_BUY:
        sl = max(pos.price_open - distance, tick.bid - min_dist)
    else:
        sl = min(pos.price_open + distance, tick.ask + min_dist)
    sl = round(sl, digits)

    ok, rc, cm = modify_position_sl(pos, sl)
    if ok:
        STATE["log"].append(
            f"⛔ Backstop SL set {pos.symbol} #{pos.ticket} → {sl:.{digits}f} "
            f"({pct:.2f}% of balance)"
        )
    return None


# =================================================
# REVERSE CHECK
# =================================================
def check_and_reverse():
    if not CONFIG["ENABLE_REVERSE"]:
        return 0

    target = STATE["target_amount"]
    if target <= 0:
        return 0

    reversed_now = 0

    for pos in STATE["positions"]:
        if pos.ticket in STATE["reversed_tickets"]:
            continue

        pct = get_reverse_threshold_pct(pos.symbol)
        threshold = target * (pct / 100.0)

        if pos.profit > -threshold:
            continue

        if pos.comment == REVERSE_COMMENT:
            STATE["reversed_tickets"].add(pos.ticket)
            continue

        ok, rc, cm = close_position(pos, reason="reverse_triggered")
        if not ok:
            STATE["log"].append(f"✖ Close failed {pos.ticket}: {rc} – {cm}")
            continue

        STATE["reversed_tickets"].add(pos.ticket)
        STATE["log"].append(
            f"⟲ Closed loser {pos.ticket} {pos.symbol} {pos.profit:+.2f} "
            f"(hit {pct:.0f}% of target)"
        )

        open_reversed_position(pos)
        reversed_now += 1

    return reversed_now


# =================================================
# PER-SYMBOL PROFIT LOCKS
# =================================================
def close_symbol_positions(symbol, reason="symbol_profit_lock"):
    positions = mt5.positions_get(symbol=symbol)
    if not positions:
        return 0, 0

    closed, failed = 0, 0
    errors = []

    for pos in positions:
        ok, rc, cm = close_position(pos, reason=reason,
                                    was_reversed=is_reversed_position(pos))
        if ok:
            closed += 1
            if pos.profit >= 0:
                STATE["wins"] += 1
            else:
                STATE["losses"] += 1
            STATE["log"].append(f"🔒 Locked {symbol} #{pos.ticket} {pos.profit:+.2f}")
        else:
            failed += 1
            errors.append(f"{pos.ticket} {symbol}: retcode={rc} – {cm}")

    for e in errors:
        console.print(f"[red]  ✖ {e}[/]")
        STATE["log"].append(f"✖ {e}")

    STATE["log"] = STATE["log"][-15:]
    return closed, failed


def check_symbol_profit_locks():
    locks = CONFIG.get("SYMBOL_PROFIT_LOCKS") or {}
    if not locks:
        return []

    acc = STATE["account"]
    if acc is None:
        return []

    balance = acc.balance
    if balance <= 0:
        return []

    symbol_pnl = defaultdict(float)
    for p in STATE["positions"]:
        symbol_pnl[p.symbol] += p.profit

    triggered = []
    for symbol, pct_threshold in locks.items():
        if symbol not in symbol_pnl:
            continue
        total = symbol_pnl[symbol]
        threshold_amount = balance * (pct_threshold / 100.0)
        if total >= threshold_amount:
            closed, failed = close_symbol_positions(symbol)
            STATE["locked_symbols_this_session"][symbol] += 1
            triggered.append((symbol, closed, failed, total, balance, pct_threshold))

    return triggered


# =================================================
# PER-SYMBOL LOSS LOCKS
# =================================================
def close_symbol_positions_loss(symbol, reason="symbol_loss_lock"):
    positions = mt5.positions_get(symbol=symbol)
    if not positions:
        return 0, 0

    closed, failed = 0, 0
    errors = []

    for pos in positions:
        ok, rc, cm = close_position(pos, reason=reason,
                                    was_reversed=is_reversed_position(pos))
        if ok:
            closed += 1
            if pos.profit >= 0:
                STATE["wins"] += 1
            else:
                STATE["losses"] += 1
            STATE["log"].append(f"⛔ Loss-locked {symbol} #{pos.ticket} {pos.profit:+.2f}")
        else:
            failed += 1
            errors.append(f"{pos.ticket} {symbol}: retcode={rc} – {cm}")

    for e in errors:
        console.print(f"[red]  ✖ {e}[/]")
        STATE["log"].append(f"✖ {e}")

    STATE["log"] = STATE["log"][-15:]
    return closed, failed


def check_symbol_loss_locks():
    locks = CONFIG.get("SYMBOL_LOSS_LOCKS") or {}
    if not locks:
        return []

    acc = STATE["account"]
    if acc is None:
        return []
    balance = acc.balance
    if balance <= 0:
        return []

    symbol_pnl = defaultdict(float)
    for p in STATE["positions"]:
        symbol_pnl[p.symbol] += p.profit

    triggered = []
    for symbol, pct_threshold in locks.items():
        if symbol not in symbol_pnl:
            continue
        total = symbol_pnl[symbol]
        threshold_amount = balance * (pct_threshold / 100.0)
        if total <= -threshold_amount:
            closed, failed = close_symbol_positions_loss(symbol)
            STATE["loss_locked_symbols_this_session"][symbol] += 1
            triggered.append((symbol, closed, failed, total, balance, pct_threshold))

    return triggered


# =================================================
# CLOSE ALL POSITIONS
# =================================================
def close_all_positions(native_only=False):
    positions = mt5.positions_get()
    if not positions:
        return 0, 0

    closed, failed = 0, 0
    errors = []

    for pos in positions:
        if native_only and is_reversed_position(pos):
            continue

        ok, rc, cm = close_position(pos, reason="target_hit")
        if ok:
            closed += 1
            if pos.profit >= 0:
                STATE["wins"] += 1
            else:
                STATE["losses"] += 1
            STATE["log"].append(f"✔ Closed {pos.ticket} {pos.symbol} {pos.profit:+.2f}")
        else:
            failed += 1
            errors.append(f"{pos.ticket} {pos.symbol}: retcode={rc} – {cm}")

    STATE["log"] = STATE["log"][-15:]

    for e in errors:
        console.print(f"[red]  ✖ {e}[/]")
        STATE["log"].append(f"✖ {e}")

    return closed, failed


# =================================================
# SL/TP EXIT DETECTOR
# =================================================
def detect_sl_tp_exits():
    current_tickets = {p.ticket for p in STATE["positions"]}
    vanished = STATE["known_tickets"] - current_tickets

    for ticket in vanished:
        if any(t["ticket"] == ticket for t in ANALYTICS["trades"][-30:]):
            continue

        from_ts = int(time.time()) - 60 * 60 * 24 * 7
        to_ts = int(time.time()) + 60
        deals = mt5.history_deals_get(from_ts, to_ts, group=None, position=ticket)
        if not deals:
            continue

        close_deal = next((d for d in deals if d.entry == 1), None)
        if close_deal is None:
            continue

        class _P:
            pass

        p = _P()
        p.ticket = ticket
        p.symbol = close_deal.symbol
        p.type = mt5.ORDER_TYPE_BUY if close_deal.type == mt5.ORDER_TYPE_SELL else mt5.ORDER_TYPE_SELL
        p.volume = close_deal.volume
        p.price_open = close_deal.price
        p.sl = 0.0
        p.tp = 0.0
        p.swap = close_deal.swap
        p.profit = close_deal.profit
        p.comment = close_deal.comment or ""
        p.magic = close_deal.magic
        p.time = close_deal.time

        reason = "tp_hit" if close_deal.profit >= 0 else "sl_hit"
        was_rev = (close_deal.comment == REVERSE_COMMENT or
                   close_deal.magic in STATE.get("reverse_magics", set()))
        try:
            record_trade(p, reason, was_reversed=was_rev, pnl_override=close_deal.profit)
            STATE["log"].append(f"✔ Recorded {reason} {ticket} {close_deal.profit:+.2f}")
        except Exception as e:
            console.print(f"[yellow]⚠ History record failed: {e}[/]")

    STATE["known_tickets"] = current_tickets


# =================================================
# DIAGNOSTICS
# =================================================
def diagnose_symbols():
    positions = mt5.positions_get()
    if not positions:
        console.print("[yellow]No open positions to diagnose.[/]")
        return

    seen = set()
    table = Table(title="Symbol Trade Mode Diagnostics", box=box.SIMPLE_HEAVY,
                  header_style="bold bright_white on grey23")
    table.add_column("Symbol", style="bold white")
    table.add_column("Trade Mode", justify="center")
    table.add_column("Filling Mask", justify="center")
    table.add_column("FOK?", justify="center")
    table.add_column("IOC?", justify="center")
    table.add_column("Chosen", justify="center")

    for p in positions:
        if p.symbol in seen:
            continue
        seen.add(p.symbol)

        info = mt5.symbol_info(p.symbol)
        if info is None:
            table.add_row(p.symbol, "[red]no info[/]", "—", "—", "—", "—")
            continue

        fm = info.filling_mode
        trade_mode_map = {
            mt5.SYMBOL_TRADE_MODE_DISABLED: "Disabled",
            mt5.SYMBOL_TRADE_MODE_LONGONLY: "Long only",
            mt5.SYMBOL_TRADE_MODE_SHORTONLY: "Short only",
            mt5.SYMBOL_TRADE_MODE_CLOSEONLY: "Close only",
            mt5.SYMBOL_TRADE_MODE_FULL: "Full",
        }
        trade_mode = trade_mode_map.get(info.trade_mode, str(info.trade_mode))
        chosen = get_filling_mode(p.symbol)
        chosen_name = {
            mt5.ORDER_FILLING_FOK: "FOK",
            mt5.ORDER_FILLING_IOC: "IOC",
            mt5.ORDER_FILLING_RETURN: "RETURN",
        }.get(chosen, "?")

        table.add_row(
            p.symbol, trade_mode, str(fm),
            "[bright_green]✔[/]" if fm & 1 else "[dim]—[/]",
            "[bright_green]✔[/]" if fm & 2 else "[dim]—[/]",
            f"[bright_yellow]{chosen_name}[/]",
        )

    console.print(table)
    time.sleep(2)


# =================================================
# HELPERS
# =================================================
def make_bar(pct, width=20, fill="█", empty="░",
             color_low="bright_green", color_mid="yellow", color_high="bright_red",
             invert=False, mid_threshold=50, high_threshold=80):
    pct = max(0.0, min(pct, 100.0))
    filled = int(width * pct / 100)
    bar = fill * filled + empty * (width - filled)
    if invert:
        color = color_high if pct >= high_threshold else (color_mid if pct >= mid_threshold else color_low)
    else:
        color = color_low if pct >= high_threshold else (color_mid if pct >= mid_threshold else color_high)
    return bar, color


# =================================================
# CONFIG MODE
# =================================================
def config_mode(initial_cfg=None, save_to=None):
    if initial_cfg:
        CONFIG.update(initial_cfg)

    console.clear()
    banner = Panel(
        Align.center(Group(
            Text("◆ MT5 PROFIT LOCK MONITOR ◆", style="bold bright_cyan"),
            Text("Configuration Mode", style="dim white"),
        )),
        border_style="bright_cyan", box=box.DOUBLE,
    )
    console.print(banner)
    console.print()

    if not mt5_init():
        sys.exit(1)

    acc = mt5.account_info()
    if acc is None:
        console.print("[bold red]✖ Could not read account info. Is the terminal logged in?[/]")
        mt5.shutdown()
        sys.exit(1)

    acc_table = Table.grid(padding=(0, 2))
    acc_table.add_column(style="dim white")
    acc_table.add_column(style="bold white")
    acc_table.add_row("Login", str(acc.login))
    acc_table.add_row("Server", acc.server)
    acc_table.add_row("Balance", f"{acc.balance:,.2f} {acc.currency}")
    acc_table.add_row("Equity", f"{acc.equity:,.2f} {acc.currency}")

    console.print(Panel(
        acc_table,
        title="[bold]👤 Connected Account[/]", border_style="bright_blue", box=box.ROUNDED,
    ))
    console.print()

    try:
        CONFIG["TARGET_PROFIT_PERCENT"] = FloatPrompt.ask(
            "[bright_yellow]Profit target % of balance[/]",
            default=CONFIG["TARGET_PROFIT_PERCENT"])
        CONFIG["MAX_DRAWDOWN_PERCENT"] = FloatPrompt.ask(
            "[bright_red]Max drawdown warning %[/]",
            default=CONFIG["MAX_DRAWDOWN_PERCENT"])
        CONFIG["REVERSE_LOSS_PERCENT"] = FloatPrompt.ask(
            "[bright_magenta]Reverse trigger — loss as % of target (global default)[/]",
            default=CONFIG["REVERSE_LOSS_PERCENT"])
        CONFIG["ENABLE_REVERSE"] = Confirm.ask(
            "[bright_magenta]Enable reverse-on-loss?[/]",
            default=CONFIG["ENABLE_REVERSE"])
        if CONFIG["ENABLE_REVERSE"]:
            CONFIG["REVERSE_TP_PERCENT"] = FloatPrompt.ask(
                "[bright_green]Reverse position TP — % of target[/]",
                default=CONFIG["REVERSE_TP_PERCENT"])

        current_thresholds = CONFIG.get("SYMBOL_REVERSE_THRESHOLDS", {}) or {}
        th_str = ", ".join(f"{s}={v}%" for s, v in current_thresholds.items()) or "(none)"
        console.print(f"\n[dim]Current symbol reverse thresholds:[/] [bright_magenta]{th_str}[/]")
        if Confirm.ask("[bright_magenta]Edit per-symbol reverse thresholds?[/]", default=False):
            thresholds = {}
            while True:
                sym = Prompt.ask(
                    "[bright_magenta]Symbol (leave blank to finish)[/]",
                    default="", show_default=False,
                ).strip().upper()
                if not sym:
                    break
                pct = FloatPrompt.ask(
                    f"  [bright_magenta]Reverse loss % for {sym}[/]",
                    default=CONFIG["REVERSE_LOSS_PERCENT"],
                )
                thresholds[sym] = pct
                console.print(f"  [bright_green]✔ Added {sym} → {pct}%[/]")
            CONFIG["SYMBOL_REVERSE_THRESHOLDS"] = thresholds
        else:
            CONFIG["SYMBOL_REVERSE_THRESHOLDS"] = current_thresholds

        CONFIG["ENABLE_BREAKEVEN"] = Confirm.ask(
            "[cyan]Enable breakeven move?[/]",
            default=CONFIG["ENABLE_BREAKEVEN"])
        if CONFIG["ENABLE_BREAKEVEN"]:
            CONFIG["BREAKEVEN_TRIGGER_PCT"] = FloatPrompt.ask(
                "[cyan]Breakeven trigger — % of TP distance[/]",
                default=CONFIG["BREAKEVEN_TRIGGER_PCT"])
            CONFIG["BREAKEVEN_OFFSET_POINTS"] = IntPrompt.ask(
                "[cyan]Breakeven SL offset (points)[/]",
                default=CONFIG["BREAKEVEN_OFFSET_POINTS"])
        CONFIG["ENABLE_PROFIT_LOCK"] = Confirm.ask(
            "[cyan]Enable profit lock (trailing)?[/]",
            default=CONFIG["ENABLE_PROFIT_LOCK"])
        if CONFIG["ENABLE_PROFIT_LOCK"]:
            CONFIG["PROFIT_LOCK_STEP_PCT"] = FloatPrompt.ask(
                "[cyan]Lock step — every X% of TP distance[/]",
                default=CONFIG["PROFIT_LOCK_STEP_PCT"])
            CONFIG["PROFIT_LOCK_KEEP_PCT"] = FloatPrompt.ask(
                "[cyan]Keep — % of distance locked each step[/]",
                default=CONFIG["PROFIT_LOCK_KEEP_PCT"])

        current_locks = CONFIG.get("SYMBOL_PROFIT_LOCKS", {}) or {}
        locks_str = ", ".join(f"{s}={v}%" for s, v in current_locks.items()) or "(none)"
        console.print(f"\n[dim]Current symbol locks:[/] [cyan]{locks_str}[/]")
        if Confirm.ask("[bright_cyan]Edit per-symbol profit locks?[/]", default=False):
            locks = {}
            while True:
                sym = Prompt.ask(
                    "[cyan]Symbol (leave blank to finish)[/]",
                    default="", show_default=False,
                ).strip().upper()
                if not sym:
                    break
                pct = FloatPrompt.ask(f"  [cyan]Profit lock % of balance for {sym}[/]",
                                      default=0.5)
                locks[sym] = pct
                console.print(f"  [bright_green]✔ Added {sym} → {pct}%[/]")
            CONFIG["SYMBOL_PROFIT_LOCKS"] = locks
        else:
            CONFIG["SYMBOL_PROFIT_LOCKS"] = current_locks

        current_loss = CONFIG.get("SYMBOL_LOSS_LOCKS", {}) or {}
        loss_str = ", ".join(f"{s}={v}%" for s, v in current_loss.items()) or "(none)"
        console.print(f"\n[dim]Current symbol loss locks:[/] [bright_red]{loss_str}[/]")
        if Confirm.ask("[bright_red]Edit per-symbol loss locks?[/]", default=False):
            loss_locks = {}
            while True:
                sym = Prompt.ask(
                    "[bright_red]Symbol (blank to finish)[/]",
                    default="", show_default=False,
                ).strip().upper()
                if not sym:
                    break
                pct = FloatPrompt.ask(
                    f"  [bright_red]Max loss % of balance for {sym}[/]",
                    default=CONFIG["REVERSE_LOSS_PERCENT"],
                )
                loss_locks[sym] = pct
                console.print(f"  [bright_green]✔ Added {sym} → -{pct}%[/]")
            CONFIG["SYMBOL_LOSS_LOCKS"] = loss_locks
        else:
            CONFIG["SYMBOL_LOSS_LOCKS"] = current_loss

        current_pos_sl = CONFIG.get("SYMBOL_POSITION_SL_PERCENT", {}) or {}
        pos_sl_str = ", ".join(f"{s}={v}%" for s, v in current_pos_sl.items()) or "(none)"
        console.print(f"\n[dim]Current per-ticket SL overrides:[/] [bright_red]{pos_sl_str}[/]")
        if Confirm.ask("[bright_red]Edit per-symbol per-ticket SL?[/]", default=False):
            pos_sl = {}
            while True:
                sym = Prompt.ask(
                    "[bright_red]Symbol (blank to finish)[/]",
                    default="", show_default=False,
                ).strip().upper()
                if not sym:
                    break
                pct = FloatPrompt.ask(
                    f"  [bright_red]Per-ticket SL % of balance for {sym}[/]",
                    default=2.0,
                )
                pos_sl[sym] = pct
                console.print(f"  [bright_green]✔ Added {sym} → {pct}%[/]")
            CONFIG["SYMBOL_POSITION_SL_PERCENT"] = pos_sl
        else:
            CONFIG["SYMBOL_POSITION_SL_PERCENT"] = current_pos_sl

        CONFIG["POSITION_SL_PERCENT"] = FloatPrompt.ask(
            "[bright_red]Global per-ticket SL % (fallback for unlisted symbols, 0 = disabled)[/]",
            default=CONFIG["POSITION_SL_PERCENT"])

        CONFIG["CHECK_INTERVAL_SECONDS"] = IntPrompt.ask(
            "[cyan]Refresh interval (seconds)[/]",
            default=CONFIG["CHECK_INTERVAL_SECONDS"])
        CONFIG["MAX_SLIPPAGE_POINTS"] = IntPrompt.ask(
            "[cyan]Max slippage (points)[/]",
            default=CONFIG["MAX_SLIPPAGE_POINTS"])
        CONFIG["CLOSE_AFTER_TARGET"] = Confirm.ask(
            "[bright_green]Exit after hitting target?[/]",
            default=CONFIG["CLOSE_AFTER_TARGET"])
        CONFIG["SHOW_DIAGNOSTICS"] = Confirm.ask(
            "[dim]Show symbol diagnostics on start?[/]",
            default=CONFIG["SHOW_DIAGNOSTICS"])
    except (KeyboardInterrupt, EOFError):
        console.print("\n[red]Configuration cancelled.[/]")
        mt5.shutdown()
        sys.exit(0)

    target_amount = acc.balance * CONFIG["TARGET_PROFIT_PERCENT"] / 100.0
    reverse_trigger = target_amount * CONFIG["REVERSE_LOSS_PERCENT"] / 100.0
    reverse_tp = target_amount * CONFIG["REVERSE_TP_PERCENT"] / 100.0

    summary = Table.grid(padding=(0, 2))
    summary.add_column(style="dim white")
    summary.add_column(style="bold white")
    summary.add_row("Profit target",
                    f"[bright_yellow]{CONFIG['TARGET_PROFIT_PERCENT']}%[/]  "
                    f"([bright_yellow]{target_amount:,.2f} {acc.currency}[/])")
    summary.add_row("Max DD warning", f"[bright_red]{CONFIG['MAX_DRAWDOWN_PERCENT']}%[/]")
    summary.add_row("Reverse",
                    f"[bright_magenta]{'ENABLED' if CONFIG['ENABLE_REVERSE'] else 'disabled'}[/]")
    if CONFIG["ENABLE_REVERSE"]:
        summary.add_row("↳ Trigger loss (default)",
                        f"[bright_magenta]-{CONFIG['REVERSE_LOSS_PERCENT']}%[/] "
                        f"(-{reverse_trigger:,.2f} {acc.currency})")
        summary.add_row("↳ Reverse TP",
                        f"[bright_green]+{CONFIG['REVERSE_TP_PERCENT']}%[/] "
                        f"(+{reverse_tp:,.2f} {acc.currency})")
        summary.add_row("↳ Reverse SL", "[cyan]at original entry price[/]")

    thresholds = CONFIG.get("SYMBOL_REVERSE_THRESHOLDS") or {}
    if thresholds:
        th_txt = ", ".join(f"{s} {v}%" for s, v in thresholds.items())
        summary.add_row("Reverse overrides", f"[bright_magenta]{th_txt}[/]")

    if CONFIG["ENABLE_BREAKEVEN"]:
        summary.add_row("↳ Breakeven",
                        f"[cyan]+{CONFIG['BREAKEVEN_TRIGGER_PCT']}% of TP[/] "
                        f"(offset {CONFIG['BREAKEVEN_OFFSET_POINTS']} pts)")
    if CONFIG["ENABLE_PROFIT_LOCK"]:
        summary.add_row("↳ Profit lock",
                        f"[cyan]step {CONFIG['PROFIT_LOCK_STEP_PCT']}%, "
                        f"keep {CONFIG['PROFIT_LOCK_KEEP_PCT']}%[/]")

    locks = CONFIG.get("SYMBOL_PROFIT_LOCKS") or {}
    if locks:
        locks_txt = ", ".join(f"{s} {v}%" for s, v in locks.items())
        summary.add_row("Symbol profit locks", f"[bright_cyan]{locks_txt}[/]")
    else:
        summary.add_row("Symbol profit locks", "[dim]disabled[/]")

    loss_locks = CONFIG.get("SYMBOL_LOSS_LOCKS") or {}
    if loss_locks:
        loss_txt = ", ".join(f"{s} -{v}%" for s, v in loss_locks.items())
        summary.add_row("Symbol loss locks", f"[bright_red]{loss_txt}[/]")
    else:
        summary.add_row("Symbol loss locks", "[dim]disabled[/]")

    pos_sl_map = CONFIG.get("SYMBOL_POSITION_SL_PERCENT") or {}
    if pos_sl_map:
        pos_sl_txt = ", ".join(f"{s} {v}%" for s, v in pos_sl_map.items())
        summary.add_row("Per-ticket SL map", f"[bright_red]{pos_sl_txt}[/]")
    if CONFIG["POSITION_SL_PERCENT"] > 0:
        summary.add_row("Per-ticket SL fallback",
                        f"[bright_red]{CONFIG['POSITION_SL_PERCENT']}% of balance[/]")
    else:
        summary.add_row("Per-ticket SL fallback", "[dim]disabled[/]")

    summary.add_row("Refresh", f"{CONFIG['CHECK_INTERVAL_SECONDS']}s")
    summary.add_row("Slippage", f"{CONFIG['MAX_SLIPPAGE_POINTS']} pts")

    console.print()
    console.print(Panel(summary, title="[bold]⚙ Configuration Summary[/]",
                        border_style="bright_green", box=box.ROUNDED))

    save_path = save_to or str(Path.cwd() / DEFAULT_CONFIG_FILENAME)
    if Confirm.ask(f"[bright_yellow]Save this config to '{Path(save_path).name}'?[/]",
                   default=True):
        try:
            saved = save_config_file(save_path, CONFIG)
            console.print(f"[bright_green]✔ Saved:[/] {saved}")
        except Exception as e:
            console.print(f"[red]✖ Could not save: {e}[/]")
    else:
        save_path = None

    if not Confirm.ask("[bold]Start monitoring?[/]", default=True):
        console.print("[yellow]Exiting.[/]")
        mt5.shutdown()
        sys.exit(0)

    console.print("[bold green]✔ Starting monitor...[/]")
    time.sleep(0.8)
    return save_path


# =================================================
# DASHBOARD BUILDERS
# =================================================
def build_header():
    now = datetime.now().strftime("%Y-%m-%d  %H:%M:%S")
    elapsed = str(datetime.now() - STATE["start_time"]).split(".")[0]
    src = STATE.get("config_source")
    src_label = Path(src).name if src else "interactive"

    title = Text("◆ MT5  PROFIT  LOCK  MONITOR ◆", style="bold bright_cyan", justify="center")
    sub = Text(f"Config: {src_label}    |    Uptime: {elapsed}    |    {now}",
               style="dim white", justify="center")
    return Panel(Align.center(Group(title, sub)), border_style="bright_cyan", box=box.DOUBLE)


def build_account_panel():
    acc = STATE["account"]
    if acc is None:
        return Panel("[red]No account data[/]", title="Account", border_style="red")

    pnl = STATE["total_pnl"]
    pnl_color = "bright_green" if pnl >= 0 else "bright_red"

    margin_level = (acc.equity / acc.margin * 100) if acc.margin > 0 else 0.0
    if margin_level == 0:
        ml_str, ml_color = "∞", "bright_green"
    elif margin_level < 100:
        ml_str, ml_color = f"{margin_level:.1f}%", "bright_red"
    elif margin_level < 200:
        ml_str, ml_color = f"{margin_level:.1f}%", "yellow"
    else:
        ml_str, ml_color = f"{margin_level:.1f}%", "bright_green"

    fm_pct = (acc.margin_free / acc.equity * 100) if acc.equity > 0 else 0.0
    fm_color = "bright_green" if fm_pct > 50 else ("yellow" if fm_pct > 20 else "bright_red")

    session_pnl = acc.equity - STATE["starting_balance"]
    sp_color = "bright_green" if session_pnl >= 0 else "bright_red"

    table = Table.grid(expand=True, padding=(0, 2))
    table.add_column(justify="left", style="dim white")
    table.add_column(justify="right", style="bold white")
    table.add_row("Login", f"{acc.login}")
    table.add_row("Server", f"{acc.server}")
    table.add_row("Leverage", f"1:{acc.leverage}")
    table.add_row("", "")
    table.add_row("Balance", f"[bright_green]{acc.balance:,.2f}[/]")
    table.add_row("Equity", f"{acc.equity:,.2f}")
    table.add_row("Margin", f"{acc.margin:,.2f}")
    table.add_row("Free Margin", f"[{fm_color}]{acc.margin_free:,.2f} ({fm_pct:.1f}%)[/]")
    table.add_row("Margin Level", f"[{ml_color}]{ml_str}[/]")
    table.add_row("", "")
    table.add_row("Floating PnL", f"[{pnl_color}]{pnl:+,.2f}[/]")
    table.add_row("Session PnL", f"[{sp_color}]{session_pnl:+,.2f}[/]")
    table.add_row("Peak Equity", f"[cyan]{STATE['peak_equity']:,.2f}[/]")

    return Panel(table, title="[bold]👤 Account[/]", border_style="bright_blue", box=box.ROUNDED)


def build_targets_panel():
    target = STATE["target_amount"]

    native_positions, reversed_positions = split_positions()
    native_pnl = sum(p.profit for p in native_positions)
    reversed_pnl = sum(p.profit for p in reversed_positions)

    pct = max(0.0, min(native_pnl / target * 100, 100.0)) if target > 0 else 0.0
    profit_bar, profit_color = make_bar(pct, width=30, invert=False,
                                        mid_threshold=50, high_threshold=100)

    rev_tp_goal = target * (CONFIG["REVERSE_TP_PERCENT"] / 100.0) * max(len(reversed_positions), 1)
    rev_pct = max(0.0, min(reversed_pnl / rev_tp_goal * 100, 100.0)) if rev_tp_goal > 0 else 0.0
    rev_bar, rev_color = make_bar(rev_pct, width=30, invert=False,
                                  mid_threshold=50, high_threshold=100)

    dd_pct = STATE["current_dd_pct"]
    dd_scaled = min(dd_pct / CONFIG["MAX_DRAWDOWN_PERCENT"] * 100, 100.0) if CONFIG["MAX_DRAWDOWN_PERCENT"] > 0 else 0
    dd_bar, dd_color = make_bar(dd_scaled, width=30, invert=True,
                                mid_threshold=30, high_threshold=70)

    txt = Text()
    txt.append("Native   ", style="dim white")
    txt.append(f"{profit_bar}  ", style=profit_color)
    txt.append(f"{pct:5.1f}%", style=f"bold {profit_color}")
    txt.append(f"  ({native_pnl:+,.2f})", style="bright_green" if native_pnl >= 0 else "bright_red")
    txt.append(f"  [{len(native_positions)} pos]\n", style="dim white")

    txt.append("Reversed ", style="dim white")
    txt.append(f"{rev_bar}  ", style=rev_color)
    txt.append(f"{rev_pct:5.1f}%", style=f"bold {rev_color}")
    txt.append(f"  ({reversed_pnl:+,.2f})", style="bright_green" if reversed_pnl >= 0 else "bright_red")
    txt.append(f"  [{len(reversed_positions)} pos]\n", style="dim white")

    txt.append("Drawdown ", style="dim white")
    txt.append(f"{dd_bar}  ", style=dd_color)
    txt.append(f"{dd_pct:5.1f}%", style=f"bold {dd_color}")
    txt.append(f"  (-{STATE['current_dd_abs']:,.2f})\n", style="bright_red" if dd_pct > 0 else "dim white")

    txt.append("\n")
    txt.append("Target:   ", style="dim white")
    txt.append(f"{target:,.2f}", style="bright_yellow")
    txt.append("     Remaining: ", style="dim white")
    txt.append(f"{max(target - native_pnl, 0):,.2f}", style="bright_magenta")

    return Panel(Align.center(txt, vertical="middle"),
                 title="[bold]🎯 Targets & Risk[/]",
                 border_style="bright_cyan", box=box.ROUNDED)


def build_profit_target_panel():
    acc = STATE["account"]
    if acc is None:
        return Panel("[red]No data[/]", title="Profit Target", border_style="red")

    balance = acc.balance
    target_amount = STATE["target_amount"]

    native_positions, _ = split_positions()
    native_pnl = sum(p.profit for p in native_positions)
    remaining = max(target_amount - native_pnl, 0)
    pct = max(0.0, min((native_pnl / target_amount * 100) if target_amount > 0 else 0, 100.0))

    reverse_amount = target_amount * (CONFIG["REVERSE_LOSS_PERCENT"] / 100.0)
    reverse_tp_amount = target_amount * (CONFIG["REVERSE_TP_PERCENT"] / 100.0)
    reverse_enabled = CONFIG["ENABLE_REVERSE"]
    rev_color = "bright_magenta" if reverse_enabled else "dim white"
    rev_label = f"-{CONFIG['REVERSE_LOSS_PERCENT']:.0f}%  (-{reverse_amount:,.2f} {acc.currency})"
    if not reverse_enabled:
        rev_label += "  [disabled]"

    big = Text()
    big.append(f"{target_amount:,.2f}", style="bold bright_yellow")
    big.append(f" {acc.currency}", style="bold yellow")
    big.append("\n")
    big.append(f"{CONFIG['TARGET_PROFIT_PERCENT']}% of balance ", style="dim white")
    big.append(f"({balance:,.2f})", style="dim cyan")

    sub = Text()
    sub.append("\n\nNative progress  ", style="dim white")
    sub.append(f"{pct:5.1f}%", style=f"bold {'bright_green' if pct >= 100 else 'bright_cyan'}")
    sub.append("     Remaining  ", style="dim white")
    sub.append(f"{remaining:,.2f}\n", style="bold bright_magenta")
    sub.append("⟲ Reversing at  ", style=f"bold {rev_color}")
    sub.append(rev_label + "\n", style=f"bold {rev_color}")
    if reverse_enabled:
        sub.append("   Reverse TP:  ", style="dim white")
        sub.append(f"+{CONFIG['REVERSE_TP_PERCENT']:.0f}%  (+{reverse_tp_amount:,.2f} {acc.currency})",
                   style="bold bright_green")

    border = "bright_yellow" if reverse_enabled else "yellow"
    return Panel(Align.center(Group(Align.center(big), Align.center(sub)), vertical="middle"),
                 title="[bold]🎯 Current Profit Target[/]",
                 border_style=border, box=box.HEAVY)


def build_positions_table():
    positions = sorted(STATE["positions"], key=lambda p: -p.profit)
    table = Table(
        title=f"[bold]📊 Open Positions ({len(positions)})[/]",
        box=box.SIMPLE_HEAVY,
        border_style="bright_magenta",
        header_style="bold bright_white on grey23",
        expand=True,
        show_lines=False,
    )
    table.add_column("Ticket", justify="right", style="dim cyan")
    table.add_column("Tag", justify="center", width=4)
    table.add_column("Prot", justify="center", width=4)
    table.add_column("Symbol", style="bold white")
    table.add_column("Side", justify="center")
    table.add_column("Volume", justify="right")
    table.add_column("SL", justify="right")
    table.add_column("TP", justify="right")
    table.add_column("Rev%", justify="right", style="dim magenta")
    table.add_column("TicketSL%", justify="right", style="dim red")
    table.add_column("Profit", justify="right")

    if not positions:
        table.add_row("—", "", "", "[dim]No open positions[/]", "", "", "", "", "", "", "")
        return table

    for p in positions:
        pnl_color = "bright_green" if p.profit >= 0 else "bright_red"
        side = "[bright_green]▲ BUY[/]" if p.type == mt5.ORDER_TYPE_BUY else "[bright_red]▼ SELL[/]"
        info = mt5.symbol_info(p.symbol)
        digits = info.digits if info else 5

        if is_reversed_position(p):
            tag = "[bold bright_magenta]⟲[/]"
            symbol_str = f"[bold bright_magenta]{p.symbol}[/]"
        else:
            tag = "[dim]·[/]"
            symbol_str = p.symbol

        sl_str = f"[bright_red]{p.sl:.{digits}f}[/]" if p.sl > 0 else "[dim]—[/]"
        tp_str = f"[bright_green]{p.tp:.{digits}f}[/]" if p.tp > 0 else "[dim]—[/]"

        if p.sl == 0:
            prot = "[dim]—[/]"
        elif (p.type == mt5.ORDER_TYPE_BUY and p.sl >= p.price_open) or \
             (p.type == mt5.ORDER_TYPE_SELL and p.sl <= p.price_open):
            prot = "[bright_green]🛡[/]"
        else:
            prot = "[bright_red]⛔[/]"

        rev_pct = get_reverse_threshold_pct(p.symbol)
        is_override = p.symbol in (CONFIG.get("SYMBOL_REVERSE_THRESHOLDS") or {})
        rev_str = (f"[bold bright_magenta]{rev_pct:.0f}%[/]" if is_override
                   else f"[dim]{rev_pct:.0f}%[/]")

        tsl_pct = get_position_sl_percent(p.symbol)
        tsl_str = f"[bold bright_red]{tsl_pct:.2f}%[/]" if tsl_pct > 0 else "[dim]—[/]"

        table.add_row(
            str(p.ticket),
            tag,
            prot,
            symbol_str,
            side,
            f"{p.volume:.2f}",
            sl_str,
            tp_str,
            rev_str,
            tsl_str,
            f"[{pnl_color}]{p.profit:+,.2f}[/]",
        )
    return table


def build_symbol_locks_panel():
    locks = CONFIG.get("SYMBOL_PROFIT_LOCKS") or {}
    loss_locks = CONFIG.get("SYMBOL_LOSS_LOCKS") or {}
    thresholds = CONFIG.get("SYMBOL_REVERSE_THRESHOLDS") or {}
    pos_sl_map = CONFIG.get("SYMBOL_POSITION_SL_PERCENT") or {}

    symbols = list(dict.fromkeys(
        list(locks.keys()) + list(loss_locks.keys())
        + list(thresholds.keys()) + list(pos_sl_map.keys())
    ))

    if not symbols:
        return Panel("[dim]No symbol overrides configured.[/]",
                     title="[bold]🔒 Symbol Overrides[/]",
                     border_style="bright_cyan", box=box.ROUNDED)

    acc = STATE["account"]
    balance = acc.balance if acc else 0.0

    symbol_pnl = defaultdict(float)
    for p in STATE["positions"]:
        symbol_pnl[p.symbol] += p.profit

    table = Table(box=box.SIMPLE, expand=True, padding=(0, 1),
                  header_style="bold bright_white on grey23", show_edge=False)
    table.add_column("Symbol", style="bold white")
    table.add_column("Lock%", justify="right", style="dim cyan")
    table.add_column("Lock", justify="right", style="cyan")
    table.add_column("Stop%", justify="right", style="dim red")
    table.add_column("Stop", justify="right", style="bright_red")
    table.add_column("TicketSL%", justify="right", style="dim red")
    table.add_column("Rev%", justify="right", style="bright_magenta")

    for sym in symbols:
        pnl = symbol_pnl.get(sym, 0.0)

        if sym in locks:
            pct = locks[sym]
            threshold = balance * (pct / 100.0)
            progress = max(0.0, min(pnl / threshold * 100, 100.0)) if threshold > 0 else 0
            color = "bright_green" if progress >= 100 else ("yellow" if progress >= 70 else "cyan")
            lock_pct_str = f"{pct:.2f}%"
            lock_prog_str = f"[{color}]{progress:.0f}%[/]"
        else:
            lock_pct_str = "[dim]—[/]"
            lock_prog_str = "[dim]—[/]"

        if sym in loss_locks:
            lpct = loss_locks[sym]
            lthreshold = balance * (lpct / 100.0)
            lprogress = max(0.0, min((-pnl) / lthreshold * 100, 100.0)) if lthreshold > 0 else 0
            lcolor = "bright_red" if lprogress >= 100 else ("yellow" if lprogress >= 70 else "dim red")
            stop_pct_str = f"{lpct:.2f}%"
            stop_prog_str = f"[{lcolor}]{lprogress:.0f}%[/]"
        else:
            stop_pct_str = "[dim]—[/]"
            stop_prog_str = "[dim]—[/]"

        if sym in pos_sl_map:
            tsl_str = f"[bold bright_red]{pos_sl_map[sym]:.2f}%[/]"
        elif CONFIG["POSITION_SL_PERCENT"] > 0:
            tsl_str = f"[dim]{CONFIG['POSITION_SL_PERCENT']:.2f}%[/]"
        else:
            tsl_str = "[dim]—[/]"

        rev_pct = thresholds.get(sym)
        rev_str = f"[bright_magenta]{rev_pct:.1f}%[/]" if rev_pct is not None else "[dim]—[/]"

        table.add_row(
            sym,
            lock_pct_str,
            lock_prog_str,
            stop_pct_str,
            stop_prog_str,
            tsl_str,
            rev_str,
        )

    return Panel(table, title="[bold]🔒 Symbol Overrides[/]",
                 border_style="bright_cyan", box=box.ROUNDED)


def build_status_panel():
    status = STATE["status"]
    color = "bright_green" if "Monitoring" in status else (
        "bright_yellow" if ("Target" in status or "Closing" in status or "Waiting" in status)
        else "bright_red")

    wins = STATE["wins"]
    losses = STATE["losses"]
    total = wins + losses
    wr = (wins / total * 100) if total > 0 else 0.0
    wr_color = "bright_green" if wr >= 60 else ("yellow" if wr >= 40 else "bright_red")

    rev_count = STATE["reversed_count"]
    rev_color = "bright_magenta" if rev_count > 0 else "dim white"
    loss_locked = sum(STATE.get("loss_locked_symbols_this_session", {}).values())
    ticket_sl_count = ANALYTICS["totals"].get("ticket_sl_moves", 0)

    txt = Text()
    txt.append("● ", style=color)
    txt.append(status, style=f"bold {color}")
    txt.append("\n\nLast action: ", style="dim white")
    txt.append(STATE["last_action"], style="white")
    txt.append("\nAt: ", style="dim white")
    txt.append(STATE["last_action_time"], style="dim cyan")
    txt.append("\n\nClosed: ", style="dim white")
    txt.append(f"{wins}W", style="bright_green")
    txt.append(" / ", style="dim white")
    txt.append(f"{losses}L", style="bright_red")
    txt.append("   Win rate: ", style="dim white")
    txt.append(f"{wr:.0f}%", style=f"bold {wr_color}")
    txt.append("\nReversed: ", style="dim white")
    txt.append(f"⟲ {rev_count}", style=f"bold {rev_color}")
    txt.append("   Loss-locked: ", style="dim white")
    txt.append(f"⛔ {loss_locked}", style="bold bright_red" if loss_locked else "dim white")
    txt.append("   Ticket SL: ", style="dim white")
    txt.append(f"🎯 {ticket_sl_count}", style="bold bright_red" if ticket_sl_count else "dim white")
    txt.append("\nGlobal trigger: ", style="dim white")
    txt.append(f"-{CONFIG['REVERSE_LOSS_PERCENT']:.0f}%", style="bright_magenta")
    txt.append("\n\nTarget: ", style="dim white")
    txt.append(f"{CONFIG['TARGET_PROFIT_PERCENT']}%", style="bright_yellow")
    txt.append("   Max DD: ", style="dim white")
    txt.append(f"{CONFIG['MAX_DRAWDOWN_PERCENT']}%", style="bright_red")

    return Panel(txt, title="[bold]⚙ Status[/]", border_style=color, box=box.ROUNDED)


def build_log_panel():
    lines = STATE["log"][-8:] or ["[dim]No events yet[/]"]
    txt = Text()
    for line in lines:
        if line.startswith("⟲"):
            txt.append(line + "\n", style="bold bright_magenta")
        elif line.startswith("🔒"):
            txt.append(line + "\n", style="bold bright_cyan")
        elif line.startswith("⛔"):
            txt.append(line + "\n", style="bold bright_red")
        elif line.startswith("✔"):
            txt.append(line + "\n", style="bright_green")
        elif line.startswith("✖"):
            txt.append(line + "\n", style="bright_red")
        else:
            txt.append(line + "\n", style="white")
    return Panel(txt, title="[bold]📜 Recent Events[/]", border_style="grey50", box=box.ROUNDED)


def build_layout():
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
        Layout(name="account", ratio=3),
        Layout(name="targets", ratio=2),
        Layout(name="profit_target", ratio=3),
        Layout(name="status", ratio=2),
    )
    layout["right"].split_column(
        Layout(name="positions", ratio=3),
        Layout(name="bottom", ratio=2),
    )
    layout["right"]["bottom"].split_row(
        Layout(name="locks", ratio=45),
        Layout(name="log", ratio=55),
    )

    layout["header"].update(build_header())
    layout["left"]["account"].update(build_account_panel())
    layout["left"]["targets"].update(build_targets_panel())
    layout["left"]["profit_target"].update(build_profit_target_panel())
    layout["left"]["status"].update(build_status_panel())
    layout["right"]["positions"].update(build_positions_table())
    layout["right"]["bottom"]["locks"].update(build_symbol_locks_panel())
    layout["right"]["bottom"]["log"].update(build_log_panel())

    footer = Panel(
        Align.center(Text("Press Ctrl+C to stop the monitor", style="dim white")),
        border_style="grey50", box=box.ROUNDED,
    )
    layout["footer"].update(footer)
    return layout


# =================================================
# STATE UPDATE
# =================================================
def update_state():
    acc = mt5.account_info()
    if acc is None:
        STATE["status"] = "Connection lost – retrying..."
        return

    if STATE["starting_balance"] == 0.0:
        STATE["starting_balance"] = acc.balance

    STATE["account"] = acc
    positions = mt5.positions_get()
    STATE["positions"] = list(positions) if positions else []
    STATE["total_pnl"] = sum(p.profit for p in STATE["positions"])
    STATE["target_amount"] = acc.balance * (CONFIG["TARGET_PROFIT_PERCENT"] / 100.0)

    if acc.equity > STATE["peak_equity"]:
        STATE["peak_equity"] = acc.equity

    if STATE["peak_equity"] > 0:
        dd_abs = STATE["peak_equity"] - acc.equity
        dd_pct = dd_abs / STATE["peak_equity"] * 100
        STATE["current_dd_abs"] = max(dd_abs, 0)
        STATE["current_dd_pct"] = max(dd_pct, 0)
    else:
        STATE["current_dd_abs"] = 0
        STATE["current_dd_pct"] = 0


# =================================================
# MAIN
# =================================================
def main():
    global MT5_TERMINAL_PATH

    cli_arg = None
    flags = set()

    i = 1
    positional = []
    while i < len(sys.argv):
        arg = sys.argv[i]
        if arg == "--terminal" and i + 1 < len(sys.argv):
            MT5_TERMINAL_PATH = sys.argv[i + 1]
            i += 2
            continue
        if arg.startswith("--terminal="):
            MT5_TERMINAL_PATH = arg.split("=", 1)[1]
            i += 1
            continue
        if arg.startswith("--") or arg.startswith("-"):
            flags.add(arg)
            i += 1
            continue
        positional.append(arg)
        i += 1

    if positional:
        cli_arg = positional[0]

    if MT5_TERMINAL_PATH:
        console.print(f"[bright_cyan]◆ Terminal override:[/] {MT5_TERMINAL_PATH}")
    else:
        console.print("[dim]◆ Using default MT5 terminal[/]")

    force_interactive = "--config" in flags or "-c" in flags
    config_source = None

    if force_interactive:
        config_source = config_mode(initial_cfg=None, save_to=None)
    else:
        cfg, src = resolve_config(cli_arg)
        if cfg is not None:
            apply_config(cfg)
            config_source = src

            # ── DIAGNOSTIC ── confirm loss-lock config was actually loaded
            console.print(
                f"[cyan]◆ Loaded loss locks:[/] "
                f"{len(CONFIG.get('SYMBOL_LOSS_LOCKS') or {})} symbols"
            )
            console.print(
                f"[cyan]◆ Loaded per-ticket SL:[/] "
                f"{len(CONFIG.get('SYMBOL_POSITION_SL_PERCENT') or {})} symbols"
            )
            console.print(
                f"[cyan]◆ Global POSITION_SL_PERCENT:[/] "
                f"{CONFIG.get('POSITION_SL_PERCENT')}"
            )
            # ── END DIAGNOSTIC ──

            if not mt5_init():
                sys.exit(1)
        else:
            config_source = config_mode(initial_cfg=None, save_to=None)

    STATE["config_source"] = config_source

    load_analytics()

    if CONFIG["SHOW_DIAGNOSTICS"]:
        diagnose_symbols()

    STATE["status"] = "Monitoring..."
    with Live(build_layout(), console=console, refresh_per_second=4, screen=True) as live:
        try:
            while True:
                update_state()
                detect_sl_tp_exits()

                for pos in STATE["positions"]:
                    if pos.ticket not in STATE["captured_entries"]:
                        try:
                            ml_entry_snapshot(pos)
                        except Exception as e:
                            console.print(f"[yellow]⚠ Entry snapshot failed: {e}[/]")
                        STATE["captured_entries"].add(pos.ticket)

                    try:
                        closed_reason = ensure_position_stop_loss(pos)
                        if closed_reason:
                            STATE["last_action"] = f"⛔ Ticket SL closed #{pos.ticket} {pos.symbol}"
                            STATE["last_action_time"] = datetime.now().strftime("%H:%M:%S")
                    except Exception as e:
                        console.print(f"[yellow]⚠ Ticket SL failed: {e}[/]")

                live.update(build_layout())

                # 1) Breakeven + profit lock
                sl_moved = manage_all_positions_sl()
                if sl_moved:
                    STATE["last_action"] = f"🛡 SL updated on {sl_moved} position(s)"
                    STATE["last_action_time"] = datetime.now().strftime("%H:%M:%S")
                    time.sleep(0.3)
                    update_state()
                    live.update(build_layout())

                # 2) Per-symbol profit locks
                symbol_locks = check_symbol_profit_locks()
                if symbol_locks:
                    summary = " | ".join(
                        f"{s} +{pnl:,.2f} ({pct}%)"
                        for s, c, f, pnl, bal, pct in symbol_locks
                    )
                    STATE["last_action"] = f"🔒 {summary}"
                    STATE["last_action_time"] = datetime.now().strftime("%H:%M:%S")
                    time.sleep(1)
                    update_state()
                    live.update(build_layout())

                # 2b) Per-symbol loss locks
                symbol_loss_locks = check_symbol_loss_locks()
                if symbol_loss_locks:
                    summary = " | ".join(
                        f"{s} {pnl:,.2f} (-{pct}%)"
                        for s, c, f, pnl, bal, pct in symbol_loss_locks
                    )
                    STATE["last_action"] = f"⛔ {summary}"
                    STATE["last_action_time"] = datetime.now().strftime("%H:%M:%S")
                    time.sleep(1)
                    update_state()
                    live.update(build_layout())

                # 3) Reverse check
                reversed_now = check_and_reverse()
                if reversed_now:
                    STATE["last_action"] = f"⟲ Reversed {reversed_now} position(s)"
                    STATE["last_action_time"] = datetime.now().strftime("%H:%M:%S")
                    time.sleep(1)
                    update_state()
                    live.update(build_layout())

                # 4) Global profit target — ONLY native positions count
                target = STATE["target_amount"]
                native_positions, reversed_positions = split_positions()
                native_pnl = sum(p.profit for p in native_positions)

                if target > 0 and native_pnl >= target and native_positions:
                    STATE["status"] = "Target reached – Closing native positions..."
                    live.update(build_layout())

                    closed, failed = close_all_positions(native_only=True)
                    STATE["last_action"] = f"Closed {closed} native | Failed {failed}"
                    STATE["last_action_time"] = datetime.now().strftime("%H:%M:%S")
                    STATE["status"] = "Native closed ✔ (reversals still running)"

                    time.sleep(1)
                    update_state()
                    live.update(build_layout())

                    if CONFIG["CLOSE_AFTER_TARGET"]:
                        STATE["status"] = "Waiting for reversed positions to close..."
                        live.update(build_layout())
                        while any(is_reversed_position(p) for p in STATE["positions"]):
                            update_state()
                            live.update(build_layout())
                            time.sleep(CONFIG["CHECK_INTERVAL_SECONDS"])
                        break

                time.sleep(CONFIG["CHECK_INTERVAL_SECONDS"])

        except KeyboardInterrupt:
            STATE["status"] = "Stopped by user"
            live.update(build_layout())
            time.sleep(1)

    mt5.shutdown()
    console.print("\n[bold green]✔ MT5 connection closed. Goodbye.[/]")


if __name__ == "__main__":
    main()
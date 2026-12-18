"""
signal_bot.py — v6 — fixes:
  - retcode=10027 (AutoTrading disabled): startup check + clear message
  - retcode=10014 (Invalid volume): enforce min/max after weight multiplication
  - retcode=10030 (Unsupported filling mode): retry chain from money_management_alpha.py
  - logs every evaluation to JSONL (verbose mode)
"""

import sys
import json
import time
import argparse
import numpy as np
import pandas as pd
from pathlib import Path
from datetime import datetime, timezone

try:
    import MetaTrader5 as mt5
except ImportError:
    print("ERROR: MetaTrader5 not installed.")
    sys.exit(1)

from rich.console import Console, Group
from rich.table import Table
from rich.panel import Panel
from rich.live import Live
from rich.text import Text
from rich.align import Align
from rich import box

STRATEGIES_ROOT = Path(
    r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement"
    r"\genX-feature-dashboard-enhancement"
)
sys.path.insert(0, str(STRATEGIES_ROOT))

from strategies.scalping_rsi_vwma import ScalpingStrategyRSI_VWMA
from strategies.trend_following_adx import TrendFollowingADX

console = Console()


# ==================================================================
# CONFIG
# ==================================================================
DEFAULT_CONFIG = {
    "MT5_TERMINAL_PATH": None,
    "DRY_RUN": False,
    "MAGIC_NUMBER": 20261007,
    "SYMBOL_SUFFIX": "",
    "RISK_PER_TRADE_PCT": 2.0,
    "MAX_POSITIONS": 2,
    "MAX_POSITIONS_PER_SYMBOL": 1,
    "MAX_DAILY_TRADES": 10,
    "FLIP_ON_CLOSE": False,
    "SIGNALS": [
        {"name": "painx_rsi", "symbol": "MAX PainX 2000", "timeframe": "M1",
         "strategy": "ScalpingStrategyRSI_VWMA", "spread": 7.36, "weight": 0.60},
        {"name": "switchx_rsi", "symbol": "SwitchX 600", "timeframe": "M1",
         "strategy": "ScalpingStrategyRSI_VWMA", "spread": 5.00, "weight": 0.20},
        {"name": "breakx_adx", "symbol": "BreakX 600", "timeframe": "M1",
         "strategy": "TrendFollowingADX", "spread": 5.00, "weight": 0.20},
    ],
    "CHECK_INTERVAL_SECONDS": 5,
    "HISTORY_BARS": 300,
    "SL_ATR_MULT": 1.5,
    "TP_ATR_MULT": 2.0,
    "MAX_SLIPPAGE_POINTS": 100,
    "SIGNAL_LOG": "signal_bot_signals.jsonl",
    "TRADE_LOG": "signal_bot_trades.jsonl",
    "SKIP_LOG": "signal_bot_skipped.jsonl",
}


STRATEGY_MAP = {
    "ScalpingStrategyRSI_VWMA": ScalpingStrategyRSI_VWMA,
    "TrendFollowingADX": TrendFollowingADX,
}


CONFIG_RUNTIME = {}

STATE = {
    "last_bar_time": {},
    "signals_today": 0,
    "trades_today": 0,
    "today": None,
    "last_scan_time": None,
    "scan_ms": None,
    "log": [],
    "last_results": {},
    "startup_balance": 0.0,
    "processed": set(),
}

OHLC_CACHE = {}


# ==================================================================
# UTILITIES
# ==================================================================
def now_utc():
    return datetime.now(timezone.utc)


def append_jsonl(path, row):
    try:
        with Path(path).open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, default=str) + "\n")
    except Exception as e:
        STATE["log"].append(f"✖ log write failed: {e}")


def log_event(msg):
    STATE["log"].append(msg)


# ==================================================================
# MT5 HELPERS
# ==================================================================
def mt5_init(terminal_path=None):
    if terminal_path:
        if not Path(terminal_path).exists():
            console.print(f"[red]✖ Terminal not found:[/] {terminal_path}")
            return False
        ok = mt5.initialize(terminal_path)
    else:
        ok = mt5.initialize()

    if not ok:
        console.print(f"[red]✖ MT5 init failed:[/] {mt5.last_error()}")
        return False

    ti = mt5.terminal_info()
    if ti is None:
        console.print("[red]✖ terminal_info() returned None[/]")
        mt5.shutdown()
        return False

    if not ti.trade_allowed:
        console.print("[red]✖ ALGO TRADING DISABLED IN MT5 TERMINAL[/]")
        console.print("[yellow]→ Click the 'Algo Trading' button in the MT5 toolbar[/]")
        console.print("[yellow]→ Or: Tools → Options → Expert Advisors → "
                      "check 'Allow algorithmic trading'[/]")
        mt5.shutdown()
        return False

    acc = mt5.account_info()
    if acc is None:
        console.print("[red]✖ Not logged in[/]")
        mt5.shutdown()
        return False

    console.print(
        f"[green]✔ MT5 connected:[/] {acc.name} #{acc.login} "
        f"({acc.server}) balance={acc.balance} {acc.currency}"
    )
    console.print(f"[green]✔ Algo Trading ENABLED[/]")
    return True


# --- Exact copy from money_management_alpha.py ---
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


def _try_filling_modes(order_func, request, preferred):
    """
    Try preferred mode. If rejected with 10030 (Unsupported filling), retry
    with the other two modes. Matches money_management_alpha.py.
    """
    alt_modes = [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN]
    alt_modes = [m for m in alt_modes if m != preferred]

    request["type_filling"] = preferred
    result = order_func(request)
    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
        return result, preferred

    if result and result.retcode == 10030:
        for alt in alt_modes:
            request["type_filling"] = alt
            result = order_func(request)
            if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                return result, alt

    return result, request.get("type_filling")


def fetch_ohlc(symbol, tf_str, count):
    tf_map = {"M1": mt5.TIMEFRAME_M1, "M5": mt5.TIMEFRAME_M5, "M15": mt5.TIMEFRAME_M15}
    tf = tf_map.get(tf_str.upper())
    if tf is None:
        return None
    rates = mt5.copy_rates_from_pos(symbol, tf, 0, count)
    if rates is None or len(rates) == 0:
        return None
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s")
    df = df.rename(columns={
        "open": "Open", "high": "High", "low": "Low",
        "close": "Close", "tick_volume": "Volume",
    })
    return df


def our_positions(symbol=None):
    all_pos = mt5.positions_get(symbol=symbol) if symbol else mt5.positions_get()
    if not all_pos:
        return []
    magic = CONFIG_RUNTIME.get("MAGIC_NUMBER", DEFAULT_CONFIG["MAGIC_NUMBER"])
    return [p for p in all_pos if p.magic == magic]


# ==================================================================
# SIGNAL EXTRACTION
# ==================================================================
def evaluate_signal(symbol, tf_str, strat_cls, history_bars):
    rates_now = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_M1, 0, 3)
    if rates_now is None or len(rates_now) < 2:
        return None

    latest_closed_bar_time = pd.to_datetime(rates_now[-2]["time"], unit="s")

    cached = OHLC_CACHE.get(symbol)
    if cached is not None and cached[0] == latest_closed_bar_time:
        df = cached[1]
    else:
        df = fetch_ohlc(symbol, tf_str, history_bars)
        if df is None or len(df) < 50:
            return None
        OHLC_CACHE[symbol] = (latest_closed_bar_time, df)

    df_closed = df.iloc[:-1].reset_index(drop=True)
    if len(df_closed) < 40:
        return None

    strat = strat_cls()
    try:
        ind = strat.precompute_indicators(df_closed)
    except Exception as e:
        return {"error": f"precompute: {e}"}

    idx = len(df_closed) - 1
    try:
        sig = strat.generate_signal_with_indicators(df_closed, ind, idx)
    except Exception as e:
        return {"error": f"signal: {e}"}

    bar_time = df_closed["time"].iloc[idx]
    action = sig.get("action", "HOLD")

    return {
        "symbol": symbol,
        "timeframe": tf_str,
        "bar_time": str(bar_time),
        "action": action,
        "entry": sig.get("entry"),
        "stop_loss": sig.get("stop_loss"),
        "take_profit": sig.get("take_profit"),
        "reason": sig.get("reason", ""),
        "atr": float(ind["atr"][idx]) if "atr" in ind and ind["atr"] is not None else None,
        "close": float(df_closed["Close"].iloc[-1]),
    }


# ==================================================================
# VOLUME COMPUTATION — enforces broker limits
# ==================================================================
def compute_volume(symbol, balance, atr, risk_pct, sl_mult, weight=1.0):
    """
    Compute final volume for the order.
    Applies: risk% → ATR-based sl_distance → weight → min/max clamp.
    Always returns a valid volume that respects broker constraints.
    """
    info = mt5.symbol_info(symbol)
    if info is None or atr is None or atr <= 0:
        return None

    min_vol = info.volume_min or 0.01
    max_vol = info.volume_max or 100.0
    step = info.volume_step or 0.01
    contract_size = info.trade_contract_size or 1.0

    # 1) Base risk amount
    risk_amount = balance * (risk_pct / 100.0)

    # 2) ATR-based SL distance
    sl_distance = atr * sl_mult
    if sl_distance <= 0:
        return None

    # 3) Raw volume (before weight, before limits)
    value_per_lot = sl_distance * contract_size
    if value_per_lot <= 0:
        return None
    raw_vol = risk_amount / value_per_lot

    # 4) Apply signal weight
    weighted = raw_vol * weight

    # 5) Round to step
    rounded = round(weighted / step) * step

    # 6) Clamp to broker limits
    final = max(min_vol, min(max_vol, rounded))

    # 7) Re-round after clamp (in case clamp changed magnitude)
    final = round(final / step) * step
    final = round(final, 2)

    return final


# ==================================================================
# ORDER PLACEMENT
# ==================================================================
def place_order(symbol, action, volume, sl, tp, magic, max_slippage, dry_run):
    tick = mt5.symbol_info_tick(symbol)
    info = mt5.symbol_info(symbol)
    if tick is None or info is None:
        return False, "no tick/info"

    order_type = mt5.ORDER_TYPE_BUY if action == "BUY" else mt5.ORDER_TYPE_SELL
    price = tick.ask if action == "BUY" else tick.bid
    preferred = get_filling_mode(symbol)

    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": volume,
        "type": order_type,
        "price": price,
        "sl": sl,
        "tp": tp,
        "deviation": max_slippage,
        "magic": magic,
        "comment": f"SB-{action}",
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": preferred,
    }

    if dry_run:
        return True, {
            "dry_run": True,
            "request": {k: v for k, v in request.items() if k != "type_filling"},
            "filling_used": preferred,
        }

    result, used_mode = _try_filling_modes(mt5.order_send, request, preferred)

    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
        return True, {
            "ticket": result.order,
            "price": result.price,
            "volume": result.volume,
            "filling_used": used_mode,
        }

    rc = result.retcode if result else None
    cm = result.comment if result else "no result"
    return False, f"retcode={rc} – {cm}"


def close_our_positions(symbol, reason, dry_run):
    to_close = our_positions(symbol)
    if not to_close:
        return 0, "none to close"

    closed = 0
    errors = []

    for pos in to_close:
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            errors.append(f"{pos.ticket}: no tick")
            continue

        close_type = (mt5.ORDER_TYPE_BUY if pos.type == mt5.ORDER_TYPE_SELL
                      else mt5.ORDER_TYPE_SELL)
        price = tick.ask if close_type == mt5.ORDER_TYPE_BUY else tick.bid
        preferred = get_filling_mode(symbol)

        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": pos.volume,
            "type": close_type,
            "position": pos.ticket,
            "price": price,
            "deviation": CONFIG_RUNTIME.get("MAX_SLIPPAGE_POINTS", 100),
            "magic": CONFIG_RUNTIME.get("MAGIC_NUMBER", 0),
            "comment": f"SB-{reason}",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": preferred,
        }

        if dry_run:
            closed += 1
            continue

        result, used_mode = _try_filling_modes(mt5.order_send, request, preferred)
        if result and result.retcode == mt5.TRADE_RETCODE_DONE:
            closed += 1
        else:
            rc = result.retcode if result else None
            cm = result.comment if result else "no result"
            errors.append(f"{pos.ticket}: rc={rc} {cm}")

    return closed, ("; ".join(errors) if errors else "ok")


# ==================================================================
# SKIP LOGGING
# ==================================================================
def log_skip(config, sig, reason):
    append_jsonl(config["SKIP_LOG"], {
        "ts": now_utc().isoformat(),
        "signal_name": sig["signal_name"],
        "symbol": sig["symbol"],
        "bar_time": sig["bar_time"],
        "action": sig["action"],
        "reason": reason,
    })


# ==================================================================
# SCAN AND EXECUTE
# ==================================================================
def scan_signals(config):
    t0 = time.time()
    actionable = []
    acc = mt5.account_info()
    if acc is None:
        return actionable

    all_open = mt5.positions_get() or []
    bot_open = [p for p in all_open if p.magic == config["MAGIC_NUMBER"]]

    if len(bot_open) >= config["MAX_POSITIONS"]:
        log_event(f"⏸ Max positions reached ({len(bot_open)})")
        return actionable

    bot_per_symbol = {}
    for p in bot_open:
        bot_per_symbol[p.symbol] = bot_per_symbol.get(p.symbol, 0) + 1

    for sig_cfg in config["SIGNALS"]:
        name = sig_cfg["name"]
        symbol = sig_cfg["symbol"] + config.get("SYMBOL_SUFFIX", "")
        tf = sig_cfg["timeframe"]
        strat_cls = STRATEGY_MAP.get(sig_cfg["strategy"])
        if strat_cls is None:
            continue

        at_cap = bot_per_symbol.get(symbol, 0) >= config["MAX_POSITIONS_PER_SYMBOL"]
        key = f"{name}:{symbol}"
        last_bar = STATE["last_bar_time"].get(key)

        result = evaluate_signal(symbol, tf, strat_cls, config["HISTORY_BARS"])
        if result is None:
            log_event(f"⚠ {name}: no data")
            continue
        if "error" in result:
            log_event(f"✖ {name}: {result['error']}")
            STATE["last_results"][name] = {
                "symbol": symbol, "action": "ERROR", "bar_time": "—"
            }
            continue

        STATE["last_results"][name] = {
            "symbol": symbol, "action": result["action"],
            "bar_time": result["bar_time"],
        }

        dedup_key = (name, result["bar_time"], result["action"])
        if dedup_key in STATE["processed"]:
            continue
        STATE["processed"].add(dedup_key)

        append_jsonl(config["SIGNAL_LOG"], {
            "ts": now_utc().isoformat(),
            "event": "evaluation",
            "signal_name": name,
            "weight": sig_cfg.get("weight", 1.0),
            **result,
        })

        STATE["last_bar_time"][key] = result["bar_time"]
        result["signal_name"] = name
        result["weight"] = sig_cfg.get("weight", 1.0)

        if result["action"] in ("BUY", "SELL"):
            if at_cap:
                log_event(f"⏸ {name} at cap for {symbol}")
                log_skip(config, result, "at cap for symbol")
            else:
                actionable.append(result)
                log_event(f"◆ {name} {result['action']} bar {result['bar_time'][:19]}")
        elif result["action"] in ("CLOSE_LONG", "CLOSE_SHORT"):
            if bot_per_symbol.get(symbol, 0) > 0:
                actionable.append(result)
                log_event(f"◆ {name} {result['action']}")
            elif config.get("FLIP_ON_CLOSE", False) and not at_cap:
                flipped = dict(result)
                flipped["action"] = "SELL" if result["action"] == "CLOSE_LONG" else "BUY"
                flipped["reason"] = f"FLIP: {result['reason']}"
                actionable.append(flipped)
                log_event(f"◆ {name} FLIP → {flipped['action']}")
            else:
                log_skip(config, result, "no position to close")

    STATE["scan_ms"] = (time.time() - t0) * 1000
    return actionable


def execute_signal(sig, config, dry_run):
    symbol = sig["symbol"]
    action = sig["action"]
    name = sig["signal_name"]
    weight = sig.get("weight", 1.0)

    existing = our_positions(symbol)
    has_position = len(existing) > 0

    if action in ("CLOSE_LONG", "CLOSE_SHORT"):
        if not has_position:
            log_skip(config, sig, "no position (execute stage)")
            return False, "no position to close"
        closed, info = close_our_positions(symbol, action, dry_run)
        log_event(f"✔ {name} closed {closed} pos on {symbol}")
        append_jsonl(config["TRADE_LOG"], {
            "ts": now_utc().isoformat(), "signal_name": name,
            "symbol": symbol, "action": action, "closed": closed,
            "reason": sig.get("reason", ""), "dry_run": dry_run, "ok": True,
        })
        return True, f"closed {closed}"

    if action in ("BUY", "SELL") and has_position:
        log_skip(config, sig, "already in position")
        return False, "already in position"

    acc = mt5.account_info()
    if acc is None:
        log_skip(config, sig, "no account")
        return False, "no account"

    balance = acc.balance

    # --- FIXED: compute_volume handles min/max/step/weight ---
    weighted_vol = compute_volume(
        symbol, balance, sig.get("atr"),
        config["RISK_PER_TRADE_PCT"],
        config["SL_ATR_MULT"],
        weight=weight,
    )
    if weighted_vol is None or weighted_vol <= 0:
        log_skip(config, sig, "volume compute failed")
        log_event(f"✖ {name} volume compute failed")
        return False, "volume compute failed"

    tick = mt5.symbol_info_tick(symbol)
    info = mt5.symbol_info(symbol)
    if tick is None or info is None:
        log_skip(config, sig, "no tick/info")
        return False, "no tick/info"

    digits = info.digits
    entry = tick.ask if action == "BUY" else tick.bid
    atr = sig.get("atr") or 0.0

    if action == "BUY":
        sl = round(entry - config["SL_ATR_MULT"] * atr, digits)
        tp = round(entry + config["TP_ATR_MULT"] * atr, digits)
    else:
        sl = round(entry + config["SL_ATR_MULT"] * atr, digits)
        tp = round(entry - config["TP_ATR_MULT"] * atr, digits)

    log_event(
        f"  → {name} {action} vol={weighted_vol} "
        f"(min={info.volume_min}, max={info.volume_max}, w={weight})"
    )

    ok, info_ret = place_order(symbol, action, weighted_vol, sl, tp,
                                config["MAGIC_NUMBER"],
                                config["MAX_SLIPPAGE_POINTS"],
                                dry_run=dry_run)

    record = {
        "ts": now_utc().isoformat(), "signal_name": name,
        "symbol": symbol, "action": action, "volume": weighted_vol,
        "entry": entry, "sl": sl, "tp": tp, "atr": atr,
        "reason": sig.get("reason", ""), "dry_run": dry_run,
        "ok": ok, "result": info_ret,
    }
    append_jsonl(config["TRADE_LOG"], record)

    if ok:
        STATE["trades_today"] += 1
        log_event(f"✔ {name} {action} {weighted_vol} @ {entry:.{digits}f}")
    else:
        log_event(f"✖ {name} failed: {info_ret}")
        log_skip(config, sig, f"order failed: {info_ret}")

    return ok, info_ret


# ==================================================================
# DASHBOARD
# ==================================================================
def _build_signals_table(config):
    table = Table(box=box.SIMPLE_HEAVY, expand=True,
                  header_style="bold bright_white on grey23")
    table.add_column("Signal", style="bold white", no_wrap=True)
    table.add_column("Symbol", no_wrap=True)
    table.add_column("TF", justify="center", no_wrap=True)
    table.add_column("Action", justify="center", no_wrap=True)
    table.add_column("Bar Time", no_wrap=True)
    table.add_column("Pos", justify="center", no_wrap=True)

    for sig_cfg in config["SIGNALS"]:
        name = sig_cfg["name"]
        symbol = sig_cfg["symbol"] + config.get("SYMBOL_SUFFIX", "")
        tf = sig_cfg["timeframe"]

        cached = STATE["last_results"].get(name)
        if cached is None:
            action = "—"; bar_time = "not scanned"
        else:
            action = cached.get("action", "—")
            bar_time = cached.get("bar_time", "—")[:19]

        pos_count = len(our_positions(symbol))
        pos_str = f"[bright_green]{pos_count}[/]" if pos_count > 0 else "[dim]0[/]"

        action_color = {
            "BUY": "bright_green", "SELL": "bright_red",
            "HOLD": "dim white", "CLOSE_LONG": "yellow",
            "CLOSE_SHORT": "yellow", "ERROR": "red", "—": "dim white",
        }.get(action, "white")

        table.add_row(name, symbol, tf,
                      f"[{action_color}]{action}[/]",
                      bar_time, pos_str)
    return table


def _build_status_panel(config, dry_run):
    acc = mt5.account_info()
    header = Text()
    if acc:
        header.append("Balance: ", style="dim white")
        header.append(f"{acc.balance:,.2f} {acc.currency}", style="bold bright_green")
        header.append("   Equity: ", style="dim white")
        header.append(f"{acc.equity:,.2f}", style="bold bright_cyan")
        header.append("   Margin free: ", style="dim white")
        header.append(f"{acc.margin_free:,.2f}", style="bright_green")
        header.append("   Bot open: ", style="dim white")
        header.append(f"{len(our_positions())}", style="bright_yellow")
    else:
        header.append("No account data", style="red")

    ti = mt5.terminal_info()
    algo_on = ti.trade_allowed if ti else False
    algo_str = "[bright_green]ON[/]" if algo_on else "[bright_red]OFF[/]"

    mode_txt = "[bold yellow]DRY RUN[/]" if dry_run else "[bold bright_green]LIVE[/]"
    scan_ms = f"{STATE['scan_ms']:.0f}ms" if STATE['scan_ms'] is not None else "—"
    footer = Text.from_markup(
        f"{mode_txt}   |   Algo: {algo_str}   |   "
        f"Signals: {STATE['signals_today']}   |   "
        f"Trades: {STATE['trades_today']}   |   "
        f"Last scan: {STATE['last_scan_time'] or '—'} ({scan_ms})"
    )
    return Panel(Group(header, "", footer),
                 title="[bold]⚙ Status[/]", border_style="bright_cyan")


def _build_log_panel():
    if not STATE["log"]:
        return Panel(Text("No events yet", style="dim"),
                     title="[bold]📜 Recent[/]", border_style="grey50")
    lines = STATE["log"][-14:]
    txt = Text()
    for line in lines:
        if line.startswith("✔"):
            txt.append(line + "\n", style="bright_green")
        elif line.startswith("✖"):
            txt.append(line + "\n", style="bright_red")
        elif line.startswith("⏸"):
            txt.append(line + "\n", style="yellow")
        elif line.startswith("◆"):
            txt.append(line + "\n", style="bright_cyan")
        elif line.startswith("⚠"):
            txt.append(line + "\n", style="yellow")
        elif line.startswith("  →"):
            txt.append(line + "\n", style="dim cyan")
        else:
            txt.append(line + "\n", style="white")
    return Panel(txt, title="[bold]📜 Recent[/]", border_style="grey50")


def build_dashboard(config, dry_run):
    header = Text(
        f"◆ SIGNAL BOT v6  |  {now_utc().strftime('%Y-%m-%d %H:%M:%S')} UTC",
        style="bold bright_cyan", justify="center",
    )
    body = Group(
        Align.center(header), "",
        _build_signals_table(config), "",
        _build_status_panel(config, dry_run), "",
        _build_log_panel(),
    )
    return Panel(body, border_style="bright_blue", box=box.DOUBLE)


# ==================================================================
# FORCE SIGNAL
# ==================================================================
def force_signal(config, dry_run, signal_name, action):
    for sig_cfg in config["SIGNALS"]:
        if sig_cfg["name"] != signal_name:
            continue
        symbol = sig_cfg["symbol"] + config.get("SYMBOL_SUFFIX", "")
        tf = sig_cfg["timeframe"]
        strat_cls = STRATEGY_MAP.get(sig_cfg["strategy"])
        if strat_cls is None:
            console.print(f"[red]✖ Unknown strategy for {signal_name}[/]")
            return

        result = evaluate_signal(symbol, tf, strat_cls, config["HISTORY_BARS"])
        if result is None:
            console.print(f"[red]✖ No data for {symbol}[/]")
            return

        result["signal_name"] = signal_name
        result["weight"] = sig_cfg.get("weight", 1.0)
        result["action"] = action.upper()
        result["reason"] = f"FORCED {action}"

        console.print(f"[yellow]⚠ Forcing {signal_name} {action} on {symbol}[/]")
        console.print(f"  Mode: {'DRY RUN' if dry_run else 'LIVE'}")

        info = mt5.symbol_info(symbol)
        if info:
            console.print(f"  Broker min_lot={info.volume_min}  "
                          f"max_lot={info.volume_max}  step={info.volume_step}")

        ok, info_ret = execute_signal(result, config, dry_run)
        console.print(f"[bold]Result:[/] ok={ok}  info={info_ret}")
        return

    console.print(f"[red]✖ Signal '{signal_name}' not in config[/]")


# ==================================================================
# MAIN
# ==================================================================
def main():
    global CONFIG_RUNTIME

    parser = argparse.ArgumentParser()
    parser.add_argument("--terminal", type=str, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--config", type=str, default="signal_bot_config.json")
    parser.add_argument("--force-signal", nargs=2, metavar=("NAME", "ACTION"))
    args = parser.parse_args()

    config = DEFAULT_CONFIG.copy()
    cfg_path = Path(args.config)
    if cfg_path.exists():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            config.update(loaded)
            console.print(f"[green]✔ Loaded config:[/] {cfg_path}")
        except Exception as e:
            console.print(f"[yellow]⚠ Config load failed:[/] {e}")

    if args.terminal:
        config["MT5_TERMINAL_PATH"] = args.terminal

    if args.live:
        dry_run = False
        console.print("[bold bright_green]→ --live flag set[/]")
    else:
        dry_run = args.dry_run or config.get("DRY_RUN", False)

    CONFIG_RUNTIME = config

    console.print("=" * 80)
    console.print("[bold bright_cyan]SIGNAL BOT v6[/]")
    console.print(f"  Mode:        {'DRY RUN' if dry_run else 'LIVE'}")
    console.print(f"  Signals:     {len(config['SIGNALS'])}")
    console.print(f"  Interval:    {config['CHECK_INTERVAL_SECONDS']}s")
    console.print(f"  History:     {config['HISTORY_BARS']} bars")
    console.print(f"  Magic:       {config['MAGIC_NUMBER']}")
    console.print("=" * 80)

    if not mt5_init(config["MT5_TERMINAL_PATH"]):
        sys.exit(1)

    console.print("\n[bold]Verifying symbols...[/]")
    missing = []
    for sig_cfg in config["SIGNALS"]:
        sym = sig_cfg["symbol"] + config.get("SYMBOL_SUFFIX", "")
        info = mt5.symbol_info(sym)
        if info is None:
            missing.append(sym)
            console.print(f"  [red]✖[/] {sym}  NOT FOUND")
        else:
            fm = info.filling_mode
            console.print(
                f"  [green]✔[/] {sym}  digits={info.digits}  "
                f"min_lot={info.volume_min}  max_lot={info.volume_max}  "
                f"step={info.volume_step}  fm={fm}"
            )

    if missing:
        console.print(f"\n[red]✖ Missing symbols: {missing}[/]")
        mt5.shutdown()
        sys.exit(1)

    if args.force_signal:
        signal_name, action = args.force_signal
        force_signal(config, dry_run, signal_name, action)
        mt5.shutdown()
        return

    STATE["today"] = now_utc().date().isoformat()
    mode_str = "DRY RUN" if dry_run else "LIVE"
    console.print(f"\n[{'yellow' if dry_run else 'red'}]{mode_str} starting...[/]\n")

    try:
        with Live(console=console, refresh_per_second=1, screen=True) as live:
            while True:
                today = now_utc().date().isoformat()
                if today != STATE["today"]:
                    STATE["today"] = today
                    STATE["signals_today"] = 0
                    STATE["trades_today"] = 0
                    log_event(f"── new day: {today} ──")

                signals = scan_signals(config)
                STATE["signals_today"] += len(signals)
                STATE["last_scan_time"] = now_utc().strftime("%H:%M:%S")

                for sig in signals:
                    if STATE["trades_today"] >= config["MAX_DAILY_TRADES"]:
                        log_event("⏸ Daily trade limit")
                        break
                    execute_signal(sig, config, dry_run)

                STATE["log"] = STATE["log"][-30:]
                live.update(build_dashboard(config, dry_run))
                time.sleep(config["CHECK_INTERVAL_SECONDS"])

    except KeyboardInterrupt:
        console.print("\n[yellow]Stopped by user[/]")
    finally:
        mt5.shutdown()
        console.print("[green]✔ MT5 disconnected[/]")


if __name__ == "__main__":
    main()
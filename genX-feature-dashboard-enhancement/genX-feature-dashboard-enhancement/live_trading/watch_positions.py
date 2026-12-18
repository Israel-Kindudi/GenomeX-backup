"""
watch_positions.py — Continuous position monitor with built-in conflict resolver.

Runs in a loop:
  • Fetches live positions from MT5
  • Checks each against the edge matrix router
  • Detects BUY/SELL conflicts on the same symbol
  • Runs the ConflictResolver to generate a plan
  • Optionally executes the plan (closes conflicting positions)

Usage:
    python watch_positions.py                    # monitor only, 30s refresh
    python watch_positions.py --once             # single snapshot
    python watch_positions.py --interval 10      # 10s refresh
    python watch_positions.py --execute          # actually close conflicting positions
    python watch_positions.py --execute --yes    # no confirmation prompt
    python watch_positions.py --no-color         # plain text
    python watch_positions.py --recent-trades 30 # show at least 20 recent closed trades
"""
import argparse
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# PATH SETUP
# ---------------------------------------------------------------------------
PROJECT_ROOT = Path(r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement")
LIVE_TRADING_DIR = PROJECT_ROOT / "live_trading"
MATRIX_DIR = PROJECT_ROOT / "optimized_strategies"
ROTATION_FILE = MATRIX_DIR / "matrix_rotation.json"

for _p in (PROJECT_ROOT, LIVE_TRADING_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


TREND_CONFIRMATION_STRATEGIES = (
    "Trend Following (default)",
    "Trend Following ADX (default)",
    "Trend PMax+NSM (default)",
)
DEFAULT_QUANTX_STRATEGY = None
DEFAULT_CONFIRMATION_STRATEGY = "quantX: triple_confirmation"
MIN_RECENT_TRADES = 20


def _recent_closed_trades(mt5, limit=MIN_RECENT_TRADES, now=None):
    """Fetch the newest closed deal records, expanding the history window as needed."""
    now = now or datetime.now(timezone.utc)
    closed_entries = {
        getattr(mt5, "DEAL_ENTRY_OUT", 1),
        getattr(mt5, "DEAL_ENTRY_OUT_BY", 3),
        getattr(mt5, "DEAL_ENTRY_INOUT", 2),
    }
    window_days = 30
    max_window_days = 3650

    while True:
        try:
            deals = mt5.history_deals_get(now - timedelta(days=window_days), now)
        except Exception as exc:
            return [], f"history_deals_get failed: {exc}"
        if deals is None:
            return [], f"history_deals_get failed: {mt5.last_error()}"

        closed = [deal for deal in deals if getattr(deal, "entry", None) in closed_entries]
        closed.sort(
            key=lambda deal: (
                int(getattr(deal, "time_msc", 0) or 0),
                int(getattr(deal, "time", 0) or 0),
                int(getattr(deal, "ticket", 0) or 0),
            ),
            reverse=True,
        )
        if len(closed) >= limit or window_days >= max_window_days:
            break
        window_days = min(window_days * 2, max_window_days)

    trades = []
    for deal in closed[:limit]:
        timestamp = getattr(deal, "time", 0) or 0
        deal_type = getattr(deal, "type", None)
        if deal_type == getattr(mt5, "DEAL_TYPE_BUY", 0):
            direction = "BUY"
        elif deal_type == getattr(mt5, "DEAL_TYPE_SELL", 1):
            direction = "SELL"
        else:
            direction = "UNKNOWN"
        trades.append({
            "time": datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")
            if timestamp else "unknown",
            "ticket": getattr(deal, "ticket", 0),
            "position_id": getattr(deal, "position_id", 0),
            "symbol": getattr(deal, "symbol", "UNKNOWN"),
            "direction": direction,
            "volume": float(getattr(deal, "volume", 0) or 0),
            "profit": float(getattr(deal, "profit", 0) or 0),
        })
    return trades, None


def _load_market_context(mt5, symbol):
    import pandas as pd

    timeframe = getattr(mt5, "TIMEFRAME_H1", None)
    if timeframe is None:
        return None
    try:
        rates = mt5.copy_rates_from_pos(symbol, timeframe, 1, 500)
    except Exception:
        return None
    if rates is None or len(rates) < 100:
        return None

    frame = pd.DataFrame(rates)
    frame.columns = [str(column).lower() for column in frame.columns]
    required = {"open", "high", "low", "close"}
    if not required.issubset(frame.columns):
        return None
    frame = frame.rename(columns={
        "open": "Open", "high": "High", "low": "Low", "close": "Close",
    })
    volume_column = "tick_volume" if "tick_volume" in frame.columns else "real_volume"
    if volume_column in frame.columns:
        frame["Volume"] = frame[volume_column].astype(float)
        frame["volume"] = frame[volume_column].astype(float)

    try:
        from mining.market_regime_detector_live import LiveRegimeDetector

        detector = LiveRegimeDetector(lookback=100)
        regime, metrics = detector.detect(frame, dt_utc=datetime.now(timezone.utc))
        return {
            "frame": frame,
            "regime": regime.name,
            "session": metrics.get("session", "UNKNOWN"),
            "metrics": metrics,
        }
    except Exception:
        return None


def _action_direction(action):
    action = str(action or "").upper()
    if action in ("BUY", "CLOSE_SHORT"):
        return 1
    if action in ("SELL", "CLOSE_LONG"):
        return -1
    return 0


def _evaluate_confirmation(frame, direction, regime, position_strategy,
                           quantx_strategy, confirmation_strategy,
                           strategy_class_map, default_params):
    if quantx_strategy is None:
        quantx_strategies = sorted(
            name for name in strategy_class_map
            if name.startswith("quantX:")
        )
    elif isinstance(quantx_strategy, str):
        quantx_strategies = [quantx_strategy]
    else:
        quantx_strategies = list(quantx_strategy)

    if str(position_strategy).startswith("quantX:"):
        quantx_strategies.append(position_strategy)
    strategy_names = list(dict.fromkeys((
        *quantx_strategies,
        *TREND_CONFIRMATION_STRATEGIES,
        confirmation_strategy,
    )))
    votes = []

    for strategy_name in strategy_names:
        strategy_class = strategy_class_map.get(strategy_name)
        if strategy_class is None:
            continue
        try:
            strategy = strategy_class(**default_params.get(strategy_name, {}))
            signal = strategy.generate_signal(frame)
            if not isinstance(signal, dict):
                continue
            vote = _action_direction(signal.get("action"))
            confidence = float(signal.get("confidence", 100))
            if vote and confidence >= 50:
                votes.append({
                    "source": strategy_name,
                    "direction": vote,
                    "action": signal.get("action"),
                })
        except Exception:
            continue

    regime_vote = {
        "STRONG_TREND_UP": 1,
        "STRONG_TREND_DOWN": -1,
    }.get(regime)
    if regime_vote:
        votes.append({"source": "regime", "direction": regime_vote,
                      "action": regime})

    target = 1 if direction == "BUY" else -1
    support = sum(vote["direction"] == target for vote in votes)
    opposition = sum(vote["direction"] == -target for vote in votes)
    if opposition >= 2 and opposition > support:
        state = "weak"
    elif support >= 2 and support > opposition:
        state = "confirmed"
    else:
        state = "uncertain"
    return {
        "state": state,
        "support": support,
        "opposition": opposition,
        "votes": votes,
        "regime": regime,
    }


# ---------------------------------------------------------------------------
# COLOR HELPERS
# ---------------------------------------------------------------------------
class Color:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    BLUE = "\033[34m"
    MAGENTA = "\033[35m"
    CYAN = "\033[36m"
    WHITE = "\033[37m"
    BG_RED = "\033[41m"
    BG_GREEN = "\033[42m"
    BG_YELLOW = "\033[43m"


class NoColor:
    RESET = BOLD = DIM = ""
    RED = GREEN = YELLOW = BLUE = MAGENTA = CYAN = WHITE = ""
    BG_RED = BG_GREEN = BG_YELLOW = ""


def get_colors(use_color):
    return Color if use_color else NoColor


# ---------------------------------------------------------------------------
# MT5 CLOSE HELPER
# ---------------------------------------------------------------------------
def close_mt5_position(mt5, ticket: int) -> tuple:
    """
    Close a single MT5 position by ticket.
    Handles synthetic symbols (which often require RETURN filling).
    Retries across all modes on 10030 (INVALID_FILL).
    Returns (success, message).
    """
    try:
        positions = mt5.positions_get(ticket=ticket)
        if not positions or len(positions) == 0:
            return False, f"Position {ticket} not found"

        pos = positions[0]
        symbol = pos.symbol
        volume = pos.volume
        info = mt5.symbol_info(symbol)
        if info is None:
            return False, f"Symbol info missing for {symbol}"

        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            return False, f"No tick for {symbol}"

        if pos.type == mt5.ORDER_TYPE_BUY:
            close_type = mt5.ORDER_TYPE_SELL
            price = tick.bid
        else:
            close_type = mt5.ORDER_TYPE_BUY
            price = tick.ask

        # --- Filling mode strategy ---
        # Synthetics often require RETURN; try it first
        SYNTH_PREFIXES = (
            "GainX", "PainX", "BreakX", "SwitchX", "TrendX", "FlipX",
            "FX Vol", "SFX Vol", "MAX GainX", "MAX PainX", "PlusX",
        )
        is_synthetic = any(symbol.startswith(p) for p in SYNTH_PREFIXES)

        if is_synthetic:
            preferred = [
                mt5.ORDER_FILLING_RETURN,
                mt5.ORDER_FILLING_IOC,
                mt5.ORDER_FILLING_FOK,
            ]
        else:
            preferred = [
                mt5.ORDER_FILLING_IOC,
                mt5.ORDER_FILLING_FOK,
                mt5.ORDER_FILLING_RETURN,
            ]

        last_error = None
        tried = []
        for filling_mode in preferred:
            request = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": symbol,
                "volume": volume,
                "type": close_type,
                "position": ticket,
                "price": price,
                "deviation": 50,
                "magic": 123456,
                "comment": "conflict_resolver",
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": filling_mode,
            }

            result = mt5.order_send(request)
            mode_name = {
                mt5.ORDER_FILLING_FOK: "FOK",
                mt5.ORDER_FILLING_IOC: "IOC",
                mt5.ORDER_FILLING_RETURN: "RETURN",
            }.get(filling_mode, str(filling_mode))
            tried.append(mode_name)

            if result is None:
                last_error = f"order_send None: {mt5.last_error()}"
                continue

            if result.retcode == mt5.TRADE_RETCODE_DONE:
                return True, f"Closed {ticket} at {result.price} (fill={mode_name})"

            # If fill mode is rejected, try next
            if result.retcode == mt5.TRADE_RETCODE_INVALID_FILL:
                last_error = f"INVALID_FILL with {mode_name}"
                continue

            # Other hard errors — fail immediately
            if result.retcode in (
                mt5.TRADE_RETCODE_INVALID_VOLUME,
                mt5.TRADE_RETCODE_INVALID_PRICE,
                mt5.TRADE_RETCODE_MARKET_CLOSED,
                mt5.TRADE_RETCODE_NO_MONEY,
                mt5.TRADE_RETCODE_TRADE_DISABLED,
            ):
                return False, f"retcode {result.retcode}: {result.comment}"

            # Unknown error — log and try next mode
            last_error = f"retcode {result.retcode}: {result.comment}"
            # continue

        return False, f"All fill modes failed (tried={tried}). Last: {last_error}"

    except Exception as e:
        return False, f"Exception: {e}"
# ---------------------------------------------------------------------------
# DIAGNOSTIC SNAPSHOT
# ---------------------------------------------------------------------------
def diagnose_once(router, MT5_TO_GENX_MAP, colors, resolver,
                  quantx_strategy=DEFAULT_QUANTX_STRATEGY,
                  confirmation_strategy=DEFAULT_CONFIRMATION_STRATEGY,
                  recent_trade_limit=MIN_RECENT_TRADES):
    """Return dict with diagnostic data + resolution plans for one snapshot."""
    import MetaTrader5 as mt5

    result = {
        "timestamp": datetime.now(),
        "connected": False,
        "error": None,
        "positions": [],
        "recent_trades": [],
        "recent_trades_error": None,
        "conflicts": [],
        "resolution_plans": [],
        "day": "",
        "phases": [],
        "summary": {},
    }

    try:
        if not mt5.initialize():
            result["error"] = f"MT5 init failed: {mt5.last_error()}"
            return result
    except Exception as e:
        result["error"] = f"MT5 import failed: {e}"
        return result

    account = mt5.account_info()
    if account is None:
        result["error"] = "No account (log into MT5 first)"
        mt5.shutdown()
        return result

    result["connected"] = True
    result["account"] = {
        "login": account.login,
        "server": account.server,
        "balance": account.balance,
        "equity": account.equity,
    }
    result["recent_trades"], result["recent_trades_error"] = _recent_closed_trades(
        mt5, limit=recent_trade_limit
    )

    positions = mt5.positions_get() or []

    now = datetime.now()
    day, phases = router._resolve_day_and_phases(now)
    result["day"] = day
    result["phases"] = phases

    # Regime (best-effort from current positions)
    current_regime = "UNKNOWN"

    by_symbol = defaultdict(list)
    market_contexts = {}
    try:
        from live_trading.live_regime_detection_v2_1 import (
            DEFAULT_PARAMS, STRATEGY_CLASS_MAP, resolve_strategy_comment,
        )
    except Exception:
        DEFAULT_PARAMS = {}
        STRATEGY_CLASS_MAP = {}
        resolve_strategy_comment = lambda comment, names: None

    for pos in positions:
        mt5_symbol = pos.symbol
        genx_symbol = MT5_TO_GENX_MAP.get(mt5_symbol, mt5_symbol)
        direction = "BUY" if pos.type == mt5.ORDER_TYPE_BUY else "SELL"
        comment = pos.comment or ""

        strategy = resolve_strategy_comment(comment, STRATEGY_CLASS_MAP)
        if not strategy and comment.startswith("conflict_resolver"):
            strategy = "conflict_resolver"
        elif not strategy and comment and comment not in ("GenX", "GenX_Close"):
            strategy = comment
        if not strategy:
            strategy = "unknown"

        if genx_symbol not in market_contexts:
            market_contexts[genx_symbol] = _load_market_context(mt5, mt5_symbol)
        context = market_contexts[genx_symbol]
        match = None
        regime = context["regime"] if context else "UNKNOWN"
        session = context["session"] if context else "UNKNOWN"
        if regime != "UNKNOWN":
            current_regime = regime
            try:
                decision = router.decide(strategy, genx_symbol, regime, session, now)
                if decision.allowed:
                    spec = router._matrices.get(decision.matrix_name, {})
                    match = {
                        "regime": regime,
                        "session": session,
                        "matrix": decision.matrix_name,
                        "phase": decision.day_phase,
                        "multiplier": decision.multiplier,
                        "expected_pnl": spec.get("expected_pnl", 0.0),
                    }
            except Exception:
                match = None

        pos_dict = {
            "ticket": pos.ticket,
            "mt5_symbol": mt5_symbol,
            "genx_symbol": genx_symbol,
            "direction": direction,
            "lot": pos.volume,
            "entry_price": pos.price_open,
            "current_price": pos.price_current,
            "profit": pos.profit,
            "sl": pos.sl,
            "tp": pos.tp,
            "comment": comment,
            "strategy": strategy,
            "match": match,
            "market_regime": regime,
            "confirmation": {
                "state": "unavailable", "support": 0,
                "opposition": 0, "votes": [], "regime": regime,
            },
            "entry_time": datetime.fromtimestamp(pos.time) if pos.time else now,
        }
        result["positions"].append(pos_dict)
        by_symbol[genx_symbol].append(pos_dict)

    # Conflict detection
    for symbol, pos_list in by_symbol.items():
        directions = set(p["direction"] for p in pos_list)
        if "BUY" in directions and "SELL" in directions:
            buys = [p for p in pos_list if p["direction"] == "BUY"]
            sells = [p for p in pos_list if p["direction"] == "SELL"]
            result["conflicts"].append({
                "symbol": symbol,
                "buys": buys,
                "sells": sells,
                "net_pnl": sum(p["profit"] for p in pos_list),
            })

    for conflict in result["conflicts"]:
        for position in conflict["buys"] + conflict["sells"]:
            context = market_contexts.get(position["genx_symbol"])
            if not context:
                continue
            position["confirmation"] = _evaluate_confirmation(
                context["frame"],
                position["direction"],
                context["regime"],
                position["strategy"],
                quantx_strategy,
                confirmation_strategy,
                STRATEGY_CLASS_MAP,
                DEFAULT_PARAMS,
            )

    # Run conflict resolver
    if result["conflicts"]:
        try:
            resolver_positions = []
            for p in result["positions"]:
                resolver_positions.append({
                    "ticket": p["ticket"],
                    "symbol": p["genx_symbol"],
                    "direction": p["direction"],
                    "lot": p["lot"],
                    "entry_price": p["entry_price"],
                    "profit": p["profit"],
                    "strategy": p["strategy"],
                    "entry_time": p["entry_time"],
                    "size_multiplier": (p["match"]["multiplier"]
                                        if p["match"] else 1.0),
                    "matrix_source": ("edge_schedule" if p["match"] else "default"),
                    "session": (p["match"]["session"] if p["match"] else "UNKNOWN"),
                    "sl": p["sl"],
                    "market_regime": p["market_regime"],
                    "confirmation_state": p["confirmation"]["state"],
                    "confirmation_support": p["confirmation"]["support"],
                    "confirmation_opposition": p["confirmation"]["opposition"],
                    "confirmation_votes": p["confirmation"]["votes"],
                })

            plans = resolver.resolve(
                positions=resolver_positions,
                regime=current_regime,
                edge_router=router,
                now=now,
            )
            result["resolution_plans"] = plans
        except Exception as e:
            result["resolution_error"] = str(e)

    # Summary
    matched = sum(1 for p in result["positions"] if p["match"])
    unmatched = len(result["positions"]) - matched
    total_pnl = sum(p["profit"] for p in result["positions"])

    result["summary"] = {
        "n_positions": len(result["positions"]),
        "n_recent_trades": len(result["recent_trades"]),
        "n_matched": matched,
        "n_unmatched": unmatched,
        "n_conflicts": len(result["conflicts"]),
        "n_plans": len(result["resolution_plans"]),
        "total_pnl": total_pnl,
    }

    mt5.shutdown()
    return result


# ---------------------------------------------------------------------------
# RENDER
# ---------------------------------------------------------------------------
def render(result, colors, execute_mode: bool):
    """Render one snapshot."""
    C = colors
    lines = []
    lines.append("\033[2J\033[H")  # clear screen

    ts = result["timestamp"].strftime("%Y-%m-%d %H:%M:%S")
    mode_str = f"{C.BG_RED}{C.WHITE} EXECUTE {C.RESET}" if execute_mode else f"{C.DIM}MONITOR{C.RESET}"

    lines.append(f"{C.BOLD}{C.CYAN}{'=' * 92}{C.RESET}")
    lines.append(f"{C.BOLD}{C.CYAN}  LIVE POSITION MONITOR  |  {ts}  |  {mode_str}{C.RESET}")
    lines.append(f"{C.BOLD}{C.CYAN}{'=' * 92}{C.RESET}")

    if result["error"]:
        lines.append(f"{C.BG_RED}{C.WHITE}  ERROR: {result['error']}  {C.RESET}")
        return "\n".join(lines)

    if result["connected"]:
        acct = result["account"]
        day = result["day"]
        phases = ", ".join(result["phases"]) if result["phases"] else C.RED + "NONE" + C.RESET
        lines.append(
            f"  {C.DIM}Account:{C.RESET} {acct['login']}  "
            f"{C.DIM}Equity:{C.RESET} {C.BOLD}{acct['equity']:.2f}{C.RESET}  "
            f"{C.DIM}Balance:{C.RESET} {acct['balance']:.2f}"
        )
        lines.append(f"  {C.DIM}Day:{C.RESET} {day}  {C.DIM}Phases:{C.RESET} {phases}")
    lines.append("")

    # Conflicts banner
    conflicts = result["conflicts"]
    if conflicts:
        lines.append(f"{C.BG_RED}{C.WHITE}  ⚠ CONFLICTS DETECTED: {len(conflicts)} symbol(s)  {C.RESET}")
        for conflict in conflicts:
            sym = conflict["symbol"]
            buys = conflict["buys"]
            sells = conflict["sells"]
            net = conflict["net_pnl"]
            pnl_color = C.GREEN if net >= 0 else C.RED
            lines.append(
                f"  {C.RED}✗ {sym}{C.RESET}: "
                f"{C.GREEN}{len(buys)} BUY{C.RESET} vs "
                f"{C.RED}{len(sells)} SELL{C.RESET}  "
                f"(net: {pnl_color}${net:+.2f}{C.RESET})"
            )
        lines.append("")

    # Resolution plans
    plans = result["resolution_plans"]
    if plans:
        lines.append(f"{C.BOLD}{C.YELLOW}  ⚔ CONFLICT RESOLUTION PLAN{' (will execute)' if execute_mode else ' (dry run)'}{C.RESET}")
        for plan in plans:
            lines.append(f"  {C.YELLOW}▸ {plan.symbol}{C.RESET}  {C.DIM}{plan.reason}{C.RESET}")
            if plan.keep:
                keep_str = ", ".join(
                    f"{p.direction} {p.ticket} ({p.strategy.split(':')[-1].strip()})"
                    for p in plan.keep
                )
                lines.append(f"      {C.GREEN}KEEP:{C.RESET}  {keep_str}")
            if plan.close:
                close_str = ", ".join(
                    f"{p.direction} {p.ticket} (R={p.r_multiple:+.2f})"
                    for p in plan.close
                )
                lines.append(f"      {C.RED}CLOSE:{C.RESET} {close_str}")
        lines.append("")

    # Positions table
    positions = result["positions"]
    if not positions:
        lines.append(f"  {C.DIM}No open positions.{C.RESET}")
    else:
        lines.append(f"  {C.BOLD}{'':2} {'Ticket':<11} {'Symbol':<14} {'Dir':<5} {'Lot':>5} {'Entry':>10} {'Current':>10} {'P&L':>9}  {'Status':<10} {'Matrix':<28}{C.RESET}")
        lines.append(f"  {'-' * 108}")

        for p in positions:
            match = p["match"]

            if p["direction"] == "BUY":
                dir_colored = f"{C.GREEN}BUY  {C.RESET}"
            else:
                dir_colored = f"{C.RED}SELL {C.RESET}"

            pnl = p["profit"]
            pnl_colored = (f"{C.GREEN}${pnl:+.2f}{C.RESET}" if pnl >= 0
                           else f"{C.RED}${pnl:+.2f}{C.RESET}")

            if match:
                status = f"{C.GREEN}AUTH{C.RESET}"
                matrix = match["matrix"] or "-"
                if len(matrix) > 27:
                    matrix = matrix[:24] + "..."
                matrix_str = f"{C.DIM}{matrix}{C.RESET}"
            else:
                status = f"{C.RED}UNAUTH{C.RESET}"
                matrix_str = f"{C.DIM}no match{C.RESET}"

            lines.append(
                f"  {'':2} {p['ticket']:<11} {p['genx_symbol']:<14} "
                f"{dir_colored} {p['lot']:>5.2f} {p['entry_price']:>10.2f} "
                f"{p['current_price']:>10.2f} {pnl_colored:>18}  "
                f"{status:<16} {matrix_str:<35}"
            )

            if match:
                prob = _prob_from_mult(match["multiplier"])
                expected = match["expected_pnl"]
                exp_str = f"${expected:,.0f}" if expected else "-"
                lines.append(
                    f"      {C.DIM}└─ prob={prob:.1%}  "
                    f"regime={match['regime']}  session={match['session']}  "
                    f"matrix_pnl={exp_str}{C.RESET}"
                )
            confirmation = p.get("confirmation", {})
            if confirmation.get("state") != "unavailable":
                lines.append(
                    f"      {C.DIM}confirmation={confirmation['state']} "
                    f"support={confirmation['support']} "
                    f"opposition={confirmation['opposition']} "
                    f"regime={confirmation['regime']}{C.RESET}"
                )
                votes = confirmation.get("votes", [])
                if votes:
                    vote_summary = ", ".join(
                        f"{vote['source']}={vote['action']}"
                        for vote in votes
                    )
                    lines.append(f"      {C.BOLD}CONFLUENCE:{C.RESET} {vote_summary}")

    recent_trades = result.get("recent_trades", [])
    lines.append("")
    lines.append(f"  {C.BOLD}RECENT CLOSED TRADES ({len(recent_trades)}){C.RESET}")
    if result.get("recent_trades_error"):
        lines.append(
            f"  {C.YELLOW}History unavailable: "
            f"{result['recent_trades_error']}{C.RESET}"
        )
    elif not recent_trades:
        lines.append(f"  {C.DIM}No closed trades found in MT5 history.{C.RESET}")
    else:
        for trade in recent_trades:
            trade_pnl_color = C.GREEN if trade["profit"] >= 0 else C.RED
            lines.append(
                f"  {trade['time']}  {trade['symbol']:<14} {trade['direction']:<7} "
                f"{trade['volume']:>7.2f}  "
                f"{trade_pnl_color}{trade['profit']:+.2f}{C.RESET}  "
                f"ticket={trade['ticket']} position={trade['position_id']}"
            )

    # Summary
    lines.append("")
    lines.append(f"{C.BOLD}{C.CYAN}{'─' * 92}{C.RESET}")
    s = result["summary"]
    total_pnl = s["total_pnl"]
    pnl_color = C.GREEN if total_pnl >= 0 else C.RED

    parts = [
        f"{C.BOLD}Positions:{C.RESET} {s['n_positions']}",
        f"{C.DIM}Recent trades:{C.RESET} {s['n_recent_trades']}",
        f"{C.GREEN}Auth:{C.RESET} {s['n_matched']}",
        f"{C.RED}Unauth:{C.RESET} {s['n_unmatched']}",
    ]
    if s["n_conflicts"]:
        parts.append(f"{C.BG_RED}{C.WHITE}Conflicts: {s['n_conflicts']}{C.RESET}")
    else:
        parts.append(f"{C.GREEN}Conflicts: 0{C.RESET}")
    if s["n_plans"]:
        parts.append(f"{C.YELLOW}Plans: {s['n_plans']}{C.RESET}")
    parts.append(f"{C.DIM}P&L:{C.RESET} {pnl_color}${total_pnl:+.2f}{C.RESET}")

    lines.append("  " + "  |  ".join(parts))
    lines.append(f"{C.BOLD}{C.CYAN}{'─' * 92}{C.RESET}")
    lines.append(f"{C.DIM}  Ctrl+C to exit  |  Use --execute to close conflicting positions{C.RESET}")

    return "\n".join(lines)


def _prob_from_mult(m):
    if m <= 1.0:
        return 0.55
    if m >= 2.0:
        return 0.65
    return 0.55 + (m - 1.0) * 0.10


# ---------------------------------------------------------------------------
# EXECUTE PLAN
# ---------------------------------------------------------------------------
def execute_plans(plans, colors, require_confirm=True):
    """Execute resolution plans — close the `close` tickets via MT5."""
    C = colors
    import MetaTrader5 as mt5

    if not plans:
        return 0, 0

    # Show what will be closed
    total_close = sum(len(p.close) for p in plans)
    if total_close == 0:
        return 0, 0

    eligible = []
    rejected = []
    for plan in plans:
        print(f"  {C.BOLD}{plan.symbol}:{C.RESET} {plan.reason}")
        for score in plan.close:
            if score.confirmation_state != "weak":
                rejected.append(score)
                print(
                    f"    {C.YELLOW}SKIP{C.RESET} [{score.ticket}] "
                    f"confirmation={score.confirmation_state}; "
                    "only weak positions may be closed"
                )
                continue
            eligible.append((plan, score))

            vote_summary = ", ".join(
                f"{vote.get('source')}={vote.get('action')}"
                for vote in score.confirmation_votes
            ) or "no directional votes"
            print(
                f"    {C.DIM}CONFLUENCE [{score.ticket}]: "
                f"state={score.confirmation_state} "
                f"support={score.confirmation_support} "
                f"opposition={score.confirmation_opposition}; "
                f"votes: {vote_summary}{C.RESET}"
            )

    total_close = len(eligible)
    if total_close == 0:
        print("No weakly confirmed positions eligible to close.")
        return 0, len(rejected)

    print()
    print(f"{C.BOLD}{C.YELLOW}  About to close {total_close} position(s):{C.RESET}")
    for plan, score in eligible:
        print(f"    {C.RED}✗{C.RESET} {plan.symbol} [{score.ticket}] "
              f"{score.direction} R={score.r_multiple:+.2f} "
              f"confirmation={score.confirmation_state}")
    print()

    if require_confirm:
        try:
            resp = input(f"{C.YELLOW}Type 'YES' to confirm: {C.RESET}").strip()
        except (EOFError, KeyboardInterrupt):
            return 0, 0
        if resp != "YES":
            print(f"{C.DIM}Cancelled.{C.RESET}")
            return 0, 0

    if not mt5.initialize():
        print(f"{C.RED}✗ MT5 init failed{C.RESET}")
        return 0, 0

    success = 0
    failed = 0
    for plan, score in eligible:
        ok, msg = close_mt5_position(mt5, score.ticket)
        if ok:
            print(f"  {C.GREEN}✓{C.RESET} {plan.symbol} [{score.ticket}] {msg}")
            success += 1
        else:
            print(f"  {C.RED}✗{C.RESET} {plan.symbol} [{score.ticket}] {msg}")
            failed += 1

    mt5.shutdown()
    print()
    print(f"{C.GREEN}Closed: {success}{C.RESET}  |  {C.RED}Failed: {failed}{C.RESET}  |  "
          f"{C.YELLOW}Skipped: {len(rejected)} non-weak{C.RESET}")
    return success, failed


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="Live position monitor with conflict resolver")
    parser.add_argument("--interval", type=int, default=30)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--no-color", action="store_true")
    parser.add_argument("--execute", action="store_true",
                        help="Actually close conflicting positions")
    parser.add_argument("--yes", action="store_true",
                        help="Skip confirmation prompt when --execute")
    parser.add_argument("--max-iterations", type=int, default=0,
                        help="Stop after N iterations (0 = unlimited)")
    parser.add_argument("--recent-trades", type=int, default=MIN_RECENT_TRADES,
                        help="Number of latest closed trades to display (minimum 20)")
    parser.add_argument("--quantx-strategy", default=None,
                        help="Use only this QuantX strategy for confirmation; default uses all registered QuantX strategies.")
    parser.add_argument("--confirmation-strategy", default=DEFAULT_CONFIRMATION_STRATEGY,
                        help="QuantX confirmation strategy included in voting.")
    args = parser.parse_args()
    if args.recent_trades < MIN_RECENT_TRADES:
        parser.error(f"--recent-trades must be at least {MIN_RECENT_TRADES}")

    colors = get_colors(not args.no_color)

    print("Loading EdgeMatrixRouter...")
    try:
        from edge_matrix_router import EdgeMatrixRouter
    except ImportError as e:
        print(f"✗ Cannot import router: {e}")
        return 1

    if not ROTATION_FILE.exists():
        print(f"✗ Rotation file missing: {ROTATION_FILE}")
        return 1

    router = EdgeMatrixRouter(
        rotation_path=str(ROTATION_FILE),
        matrix_dir=str(MATRIX_DIR),
        verbose=True,
    )
    if not router.load():
        print("✗ Router failed to load")
        return 1

    stats = router.stats()
    print(f"✓ Router: prob={stats['prob_loaded']} allow={stats['allow_loaded']}")

    print("Loading ConflictResolver...")
    try:
        from conflict_resolver import ConflictResolver, ResolverConfig
    except ImportError as e:
        print(f"✗ Cannot import resolver: {e}")
        return 1

    resolver = ConflictResolver(ResolverConfig(
        dry_run=not args.execute,
        enforce_edge_auth=True,
    ))
    print(f"✓ Resolver ready (mode={'EXECUTE' if args.execute else 'DRY RUN'})\n")

    try:
        from mt5_connection_multi_terminal_v1 import MT5_TO_GENX_MAP
    except ImportError:
        MT5_TO_GENX_MAP = {}
        print("⚠ MT5_TO_GENX_MAP not available\n")

    iteration = 0
    try:
        while True:
            iteration += 1
            try:
                result = diagnose_once(
                    router, MT5_TO_GENX_MAP, colors, resolver,
                    quantx_strategy=args.quantx_strategy,
                    confirmation_strategy=args.confirmation_strategy,
                    recent_trade_limit=args.recent_trades,
                )
                print(render(result, colors, args.execute), flush=True)

                if args.execute and result["resolution_plans"]:
                    execute_plans(
                        result["resolution_plans"],
                        colors,
                        require_confirm=not args.yes,
                    )

            except Exception as e:
                print(f"\n{colors.RED}✗ Diagnostic error: {type(e).__name__}: {e}{colors.RESET}")
                import traceback
                traceback.print_exc()

            if args.once:
                return 0
            if args.max_iterations > 0 and iteration >= args.max_iterations:
                return 0

            time.sleep(args.interval)

    except KeyboardInterrupt:
        print(f"\n{colors.DIM}Stopped.{colors.RESET}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
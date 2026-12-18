# live_trading/publisher.py — master account publisher (operator PC)
# Publishes equity every INTERVAL and reconciles trades plus locally computed
# 10-year MT5 history analytics every TRADE_SYNC_INTERVAL using X-Master-Token.
# No engine dependency.
# Optional MT5 terminal override: python publisher.py --terminal "C:\path\terminal64.exe"
import argparse
import math
import os, sys, time, json, urllib.request, urllib.error
from datetime import datetime, timedelta, timezone
import MetaTrader5 as mt5

BASE = os.environ.get("GENX_VPS", "https://genx.vortech.markets")
TOKEN = os.environ.get("GENX_MASTER_TOKEN", "")
INTERVAL = float(os.environ.get("GENX_PUBLISH_INTERVAL", "5"))
TRADE_SYNC_INTERVAL = float(os.environ.get("GENX_TRADES_SYNC_INTERVAL", "300"))
TRADE_HISTORY_DAYS = 20
ANALYTICS_HISTORY_DAYS = 3650
INITIAL_CAPITAL = float(os.environ.get("GENX_INITIAL_CAPITAL", "541.13"))

def request(method, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"X-Master-Token": TOKEN}
    if data is not None:
        headers["content-type"] = "application/json"
    req = urllib.request.Request(
        BASE.rstrip("/") + path,
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:500]
    except Exception as e:
        return None, repr(e)


def post(path, payload):
    return request("POST", path, payload)


def request_json(method, path, payload=None):
    code, body = request(method, path, payload)
    if code not in (200, 201):
        raise RuntimeError(f"{method} {path} failed ({code}): {body}")
    try:
        return json.loads(body) if body else {}
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{method} {path} returned invalid JSON") from error


def _deal_timestamp(deal):
    milliseconds = int(getattr(deal, "time_msc", 0) or 0)
    seconds = milliseconds / 1000 if milliseconds else int(getattr(deal, "time", 0))
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def _position_id(item):
    return int(
        getattr(item, "position_id", 0)
        or getattr(item, "identifier", 0)
        or getattr(item, "position", 0)
        or getattr(item, "ticket", 0)
        or 0
    )


def build_recent_trade_events(mt5_module, now=None):
    """Build open/close snapshots from the broker's last 20 days of history."""
    end = now or datetime.now(timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    start = end - timedelta(days=TRADE_HISTORY_DAYS)
    deals = mt5_module.history_deals_get(start, end)
    if deals is None:
        raise RuntimeError(f"MT5 history_deals_get failed: {mt5_module.last_error()}")
    positions = mt5_module.positions_get()
    if positions is None:
        raise RuntimeError(f"MT5 positions_get failed: {mt5_module.last_error()}")

    active_positions = {_position_id(position): position for position in positions}
    buy = getattr(mt5_module, "DEAL_TYPE_BUY", 0)
    sell = getattr(mt5_module, "DEAL_TYPE_SELL", 1)
    entry_in = getattr(mt5_module, "DEAL_ENTRY_IN", 0)
    entry_out = getattr(mt5_module, "DEAL_ENTRY_OUT", 1)
    entry_inout = getattr(mt5_module, "DEAL_ENTRY_INOUT", 2)
    entry_out_by = getattr(mt5_module, "DEAL_ENTRY_OUT_BY", 3)
    groups = {}
    for deal in deals:
        if getattr(deal, "type", None) not in (buy, sell):
            continue
        ticket = _position_id(deal)
        if ticket:
            groups.setdefault(ticket, []).append(deal)

    for ticket in active_positions:
        groups.setdefault(ticket, [])

    # A position closed during the lookback may have opened earlier. Fetch its
    # full broker history so entry price, opening time, and net PnL are accurate.
    for ticket, ticket_deals in list(groups.items()):
        if ticket in active_positions or any(
            getattr(deal, "entry", None) in (entry_in, entry_inout)
            for deal in ticket_deals
        ):
            continue
        full_history = mt5_module.history_deals_get(position=ticket)
        if full_history is None:
            raise RuntimeError(
                f"MT5 history_deals_get(position={ticket}) failed: "
                f"{mt5_module.last_error()}"
            )
        if full_history:
            groups[ticket] = [
                deal for deal in full_history
                if getattr(deal, "type", None) in (buy, sell)
            ]

    result = []
    for ticket, ticket_deals in groups.items():
        position = active_positions.get(ticket)
        ticket_deals.sort(key=lambda deal: (
            int(getattr(deal, "time_msc", 0) or 0),
            int(getattr(deal, "time", 0) or 0),
        ))
        opening = [
            deal for deal in ticket_deals
            if getattr(deal, "entry", None) in (entry_in, entry_inout)
        ]
        closing = [
            deal for deal in ticket_deals
            if getattr(deal, "entry", None) in (entry_out, entry_out_by, entry_inout)
        ]
        if position is None and not closing:
            continue

        first_open = opening[0] if opening else None
        last_close = closing[-1] if closing else None
        if first_open is not None:
            action = "BUY" if first_open.type == buy else "SELL"
            entry_price = sum(
                float(deal.price) * float(deal.volume) for deal in opening
            ) / max(sum(float(deal.volume) for deal in opening), 1e-12)
            lot = sum(float(deal.volume) for deal in opening)
            entry_time = _deal_timestamp(first_open)
        elif position is not None:
            action = (
                "BUY"
                if getattr(position, "type", 0)
                == getattr(mt5_module, "POSITION_TYPE_BUY", 0)
                else "SELL"
            )
            entry_price = float(getattr(position, "price_open", 0.0)) or None
            lot = float(getattr(position, "volume", 0.0)) or None
            entry_time = _deal_timestamp(ticket_deals[0]) if ticket_deals else None
        else:
            # MT5 records a closing deal in the opposite direction of its position.
            action = "SELL" if last_close.type == buy else "BUY"
            entry_price = None
            lot = None
            entry_time = None

        source = first_open or last_close or (ticket_deals[0] if ticket_deals else None)
        if source is None:
            continue
        symbol = getattr(position, "symbol", None) or getattr(source, "symbol", "")
        open_event = {
            "event": "open",
            "ticket": ticket,
            "strategy": getattr(source, "comment", "") or "",
            "symbol": symbol,
            "action": action,
            "entry_price": entry_price,
            "lot": lot,
            "sl": (
                float(getattr(position, "sl", 0.0)) or None
                if position else None
            ),
            "tp": (
                float(getattr(position, "tp", 0.0)) or None
                if position else None
            ),
            "session": "master",
            "timestamp": entry_time,
            "entry_time": entry_time,
        }
        if first_open is not None or position is not None:
            result.append(open_event)

        if position is None and last_close is not None:
            net_pnl = sum(
                float(getattr(deal, "profit", 0.0) or 0.0)
                + float(getattr(deal, "commission", 0.0) or 0.0)
                + float(getattr(deal, "swap", 0.0) or 0.0)
                + float(getattr(deal, "fee", 0.0) or 0.0)
                for deal in ticket_deals
            )
            result.append({
                "event": "close",
                "ticket": ticket,
                "exit_price": float(last_close.price),
                "pnl": net_pnl,
                "reason": "MT5 history reconciliation",
                "session": "master",
                "timestamp": _deal_timestamp(last_close),
                "exit_time": _deal_timestamp(last_close),
            })
    return result


def missing_trade_events(events, server_trades):
    """Return only missing or incomplete events compared with the VPS state."""
    server_by_ticket = {}
    for trade in server_trades:
        try:
            server_by_ticket[int(trade["ticket"])] = trade
        except (KeyError, TypeError, ValueError):
            continue

    missing = []
    for event in events:
        existing = server_by_ticket.get(event["ticket"])
        if existing is None:
            missing.append(event)
            continue
        status = existing.get("status")
        if event["event"] == "open":
            keys = ("symbol", "action", "entry_price", "lot", "sl", "tp", "entry_time")
            incomplete = any(
                event.get(key) is not None and existing.get(key) != event[key]
                for key in keys
            )
            if incomplete:
                missing.append(event)
        elif status != "closed" or any(
            event.get(key) is not None and existing.get(key) != event[key]
            for key in ("exit_price", "pnl", "exit_time")
        ):
            missing.append(event)
    return missing


def sync_recent_trades(mt5_module, now=None):
    events = build_recent_trade_events(mt5_module, now=now)
    server_state = request_json("GET", "/api/master/trades?limit=10000")
    server_trades = server_state.get("trades")
    if not isinstance(server_trades, list):
        raise RuntimeError("VPS trade history response is missing its trades array")

    missing = missing_trade_events(events, server_trades)
    for offset in range(0, len(missing), 1000):
        request_json(
            "POST",
            "/api/master/trades/sync",
            {"trades": missing[offset : offset + 1000]},
        )
    return len(events), len(missing)


def build_master_analytics(mt5_module, account, now=None):
    """Reconstruct flow-adjusted daily returns and metrics from local MT5 history."""
    end = now or datetime.now(timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    start = end - timedelta(days=ANALYTICS_HISTORY_DAYS)
    deals = mt5_module.history_deals_get(start, end)
    if deals is None:
        raise RuntimeError(f"MT5 history_deals_get failed: {mt5_module.last_error()}")
    positions = mt5_module.positions_get()
    if positions is None:
        raise RuntimeError(f"MT5 positions_get failed: {mt5_module.last_error()}")

    ordered = sorted(
        deals,
        key=lambda deal: (
            int(getattr(deal, "time_msc", 0) or 0),
            int(getattr(deal, "time", 0) or 0),
        ),
    )
    buy = getattr(mt5_module, "DEAL_TYPE_BUY", 0)
    sell = getattr(mt5_module, "DEAL_TYPE_SELL", 1)
    closing_entries = {
        getattr(mt5_module, name)
        for name in ("DEAL_ENTRY_OUT", "DEAL_ENTRY_OUT_BY", "DEAL_ENTRY_INOUT")
        if hasattr(mt5_module, name)
    }
    cashflow_types = {
        getattr(mt5_module, name)
        for name in (
            "DEAL_TYPE_BALANCE", "DEAL_TYPE_CREDIT", "DEAL_TYPE_CHARGE",
            "DEAL_TYPE_CORRECTION", "DEAL_TYPE_BONUS", "DEAL_TYPE_INTEREST",
            "DEAL_TYPE_DIVIDEND", "DEAL_TYPE_DIVIDEND_FRANKED", "DEAL_TYPE_TAX",
        )
        if hasattr(mt5_module, name)
    }
    active_ids = {_position_id(position) for position in positions}
    groups = {}
    all_amount = 0.0
    daily_deltas = {}
    for deal in ordered:
        amount = sum(
            float(getattr(deal, field, 0.0) or 0.0)
            for field in ("profit", "commission", "swap", "fee")
        )
        if not math.isfinite(amount):
            raise RuntimeError("MT5 returned a non-finite deal amount")
        all_amount += amount
        is_cashflow = getattr(deal, "type", None) in cashflow_types
        timestamp = _deal_timestamp(deal)
        daily = daily_deltas.setdefault(timestamp[:10], [0.0, 0.0])
        daily[0] += amount
        if not is_cashflow:
            daily[1] += amount
        position_id = _position_id(deal)
        if position_id:
            groups.setdefault(position_id, []).append(deal)

    closed_pnls = []
    for position_id, position_deals in groups.items():
        has_close = any(
            getattr(deal, "entry", None) in closing_entries
            and getattr(deal, "type", None) in (buy, sell)
            for deal in position_deals
        )
        if has_close and position_id not in active_ids:
            pnl = sum(
                float(getattr(deal, field, 0.0) or 0.0)
                for deal in position_deals
                for field in ("profit", "commission", "swap", "fee")
            )
            if math.isfinite(pnl):
                closed_pnls.append(pnl)

    balance = float(account.balance) - all_amount
    adjusted_equity = balance
    initial_capital = adjusted_equity
    if adjusted_equity <= 0 and ordered:
        adjusted_equity = next(
            (
                sum(
                    float(getattr(deal, field, 0.0) or 0.0)
                    for field in ("profit", "commission", "swap", "fee")
                )
                for deal in ordered
                if getattr(deal, "type", None) in cashflow_types
                and sum(
                    float(getattr(deal, field, 0.0) or 0.0)
                    for field in ("profit", "commission", "swap", "fee")
                ) > 0
            ),
            0.0,
        )
        initial_capital = adjusted_equity

    history_start = _deal_timestamp(ordered[0]) if ordered else end.isoformat()
    first_day = datetime.fromisoformat(history_start.replace("Z", "+00:00")).date()
    end_day = end.astimezone(timezone.utc).date()
    day_count = min(max((end_day - first_day).days, 0), ANALYTICS_HISTORY_DAYS)
    points = []
    for offset in range(day_count + 1):
        day = first_day + timedelta(days=offset)
        deltas = daily_deltas.get(day.isoformat(), (0.0, 0.0))
        balance += deltas[0]
        adjusted_equity += deltas[1]
        points.append({
            "timestamp": datetime(
                day.year, day.month, day.day, 23, 59, 59, tzinfo=timezone.utc
            ).isoformat(),
            "equity": round(adjusted_equity, 8),
            "balance": round(balance, 8),
        })

    current_equity = float(account.equity) - (float(account.balance) - adjusted_equity)
    latest = {
        "timestamp": end.isoformat(),
        "equity": round(current_equity, 8),
        "balance": float(account.balance),
    }
    if points and points[-1]["timestamp"][:10] == end.date().isoformat():
        points[-1] = latest
    else:
        points.append(latest)
    points = points[-(ANALYTICS_HISTORY_DAYS + 1):]

    wins = [pnl for pnl in closed_pnls if pnl > 0]
    losses = [pnl for pnl in closed_pnls if pnl < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    returns = [
        (current["equity"] - previous["equity"]) / previous["equity"]
        for previous, current in zip(points, points[1:])
        if previous["equity"] > 0
    ]
    mean_return = sum(returns) / len(returns) if returns else 0.0
    variance = (
        sum((value - mean_return) ** 2 for value in returns) / (len(returns) - 1)
        if len(returns) > 1 else 0.0
    )
    deviation = math.sqrt(variance)
    peak = float("-inf")
    max_drawdown = 0.0
    for point in points:
        peak = max(peak, point["equity"])
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - point["equity"]) / peak * 100)
    elapsed_days = (
        datetime.fromisoformat(points[-1]["timestamp"].replace("Z", "+00:00"))
        - datetime.fromisoformat(points[0]["timestamp"].replace("Z", "+00:00"))
    ).total_seconds() / 86400 if len(points) > 1 else 0
    annualized = (
        (points[-1]["equity"] / points[0]["equity"]) ** (365 / elapsed_days) - 1
        if elapsed_days >= 30 and points[0]["equity"] > 0 and points[-1]["equity"] > 0
        else None
    )
    average_win = gross_profit / len(wins) if wins else None
    average_loss = gross_loss / len(losses) if losses else None
    return {
        "source": "mt5_history_deals",
        "currency": str(account.currency),
        "history_start": history_start,
        "updated_at": end.isoformat(),
        "initial_capital": max(0.0, initial_capital),
        "equity_points": points,
        "metrics": {
            "realized_pnl": round(sum(closed_pnls), 8),
            "win_rate": round(len(wins) / len(closed_pnls) * 100, 8)
            if closed_pnls else None,
            "max_drawdown": round(max_drawdown, 8) if len(points) > 1 else None,
            "profit_factor": round(gross_profit / gross_loss, 8)
            if gross_loss > 0 else (None if gross_profit > 0 or not closed_pnls else 0.0),
            "sharpe": round(mean_return / deviation * math.sqrt(252), 8)
            if len(returns) >= 30 and deviation > 0 else None,
            "annualized_return": round(annualized, 8) if annualized is not None else None,
            "calmar": round(annualized / (max_drawdown / 100), 8)
            if annualized is not None and max_drawdown > 0 else None,
            "realized_rr": round(average_win / average_loss, 8)
            if average_win is not None and average_loss else None,
            "expectancy": round(sum(closed_pnls) / len(closed_pnls), 8)
            if closed_pnls else None,
            "closed_trades": len(closed_pnls),
            "open_trades": len(positions),
            "daily_observations": len(returns),
        },
    }


def sync_master_analytics(mt5_module, account, now=None):
    analytics = build_master_analytics(mt5_module, account, now=now)
    response = request_json("POST", "/api/master/analytics", analytics)
    return response, analytics


def main(argv=None):
    parser = argparse.ArgumentParser(description="Publish MT5 account equity")
    parser.add_argument("--terminal", help="Path to the MT5 terminal executable")
    args = parser.parse_args(argv)

    if not TOKEN:
        print("GENX_MASTER_TOKEN not set; aborting"); return 2
    initialized = mt5.initialize(path=args.terminal) if args.terminal else mt5.initialize()
    if not initialized:
        print("MT5 initialize failed:", mt5.last_error()); return 1
    terminal = f" terminal={args.terminal}" if args.terminal else ""
    print(f"publisher: {BASE} every {INTERVAL}s; mt5 ok{terminal}")
    cycle = 0
    next_trade_sync = 0.0
    try:
        while True:
            ai = mt5.account_info()
            if ai is None:
                print("account_info None; retrying"); time.sleep(INTERVAL); continue
            positions = mt5.positions_get() or []
            now = time.monotonic()
            if now >= next_trade_sync:
                try:
                    total, missing = sync_recent_trades(mt5)
                    print(
                        f"trade history verified: broker={total} "
                        f"server_updates={missing} lookback={TRADE_HISTORY_DAYS}d"
                    )
                except Exception as e:
                    print(f"trade history sync failed: {e}")
                try:
                    response, analytics = sync_master_analytics(mt5, ai)
                    print(
                        "master analytics published: "
                        f"closed={analytics['metrics']['closed_trades']} "
                        f"daily={analytics['metrics']['daily_observations']} "
                        f"-> {response}"
                    )
                except Exception as e:
                    print(f"master analytics publish failed: {e}")
                next_trade_sync = now + TRADE_SYNC_INTERVAL
            cycle += 1
            code, body = post("/api/master/equity", {
                "session_id": "master",
                "cycle": cycle,
                "equity": float(ai.equity),
                "balance": float(ai.balance),
                "open_positions": len(positions),
                "initial_capital": INITIAL_CAPITAL,
                "account_currency": ai.currency,
            })
            print(f"cycle={cycle} equity={ai.equity} balance={ai.balance} -> {code} {body[:200]}")
            time.sleep(INTERVAL)
    except KeyboardInterrupt:
        print("stopped")
    finally:
        mt5.shutdown()
    return 0

if __name__ == "__main__":
    sys.exit(main())
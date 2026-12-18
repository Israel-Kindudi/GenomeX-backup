"""Publish master engine session snapshots to the authenticated GenX API."""

import gzip
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import MetaTrader5 as mt5


ROOT = Path(__file__).resolve().parents[1]
LIVE_ROOT = ROOT / "live_results"
BASE = os.environ.get("GENX_VPS", "https://genx.vortech.markets").rstrip("/")
TOKEN = os.environ.get("GENX_MASTER_TOKEN", "")
INTERVAL = float(os.environ.get("GENX_SESSION_SYNC_INTERVAL", "30"))
SESSION_ID_PATTERN = re.compile(r"^session_[A-Za-z0-9_-]{1,64}$")
COMPRESS_THRESHOLD_BYTES = 700_000
MAX_SNAPSHOT_BYTES = 4 * 1024 * 1024
MAX_COMPRESSED_BYTES = 900_000
TRADE_STRING_LIMITS = {
    "strategy": 160,
    "symbol": 40,
    "action": 24,
    "status": 16,
    "entry_time": 64,
    "exit_time": 64,
    "regime": 80,
    "session": 80,
}

_synced_signatures = {}


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _clean_trade(source):
    if not isinstance(source, dict):
        return None
    result = {}
    ticket = source.get("ticket")
    if isinstance(ticket, int) and not isinstance(ticket, bool):
        result["ticket"] = ticket
    elif isinstance(ticket, str) and ticket:
        result["ticket"] = ticket[:80]
    for field, limit in TRADE_STRING_LIMITS.items():
        value = source.get(field)
        if isinstance(value, str) and value:
            result[field] = value[:limit]
    for field in ("entry_price", "exit_price", "lot", "pnl"):
        value = _number(source.get(field))
        if value is not None:
            result[field] = value
    return result


def _equity_point(event):
    data = event.get("data")
    timestamp = event.get("timestamp")
    if not isinstance(data, dict) or not isinstance(timestamp, str):
        return None
    equity = _number(data.get("equity"))
    if equity is None:
        return None
    point = {"timestamp": timestamp[:64], "equity": equity}
    balance = _number(data.get("balance"))
    if balance is not None:
        point["balance"] = balance
    for field in ("open_positions", "cycle"):
        value = data.get(field)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            point[field] = value
    return point


def build_session_snapshot(session_dir, active_tickets):
    session_id = session_dir.name
    if not SESSION_ID_PATTERN.fullmatch(session_id):
        raise ValueError(f"invalid engine session id: {session_id!r}")

    trades_by_ticket = {}
    trades_without_ticket = []
    trades_file = session_dir / "trades.json"
    if trades_file.is_file():
        try:
            source_trades = json.loads(trades_file.read_text(encoding="utf-8"))
        except OSError as error:
            raise RuntimeError(f"unable to read {trades_file.name}") from error
        except json.JSONDecodeError:
            print(
                f"session {session_id}: invalid {trades_file.name}; "
                "rebuilding trades from events",
                flush=True,
            )
            source_trades = []
        if not isinstance(source_trades, list):
            print(
                f"session {session_id}: {trades_file.name} is not a list; "
                "rebuilding trades from events",
                flush=True,
            )
            source_trades = []
        for source in source_trades:
            trade = _clean_trade(source)
            if trade is None:
                continue
            ticket = trade.get("ticket")
            if ticket is None:
                trades_without_ticket.append(trade)
            else:
                trades_by_ticket[str(ticket)] = trade

    equity_by_timestamp = {}
    malformed_event_lines = 0
    events_file = session_dir / "events.jsonl"
    if events_file.is_file():
        try:
            with events_file.open(encoding="utf-8") as events:
                for line in events:
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        if line.endswith("\n"):
                            malformed_event_lines += 1
                        continue
                    if not isinstance(event, dict):
                        continue
                    if event.get("type") == "equity":
                        point = _equity_point(event)
                        if point is not None:
                            equity_by_timestamp[point["timestamp"]] = point
                        continue
                    if event.get("type") not in {"trade_open", "trade_close"}:
                        continue
                    data = event.get("data")
                    if not isinstance(data, dict) or data.get("ticket") is None:
                        continue
                    key = str(data["ticket"])
                    current = trades_by_ticket.get(key, {})
                    cleaned = _clean_trade(data) or {}
                    current.update(cleaned)
                    timestamp = event.get("timestamp")
                    if event["type"] == "trade_open":
                        if not current.get("entry_time") and isinstance(timestamp, str):
                            current["entry_time"] = timestamp[:64]
                        if current.get("status") != "closed":
                            current["status"] = "open"
                    else:
                        current["status"] = "closed"
                        if isinstance(timestamp, str):
                            current["exit_time"] = timestamp[:64]
                    trades_by_ticket[key] = current
        except OSError as error:
            raise RuntimeError(f"unable to read {events_file.name}") from error
    if malformed_event_lines:
        print(
            f"session {session_id}: skipped {malformed_event_lines} "
            "malformed event rows",
            flush=True,
        )

    trades = trades_without_ticket + list(trades_by_ticket.values())
    for trade in trades:
        if trade.get("status") == "open" and str(trade.get("ticket")) not in active_tickets:
            trade["status"] = "stale"
    trades.sort(key=lambda trade: (
        trade.get("entry_time") or "",
        str(trade.get("ticket") or ""),
    ))
    equity = sorted(
        equity_by_timestamp.values(),
        key=lambda point: point["timestamp"],
    )[-10000:]
    return {"session_id": session_id, "trades": trades, "equity": equity}


def _session_signature(session_dir, active_tickets):
    signature = []
    for filename in ("trades.json", "events.jsonl"):
        path = session_dir / filename
        try:
            stat = path.stat()
        except OSError:
            signature.extend((filename, None, None))
        else:
            signature.extend((filename, stat.st_size, stat.st_mtime_ns))
    signature.append(tuple(sorted(active_tickets)))
    return tuple(signature)


def _encode_snapshot(payload):
    raw_body = json.dumps(payload, allow_nan=False).encode("utf-8")
    if len(raw_body) > MAX_SNAPSHOT_BYTES:
        raise ValueError("engine session snapshot exceeds the 4 MiB limit")
    headers = {
        "content-type": "application/json",
        "X-Master-Token": TOKEN,
    }
    path = "/api/master/live-sessions"
    if len(raw_body) > COMPRESS_THRESHOLD_BYTES:
        raw_body = gzip.compress(raw_body)
        if len(raw_body) > MAX_COMPRESSED_BYTES:
            raise ValueError("compressed engine session snapshot exceeds the upload limit")
        headers["content-encoding"] = "gzip"
        path += "/compressed"
    return path, raw_body, headers


def _post_snapshot(payload):
    path, body, headers = _encode_snapshot(payload)
    request = urllib.request.Request(
        BASE + path,
        data=body,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status not in (200, 201):
                raise RuntimeError(f"session sync failed with HTTP {response.status}")
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise RuntimeError(
            f"session sync failed with HTTP {error.code}: "
            f"{error.read().decode('utf-8', errors='replace')[:200]}"
        ) from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"session sync request failed: {error.reason}") from error


def _active_position_tickets(mt5_module):
    positions = mt5_module.positions_get()
    if positions is None:
        raise RuntimeError(f"MT5 positions_get failed: {mt5_module.last_error()}")
    tickets = set()
    for position in positions:
        for field in ("ticket", "identifier", "position"):
            value = getattr(position, field, None)
            if value:
                tickets.add(str(value))
    return tickets


def sync_sessions(active_tickets):
    if not LIVE_ROOT.is_dir():
        raise RuntimeError(f"engine session folder does not exist: {LIVE_ROOT}")
    directories = sorted(
        path for path in LIVE_ROOT.iterdir()
        if path.is_dir() and SESSION_ID_PATTERN.fullmatch(path.name)
    )
    uploaded = 0
    failed = 0
    available = 0
    for session_dir in directories:
        if not any((session_dir / name).is_file()
                   for name in ("trades.json", "events.jsonl")):
            continue
        available += 1
        signature = _session_signature(session_dir, active_tickets)
        if _synced_signatures.get(session_dir.name) == signature:
            continue
        try:
            snapshot = build_session_snapshot(session_dir, active_tickets)
            _post_snapshot(snapshot)
        except (OSError, RuntimeError, TypeError, ValueError) as error:
            failed += 1
            print(f"session {session_dir.name} sync failed: {error}", flush=True)
            continue
        _synced_signatures[session_dir.name] = signature
        uploaded += 1
    return available, uploaded, failed


def main():
    if not TOKEN:
        print("GENX_MASTER_TOKEN not set; aborting", flush=True)
        return 2
    if INTERVAL <= 0:
        print("GENX_SESSION_SYNC_INTERVAL must be positive; aborting", flush=True)
        return 2
    if not mt5.initialize():
        print(f"MT5 initialize failed: {mt5.last_error()}", flush=True)
        return 1

    print(
        f"session publisher: {BASE}; source={LIVE_ROOT}; interval={INTERVAL}s",
        flush=True,
    )
    try:
        while True:
            try:
                active_tickets = _active_position_tickets(mt5)
                available, uploaded, failed = sync_sessions(active_tickets)
                if uploaded or failed or not available:
                    print(
                        f"session sync: available={available} "
                        f"uploaded={uploaded} failed={failed}",
                        flush=True,
                    )
            except Exception as error:
                print(f"session sync cycle failed: {error}", flush=True)
            time.sleep(INTERVAL)
    except KeyboardInterrupt:
        print("stopped", flush=True)
    finally:
        mt5.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())

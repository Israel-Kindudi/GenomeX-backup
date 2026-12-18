"""
replay.py — feeds historical bars through the pipeline.

Supports two CSV formats:
  1. MT5 native export:
       Time,Open,High,Low,Close,Tick_Volume,Real_Volume,Spread
       2026.07.24 01:53:00,97641.57,97644.52,...
  2. Epoch format:
       time,open,high,low,close,tick_volume
       1735689600,600.10,600.85,...

Writes status to run/replay_status.json so the dashboard can show
progress + ETA. Simulates order fills, tracks open positions, and
emits `backtest_trade_closed` events with realized PnL.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from event_bus import EventBus

RUN_DIR = Path("./run")
RUN_DIR.mkdir(exist_ok=True)
EVENT_FILE = RUN_DIR / "events.jsonl"
ORDERS_FILE = RUN_DIR / "orders.jsonl"
ORDER_RESULTS_FILE = RUN_DIR / "order_results.jsonl"
REPLAY_STATUS_FILE = RUN_DIR / "replay_status.json"
TRADES_FILE = RUN_DIR / "trades.jsonl"

log = logging.getLogger("replay")


# ==================================================================
# CSV loading
# ==================================================================
def _parse_mt5_time(s: str) -> int:
    """Parse '2026.07.24 01:53:00' (or variants) → epoch seconds."""
    for fmt in ("%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(s.strip(), fmt)
            return int(dt.replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            continue
    return int(float(s))


def _detect_columns(fieldnames: List[str]) -> dict:
    clean = {f.lstrip("\ufeff").strip().lower(): f for f in (fieldnames or [])}
    out = {}
    for key in ("time", "date", "datetime", "timestamp"):
        if key in clean:
            out["time"] = clean[key]
            break
    for key in ("open", "high", "low", "close"):
        if key in clean:
            out[key] = clean[key]
    for key in ("tick_volume", "tickvol", "volume"):
        if key in clean:
            out["tick_volume"] = clean[key]
            break
    out.setdefault("tick_volume", None)
    for key in ("real_volume", "realvol"):
        if key in clean:
            out["real_volume"] = clean[key]
            break
    out.setdefault("real_volume", None)
    if "spread" in clean:
        out["spread"] = clean["spread"]
    out.setdefault("spread", None)
    return out


def load_csv(path: str) -> List[dict]:
    """Read MT5 native or epoch CSV. Returns list of bar dicts."""
    import csv

    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"CSV not found: {p}")

    with p.open("r", encoding="utf-8-sig", newline="") as f:
        first = f.readline()

    # delimiter detection: tab / comma / semicolon
    if first.count("\t") >= first.count(",") and first.count("\t") >= first.count(";"):
        delim = "\t"
    elif first.count(";") > first.count(","):
        delim = ";"
    else:
        delim = ","

    rows: List[dict] = []
    with p.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter=delim)
        cols = _detect_columns(reader.fieldnames or [])
        required = {"time", "open", "high", "low", "close"}
        missing = required - set(cols.keys())
        if missing:
            raise ValueError(
                f"CSV missing columns {missing}; header={reader.fieldnames}"
            )

        for row in reader:
            if not row or not row.get(cols["time"]):
                continue
            try:
                t_raw = row[cols["time"]].strip()
                if "." not in t_raw and t_raw.replace("-", "").isdigit():
                    ts = int(float(t_raw))
                else:
                    ts = _parse_mt5_time(t_raw)

                rec = {
                    "time": ts,
                    "open": float(row[cols["open"]]),
                    "high": float(row[cols["high"]]),
                    "low": float(row[cols["low"]]),
                    "close": float(row[cols["close"]]),
                    "tick_volume": int(float(row[cols["tick_volume"]]))
                        if cols["tick_volume"] and row.get(cols["tick_volume"])
                        else 0,
                    "real_volume": int(float(row[cols["real_volume"]]))
                        if cols["real_volume"] and row.get(cols["real_volume"])
                        else 0,
                    "spread": int(float(row[cols["spread"]]))
                        if cols["spread"] and row.get(cols["spread"])
                        else 0,
                }
                rows.append(rec)
            except Exception:
                continue

    rows.sort(key=lambda x: x["time"])
    return rows


# ==================================================================
# backtest book — tracks open positions and realized PnL
# ==================================================================
class _BacktestBook:
    """
    In-memory position tracker. Consumes order intents (from Hermes),
    computes realized PnL on close, and emits `backtest_trade_closed`
    events for the dashboard.
    """

    def __init__(self, bus: EventBus):
        self.bus = bus
        self.open: dict[int, dict] = {}
        self._lock = threading.Lock()
        self._ticket = int(time.time() * 1000) % 1_000_000
        self._results_fh = None
        self._results_path = ORDER_RESULTS_FILE

    def _next_ticket(self) -> int:
        self._ticket += 1
        return self._ticket

    def on_open(self, intent: dict, fill_price: float) -> int:
        ticket = self._next_ticket()
        with self._lock:
            self.open[ticket] = {
                "ticket": ticket,
                "symbol": intent["symbol"],
                "side": intent["side"],
                "lots": float(intent["lots"]),
                "entry": fill_price,
                "opened_at": time.time(),
            }
        return ticket

    def on_close(self, ticket: int, fill_price: float, reason: str):
        with self._lock:
            pos = self.open.pop(ticket, None)
        if not pos:
            return
        side_mult = 1 if pos["side"] == "buy" else -1
        pnl = (fill_price - pos["entry"]) * side_mult * pos["lots"]
        self.bus.emit(
            "backtest_trade_closed", "replay",
            ticket=ticket, symbol=pos["symbol"], side=pos["side"],
            lots=pos["lots"], entry=pos["entry"], exit=fill_price,
            opened_at=pos["opened_at"], closed_at=time.time(),
            pnl=pnl, reason=reason,
        )

    def close_all(self, price_by_symbol: dict, reason="end_of_data"):
        with self._lock:
            tickets = list(self.open.keys())
        for t in tickets:
            with self._lock:
                pos = self.open.get(t)
            if not pos:
                continue
            px = price_by_symbol.get(pos["symbol"], pos["entry"])
            self.on_close(t, px, reason)


# ==================================================================
# fill simulator
# ==================================================================
class _OrderReader:
    """Keeps file handle open and reads only new lines."""

    def __init__(self, path: Path):
        self.path = path
        self._fh = None
        self._offset = 0
        if path.exists():
            self._fh = path.open("r")
            self._offset = path.stat().st_size

    def read_new(self) -> List[dict]:
        if self._fh is None:
            if not self.path.exists():
                return []
            self._fh = self.path.open("r")
            self._offset = 0
        out = []
        try:
            self._fh.seek(self._offset)
            for line in self._fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
            self._offset = self._fh.tell()
        except Exception:
            log.exception("order read failed")
        return out

    def close(self):
        if self._fh:
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None


def simulate_fills_with_book(reader: _OrderReader, price: float,
                             bus: EventBus, book: _BacktestBook,
                             results_fh):
    """
    Apply any new order intents at `price`. Writes order_results.jsonl.
    """
    intents = reader.read_new()
    if not intents:
        return

    for intent in intents:
        action = intent.get("action")
        result = {"ok": True, "price": price}

        if action == "open":
            ticket = book.on_open(intent, price)
            result["ticket"] = ticket
        elif action == "close":
            ticket = intent.get("ticket")
            if ticket is None:
                # close the oldest open ticket for the same symbol
                with book._lock:
                    for t, p in book.open.items():
                        if p["symbol"] == intent["symbol"]:
                            ticket = t
                            break
            if ticket is not None:
                book.on_close(int(ticket), price,
                              intent.get("reason", "close"))
                result["ticket"] = int(ticket)
            else:
                result = {"ok": False, "error": "no ticket to close"}
        elif action == "modify":
            pass  # no fill effect
        else:
            result = {"ok": False, "error": f"bad action {action}"}

        rec = {
            "ts": time.time(),
            "id": intent.get("id"),
            "action": action,
            "symbol": intent.get("symbol"),
            "side": intent.get("side"),
            "lots": intent.get("lots"),
            "result": result,
        }
        try:
            results_fh.write(json.dumps(rec) + "\n")
        except Exception:
            log.exception("results write failed")


# ==================================================================
# status writer
# ==================================================================
def _write_status(
    files_total: int, files_done: int, file_idx: int,
    current_file: str, bars_total: int, bars_done: int,
    started_at: float, current_started_at: float,
    starting_equity: float = 10000.0,
):
    try:
        REPLAY_STATUS_FILE.write_text(json.dumps({
            "files_total": files_total,
            "files_done": files_done,
            "current_file": current_file,
            "current_file_index": file_idx,
            "bars_total": bars_total,
            "bars_done": bars_done,
            "started_at": started_at,
            "current_file_started_at": current_started_at,
            "starting_equity": starting_equity,
        }))
    except Exception:
        pass


# ==================================================================
# main replay loop
# ==================================================================
def run_replay(
    csv_path: str,
    symbol: str,
    timeframe: str,
    speed: float,
    rolling_size: int,
    metrics=None,
    files_total: int = 1,
    files_done: int = 0,
    file_idx: int = 0,
    batch_started_at: float = 0.0,
    starting_equity: float = 10000.0,
    # throttling knobs
    rolling_flush_every: int = 500,
    snapshot_flush_every: int = 50,
    status_flush_every: int = 1000,
    bus_buffered: bool = True,
):
    """
    Replay a CSV through the file-based pipeline.

    speed: bars/sec. Use 0 for max speed (no sleeps).
    """
    bars = load_csv(csv_path)
    if not bars:
        log.error(f"no bars loaded from {csv_path}")
        return None

    log.info(f"loaded {len(bars):,} bars from {csv_path}")
    log.info(f"  first bar: {time.ctime(bars[0]['time'])}")
    log.info(f"  last  bar: {time.ctime(bars[-1]['time'])}")

    # ---------- event bus (buffered for throughput) ----------
    bus = EventBus(
        EVENT_FILE,
        buffered=bus_buffered,
        flush_every=1.0,
        flush_lines=5000,
    )
    if metrics:
        bus.metrics_hook = metrics.observe_event

    bus.emit(
        "streamer_start", "replay",
        mode="replay", symbols=[symbol],
        timeframe=timeframe, bars=len(bars),
    )

    # ---------- book + readers ----------
    book = _BacktestBook(bus)
    order_reader = _OrderReader(ORDERS_FILE)
    results_fh = ORDER_RESULTS_FILE.open("a", buffering=1)

    rolling: List[dict] = []
    cur_started = time.time()
    delay = 1.0 / speed if speed > 0 else 0.0

    # initial status
    _write_status(
        files_total, files_done, file_idx,
        Path(csv_path).name, len(bars), 0,
        batch_started_at or cur_started, cur_started,
        starting_equity,
    )

    t_start = time.time()

    try:
        for i, b in enumerate(bars):
            # ---------- snapshot file (throttled) ----------
            if i % snapshot_flush_every == 0:
                snap = {
                    "symbol": symbol,
                    "ts": float(b["time"]),
                    "bid": b["close"] - 0.1,
                    "ask": b["close"] + 0.1,
                    "last": b["close"],
                    "spread": float(b.get("spread", 0)),
                    "volume": b["tick_volume"],
                }
                (RUN_DIR / f"snapshot_{symbol}.json").write_text(
                    json.dumps(snap)
                )

            # ---------- rolling buffer (append + throttled write) ----------
            bar = {
                "symbol": symbol,
                "timeframe": timeframe,
                "time": b["time"],
                "open": b["open"], "high": b["high"],
                "low": b["low"], "close": b["close"],
                "tick_volume": b["tick_volume"],
                "spread": b.get("spread", 0),
            }
            rolling.append(bar)
            if len(rolling) > rolling_size:
                rolling = rolling[-rolling_size:]
            if i % rolling_flush_every == 0:
                (RUN_DIR / f"rolling_{symbol}.json").write_text(
                    json.dumps(rolling)
                )

            # ---------- events ----------
            bus.emit("tick", "replay",
                     symbol=symbol, last=round(b["close"], 5))
            bus.emit("bar_close", "replay",
                     symbol=symbol, timeframe=timeframe,
                     time=b["time"],
                     open=b["open"], high=b["high"],
                     low=b["low"], close=b["close"],
                     tick_volume=b["tick_volume"])

            # ---------- fills ----------
            simulate_fills_with_book(order_reader, b["close"],
                                     bus, book, results_fh)

            # ---------- status ----------
            if i % status_flush_every == 0:
                _write_status(
                    files_total, files_done, file_idx,
                    Path(csv_path).name, len(bars), i + 1,
                    batch_started_at or cur_started, cur_started,
                    starting_equity,
                )

            # ---------- log every 5000 ----------
            if i % 5000 == 0 and i > 0:
                elapsed = time.time() - t_start
                rate = i / elapsed if elapsed > 0 else 0
                pct = 100.0 * i / len(bars)
                log.info(
                    f"replayed {i:,}/{len(bars):,} ({pct:.1f}%) "
                    f"@ {time.ctime(b['time'])} "
                    f"close={b['close']} rate={rate:,.0f}/s"
                )

            if delay:
                time.sleep(delay)

        # ---------- close remaining positions at last price ----------
        last_price = bars[-1]["close"]
        book.close_all({symbol: last_price}, reason="end_of_data")

        # final status
        _write_status(
            files_total, files_done + 1, file_idx,
            Path(csv_path).name, len(bars), len(bars),
            batch_started_at or cur_started, cur_started,
            starting_equity,
        )

        elapsed = time.time() - t_start
        rate = len(bars) / elapsed if elapsed > 0 else 0
        log.info(
            f"replay done | {len(bars):,} bars in {elapsed:.2f}s "
            f"({rate:,.0f} bars/s)"
        )
    finally:
        # ---------- clean shutdown ----------
        try:
            order_reader.close()
        except Exception:
            pass
        try:
            results_fh.close()
        except Exception:
            pass
        bus.flush()
        bus.emit("streamer_stop", "replay", symbols=[symbol])
        bus.close()

    return {
        "symbol": symbol,
        "bars": len(bars),
        "elapsed_s": round(time.time() - t_start, 2),
    }


# ==================================================================
# CLI — replay a single file
# ==================================================================
if __name__ == "__main__":
    import argparse

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--symbol", default="BreakX600")
    ap.add_argument("--timeframe", default="M1")
    ap.add_argument("--speed", type=float, default=0.0,
                    help="0 = max speed")
    ap.add_argument("--rolling-size", type=int, default=500)
    args = ap.parse_args()

    run_replay(
        csv_path=args.csv,
        symbol=args.symbol,
        timeframe=args.timeframe,
        speed=args.speed,
        rolling_size=args.rolling_size,
    )
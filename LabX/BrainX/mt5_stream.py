"""
MT5 Streamer + Executor (multi-symbol).
"""
from __future__ import annotations

import json
import logging
import os
import signal as os_signal
import threading
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Dict, List, Optional

try:
    import MetaTrader5 as mt5  # type: ignore
    MT5_AVAILABLE = True
except Exception:
    mt5 = None  # type: ignore
    MT5_AVAILABLE = False

from event_bus import EventBus
from config_loader import load_config, MT5Config

RUN_DIR = Path("./run")
RUN_DIR.mkdir(exist_ok=True)
TICKS_FILE = RUN_DIR / "ticks.jsonl"
BARS_FILE = RUN_DIR / "bars.jsonl"
EVENT_FILE = RUN_DIR / "events.jsonl"
ORDERS_FILE = RUN_DIR / "orders.jsonl"
ORDER_RESULTS_FILE = RUN_DIR / "order_results.jsonl"

log = logging.getLogger("mt5")


# ---------------- models ----------------
@dataclass
class Bar:
    symbol: str
    timeframe: str
    time: int
    open: float
    high: float
    low: float
    close: float
    tick_volume: int
    spread: int
    real_volume: int = 0

    def to_dict(self):
        return asdict(self)


@dataclass
class Tick:
    symbol: str
    time: float
    bid: float
    ask: float
    last: float
    volume: float
    flags: int = 0

    def to_dict(self):
        return asdict(self)


# ---------------- connector ----------------
from mt5_autoconnect import connect as mt5_connect, disconnect as mt5_disconnect


class MT5Connector:
    def __init__(self, cfg: MT5Config):
        self.cfg = cfg

    def connect(self) -> bool:
        if self.cfg.force_synthetic:
            return False
        return mt5_connect(launch_if_missing=True, wait=15.0)

    def shutdown(self):
        mt5_disconnect()

    # ... rest unchanged (select, tick, copy_rates, place_market, ...)

    def select(self, symbol: str) -> bool:
        if not MT5_AVAILABLE:
            return False
        return mt5.symbol_select(symbol, True)

    def tick(self, symbol: str) -> Optional[dict]:
        if not MT5_AVAILABLE:
            return None
        t = mt5.symbol_info_tick(symbol)
        if t is None:
            return None
        return {"time": float(t.time), "bid": float(t.bid), "ask": float(t.ask),
                "last": float(t.last) if t.last else (float(t.bid) + float(t.ask)) / 2,
                "volume": float(getattr(t, "volume_real", 0) or 0),
                "flags": int(getattr(t, "flags", 0))}

    def tf(self, name: str):
        if not MT5_AVAILABLE:
            return None
        return {"M1": mt5.TIMEFRAME_M1, "M5": mt5.TIMEFRAME_M5,
                "M15": mt5.TIMEFRAME_M15, "M30": mt5.TIMEFRAME_M30,
                "H1": mt5.TIMEFRAME_H1, "H4": mt5.TIMEFRAME_H4,
                "D1": mt5.TIMEFRAME_D1}.get(name)

    def copy_rates(self, symbol: str, timeframe: str, count: int) -> List[Bar]:
        if not MT5_AVAILABLE:
            return []
        tf_const = self.tf(timeframe)
        if tf_const is None:
            return []
        rates = mt5.copy_rates_from_pos(symbol, tf_const, 0, count)
        if rates is None:
            return []
        out = []
        for r in rates:
            out.append(Bar(
                symbol=symbol, timeframe=timeframe, time=int(r["time"]),
                open=float(r["open"]), high=float(r["high"]),
                low=float(r["low"]), close=float(r["close"]),
                tick_volume=int(r["tick_volume"]), spread=int(r["spread"]),
                real_volume=int(r["real_volume"]) if "real_volume" in r.dtype.names else 0,
            ))
        return out

    # ---------- execution ----------
    def place_market(self, symbol, side, lots, stop=None, take_profit=None,
                     magic=600001, comment="hermes"):
        if not MT5_AVAILABLE:
            return {"ok": False, "error": "mt5 not available"}
        tick = mt5.symbol_info_tick(symbol)
        info = mt5.symbol_info(symbol)
        if tick is None or info is None:
            return {"ok": False, "error": "no tick/info"}

        order_type = mt5.ORDER_TYPE_BUY if side == "buy" else mt5.ORDER_TYPE_SELL
        price = tick.ask if side == "buy" else tick.bid

        step = info.volume_step or 0.01
        lots = round(round(lots / step) * step, 4)
        if lots < info.volume_min:
            return {"ok": False, "error": f"lots {lots} < min {info.volume_min}"}

        filling = mt5.ORDER_FILLING_IOC
        fm = getattr(info, "filling_mode", 0)
        if fm & mt5.SYMBOL_FILLING_FOK:
            filling = mt5.ORDER_FILLING_FOK
        elif fm & mt5.SYMBOL_FILLING_IOC:
            filling = mt5.ORDER_FILLING_IOC
        else:
            filling = mt5.ORDER_FILLING_RETURN

        req = {
            "action": mt5.TRADE_ACTION_DEAL, "symbol": symbol,
            "volume": float(lots), "type": order_type, "price": float(price),
            "deviation": 20, "magic": magic, "comment": comment[:31],
            "type_time": mt5.ORDER_TIME_GTC, "type_filling": filling,
        }
        if stop is not None: req["sl"] = float(stop)
        if take_profit is not None: req["tp"] = float(take_profit)

        res = mt5.order_send(req)
        if res is None:
            return {"ok": False, "error": f"order_send None {mt5.last_error()}"}
        ok = res.retcode == mt5.TRADE_RETCODE_DONE
        return {"ok": ok, "retcode": res.retcode, "order": res.order,
                "deal": res.deal, "volume": res.volume, "price": res.price,
                "comment": res.comment,
                "error": None if ok else f"retcode={res.retcode}"}

    def modify_sl_tp(self, ticket, stop, take_profit):
        if not MT5_AVAILABLE:
            return {"ok": False, "error": "mt5 not available"}
        req = {"action": mt5.TRADE_ACTION_SLTP, "position": ticket}
        if stop is not None: req["sl"] = float(stop)
        if take_profit is not None: req["tp"] = float(take_profit)
        res = mt5.order_send(req)
        if res is None:
            return {"ok": False, "error": f"modify None {mt5.last_error()}"}
        ok = res.retcode == mt5.TRADE_RETCODE_DONE
        return {"ok": ok, "retcode": res.retcode,
                "error": None if ok else f"retcode={res.retcode}"}

    def close_position(self, ticket, lots=None, comment="close"):
        if not MT5_AVAILABLE:
            return {"ok": False, "error": "mt5 not available"}
        positions = mt5.positions_get(ticket=ticket)
        if not positions:
            return {"ok": False, "error": "position not found"}
        pos = positions[0]
        tick = mt5.symbol_info_tick(pos.symbol)
        if tick is None:
            return {"ok": False, "error": "no tick"}
        close_type = mt5.ORDER_TYPE_SELL if pos.type == mt5.POSITION_TYPE_BUY \
            else mt5.ORDER_TYPE_BUY
        price = tick.bid if pos.type == mt5.POSITION_TYPE_BUY else tick.ask
        vol = float(lots) if lots else float(pos.volume)
        vol = min(vol, float(pos.volume))
        req = {
            "action": mt5.TRADE_ACTION_DEAL, "symbol": pos.symbol,
            "volume": vol, "type": close_type, "position": ticket,
            "price": float(price), "deviation": 20, "magic": pos.magic,
            "comment": comment[:31], "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        res = mt5.order_send(req)
        if res is None:
            return {"ok": False, "error": f"close None {mt5.last_error()}"}
        ok = res.retcode == mt5.TRADE_RETCODE_DONE
        return {"ok": ok, "retcode": res.retcode, "price": res.price,
                "volume": res.volume,
                "error": None if ok else f"retcode={res.retcode}"}

    def list_positions(self, magic=None):
        if not MT5_AVAILABLE:
            return []
        positions = mt5.positions_get()
        if positions is None:
            return []
        out = []
        for p in positions:
            if magic is not None and p.magic != magic:
                continue
            out.append({"ticket": p.ticket, "symbol": p.symbol,
                        "type": "buy" if p.type == mt5.POSITION_TYPE_BUY else "sell",
                        "volume": p.volume, "price_open": p.price_open,
                        "sl": p.sl, "tp": p.tp, "profit": p.profit,
                        "magic": p.magic, "time": p.time})
        return out


# ---------------- synthetic ----------------
class SyntheticFeed:
    def __init__(self, symbol: str, base: float = 600.0, seed: int = 7):
        import random as _r
        self.symbol = symbol
        self.base = base
        self.price = base
        self.rng = _r.Random(seed + hash(symbol) % 1000)
        self._bar_start = int(time.time() // 60 * 60)
        self._bar = {"o": base, "h": base, "l": base, "c": base, "v": 0}

    def tick(self) -> Tick:
        drift = -0.02 * (self.price - self.base)
        shock = self.rng.gauss(0, 0.5)
        if self.rng.random() < 0.02:
            shock += self.rng.gauss(0, 2.5)
        self.price += drift + shock
        p = self.price
        sp = 0.2
        return Tick(symbol=self.symbol, time=time.time(),
                    bid=p - sp / 2, ask=p + sp / 2, last=p,
                    volume=float(self.rng.randint(1, 10)))

    def update_bar(self, t: Tick) -> Optional[dict]:
        ts = int(t.time // 60 * 60)
        closed = None
        if ts != self._bar_start:
            closed = {"time": self._bar_start,
                      "open": self._bar["o"], "high": self._bar["h"],
                      "low": self._bar["l"], "close": self._bar["c"],
                      "tick_volume": self._bar["v"]}
            self._bar_start = ts
            self._bar = {"o": t.last, "h": t.last, "l": t.last, "c": t.last, "v": 0}
        b = self._bar
        b["h"] = max(b["h"], t.last)
        b["l"] = min(b["l"], t.last)
        b["c"] = t.last
        b["v"] += 1
        return closed


# ---------------- streamer ----------------
class MT5Streamer:
    def __init__(self, symbols, cfg: MT5Config,
                 metrics=None, bus: Optional[EventBus] = None):
        self.symbols = symbols
        self.cfg = cfg
        self.metrics = metrics
        self.bus = bus or EventBus(EVENT_FILE)
        self.conn: Optional[MT5Connector] = None
        self.synthetic: Dict[str, SyntheticFeed] = {}
        self.use_synthetic = cfg.force_synthetic or not MT5_AVAILABLE

        self.rolling: Dict[str, List[Bar]] = {s: [] for s in symbols}
        self._last_bar_time: Dict[str, int] = {s: 0 for s in symbols}
        self._last_emit: Dict[str, float] = {s: 0.0 for s in symbols}
        self._stop = False

        self._orders_offset = ORDERS_FILE.stat().st_size if ORDERS_FILE.exists() else 0

        if self.metrics:
            self.bus.metrics_hook = self.metrics.observe_event

    def setup(self) -> bool:
        if not self.use_synthetic:
            self.conn = MT5Connector(self.cfg)
            if self.conn.connect():
                for s in self.symbols:
                    self.conn.select(s)
                self.bus.emit("streamer_start", "mt5", mode="mt5",
                              symbols=self.symbols, timeframe=self.cfg.timeframe,
                              execution=self.cfg.execution)
                self._load_history_all()
                return True
            log.warning("MT5 connect failed — synthetic fallback")
            self.conn = None

        self.use_synthetic = True
        for s in self.symbols:
            self.synthetic[s] = SyntheticFeed(s)
        self.bus.emit("streamer_start", "mt5", mode="synthetic",
                      symbols=self.symbols, timeframe=self.cfg.timeframe,
                      execution=False)
        return True

    def _load_history_all(self):
        for s in self.symbols:
            bars = self.conn.copy_rates(s, self.cfg.timeframe, self.cfg.history_bars)
            if not bars:
                continue
            self.rolling[s] = bars[-self.cfg.history_bars:]
            self._last_bar_time[s] = bars[-1].time
            with BARS_FILE.open("a", buffering=1) as f:
                for b in bars:
                    f.write(json.dumps(b.to_dict()) + "\n")
            self._write_rolling(s)
            log.info(f"loaded {len(bars)} bars for {s}")

    def tick_loop(self):
        while not self._stop:
            t0 = time.time()
            for s in self.symbols:
                try:
                    tick = self._fetch_tick(s)
                    if tick is not None:
                        self._publish_tick(s, tick)
                except Exception:
                    log.exception(f"tick error {s}")
            time.sleep(max(0.0, self.cfg.tick_interval - (time.time() - t0)))

    def bar_loop(self):
        while not self._stop:
            if self.use_synthetic:
                time.sleep(self.cfg.bar_poll_interval)
                continue
            for s in self.symbols:
                try:
                    bars = self.conn.copy_rates(s, self.cfg.timeframe, 2)
                    if not bars:
                        continue
                    for b in bars[:-1]:
                        if b.time > self._last_bar_time[s]:
                            self._publish_closed_bar(s, b)
                            self._last_bar_time[s] = b.time
                    self._publish_partial_bar(s, bars[-1])
                except Exception:
                    log.exception(f"bar error {s}")
            time.sleep(self.cfg.bar_poll_interval)

    def order_loop(self):
        if not self.cfg.execution:
            log.info("execution disabled — order loop idle")
            return
        self.bus.emit("executor_ready", "mt5", magic=self.cfg.magic)
        while not self._stop:
            try:
                self._process_order_intents()
            except Exception:
                log.exception("order loop error")
            time.sleep(0.15)

    def _fetch_tick(self, symbol: str) -> Optional[Tick]:
        if self.use_synthetic:
            return self.synthetic[symbol].tick()
        raw = self.conn.tick(symbol)
        if raw is None:
            return None
        return Tick(symbol=symbol, time=raw["time"] if raw["time"] > 0 else time.time(),
                    bid=raw["bid"], ask=raw["ask"], last=raw["last"],
                    volume=raw["volume"], flags=raw["flags"])

    def _publish_tick(self, symbol: str, t: Tick):
        with TICKS_FILE.open("a", buffering=1) as f:
            f.write(json.dumps(t.to_dict()) + "\n")

        snap = {"symbol": symbol, "ts": t.time, "bid": t.bid, "ask": t.ask,
                "last": t.last, "spread": round(t.ask - t.bid, 5),
                "volume": t.volume}
        (RUN_DIR / f"snapshot_{symbol}.json").write_text(json.dumps(snap))

        now = time.time()
        if now - self._last_emit.get(symbol, 0) > 0.25:
            self._last_emit[symbol] = now
            self.bus.emit("tick", "mt5", symbol=symbol,
                          last=round(t.last, 5), bid=round(t.bid, 5),
                          ask=round(t.ask, 5))

        if self.use_synthetic:
            closed = self.synthetic[symbol].update_bar(t)
            if closed:
                bar = Bar(symbol=symbol, timeframe=self.cfg.timeframe,
                          time=closed["time"], open=closed["open"],
                          high=closed["high"], low=closed["low"],
                          close=closed["close"],
                          tick_volume=closed["tick_volume"], spread=0)
                self._publish_closed_bar(symbol, bar)

            b = self.synthetic[symbol]._bar
            partial = {"symbol": symbol, "timeframe": self.cfg.timeframe,
                       "time": self.synthetic[symbol]._bar_start,
                       "open": b["o"], "high": b["h"], "low": b["l"],
                       "close": b["c"], "tick_volume": b["v"], "partial": True}
            (RUN_DIR / f"last_bar_{symbol}.json").write_text(json.dumps(partial))

    def _publish_closed_bar(self, symbol: str, b: Bar):
        with BARS_FILE.open("a", buffering=1) as f:
            f.write(json.dumps(b.to_dict()) + "\n")
        self.rolling[symbol].append(b)
        if len(self.rolling[symbol]) > self.cfg.history_bars:
            self.rolling[symbol] = self.rolling[symbol][-self.cfg.history_bars:]
        self._write_rolling(symbol)
        self.bus.emit("bar_close", "mt5", symbol=symbol, timeframe=b.timeframe,
                      time=b.time, open=b.open, high=b.high, low=b.low,
                      close=b.close, tick_volume=b.tick_volume)

    def _publish_partial_bar(self, symbol: str, b: Bar):
        partial = b.to_dict(); partial["partial"] = True
        (RUN_DIR / f"last_bar_{symbol}.json").write_text(json.dumps(partial))

    def _write_rolling(self, symbol: str):
        try:
            (RUN_DIR / f"rolling_{symbol}.json").write_text(
                json.dumps([b.to_dict() for b in self.rolling[symbol]]))
        except Exception:
            log.exception("rolling write failed")

    def _process_order_intents(self):
        if not ORDERS_FILE.exists():
            return
        with ORDERS_FILE.open("r") as f:
            f.seek(self._orders_offset)
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    intent = json.loads(line)
                except Exception:
                    continue
                self._execute_intent(intent)
            self._orders_offset = f.tell()

    def _execute_intent(self, intent: dict):
        action = intent.get("action"); iid = intent.get("id", "?")
        symbol = intent.get("symbol", "?"); lots = float(intent.get("lots", 0))
        side = intent.get("side"); stop = intent.get("stop")
        tp = intent.get("take_profit"); ticket = intent.get("ticket")

        if self.use_synthetic:
            result = {"ok": True, "simulated": True,
                      "price": self.synthetic[symbol].price if symbol in self.synthetic else 0.0,
                      "ticket": int(time.time() * 1000) % 1_000_000}
        elif action == "open":
            result = self.conn.place_market(symbol, side, lots, stop, tp,
                                            self.cfg.magic, intent.get("tag", "hermes"))
            if result.get("ok"):
                pos = [p for p in self.conn.list_positions(self.cfg.magic)
                       if p["symbol"] == symbol]
                if pos:
                    result["ticket"] = pos[-1]["ticket"]
        elif action == "modify":
            result = self.conn.modify_sl_tp(int(ticket), stop, tp)
        elif action == "close":
            result = self.conn.close_position(int(ticket), lots,
                                              intent.get("reason", "close"))
        else:
            result = {"ok": False, "error": f"unknown action {action}"}

        rec = {"ts": time.time(), "id": iid, "action": action,
               "symbol": symbol, "side": side, "lots": lots, "result": result}
        with ORDER_RESULTS_FILE.open("a", buffering=1) as f:
            f.write(json.dumps(rec) + "\n")

        self.bus.emit("order_result", "mt5", id=iid, action=action,
                      symbol=symbol, side=side, lots=lots,
                      ok=result.get("ok"), ticket=result.get("ticket"),
                      price=result.get("price"), error=result.get("error"),
                      simulated=result.get("simulated", False))

    def run(self):
        if not self.setup():
            return
        threads = [threading.Thread(target=self.tick_loop, daemon=True),
                   threading.Thread(target=self.bar_loop, daemon=True)]
        if self.cfg.execution:
            threads.append(threading.Thread(target=self.order_loop, daemon=True))
        for t in threads:
            t.start()
        try:
            while not self._stop:
                time.sleep(0.5)
        except KeyboardInterrupt:
            self.stop()
        for t in threads:
            t.join(timeout=2)
        self.shutdown()

    def stop(self):
        self._stop = True

    def shutdown(self):
        self.bus.emit("streamer_stop", "mt5", symbols=self.symbols)
        self.bus.close()
        if self.conn:
            self.conn.shutdown()


# ---------------- readers ----------------
def read_snapshot(symbol):
    p = RUN_DIR / f"snapshot_{symbol}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except Exception:
        return None


def read_rolling(symbol):
    p = RUN_DIR / f"rolling_{symbol}.json"
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text())
    except Exception:
        return []
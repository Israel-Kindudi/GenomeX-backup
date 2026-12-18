"""
Hermes — Order & Risk Manager (multi-symbol, metrics-enabled).
"""
from __future__ import annotations

import json
import logging
import os
import signal as os_signal
import threading
import time
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Dict, List, Optional

from event_bus import EventBus
from config_loader import SymbolConfig, load_config, resolve_all
from symbol_discovery import read_symbol_specs

RUN_DIR = Path("./run")
RUN_DIR.mkdir(exist_ok=True)
SIGNAL_FILE = RUN_DIR / "signals.jsonl"
EVENT_FILE = RUN_DIR / "events.jsonl"
ORDERS_FILE = RUN_DIR / "orders.jsonl"
ORDER_RESULTS_FILE = RUN_DIR / "order_results.jsonl"
POSITIONS_FILE = RUN_DIR / "positions.json"

log = logging.getLogger("hermes")


@dataclass
class Position:
    id: str
    ticket: Optional[int] = None
    symbol: str = ""
    side: str = "buy"
    lots: float = 0.0
    entry: float = 0.0
    opened_at: float = 0.0
    stop: Optional[float] = None
    take_profit: Optional[float] = None
    break_even_done: bool = False
    trailing_active: bool = False
    profit_locked: bool = False
    r_multiple: float = 0.0
    pending_intent_id: Optional[str] = None


class IntentBroker:
    def __init__(self, bus: EventBus):
        self.bus = bus
        self._fh = ORDERS_FILE.open("a", buffering=1)
        self._results_offset = ORDER_RESULTS_FILE.stat().st_size \
            if ORDER_RESULTS_FILE.exists() else 0
        self.pending: Dict[str, dict] = {}

    def send(self, intent: dict) -> str:
        iid = intent.setdefault("id", uuid.uuid4().hex[:12])
        self._fh.write(json.dumps(intent) + "\n")
        self.pending[iid] = {"intent": intent, "ts": time.time(), "result": None}
        return iid

    def poll_results(self) -> List[dict]:
        if not ORDER_RESULTS_FILE.exists():
            return []
        out = []
        with ORDER_RESULTS_FILE.open("r") as f:
            f.seek(self._results_offset)
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                out.append(rec)
                iid = rec.get("id")
                if iid in self.pending:
                    self.pending[iid]["result"] = rec
            self._results_offset = f.tell()
        return out

    def close(self):
        try:
            self._fh.close()
        except Exception:
            pass


class Hermes:
    def __init__(self, symbol_configs: Dict[str, SymbolConfig],
                 equity: float = 10_000.0, metrics=None):
        self.configs = symbol_configs
        self.equity = equity
        self.daily_pnl = 0.0
        self.bus = EventBus(EVENT_FILE)
        self.metrics = metrics
        if metrics:
            self.bus.metrics_hook = metrics.observe_event
        self.broker = IntentBroker(self.bus)
        self.positions: List[Position] = []
        self._stop = False
        self._sig_offset = SIGNAL_FILE.stat().st_size if SIGNAL_FILE.exists() else 0

    def _cfg(self, symbol: str) -> SymbolConfig:
        return self.configs.get(symbol, SymbolConfig())

    def _last_price(self, symbol: str) -> Optional[float]:
        p = RUN_DIR / f"snapshot_{symbol}.json"
        if not p.exists():
            return None
        try:
            return float(json.loads(p.read_text())["last"])
        except Exception:
            return None

    def _read_new_signals(self) -> List[dict]:
        if not SIGNAL_FILE.exists():
            return []
        out = []
        with SIGNAL_FILE.open("r") as f:
            f.seek(self._sig_offset)
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
            self._sig_offset = f.tell()
        return out

    def _passes_gates(self, sig: dict) -> bool:
        cfg = self._cfg(sig["symbol"])
        if sig["confidence"] < cfg.min_confidence:
            self.bus.emit("reject", "hermes", id=sig["id"],
                          symbol=sig["symbol"], reason="low_confidence")
            return False
        if self.equity <= 0:
            return False
        if -self.daily_pnl / self.equity * 100 >= cfg.max_daily_loss_pct:
            self.bus.emit("reject", "hermes", id=sig["id"],
                          symbol=sig["symbol"], reason="daily_loss_cap")
            return False
        open_syms = [p for p in self.positions if p.symbol == sig["symbol"]]
        if len(open_syms) >= cfg.max_open_positions:
            self.bus.emit("reject", "hermes", id=sig["id"],
                          symbol=sig["symbol"], reason="max_positions")
            return False
        net = sum(p.lots if p.side == "buy" else -p.lots for p in open_syms)
        if abs(net) >= cfg.max_position_lots:
            if open_syms and self._is_opposite(sig, open_syms[-1]):
                return True
            self.bus.emit("reject", "hermes", id=sig["id"],
                          symbol=sig["symbol"], reason="max_lots")
            return False
        return True

    @staticmethod
    def _is_opposite(sig, pos):
        return (sig["side"] == "buy" and pos.side == "sell") or \
               (sig["side"] == "sell" and pos.side == "buy")

    def _lots_for(self, sig):
        cfg = self._cfg(sig["symbol"])
        raw = sig["strength"] * cfg.base_lots_per_strength
        stop_dist = cfg.atr * cfg.stop_atr_mult
        budget = self.equity * cfg.max_risk_pct / 100.0
        max_by_risk = budget / max(stop_dist, 1e-9)
        return round(min(raw, max_by_risk, cfg.max_position_lots), 4)

    def _decide(self, sig):
        same = [p for p in self.positions
                if p.symbol == sig["symbol"] and p.side == sig["side"]]
        opp = [p for p in self.positions
               if p.symbol == sig["symbol"] and self._is_opposite(sig, p)]
        cfg = self._cfg(sig["symbol"])
        if not same and not opp:
            return {"action": "open", "lots": self._lots_for(sig)}
        if same:
            net = sum(p.lots for p in same)
            room = cfg.max_position_lots - net
            if sig["confidence"] >= 0.75 and room > 0:
                return {"action": "scale_in", "lots": min(self._lots_for(sig), room)}
            return {"action": "skip", "reason": "already_in"}
        if opp:
            last = opp[-1]
            return {"action": "scale_out",
                    "lots": min(last.lots, self._lots_for(sig)),
                    "position_id": last.id, "reason": "opposite_signal"}
        return {"action": "skip", "reason": "unknown"}

    def _intent_open(self, sig, lots):
        cfg = self._cfg(sig["symbol"])
        price = sig["price"]
        stop_dist = cfg.atr * cfg.stop_atr_mult
        tp_dist = cfg.atr * cfg.tp_atr_mult
        if sig["side"] == "buy":
            stop, tp = price - stop_dist, price + tp_dist
        else:
            stop, tp = price + stop_dist, price - tp_dist
        pos = Position(id=uuid.uuid4().hex[:10], symbol=sig["symbol"],
                       side=sig["side"], lots=lots, entry=price,
                       opened_at=time.time(), stop=stop, take_profit=tp)
        self.positions.append(pos)
        n = max(1, cfg.stack_children)
        child = round(lots / n, 4)
        if child <= 0:
            child = lots
            n = 1
        iid = None
        for i in range(n):
            intent = {"action": "open", "symbol": sig["symbol"],
                      "side": sig["side"], "lots": child,
                      "stop": stop, "take_profit": tp,
                      "tag": f"stack_{i+1}/{n}", "signal_id": sig["id"]}
            iid = self.broker.send(intent)
        pos.pending_intent_id = iid
        self.bus.emit("position_open_intent", "hermes",
                      id=pos.id, symbol=pos.symbol, side=pos.side,
                      lots=round(pos.lots, 4), entry=round(pos.entry, 4),
                      stop=round(pos.stop, 4) if pos.stop else None,
                      tp=round(pos.take_profit, 4) if pos.take_profit else None,
                      stack=n, reason=f"signal {sig['id']}")

    def _intent_scale_out(self, sig, lots, pos_id):
        pos = next((p for p in self.positions if p.id == pos_id), None)
        if not pos:
            return
        close_lots = min(pos.lots, lots)
        intent = {"action": "close", "symbol": pos.symbol,
                  "ticket": pos.ticket, "lots": close_lots,
                  "side": "sell" if pos.side == "buy" else "buy",
                  "reason": "opposite_signal"}
        self.broker.send(intent)
        pos.lots -= close_lots
        if pos.lots <= 1e-6:
            self.positions.remove(pos)
        self.bus.emit("scale_out_intent", "hermes", id=sig["id"],
                      symbol=pos.symbol, position_id=pos_id,
                      lots=round(close_lots, 4))

    def _intent_close_position(self, pos: Position, reason: str):
        intent = {"action": "close", "symbol": pos.symbol,
                  "ticket": pos.ticket, "lots": pos.lots,
                  "side": "sell" if pos.side == "buy" else "buy",
                  "reason": reason}
        self.broker.send(intent)
        self.bus.emit("position_close_intent", "hermes", id=pos.id,
                      symbol=pos.symbol, side=pos.side,
                      lots=round(pos.lots, 4), reason=reason)
        self.positions.remove(pos)

    def _intent_modify(self, pos: Position, new_stop, new_tp, reason):
        intent = {"action": "modify", "symbol": pos.symbol,
                  "ticket": pos.ticket, "stop": new_stop,
                  "take_profit": new_tp, "reason": reason}
        self.broker.send(intent)
        self.bus.emit("sl_move_intent", "hermes", id=pos.id,
                      symbol=pos.symbol,
                      new_stop=round(new_stop, 4) if new_stop else None,
                      reason=reason, r=round(pos.r_multiple, 2))

    def _manage_positions(self):
        for pos in list(self.positions):
            price = self._last_price(pos.symbol)
            if price is None:
                continue
            side_mult = 1 if pos.side == "buy" else -1
            move = (price - pos.entry) * side_mult
            risk = abs(pos.entry - (pos.stop or pos.entry))
            if risk <= 1e-9:
                continue
            r = move / risk
            pos.r_multiple = r
            cfg = self._cfg(pos.symbol)

            if pos.take_profit is not None:
                hit = price >= pos.take_profit if pos.side == "buy" else price <= pos.take_profit
                if hit:
                    self._intent_close_position(pos, "take_profit"); continue
            if pos.stop is not None:
                hit = price <= pos.stop if pos.side == "buy" else price >= pos.stop
                if hit:
                    self._intent_close_position(pos, "stop_loss"); continue

            if not pos.break_even_done and r >= cfg.break_even_at_r:
                pos.stop = pos.entry; pos.break_even_done = True
                self._intent_modify(pos, pos.stop, pos.take_profit, "break_even")

            if not pos.profit_locked and r >= cfg.profit_lock_at_r:
                lock = move * 0.5
                new_stop = pos.entry + lock * side_mult
                better = (pos.side == "buy" and new_stop > (pos.stop or -1e9)) or \
                         (pos.side == "sell" and new_stop < (pos.stop or 1e9))
                if better:
                    pos.stop = new_stop; pos.profit_locked = True
                    self._intent_modify(pos, new_stop, pos.take_profit, "profit_lock")

            if r >= cfg.trailing_start_r:
                trail = cfg.atr * cfg.trailing_atr_mult
                cand = price - trail * side_mult
                better = (pos.side == "buy" and cand > (pos.stop or -1e9)) or \
                         (pos.side == "sell" and cand < (pos.stop or 1e9))
                if better:
                    pos.stop = cand; pos.trailing_active = True
                    self._intent_modify(pos, cand, pos.take_profit, "trailing")

            if r >= cfg.scale_out_at_r and pos.lots > cfg.max_position_lots * 0.1:
                close_lots = round(pos.lots * cfg.scale_out_pct, 4)
                if close_lots > 0:
                    intent = {"action": "close", "symbol": pos.symbol,
                              "ticket": pos.ticket, "lots": close_lots,
                              "side": "sell" if pos.side == "buy" else "buy",
                              "reason": "scale_out_R"}
                    self.broker.send(intent)
                    pos.lots -= close_lots
                    self.bus.emit("partial_close_intent", "hermes",
                                  id=pos.id, symbol=pos.symbol,
                                  lots=round(close_lots, 4), reason="scale_out_R")

    def _reconcile(self):
        results = self.broker.poll_results()
        for rec in results:
            result = rec.get("result", {})
            symbol = rec.get("symbol")
            iid = rec.get("id")
            if rec.get("action") == "open" and result.get("ok"):
                ticket = result.get("ticket")
                for pos in self.positions:
                    if pos.symbol == symbol and pos.pending_intent_id == iid \
                            and pos.ticket is None:
                        pos.ticket = ticket
                        pos.entry = result.get("price", pos.entry)
                        break
            elif rec.get("action") == "close" and result.get("ok"):
                # realized pnl estimate
                price = float(result.get("price", 0))
                lots = float(rec.get("lots", 0))
                side = rec.get("side")
                # only realized on close
                # we don't have entry here — leave to position tracking
            elif rec.get("action") == "modify" and result.get("ok"):
                pass

    def _metrics_tick(self):
        if not self.metrics:
            return
        self.metrics.set_equity(self.equity)
        self.metrics.set_daily_pnl(self.daily_pnl)
        for sym in self.configs:
            positions = [p for p in self.positions if p.symbol == sym]
            self.metrics.open_positions.labels(symbol=sym).set(len(positions))
            buy = sum(p.lots for p in positions if p.side == "buy")
            sell = sum(p.lots for p in positions if p.side == "sell")
            self.metrics.position_lots.labels(symbol=sym, side="buy").set(buy)
            self.metrics.position_lots.labels(symbol=sym, side="sell").set(sell)
            if positions:
                self.metrics.position_r.labels(symbol=sym).set(positions[-1].r_multiple)

    def run(self):
        self.bus.emit("hermes_start", "hermes",
                      symbols=list(self.configs.keys()),
                      equity=self.equity, mode="intent")
        last_persist = 0.0
        while not self._stop:
            try:
                for raw in self._read_new_signals():
                    if not self._passes_gates(raw):
                        continue
                    decision = self._decide(raw)
                    if decision["action"] == "skip":
                        self.bus.emit("skip", "hermes", id=raw["id"],
                                      symbol=raw["symbol"],
                                      reason=decision.get("reason", "?"))
                        continue
                    if decision["action"] == "open":
                        self._intent_open(raw, decision["lots"])
                    elif decision["action"] == "scale_in":
                        self._intent_open(raw, decision["lots"])
                    elif decision["action"] == "scale_out":
                        self._intent_scale_out(raw, decision["lots"],
                                               decision["position_id"])
                self._reconcile()
                self._manage_positions()
                self._metrics_tick()
                now = time.time()
                if now - last_persist > 1.0:
                    self._persist(); last_persist = now
            except Exception:
                log.exception("hermes loop error")
            time.sleep(0.1)
        self.bus.emit("hermes_stop", "hermes")
        self.bus.close()
        self.broker.close()

    def _persist(self):
        snap = {"equity": self.equity, "daily_pnl": self.daily_pnl,
                "open_positions": [asdict(p) for p in self.positions],
                "ts": time.time()}
        try:
            POSITIONS_FILE.write_text(json.dumps(snap))
        except Exception:
            log.exception("persist failed")

    def stop(self):
        self._stop = True


def build_and_run(metrics=None):
    app = load_config()
    specs = read_symbol_specs()
    if not specs:
        log.warning("no run/symbols.json — run discovery first or set MT5_SYMBOLS")
    symbols = list(specs.keys()) or [
        s.strip() for s in os.getenv("MT5_SYMBOLS",
                                     os.getenv("MT5_SYMBOL", "BreakX600")).split(",")
        if s.strip()
    ]
    configs = resolve_all(symbols, app,
                          broker_spec_lookup=lambda s: specs.get(s))
    h = Hermes(configs, equity=app.runtime.equity, metrics=metrics)
    return h
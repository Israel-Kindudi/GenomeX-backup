"""
fast_replay.py — in-process replay (no file hops).

Loads CSV, runs signals + risk + execution entirely in memory.
Writes only the events stream (for the dashboard) and final results.

Typical speed: 50,000–500,000 bars/sec on a single core.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from collections import deque
from pathlib import Path

import numpy as np

from config_loader import load_config, resolve_all, SymbolConfig
from event_bus import EventBus
from replay import load_csv, symbol_from_filename, _write_status

RUN_DIR = Path("./run")
RUN_DIR.mkdir(exist_ok=True)
EVENT_FILE = RUN_DIR / "events.jsonl"
POSITIONS_FILE = RUN_DIR / "positions.json"
RESULTS_DIR = RUN_DIR / "results"
RESULTS_DIR.mkdir(exist_ok=True)

log = logging.getLogger("fast_replay")


class FastBacktest:
    def __init__(self, symbol: str, cfg: SymbolConfig,
                 app, equity: float, bus: EventBus,
                 window: int = 200, z_entry: float = 2.0,
                 z_strong: float = 3.0, min_conf: float = 0.55,
                 cooldown_bars: int = 2, jump_sigma: float = 3.0,
                 flush_every: int = 200):
        self.symbol = symbol
        self.cfg = cfg
        self.app = app
        self.equity = equity
        self.starting_equity = equity
        self.peak = equity
        self.max_dd = 0.0
        self.bus = bus
        self.flush_every = flush_every

        # signal engine
        self.window = window
        self.z_entry = z_entry
        self.z_strong = z_strong
        self.min_conf = min_conf
        self.cooldown_bars = cooldown_bars
        self.jump_sigma = jump_sigma
        self.prices: deque[float] = deque(maxlen=window)
        self.ewma_var = 1.0
        self.ewma_alpha = 0.055
        self.last_signal_i = -10_000

        # book
        self.open: dict[int, dict] = {}
        self._ticket = 1_000_000
        self.realized_pnl = 0.0
        self.closed_trades = 0
        self.wins = 0
        self.losses = 0
        self.signals = 0
        self.rejects = 0
        self.opens = 0

        # stats
        self.signals_total = 0
        self.bars_processed = 0
        self.trades_log: list = []

    # ---------- helpers ----------
    def _next_ticket(self) -> int:
        self._ticket += 1
        return self._ticket

    def _lots_for(self, strength: int) -> float:
        cfg = self.cfg
        raw = strength * cfg.base_lots_per_strength
        stop_dist = cfg.atr * cfg.stop_atr_mult
        budget = self.equity * cfg.max_risk_pct / 100.0
        max_by_risk = budget / max(stop_dist, 1e-9)
        return round(min(raw, max_by_risk, cfg.max_position_lots), 4)

    def _maybe_emit_signal(self, price: float, i: int, ts: float):
        self.prices.append(price)
        if len(self.prices) >= 2:
            ret = self.prices[-1] - self.prices[-2]
            self.ewma_var = (1 - self.ewma_alpha) * self.ewma_var + \
                            self.ewma_alpha * ret * ret
        if len(self.prices) < self.window:
            return
        if i - self.last_signal_i < self.cooldown_bars:
            return

        arr = np.fromiter(self.prices, dtype=float, count=len(self.prices))
        mu = arr.mean()
        sigma = arr.std(ddof=1)
        if sigma <= 1e-9:
            return
        z = (price - mu) / sigma
        if z <= -self.z_entry:
            side = "buy"
        elif z >= self.z_entry:
            side = "sell"
        else:
            return

        if abs(z) >= self.z_strong:
            strength = 3
        elif abs(z) >= (self.z_entry + self.z_strong) / 2:
            strength = 2
        else:
            strength = 1

        conf = min(0.99, abs(z) / (self.z_strong * 1.5))

        # jump filter
        recent = arr[-20:]
        r_std = recent.std(ddof=1) if len(recent) > 1 else 0.0
        if r_std > 1e-9 and (np.abs(recent - recent.mean()) >
                              self.jump_sigma * r_std).any() and conf < 0.7:
            return
        if conf < self.min_conf:
            return

        # emit signal event
        self.signals_total += 1
        self.last_signal_i = i

        # ---- Hermes logic inline ----
        if conf < self.cfg.min_confidence:
            self.rejects += 1
            return

        same = [p for p in self.open.values() if p["side"] == side]
        opp = [p for p in self.open.values() if p["side"] != side]

        if not same and not opp:
            self._open(side, strength, price, ts, i)
        elif same:
            net = sum(p["lots"] for p in same)
            if conf >= 0.75 and net < self.cfg.max_position_lots:
                room = self.cfg.max_position_lots - net
                lots = min(self._lots_for(strength), room)
                if lots > 0:
                    self._open(side, strength, price, ts, i, lots=lots)
        elif opp:
            # scale out — close the oldest opposite
            for ticket, pos in list(self.open.items()):
                if pos["side"] != side:
                    self._close(ticket, price, ts, reason="opposite_signal")
                    break

    def _open(self, side, strength, price, ts, i, lots=None):
        if lots is None:
            lots = self._lots_for(strength)
        if lots <= 0:
            return
        cfg = self.cfg
        stop_dist = cfg.atr * cfg.stop_atr_mult
        tp_dist = cfg.atr * cfg.tp_atr_mult
        if side == "buy":
            stop, tp = price - stop_dist, price + tp_dist
        else:
            stop, tp = price + stop_dist, price - tp_dist
        ticket = self._next_ticket()
        self.open[ticket] = {
            "ticket": ticket, "symbol": self.symbol, "side": side,
            "lots": lots, "entry": price, "stop": stop, "take_profit": tp,
            "opened_at": ts, "opened_i": i,
            "break_even_done": False, "trailing_active": False,
            "profit_locked": False, "r_multiple": 0.0,
        }
        self.opens += 1

    def _close(self, ticket, price, ts, reason="close", lots=None):
        pos = self.open.get(ticket)
        if pos is None:
            return
        close_lots = min(lots or pos["lots"], pos["lots"])
        side_mult = 1 if pos["side"] == "buy" else -1
        pnl = (price - pos["entry"]) * side_mult * close_lots
        self.realized_pnl += pnl
        self.equity += pnl
        self.closed_trades += 1
        if pnl > 0:
            self.wins += 1
        else:
            self.losses += 1
        self.bus.emit("backtest_trade_closed", "replay",
                      ticket=ticket, symbol=self.symbol,
                      side=pos["side"], lots=close_lots,
                      entry=pos["entry"], exit=price,
                      opened_at=pos["opened_at"], closed_at=ts,
                      pnl=pnl, reason=reason)
        pos["lots"] -= close_lots
        if pos["lots"] <= 1e-6:
            self.open.pop(ticket, None)
        if self.equity > self.peak:
            self.peak = self.equity
        dd = self.peak - self.equity
        if dd > self.max_dd:
            self.max_dd = dd

    def _manage(self, price, ts, i):
        cfg = self.cfg
        for ticket, pos in list(self.open.items()):
            side_mult = 1 if pos["side"] == "buy" else -1
            move = (price - pos["entry"]) * side_mult
            risk = abs(pos["entry"] - pos["stop"])
            if risk <= 1e-9:
                continue
            r = move / risk
            pos["r_multiple"] = r

            # TP
            if pos["take_profit"] is not None:
                hit = price >= pos["take_profit"] if pos["side"] == "buy" \
                    else price <= pos["take_profit"]
                if hit:
                    self._close(ticket, price, ts, "take_profit")
                    continue
            # SL
            if pos["stop"] is not None:
                hit = price <= pos["stop"] if pos["side"] == "buy" \
                    else price >= pos["stop"]
                if hit:
                    self._close(ticket, price, ts, "stop_loss")
                    continue
            # break-even
            if not pos["break_even_done"] and r >= cfg.break_even_at_r:
                pos["stop"] = pos["entry"]
                pos["break_even_done"] = True
            # profit-lock
            if not pos["profit_locked"] and r >= cfg.profit_lock_at_r:
                lock = move * 0.5
                new_stop = pos["entry"] + lock * side_mult
                better = (pos["side"] == "buy" and new_stop > pos["stop"]) or \
                         (pos["side"] == "sell" and new_stop < pos["stop"])
                if better:
                    pos["stop"] = new_stop
                    pos["profit_locked"] = True
            # trailing
            if r >= cfg.trailing_start_r:
                trail = cfg.atr * cfg.trailing_atr_mult
                cand = price - trail * side_mult
                better = (pos["side"] == "buy" and cand > pos["stop"]) or \
                         (pos["side"] == "sell" and cand < pos["stop"])
                if better:
                    pos["stop"] = cand
                    pos["trailing_active"] = True
            # scale-out
            if r >= cfg.scale_out_at_r and \
                    pos["lots"] > cfg.max_position_lots * 0.1:
                close_lots = round(pos["lots"] * cfg.scale_out_pct, 4)
                if close_lots > 0:
                    self._close(ticket, price, ts, "scale_out_R",
                                lots=close_lots)

    def _write_snapshot(self):
        snap = {
            "equity": self.equity,
            "daily_pnl": self.realized_pnl,
            "open_positions": list(self.open.values()),
            "ts": time.time(),
        }
        try:
            POSITIONS_FILE.write_text(json.dumps(snap))
        except Exception:
            pass


def run_fast(csv_path: str, symbol: str, app,
             speed: float = 0.0,
             files_total: int = 1, files_done: int = 0,
             file_idx: int = 0, batch_started_at: float = 0.0):
    """
    speed = 0  → as fast as possible (no sleeps)
    speed > 0  → target bars/sec
    """
    bars = load_csv(csv_path)
    if not bars:
        return None

    rt = app.runtime
    cfg = resolve_all([symbol], app)[symbol]

    bus = EventBus(EVENT_FILE, buffered=True,
                   flush_every=1.0, flush_lines=5000)
    bus.emit("streamer_start", "replay", mode="fast",
             symbols=[symbol], bars=len(bars))

    bt = FastBacktest(symbol, cfg, app, equity=rt.equity, bus=bus,
                      window=rt.brainx_window,
                      z_entry=rt.z_entry, z_strong=rt.z_strong,
                      min_conf=rt.min_confidence,
                      cooldown_bars=2, jump_sigma=rt.jump_sigma)

    cur_started = time.time()
    _write_status(files_total, files_done, file_idx,
                  Path(csv_path).name, len(bars), 0,
                  batch_started_at or cur_started, cur_started,
                  rt.equity)

    delay = 1.0 / speed if speed > 0 else 0.0
    last_snap = 0.0

    try:
        for i, b in enumerate(bars):
            price = b["close"]
            ts = float(b["time"])

            # manage open positions first
            bt._manage(price, ts, i)

            # signals
            bt._maybe_emit_signal(price, i, ts)

            # snapshot file every 250 ms
            now = time.time()
            if now - last_snap > 0.25:
                last_snap = now
                bt._write_snapshot()

            # progress file every 1000 bars
            if i % 1000 == 0:
                _write_status(files_total, files_done, file_idx,
                              Path(csv_path).name, len(bars), i + 1,
                              batch_started_at or cur_started, cur_started,
                              rt.equity)

            if delay:
                time.sleep(delay)

        # final close-outs at last price
        last_price = bars[-1]["close"]
        last_ts = float(bars[-1]["time"])
        for ticket in list(bt.open.keys()):
            bt._close(ticket, last_price, last_ts, "end_of_data")

        bt._write_snapshot()
        _write_status(files_total, files_done + 1, file_idx,
                      Path(csv_path).name, len(bars), len(bars),
                      batch_started_at or cur_started, cur_started,
                      rt.equity)
    finally:
        bus.flush()
        bus.emit("streamer_stop", "replay", symbols=[symbol])
        bus.close()

    return {
        "symbol": symbol, "csv": str(csv_path),
        "bars": len(bars),
        "signals": bt.signals_total,
        "trades": bt.closed_trades,
        "wins": bt.wins,
        "losses": bt.losses,
        "realized_pnl": bt.realized_pnl,
        "final_equity": bt.equity,
        "peak_equity": bt.peak,
        "max_dd": bt.max_dd,
    }
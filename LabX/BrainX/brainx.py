"""
BrainX — tick-driven multi-symbol signal generator.
"""
from __future__ import annotations

import json
import logging
import os
import signal as os_signal
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Dict, Optional

import numpy as np

from event_bus import EventBus
from config_loader import load_config, AppConfig

RUN_DIR = Path("./run")
RUN_DIR.mkdir(exist_ok=True)
SIGNAL_FILE = RUN_DIR / "signals.jsonl"
EVENT_FILE = RUN_DIR / "events.jsonl"

log = logging.getLogger("brainx")


class SignalGenerator:
    def __init__(self, symbol: str, window=200, z_entry=2.0, z_strong=3.0,
                 min_conf=0.55, cooldown=0.8, jump_sigma=3.0):
        self.symbol = symbol
        self.window = window
        self.z_entry = z_entry
        self.z_strong = z_strong
        self.min_conf = min_conf
        self.cooldown = cooldown
        self.jump_sigma = jump_sigma
        self.prices: deque[float] = deque(maxlen=window)
        self.last_emit = 0.0
        self.ewma_var = 1.0
        self.ewma_alpha = 0.055

    def warmup(self, closes):
        for c in closes[-self.window:]:
            self.prices.append(float(c))

    def on_tick(self, price: float, ts: float) -> Optional[dict]:
        self.prices.append(price)
        if len(self.prices) >= 2:
            ret = self.prices[-1] - self.prices[-2]
            self.ewma_var = (1 - self.ewma_alpha) * self.ewma_var + \
                            self.ewma_alpha * ret * ret
        if len(self.prices) < self.window:
            return None
        if time.time() - self.last_emit < self.cooldown:
            return None
        arr = np.asarray(self.prices, dtype=float)
        mu = float(arr.mean()); sigma = float(arr.std(ddof=1))
        if sigma <= 1e-9:
            return None
        z = (price - mu) / sigma
        if z <= -self.z_entry: side = "buy"
        elif z >= self.z_entry: side = "sell"
        else: return None
        if abs(z) >= self.z_strong: strength = 3
        elif abs(z) >= (self.z_entry + self.z_strong) / 2: strength = 2
        else: strength = 1
        conf = min(0.99, abs(z) / (self.z_strong * 1.5))
        recent = arr[-20:]
        r_std = recent.std(ddof=1) if len(recent) > 1 else 0.0
        if r_std > 1e-9 and (np.abs(recent - recent.mean()) > self.jump_sigma * r_std).any() and conf < 0.7:
            return None
        if conf < self.min_conf:
            return None
        self.last_emit = time.time()
        return {"id": uuid.uuid4().hex[:12], "symbol": self.symbol,
                "side": side, "strength": strength, "price": price,
                "timestamp": ts, "confidence": conf,
                "strategy": "mean_reversion",
                "meta": {"z": round(float(z), 4), "mu": round(mu, 4),
                         "sigma": round(sigma, 4),
                         "ewma_vol": round(float(self.ewma_var ** 0.5), 4)}}


class BrainX:
    def __init__(self, symbols, app: AppConfig, metrics=None):
        self.symbols = symbols
        self.app = app
        rt = app.runtime
        self.interval = rt.brainx_interval
        self.window = rt.brainx_window
        self.bus = EventBus(EVENT_FILE)
        self.metrics = metrics
        if metrics:
            self.bus.metrics_hook = metrics.observe_event
        self.generators = {
            s: SignalGenerator(s, window=self.window,
                               z_entry=rt.z_entry, z_strong=rt.z_strong,
                               min_conf=rt.min_confidence,
                               cooldown=rt.cooldown_s,
                               jump_sigma=rt.jump_sigma)
            for s in symbols
        }
        self._stop = False
        self._last_seen_ts = {s: 0.0 for s in symbols}

    def _warmup(self):
        for s in self.symbols:
            path = RUN_DIR / f"rolling_{s}.json"
            if not path.exists():
                continue
            try:
                bars = json.loads(path.read_text())
                closes = [b["close"] for b in bars]
                self.generators[s].warmup(closes)
                log.info(f"warmup {s}: {len(closes)} closes")
            except Exception:
                log.exception(f"warmup failed for {s}")

    def _read_snapshot(self, symbol: str) -> Optional[dict]:
        p = RUN_DIR / f"snapshot_{symbol}.json"
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text())
        except Exception:
            return None

    def _write_signal(self, sig: dict):
        with SIGNAL_FILE.open("a", buffering=1) as f:
            f.write(json.dumps(sig) + "\n")
        self.bus.emit("signal", "brainx", id=sig["id"], symbol=sig["symbol"],
                      side=sig["side"], strength=sig["strength"],
                      price=round(sig["price"], 4),
                      confidence=round(sig["confidence"], 3),
                      strategy=sig["strategy"], meta=sig["meta"])

    def run(self):
        self.bus.emit("brainx_start", "brainx", symbols=self.symbols, mode="tick")
        self._warmup()
        ticks = 0
        while not self._stop:
            t0 = time.time()
            for s in self.symbols:
                snap = self._read_snapshot(s)
                if not snap:
                    continue
                ts = float(snap.get("ts", 0.0))
                if ts <= self._last_seen_ts[s]:
                    continue
                self._last_seen_ts[s] = ts
                ticks += 1
                sig = self.generators[s].on_tick(float(snap["last"]), ts)
                if sig:
                    self._write_signal(sig)
                if ticks % 500 == 0:
                    self.bus.emit("brainx_heartbeat", "brainx",
                                  ticks=ticks, symbols=self.symbols)
            time.sleep(max(0.0, self.interval - (time.time() - t0)))
        self.bus.emit("brainx_stop", "brainx", ticks=ticks)
        self.bus.close()

    def stop(self):
        self._stop = True
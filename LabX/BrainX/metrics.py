"""
metrics.py — Prometheus metrics with graceful fallback.

If prometheus_client is missing or disabled, all gauges/counters become
no-op stubs — callers can use them unconditionally without crashing.
"""
from __future__ import annotations

import logging

log = logging.getLogger("metrics")


# ------------------------------------------------------------------
# no-op stubs (used when prometheus is unavailable)
# ------------------------------------------------------------------
class _NoOpLabeled:
    def labels(self, **kwargs):
        return self
    def set(self, v):
        return
    def inc(self, v=1):
        return


class _NoOpMetrics:
    """Same surface as Metrics but does nothing. Used when disabled."""
    enabled = False

    def __init__(self):
        # every gauge/counter the app touches must exist as a no-op
        self.equity = _NoOpLabeled()
        self.daily_pnl = _NoOpLabeled()
        self.brainx_up = _NoOpLabeled()
        self.hermes_up = _NoOpLabeled()
        self.streamer_up = _NoOpLabeled()
        self.open_positions = _NoOpLabeled()
        self.position_lots = _NoOpLabeled()
        self.position_r = _NoOpLabeled()
        self.signals_total = _NoOpLabeled()
        self.signals_rejected = _NoOpLabeled()
        self.signals_skipped = _NoOpLabeled()
        self.orders_total = _NoOpLabeled()
        self.order_lots = _NoOpLabeled()
        self.sl_moves = _NoOpLabeled()
        self.partial = _NoOpLabeled()
        self.ticks = _NoOpLabeled()
        self.bars = _NoOpLabeled()

    def start(self):
        return
    def set_equity(self, v): return
    def set_daily_pnl(self, v): return
    def set_brainx_up(self, v): return
    def set_hermes_up(self, v): return
    def set_streamer_up(self, source, v): return
    def observe_event(self, rec): return


# ------------------------------------------------------------------
# real Prometheus metrics
# ------------------------------------------------------------------
try:
    from prometheus_client import Counter, Gauge, start_http_server
    PROM_AVAILABLE = True
except Exception as e:  # pragma: no cover
    PROM_AVAILABLE = False
    log.warning(f"prometheus_client not available: {e} — metrics disabled")


class Metrics:
    def __init__(self, namespace: str = "breakx",
                 host: str = "0.0.0.0", port: int = 9101,
                 enabled: bool = True):
        self.namespace = namespace
        self.host = host
        self.port = port
        self.enabled = bool(enabled and PROM_AVAILABLE)

        if not self.enabled:
            log.info("Metrics disabled (no-op mode)")
            # still define the attributes so callers don't crash
            self._init_noop_attrs()
            return

        ns = namespace
        try:
            self.equity = Gauge(f"{ns}_equity", "Account equity")
            self.daily_pnl = Gauge(f"{ns}_daily_pnl", "Daily realized PnL")
            self.brainx_up = Gauge(f"{ns}_brainx_up", "BrainX alive")
            self.hermes_up = Gauge(f"{ns}_hermes_up", "Hermes alive")
            self.streamer_up = Gauge(f"{ns}_streamer_up", "Streamer alive",
                                     ["source"])

            self.open_positions = Gauge(f"{ns}_open_positions",
                                        "Open positions", ["symbol"])
            self.position_lots = Gauge(f"{ns}_position_lots",
                                       "Position lots", ["symbol", "side"])
            self.position_r = Gauge(f"{ns}_position_r",
                                    "Position R", ["symbol"])

            self.signals_total = Counter(f"{ns}_signals_total", "Signals",
                                         ["symbol", "side", "strength"])
            self.signals_rejected = Counter(f"{ns}_signals_rejected_total",
                                            "Rejected", ["symbol", "reason"])
            self.signals_skipped = Counter(f"{ns}_signals_skipped_total",
                                           "Skipped", ["symbol", "reason"])
            self.orders_total = Counter(f"{ns}_orders_total", "Order results",
                                        ["symbol", "side", "action", "result"])
            self.order_lots = Counter(f"{ns}_order_lots_total", "Order volume",
                                      ["symbol", "side", "action"])
            self.sl_moves = Counter(f"{ns}_sl_moves_total", "SL moves",
                                    ["symbol", "reason"])
            self.partial = Counter(f"{ns}_partial_closes_total",
                                   "Partial closes", ["symbol", "reason"])
            self.ticks = Counter(f"{ns}_ticks_total", "Ticks", ["symbol"])
            self.bars = Counter(f"{ns}_bars_total", "Closed bars", ["symbol"])
        except ValueError:
            # duplicate registration (module reloaded) — fall back to no-op
            log.warning("metrics already registered — using no-op mode")
            self.enabled = False
            self._init_noop_attrs()

    def _init_noop_attrs(self):
        for name in (
            "equity", "daily_pnl", "brainx_up", "hermes_up", "streamer_up",
            "open_positions", "position_lots", "position_r",
            "signals_total", "signals_rejected", "signals_skipped",
            "orders_total", "order_lots", "sl_moves", "partial",
            "ticks", "bars",
        ):
            setattr(self, name, _NoOpLabeled())

    # ---------- server ----------
    def start(self):
        if not self.enabled:
            return
        try:
            start_http_server(self.port, addr=self.host)
            log.info(f"metrics: http://{self.host}:{self.port}/metrics")
        except OSError as e:
            log.warning(f"metrics server failed to bind: {e} — continuing without")
            self.enabled = False
            self._init_noop_attrs()
        except Exception:
            log.exception("metrics server failed")
            self.enabled = False
            self._init_noop_attrs()

    # ---------- setters ----------
    def set_equity(self, v):
        if self.enabled:
            try: self.equity.set(v)
            except Exception: pass

    def set_daily_pnl(self, v):
        if self.enabled:
            try: self.daily_pnl.set(v)
            except Exception: pass

    def set_brainx_up(self, v):
        if self.enabled:
            try: self.brainx_up.set(1 if v else 0)
            except Exception: pass

    def set_hermes_up(self, v):
        if self.enabled:
            try: self.hermes_up.set(1 if v else 0)
            except Exception: pass

    def set_streamer_up(self, source, v):
        if self.enabled:
            try: self.streamer_up.labels(source=source).set(1 if v else 0)
            except Exception: pass

    # ---------- event ingestion ----------
    def observe_event(self, rec: dict):
        if not self.enabled:
            return
        try:
            kind = rec.get("kind")
            src = rec.get("source")
            pl = rec.get("payload", {})

            if kind == "streamer_start":
                self.set_streamer_up(src or "?", True)
            elif kind == "streamer_stop":
                self.set_streamer_up(src or "?", False)
            elif kind == "brainx_start":
                self.set_brainx_up(True)
            elif kind == "brainx_stop":
                self.set_brainx_up(False)
            elif kind == "hermes_start":
                self.set_hermes_up(True)
            elif kind == "hermes_stop":
                self.set_hermes_up(False)
            elif kind == "tick":
                self.ticks.labels(symbol=pl.get("symbol", "?")).inc()
            elif kind == "bar_close":
                self.bars.labels(symbol=pl.get("symbol", "?")).inc()
            elif kind == "signal":
                self.signals_total.labels(
                    symbol=pl.get("symbol", "?"),
                    side=pl.get("side", "?"),
                    strength=str(pl.get("strength", "?"))).inc()
            elif kind == "reject":
                self.signals_rejected.labels(
                    symbol=pl.get("symbol", "?"),
                    reason=pl.get("reason", "?")).inc()
            elif kind == "skip":
                self.signals_skipped.labels(
                    symbol=pl.get("symbol", "?"),
                    reason=pl.get("reason", "?")).inc()
            elif kind == "order_result":
                sym = pl.get("symbol", "?")
                side = pl.get("side") or "?"
                action = pl.get("action", "?")
                result = "ok" if pl.get("ok") else "err"
                self.orders_total.labels(symbol=sym, side=side,
                                         action=action, result=result).inc()
                lots = float(pl.get("lots") or 0)
                if lots > 0:
                    self.order_lots.labels(symbol=sym, side=side,
                                           action=action).inc(lots)
            elif kind == "sl_move_intent":
                self.sl_moves.labels(symbol=pl.get("symbol", "?"),
                                     reason=pl.get("reason", "?")).inc()
            elif kind == "partial_close_intent":
                self.partial.labels(symbol=pl.get("symbol", "?"),
                                    reason=pl.get("reason", "?")).inc()
        except Exception:
            # never crash the pipeline for a metrics problem
            log.exception("observe_event failed")


# ------------------------------------------------------------------
# singleton
# ------------------------------------------------------------------
_metrics = None


def get_metrics(cfg=None):
    global _metrics
    if _metrics is not None:
        return _metrics
    if cfg is None:
        _metrics = _NoOpMetrics()
        return _metrics
    _metrics = Metrics(
        namespace=getattr(cfg, "namespace", "breakx"),
        host=getattr(cfg, "host", "0.0.0.0"),
        port=getattr(cfg, "port", 9101),
        enabled=getattr(cfg, "enabled", True),
    )
    return _metrics


def reset_metrics():
    """Use this between replay runs to re-enable metrics."""
    global _metrics
    _metrics = None
"""
event_bus.py — shared JSONL event bus.

Features:
  • Append-mode writer with thread-safe emit()
  • Optional in-memory buffering (huge speedup for replay)
  • Optional metrics hook (called on every event)
  • Explicit flush() + close() for clean shutdown
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

log = logging.getLogger("event_bus")


class EventBus:
    def __init__(
        self,
        path: Path,
        buffered: bool = False,
        flush_every: float = 1.0,
        flush_lines: int = 2000,
    ):
        """
        Args:
            path:         output JSONL file
            buffered:     if True, batch writes in memory and flush periodically
            flush_every:  seconds between automatic flushes (buffered mode)
            flush_lines:  flush when buffer reaches this many lines
        """
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("a", buffering=1)  # line-buffered when not in buffered mode
        self._lock = threading.Lock()
        self.metrics_hook = None

        self.buffered = bool(buffered)
        self._buf: list[str] = []
        self._flush_every = float(flush_every)
        self._flush_lines = int(flush_lines)
        self._last_flush = time.time()

    # ------------------------------------------------------------------
    def emit(self, kind: str, source: str, **payload):
        rec = {
            "ts": time.time(),
            "kind": kind,
            "source": source,
            "payload": payload,
        }

        # JSON-encode outside the lock
        try:
            line = json.dumps(rec, default=str)
        except Exception:
            log.exception("json.dumps failed")
            return

        if self.buffered:
            with self._lock:
                self._buf.append(line)
                now = time.time()
                need = (
                    len(self._buf) >= self._flush_lines
                    or (now - self._last_flush) >= self._flush_every
                )
                if need:
                    self._flush_locked()
        else:
            with self._lock:
                try:
                    self._fh.write(line + "\n")
                except Exception:
                    log.exception("emit write failed")

        # metrics hook — outside the lock so it can't deadlock
        if self.metrics_hook:
            try:
                self.metrics_hook(rec)
            except Exception:
                log.exception("metrics hook failed")

    # ------------------------------------------------------------------
    def _flush_locked(self):
        """Caller must hold self._lock."""
        if not self._buf:
            self._last_flush = time.time()
            return
        try:
            self._fh.write("\n".join(self._buf))
            self._fh.write("\n")
            self._buf.clear()
            self._last_flush = time.time()
        except Exception:
            log.exception("flush failed")

    def flush(self):
        """Force-write any buffered lines to disk."""
        if not self.buffered:
            return
        with self._lock:
            self._flush_locked()

    # ------------------------------------------------------------------
    def close(self):
        try:
            self.flush()
        finally:
            with self._lock:
                try:
                    self._fh.close()
                except Exception:
                    pass

    # context manager support
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
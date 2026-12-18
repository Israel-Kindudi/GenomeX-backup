# FILE: C:\Users\PC\GenomeX\genx\operator\bus_mirror.py
# --- BEGIN FILE ---
"""
bus_mirror.py — the mirror seam (handoff §5).

Wraps `BUS.push` so every push ALSO lands on a second queue, `UPLOAD_QUEUE`,
which the in-process uploader drains to the VPS over /ws/engine.

Invariants:
  - UPLOAD_QUEUE is process-local. This is why the uploader must run in the
    same process as the runner (A1 supervisor, §4). Launching the uploader in
    a second process silently splits orders — do not do it.
  - install_mirror is idempotent. Second call returns the same queue and does
    NOT double-wrap BUS.push.
  - The wrapper preserves BUS.push's type check. Non-Order → BUS.push raises
    → UPLOAD_QUEUE does not get the order. Mirror and bus see the same
    orders, or neither sees the order.

Why a wrapper and not a subclass: the VPS's bus_consumer calls BUS.pop()
and must see each order exactly once, unaffected. A subclass that overrode
push could get replaced by a subsequent `install_mirror`; a wrapper on the
instance is what the handoff describes and what we test for.
"""

from __future__ import annotations

import asyncio
from typing import Optional

from ..signal_bus import BUS, Order, SignalBus


# One queue per process. Module-level. Do not create a second one.
UPLOAD_QUEUE: asyncio.Queue[Order] = asyncio.Queue()


def install_mirror(bus: SignalBus = BUS) -> asyncio.Queue[Order]:
    """Wrap bus.push so every push also lands on UPLOAD_QUEUE.

    Idempotent. Returns the module-level UPLOAD_QUEUE so callers (the
    uploader and the runner) share exactly the one queue in this process.
    """
    if getattr(bus, "_genx_mirror_installed", False):
        # Already installed on this bus. Return the queue that's already wired.
        existing: Optional[asyncio.Queue[Order]] = getattr(
            bus, "_genx_upload_queue", None
        )
        if existing is not None:
            return existing
        # Should be unreachable, but if state got tampered with, reinstalling
        # would double-wrap. Raise instead of guessing.
        raise RuntimeError(
            "BUS._genx_mirror_installed is set but _genx_upload_queue is "
            "missing — mirror state corrupted, restart the process"
        )

    original_push = bus.push

    async def _mirrored_push(order: Order) -> None:
        # Order of operations is load-bearing:
        #   1. BUS.push runs first. If it raises (e.g. non-Order), UPLOAD_QUEUE
        #      must NOT receive the order. Same-orders-or-neither.
        #   2. Then UPLOAD_QUEUE.put. If this ever raises (asyncio.Queue.put
        #      only raises on cancellation of a full queue with no consumer,
        #      which is an operator bug), BUS has already accepted the order
        #      and the uploader is behind — logged loudly at the runner level.
        await original_push(order)
        await UPLOAD_QUEUE.put(order)

    bus.push = _mirrored_push  # type: ignore[method-assign]
    bus._genx_mirror_installed = True  # type: ignore[attr-defined]
    bus._genx_upload_queue = UPLOAD_QUEUE  # type: ignore[attr-defined]
    return UPLOAD_QUEUE


def reset_mirror_for_tests(bus: SignalBus) -> None:
    """Test-only. Restore BUS.push and clear the installed flag.

    Not part of the runtime API. Exists so tests can exercise install_mirror
    more than once on a fresh bus without leaking wrappers between tests.
    """
    if getattr(bus, "_genx_mirror_installed", False):
        delattr(bus, "_genx_mirror_installed")
    if hasattr(bus, "_genx_upload_queue"):
        delattr(bus, "_genx_upload_queue")
    # We can't restore the original push without keeping a reference, but for
    # a fresh SignalBus instance the original push is the bound method, so
    # deleting the instance attribute re-exposes it via the class.
    if "push" in bus.__dict__:
        del bus.__dict__["push"]
# --- END FILE ---
# FILE: C:\Users\PC\GenomeX\genx\tests\test_engine_runner.py
# --- BEGIN FILE ---
"""
test_engine_runner.py — step-8 probe.

Asserts (all with fakes; no MT5, no MM on disk, no network):
  - Runner installs all three patches on run() start.
  - Cycle loop drives engine.run_cycle() then MM's sequence, in that order.
  - _run_one_cycle() calls update_state -> detect_sl_tp_exits ->
    ml_entry_snapshot (per new ticket) -> manage_all_positions_sl ->
    check_symbol_profit_locks -> check_and_reverse -> (close_all_positions
    if target hit).
  - Exactly one mt5.shutdown() per process lifetime.
  - Cancelling the outer run() reaches the shutdown finally.
  - Runner is not a singleton (two instances are independent).
  - If mm.mt5_init raises, run() still starts the cycle and uploader tasks.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from genx.signal_bus import SignalBus
from genx.operator_pc import genx_engine_runner as ger
from genx.operator_pc import bus_mirror, genx_engine_adapter as gea, mm_bus_adapter as mba


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class FakeMT5:
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = 6
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1

    def __init__(self):
        self.calls = []
        self.shutdown_calls = 0

    def order_send(self, req):
        self.calls.append(dict(req))
        return {"retcode": 10009}

    def symbol_info(self, symbol):
        return SimpleNamespace(point=0.00001)

    def shutdown(self):
        self.shutdown_calls += 1


class FakeEngine:
    def __init__(self):
        self.cycles = 0
        self.demo_mode = False

    def run_cycle(self):
        self.cycles += 1


class FakePosition:
    def __init__(self, ticket, profit=0.0):
        self.ticket = ticket
        self.profit = profit
        self.symbol = "EURUSD"
        self.price_open = 1.1
        self.sl = 1.098
        self.tp = 1.104
        self.volume = 0.1
        self.type = 0
        self.risk_pct = 1.0
        self.signal_id = None


class FakeMM:
    CONFIG = {"CHECK_INTERVAL_SECONDS": 0.01}

    def __init__(self):
        self.trace = []
        self.mt5 = FakeMT5()
        self.STATE = {
            "positions": [],
            "captured_entries": set(),
            "target_amount": 0.0,
        }
        self.mt5_init_raises = False
        self.mt5_init_calls = 0

    def update_state(self): self.trace.append("update_state")
    def detect_sl_tp_exits(self): self.trace.append("detect_sl_tp_exits")
    def ml_entry_snapshot(self, pos): self.trace.append(f"ml_entry:{pos.ticket}")
    def manage_all_positions_sl(self): self.trace.append("manage_all_positions_sl")
    def check_symbol_profit_locks(self): self.trace.append("check_symbol_profit_locks")
    def check_and_reverse(self): self.trace.append("check_and_reverse")
    def close_all_positions(self, native_only=True):
        self.trace.append(f"close_all:native_only={native_only}")
        return True
    def close_position(self, pos, *a, **k): return True
    def open_reversed_position(self, pos, *a, **k): return True
    def modify_position_sl(self, pos, new_sl, *a, **k): return True
    def split_positions(self): return ([], [])
    def resolve_config(self, _): return ({}, "default")
    def apply_config(self, _): pass
    def load_analytics(self): pass

    def mt5_init(self):
        self.mt5_init_calls += 1
        self.trace.append("mt5_init")
        if self.mt5_init_raises:
            raise RuntimeError("simulated mt5_init failure")
        return True


class FakeUploader:
    def __init__(self):
        self.started = False
        self.transport = SimpleNamespace(closed=False)

    async def run(self):
        self.started = True
        try:
            while True:
                await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            raise


@pytest.fixture(autouse=True)
def _reset_patches():
    mba._reset_for_tests(SimpleNamespace())
    gea._reset_for_tests()
    yield
    gea._reset_for_tests()


@pytest.fixture
def deps():
    mm = FakeMM()
    engine = FakeEngine()
    mt5 = FakeMT5()
    bus = SignalBus()
    uploader = FakeUploader()
    return dict(engine=engine, mm=mm, mt5=mt5, bus=bus, uploader=uploader)


def _mk(deps, **overrides):
    kw = {"live_mode": True, **deps, **overrides}
    return ger.Runner(cycle_interval=0.001, **kw)


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------

def test_runner_is_not_a_singleton(deps):
    r1 = _mk(deps)
    r2 = _mk(deps)
    assert r1 is not r2


def test_installs_patches(deps):
    r = _mk(deps)
    r._install_patches()
    # bus_mirror marker
    assert getattr(deps["bus"], "_genx_mirror_installed", False) is True
    # mm marker
    assert getattr(deps["mm"], mba._ATTR_PATCHED, False) is True
    # engine marker
    assert getattr(deps["mt5"], "_genx_engine_patched", False) is True


# ---------------------------------------------------------------------------
# Cycle
# ---------------------------------------------------------------------------

def test_one_cycle_order(deps):
    r = _mk(deps)
    r._run_one_cycle()
    trace = deps["mm"].trace
    # engine cycles first.
    assert deps["engine"].cycles == 1
    # MM sequence, in order.
    assert trace[0] == "update_state"
    assert trace[1] == "detect_sl_tp_exits"
    assert "manage_all_positions_sl" in trace
    assert "check_symbol_profit_locks" in trace
    assert "check_and_reverse" in trace
    # No close on no target.
    assert not any(t.startswith("close_all") for t in trace)


def test_demo_mode_blocks_live_engine_and_reverse_entries_but_keeps_management(deps):
    deps["engine"].demo_mode = False
    r = _mk(deps, live_mode=False)

    r._run_one_cycle()

    assert deps["engine"].cycles == 0
    assert "check_and_reverse" not in deps["mm"].trace
    assert "manage_all_positions_sl" in deps["mm"].trace
    assert "check_symbol_profit_locks" in deps["mm"].trace


def test_demo_engine_runs_simulated_cycle_without_live_reversals(deps):
    deps["engine"].demo_mode = True
    r = _mk(deps, live_mode=False)

    r._run_one_cycle()

    assert deps["engine"].cycles == 1
    assert "check_and_reverse" not in deps["mm"].trace


def test_live_mode_runs_engine_and_reverse_entries(deps):
    deps["engine"].demo_mode = False
    r = _mk(deps, live_mode=True)

    r._run_one_cycle()

    assert deps["engine"].cycles == 1
    assert "check_and_reverse" in deps["mm"].trace


def test_ml_entry_snapshot_fires_per_new_ticket(deps):
    pos = FakePosition(ticket=101)
    deps["mm"].STATE["positions"] = [pos]
    r = _mk(deps)
    r._run_one_cycle()
    assert "ml_entry:101" in deps["mm"].trace
    # Second cycle — same ticket, should not re-snapshot.
    deps["mm"].trace.clear()
    r._run_one_cycle()
    assert "ml_entry:101" not in deps["mm"].trace


def test_target_hit_triggers_close_all_native(deps):
    pos = FakePosition(ticket=42, profit=100.0)
    deps["mm"].STATE["positions"] = [pos]
    deps["mm"].STATE["target_amount"] = 50.0
    deps["mm"].split_positions = lambda: ([pos], [])
    r = _mk(deps)
    r._run_one_cycle()
    assert any(t.startswith("close_all:native_only=True") for t in deps["mm"].trace)


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------

def _run_briefly(coro, *, timeout=0.2):
    """Run coro for a short time, then cancel it. Return after shutdown."""
    async def _go():
        t = asyncio.create_task(coro)
        await asyncio.sleep(timeout)
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass

    return asyncio.new_event_loop().run_until_complete(_go())


def test_run_starts_cycle_and_uploader(deps):
    r = _mk(deps)
    _run_briefly(r.run())
    assert deps["engine"].cycles >= 1
    assert deps["uploader"].started


def test_exactly_one_shutdown(deps):
    r = _mk(deps)
    _run_briefly(r.run())
    # mt5.shutdown called exactly once (in run_operator's mt5 module; but here
    # we're passing FakeMT5 as `mt5`, and the runner's shutdown calls it once).
    assert deps["mt5"].shutdown_calls == 1


def test_shutdown_idempotent(deps):
    r = _mk(deps)
    _run_briefly(r.run())
    # Manually invoke shutdown again — no second mt5.shutdown.
    asyncio.new_event_loop().run_until_complete(r._shutdown())
    assert deps["mt5"].shutdown_calls == 1


def test_mt5_init_failure_does_not_crash_run(deps):
    deps["mm"].mt5_init_raises = True
    r = _mk(deps)
    _run_briefly(r.run())
    # Cycle loop still ran at least once.
    assert deps["engine"].cycles >= 1
    # Shutdown still happened.
    assert deps["mt5"].shutdown_calls == 1
# --- END FILE ---
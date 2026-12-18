# FILE: C:\Users\PC\GenomeX\genx\tests\test_terminal_dashboard.py
# --- BEGIN FILE ---
"""Step 13a probe — bridge/terminal_dashboard.py.

Read-only view over ClientRegistry + ConsumedStats + EngineEndpoint sinks.
No MT5, no operator imports, no framework.
"""

from __future__ import annotations

import ast
import inspect
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from genx.bridge import terminal_dashboard as td
from genx.vps_guard import assert_no_mt5_imports


# ---------------- helpers ---------------------------------------------------

def _imported_names(src: str) -> set[str]:
    """AST-walk for every imported module/name. Docstrings don't count."""
    tree = ast.parse(src)
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mods.add(alias.name)
                mods.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                mods.add(node.module)
                mods.add(node.module.split(".")[0])
            for alias in node.names:
                mods.add(alias.name)
    return mods


# ---------------- fakes -----------------------------------------------------

@dataclass
class FakeSession:
    session_id: str = "s1"
    tier: str = "pro"


class FakeRegistry:
    def __init__(self, sessions: Iterable[Any] = ()) -> None:
        self._sessions = list(sessions)

    def all_sessions(self) -> list[Any]:
        return list(self._sessions)

    def iter_clients_for_tier(self, tier: str) -> list[Any]:
        return [s for s in self._sessions if getattr(s, "tier", "") == tier]


@dataclass
class FakeStats:
    popped: int = 0
    dispatched: int = 0
    skipped_no_clients: int = 0
    send_errors: int = 0


# ---------------- guard -----------------------------------------------------

def test_terminal_dashboard_passes_vps_guard():
    root = Path(td.__file__).resolve().parent.parent
    assert_no_mt5_imports([root / "bridge", root / "client"])


def test_terminal_dashboard_imports_no_mt5_or_operator():
    src = inspect.getsource(td)
    mods = _imported_names(src)
    for forbidden in (
        "MetaTrader5",
        "money_management_alpha",
        "money_management_pro_v3",
        "live_trading_ml_gate_v2",
        "operator_pc",
    ):
        assert forbidden not in mods, f"forbidden import: {forbidden}"
    for not_imported in ("bridge_server", "run_all", "engine_endpoint"):
        assert not_imported not in mods, f"unexpected import: {not_imported}"


# ---------------- snapshot --------------------------------------------------

def test_snapshot_empty_registry_and_stats():
    d = td.TerminalDashboard(
        registry=FakeRegistry([]), consumer_stats=FakeStats(), sinks={},
    )
    snap = d.snapshot()
    assert snap["sessions"]["total"] == 0
    assert snap["sessions"]["by_tier"] == {}
    assert snap["consumer"]["popped"] == 0
    assert snap["engine"]["hello"] == {"wired": False, "items": 0, "data": {}}
    assert snap["engine"]["account"]["wired"] is False
    assert snap["engine"]["positions"]["wired"] is False


def test_snapshot_counts_tier_breakdown():
    d = td.TerminalDashboard(
        registry=FakeRegistry([
            FakeSession("s1", "pro"),
            FakeSession("s2", "pro"),
            FakeSession("s3", "basic"),
        ]),
        consumer_stats=FakeStats(
            popped=10, dispatched=8, skipped_no_clients=1, send_errors=1
        ),
        sinks={},
    )
    snap = d.snapshot()
    assert snap["sessions"]["total"] == 3
    assert snap["sessions"]["by_tier"] == {"pro": 2, "basic": 1}
    assert snap["consumer"]["popped"] == 10
    assert snap["consumer"]["dispatched"] == 8
    assert snap["consumer"]["skipped_no_clients"] == 1
    assert snap["consumer"]["send_errors"] == 1


def test_snapshot_renders_wired_sinks_generically():
    """Sink keys are not assumed. Whatever is present is rendered."""
    d = td.TerminalDashboard(
        registry=FakeRegistry([]),
        consumer_stats=FakeStats(),
        sinks={
            "hello": {"status": "online", "version": 3},
            "account": {"balance": 1000.0, "equity": 1025.0},
            "positions": {},
        },
    )
    snap = d.snapshot()
    assert snap["engine"]["hello"]["wired"] is True
    assert snap["engine"]["hello"]["items"] == 2
    assert snap["engine"]["hello"]["data"] == {"status": "online", "version": "3"}
    assert snap["engine"]["account"]["wired"] is True
    assert snap["engine"]["account"]["items"] == 2
    assert snap["engine"]["positions"]["wired"] is True
    assert snap["engine"]["positions"]["items"] == 0


# ---------------- render ---------------------------------------------------

def test_render_empty():
    d = td.TerminalDashboard(
        registry=FakeRegistry([]), consumer_stats=FakeStats(), sinks={},
    )
    text = d.render()
    assert "terminal dashboard" in text
    assert "sessions: 0" in text
    assert "(not wired)" in text


def test_render_with_sessions_and_sinks():
    d = td.TerminalDashboard(
        registry=FakeRegistry([FakeSession("s1", "pro")]),
        consumer_stats=FakeStats(popped=5, dispatched=5),
        sinks={"account": {"balance": 250.5}},
    )
    text = d.render()
    assert "sessions: 1" in text
    assert "'pro': 1" in text or '"pro": 1' in text
    assert "popped=5" in text
    assert "balance = 250.5" in text
    assert "hello: (not wired)" in text
    assert "positions: (not wired)" in text


def test_render_is_pure_does_not_mutate_inputs():
    reg = FakeRegistry([FakeSession("s1", "pro")])
    stats = FakeStats(popped=3)
    sinks = {"hello": {"status": "online"}}
    d = td.TerminalDashboard(registry=reg, consumer_stats=stats, sinks=sinks)
    before = repr(sinks)
    _ = d.render()
    assert repr(sinks) == before
    assert len(reg.all_sessions()) == 1
    assert stats.popped == 3


# --- END FILE ---
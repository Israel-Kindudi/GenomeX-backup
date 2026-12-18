# FILE: C:\Users\PC\GenomeX\genx\tests\test_admin_dashboard.py
# --- BEGIN FILE ---
"""Step 13b probe — bridge/admin_dashboard.py.

Read-only view over AuthService (list_users/list_licenses_for_user) + ClientRegistry.
No MT5, no operator imports, no framework.
"""

from __future__ import annotations

import ast
import inspect
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from genx.bridge import admin_dashboard as ad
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
class FakeUser:
    user_id: str = ""
    username: str = ""
    plan: str = ""
    active: bool = True


@dataclass
class FakeLicense:
    license_key: str = ""
    user_id: str = ""


class FakeAuth:
    def __init__(self, users=(), licenses_by_user=None) -> None:
        self._users = list(users)
        self._licenses = licenses_by_user or {}

    def list_users(self) -> list[Any]:
        return list(self._users)

    def list_licenses_for_user(self, user_id: str) -> list[Any]:
        return list(self._licenses.get(user_id, []))


@dataclass
class FakeSession:
    session_id: str = "s1"
    tier: str = "pro"
    client_id: str = ""
    metadata: dict = field(default_factory=dict)


class FakeRegistry:
    def __init__(self, sessions: Iterable[Any] = ()) -> None:
        self._sessions = list(sessions)

    def all_sessions(self) -> list[Any]:
        return list(self._sessions)


# ---------------- guard -----------------------------------------------------

def test_admin_dashboard_passes_vps_guard():
    root = Path(ad.__file__).resolve().parent.parent
    assert_no_mt5_imports([root / "bridge", root / "client"])


def test_admin_dashboard_imports_no_mt5_or_operator():
    src = inspect.getsource(ad)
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


# ---------------- users -----------------------------------------------------

def test_user_summary_lists_users_and_license_counts():
    auth = FakeAuth(
        users=[
            FakeUser("u1", "alice", "pro", True),
            FakeUser("u2", "bob", "free", False),
        ],
        licenses_by_user={
            "u1": [FakeLicense("L1", "u1"), FakeLicense("L2", "u1")],
            "u2": [],
        },
    )
    d = ad.AdminDashboard(auth=auth, registry=FakeRegistry([]))
    rows = d.user_summary()
    by_name = {u["username"]: u for u in rows}
    assert by_name["alice"]["plan"] == "pro"
    assert by_name["alice"]["active"] is True
    assert by_name["alice"]["license_count"] == 2
    assert by_name["bob"]["active"] is False
    assert by_name["bob"]["license_count"] == 0


def test_user_summary_empty():
    d = ad.AdminDashboard(auth=FakeAuth(), registry=FakeRegistry([]))
    assert d.user_summary() == []


# ---------------- sessions --------------------------------------------------

def test_session_summary_lists_sessions_and_metadata():
    reg = FakeRegistry([
        FakeSession("s1", "pro", "u1", {"plan": "pro", "username": "alice"}),
        FakeSession("s2", "basic", "u2", {}),
    ])
    d = ad.AdminDashboard(auth=FakeAuth(), registry=reg)
    rows = d.session_summary()
    assert len(rows) == 2
    by_id = {s["session_id"]: s for s in rows}
    assert by_id["s1"]["tier"] == "pro"
    assert by_id["s1"]["plan"] == "pro"
    assert by_id["s1"]["username"] == "alice"
    assert by_id["s2"]["tier"] == "basic"
    assert by_id["s2"]["plan"] == ""


# ---------------- snapshot + render ---------------------------------------

def test_snapshot_combines_users_and_sessions():
    auth = FakeAuth(
        users=[FakeUser("u1", "alice", "pro", True)],
        licenses_by_user={"u1": [FakeLicense("L1", "u1")]},
    )
    reg = FakeRegistry([FakeSession("s1", "pro", "u1", {"plan": "pro"})])
    d = ad.AdminDashboard(auth=auth, registry=reg)
    snap = d.snapshot()
    assert snap["counts"]["users"] == 1
    assert snap["counts"]["active_users"] == 1
    assert snap["counts"]["sessions"] == 1


def test_render_empty_and_populated():
    d_empty = ad.AdminDashboard(auth=FakeAuth(), registry=FakeRegistry([]))
    assert "(none)" in d_empty.render()

    auth = FakeAuth(
        users=[FakeUser("u1", "alice", "pro", True)],
        licenses_by_user={"u1": [FakeLicense("L1", "u1")]},
    )
    reg = FakeRegistry([FakeSession("s1", "pro", "u1", {"plan": "pro", "username": "alice"})])
    d = ad.AdminDashboard(auth=auth, registry=reg)
    text = d.render()
    assert "admin dashboard" in text
    assert "alice" in text
    assert "s1" in text
    assert "users: 1" in text


def test_render_does_not_mutate_inputs():
    auth = FakeAuth(users=[FakeUser("u1", "alice", "pro", True)])
    reg = FakeRegistry([FakeSession("s1", "pro", "u1", {"plan": "pro"})])
    d = ad.AdminDashboard(auth=auth, registry=reg)
    before = len(auth.list_users())
    _ = d.render()
    assert len(auth.list_users()) == before
    assert len(reg.all_sessions()) == 1


# --- END FILE ---
# FILE: C:\Users\PC\GenomeX\genx\tests\test_vps_guard.py
# --- BEGIN FILE ---
"""
test_vps_guard.py — step-9 probe.

Asserts:
  - vps_guard.py itself does not import MT5 or operator-only modules.
  - assert_no_mt5_imports passes on genx/bridge and genx/client (currently
    empty of MT5 imports — bridge modules will be added in steps 10-14).
  - assert_no_mt5_imports catches a synthetic direct MT5 import.
  - assert_no_mt5_imports catches a synthetic transitive MT5 import via
    money_management_alpha / money_management_pro_v3 /
    live_trading_edgefilter_alpha / live_trading_ml_gate_v2.
  - assert_no_mt5_imports catches a synthetic genx.operator_pc import.
  - guard_vps_import is a no-op when GENX_ROLE != "vps".
  - guard_vps_import installs a blocker when GENX_ROLE == "vps" and raises
    when MT5 is imported at runtime.
"""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path

import pytest

from genx import vps_guard


REPO_ROOT = Path(__file__).resolve().parent.parent
BRIDGE_DIR = REPO_ROOT / "bridge"
CLIENT_DIR = REPO_ROOT / "client"


@pytest.fixture(autouse=True)
def _reset_guard():
    vps_guard._reset_for_tests()
    yield
    vps_guard._reset_for_tests()


# ---------------------------------------------------------------------------
# vps_guard.py is clean
# ---------------------------------------------------------------------------

def test_vps_guard_itself_is_clean():
    vps_guard.assert_no_mt5_imports([Path(vps_guard.__file__)])


# ---------------------------------------------------------------------------
# Live bridge/client dirs are clean
# ---------------------------------------------------------------------------

def test_bridge_and_client_dirs_are_clean():
    """
    Today these directories may be empty (bridge files come in later steps).
    The check passes if there are no files, or if files are clean.
    """
    paths = []
    if BRIDGE_DIR.is_dir():
        paths.append(BRIDGE_DIR)
    if CLIENT_DIR.is_dir():
        paths.append(CLIENT_DIR)
    assert paths, "expected at least one of bridge/client to exist"
    vps_guard.assert_no_mt5_imports(paths)


# ---------------------------------------------------------------------------
# Catches direct MT5 import
# ---------------------------------------------------------------------------

def test_catches_direct_mt5_import(tmp_path):
    f = tmp_path / "bad.py"
    f.write_text("import MetaTrader5 as mt5\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="direct import of MetaTrader5"):
        vps_guard.assert_no_mt5_imports([f])


def test_catches_from_mt5_import(tmp_path):
    f = tmp_path / "bad.py"
    f.write_text("from MetaTrader5 import initialize\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="direct import of MetaTrader5"):
        vps_guard.assert_no_mt5_imports([f])


# ---------------------------------------------------------------------------
# Catches transitive MT5 imports
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("modname", [
    "money_management_alpha",
    "money_management_pro_v3",
    "live_trading_edgefilter_alpha",
    "live_trading_ml_gate_v2",
])
def test_catches_transitive_mt5_via_shim_or_engine(tmp_path, modname):
    f = tmp_path / "bad.py"
    f.write_text(f"import {modname}\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="transitive MT5 import"):
        vps_guard.assert_no_mt5_imports([f])


def test_catches_genx_operator_pc_import(tmp_path):
    f = tmp_path / "bad.py"
    f.write_text(
        "from genx.operator_pc import money_management_pro_v3\n",
        encoding="utf-8",
    )
    with pytest.raises(AssertionError, match="operator-only package"):
        vps_guard.assert_no_mt5_imports([f])


# ---------------------------------------------------------------------------
# Multiple violations reported
# ---------------------------------------------------------------------------

def test_reports_all_violations(tmp_path):
    (tmp_path / "a.py").write_text("import MetaTrader5\n", encoding="utf-8")
    (tmp_path / "b.py").write_text(
        "from genx.operator_pc import money_management_pro_v3\n",
        encoding="utf-8",
    )
    with pytest.raises(AssertionError) as ei:
        vps_guard.assert_no_mt5_imports([tmp_path])
    msg = str(ei.value)
    assert "a.py" in msg
    assert "b.py" in msg
    assert "direct import of MetaTrader5" in msg
    assert "operator-only package" in msg


# ---------------------------------------------------------------------------
# Directory walk
# ---------------------------------------------------------------------------

def test_directory_walk(tmp_path):
    sub = tmp_path / "sub"
    sub.mkdir()
    (tmp_path / "clean.py").write_text("x = 1\n", encoding="utf-8")
    (sub / "bad.py").write_text("import MetaTrader5\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="direct import of MetaTrader5"):
        vps_guard.assert_no_mt5_imports([tmp_path])


# ---------------------------------------------------------------------------
# Runtime guard
# ---------------------------------------------------------------------------

def test_runtime_guard_noop_when_not_vps(monkeypatch):
    monkeypatch.delenv("GENX_ROLE", raising=False)
    vps_guard.guard_vps_import()
    # Blocker NOT installed. Importing MT5 would attempt a real import — we
    # don't test that (MT5 may or may not be installed on the test machine).
    # We only assert that our blocker is not in sys.meta_path.
    assert not any(isinstance(f, vps_guard._MT5Blocker) for f in sys.meta_path)


def test_runtime_guard_installs_when_vps(monkeypatch):
    monkeypatch.setenv("GENX_ROLE", "vps")
    vps_guard.guard_vps_import()
    assert any(isinstance(f, vps_guard._MT5Blocker) for f in sys.meta_path)


def test_runtime_guard_raises_on_mt5_import(monkeypatch):
    monkeypatch.setenv("GENX_ROLE", "vps")
    vps_guard.guard_vps_import()
    # Ensure MetaTrader5 is not already in sys.modules (it would bypass the
    # meta-path hook).
    sys.modules.pop("MetaTrader5", None)
    with pytest.raises(ImportError, match="§7.1"):
        import MetaTrader5  # noqa: F401


def test_runtime_guard_is_idempotent(monkeypatch):
    monkeypatch.setenv("GENX_ROLE", "vps")
    vps_guard.guard_vps_import()
    vps_guard.guard_vps_import()
    # Only one blocker.
    blockers = [f for f in sys.meta_path if isinstance(f, vps_guard._MT5Blocker)]
    assert len(blockers) == 1
# --- END FILE ---
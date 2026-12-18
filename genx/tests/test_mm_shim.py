# FILE: C:\Users\PC\GenomeX\genx\tests\test_mm_shim.py
# --- BEGIN FILE ---
"""
test_mm_shim.py — step-6 probe, matched to the lazy-import shim.

Asserts:
  - _resolve_mm_dir raises ImportError for a missing path (no MM import).
  - Importing the shim itself never touches MM (lazy).
  - Accessing an MM attr triggers _ensure_loaded, which imports the real MM.
  - _real_module is the actual imported module object (identity).
  - _MISSING_EXPORTS is empty against a fake MM with all expected names.
  - _ensure_loaded is idempotent (calling twice yields the same module).
  - sys.path is not double-added.
"""

from __future__ import annotations

import importlib
import sys
import textwrap
from pathlib import Path

import pytest


@pytest.fixture
def fake_mm_dir(tmp_path, monkeypatch):
    """Create a temporary directory with a fake money_management_alpha.py."""
    mm_file = tmp_path / "money_management_alpha.py"
    mm_file.write_text(textwrap.dedent("""
        CONFIG = {"CHECK_INTERVAL_SECONDS": 2}
        STATE = {"positions": [], "captured_entries": set(),
                 "target_amount": 0.0}
        mt5 = None

        def update_state(): return "update_state"
        def detect_sl_tp_exits(): return "detect_sl_tp_exits"
        def ml_entry_snapshot(pos): return "ml_entry_snapshot"
        def manage_all_positions_sl(): return "manage_all_positions_sl"
        def check_symbol_profit_locks(): return "check_symbol_profit_locks"
        def check_and_reverse(): return "check_and_reverse"
        def close_all_positions(native_only=True): return "close_all_positions"
        def close_position(pos, *a, **k): return True
        def open_reversed_position(pos, *a, **k): return True
        def modify_position_sl(pos, new_sl, *a, **k): return True
        def split_positions(): return ([], [])
        def mt5_init(): return True
        def load_analytics(): return None
        def resolve_config(_): return ({}, "default")
        def apply_config(_): return None
    """), encoding="utf-8")
    monkeypatch.setenv("GENX_MM_PATH", str(tmp_path))
    return tmp_path


@pytest.fixture
def clean_modules(monkeypatch):
    """Evict any previously-imported shim and MM before/after each test."""
    sys.modules.pop("money_management_alpha", None)
    sys.modules.pop("genx.operator_pc.money_management_alpha", None)
    sys.modules.pop("genx.operator_pc.money_management_pro_v3", None)
    yield
    sys.modules.pop("money_management_alpha", None)
    sys.modules.pop("genx.operator_pc.money_management_alpha", None)
    sys.modules.pop("genx.operator_pc.money_management_pro_v3", None)


def _fresh_shim() -> object:
    import genx.operator_pc  # noqa: F401
    return importlib.import_module("genx.operator_pc.money_management_pro_v3")


# ---------------------------------------------------------------------------
# Locator (no MM import involved)
# ---------------------------------------------------------------------------

def test_resolve_mm_dir_missing_raises(tmp_path, monkeypatch):
    """_resolve_mm_dir raises with a clear message, no import side effects."""
    nonexistent = tmp_path / "no_such_dir"
    nonexistent.mkdir()  # exists, but has no MM file
    monkeypatch.setenv("GENX_MM_PATH", str(nonexistent))

    shim = _fresh_shim()  # importing the shim is a no-op for MM
    with pytest.raises(ImportError, match="money_management_alpha.py not found"):
        shim._resolve_mm_dir()


def test_import_shim_does_not_touch_mm(fake_mm_dir, clean_modules):
    """Importing the shim should NOT import money_management_alpha (lazy)."""
    shim = _fresh_shim()
    # After import only: MM has not been imported.
    assert "money_management_alpha" not in sys.modules
    # And the shim itself is in sys.modules.
    assert "genx.operator_pc.money_management_pro_v3" in sys.modules
    # No MM attr exists yet (only the lazy __getattr__ hook).
    assert "_real_module" not in shim.__dict__


# ---------------------------------------------------------------------------
# Lazy load on first access
# ---------------------------------------------------------------------------

def test_real_module_triggers_load(fake_mm_dir, clean_modules):
    """Accessing _real_module imports the real MM."""
    shim = _fresh_shim()
    real = shim._real_module
    assert real.__name__ == "money_management_alpha"
    real_path = Path(real.__file__).resolve()
    assert str(fake_mm_dir.resolve()) in str(real_path)
    # Now it's in sys.modules.
    assert "money_management_alpha" in sys.modules


def test_accessing_exported_function_triggers_load(fake_mm_dir, clean_modules):
    """shim.update_state imports MM and returns the real function."""
    shim = _fresh_shim()
    fn = shim.update_state
    assert fn() == "update_state"
    real = shim._real_module
    assert fn is real.update_state


# ---------------------------------------------------------------------------
# Re-exports
# ---------------------------------------------------------------------------

def test_shim_reexports_expected_surface(fake_mm_dir, clean_modules):
    shim = _fresh_shim()
    # Trigger load once.
    _ = shim.update_state
    for name in (
        "update_state", "detect_sl_tp_exits", "ml_entry_snapshot",
        "manage_all_positions_sl", "check_symbol_profit_locks",
        "check_and_reverse", "close_all_positions",
        "close_position", "open_reversed_position", "modify_position_sl",
        "split_positions", "mt5_init", "load_analytics",
        "resolve_config", "apply_config",
        "CONFIG", "STATE", "mt5",
    ):
        assert hasattr(shim, name), f"missing export: {name}"


def test_shim_reexports_are_same_objects_as_real(fake_mm_dir, clean_modules):
    shim = _fresh_shim()
    _ = shim.update_state  # force load
    real = shim._real_module
    for name in ("update_state", "detect_sl_tp_exits", "manage_all_positions_sl",
                 "check_and_reverse", "close_all_positions"):
        assert getattr(shim, name) is getattr(real, name), name


def test_shim_reports_no_missing_exports(fake_mm_dir, clean_modules):
    shim = _fresh_shim()
    _ = shim.update_state  # force load
    assert shim._MISSING_EXPORTS == (), (
        f"unexpected missing exports: {shim._MISSING_EXPORTS}"
    )


# ---------------------------------------------------------------------------
# Idempotence
# ---------------------------------------------------------------------------

def test_ensure_loaded_is_idempotent(fake_mm_dir, clean_modules):
    shim = _fresh_shim()
    real1 = shim._real_module
    real2 = shim._real_module
    assert real1 is real2


def test_import_twice_does_not_readd_path(fake_mm_dir, clean_modules):
    shim1 = _fresh_shim()
    _ = shim1.update_state  # trigger load, which adds path
    path_after_first = list(sys.path)

    shim2 = importlib.import_module("genx.operator_pc.money_management_pro_v3")
    _ = shim2.update_state  # already-loaded, no re-import
    path_after_second = list(sys.path)

    assert shim1 is shim2
    mm_dir_str = str(fake_mm_dir)
    # Exactly one occurrence in sys.path, both after first load and after
    # the second access (no re-add).
    assert path_after_first.count(mm_dir_str) == 1
    assert path_after_second.count(mm_dir_str) == 1


# ---------------------------------------------------------------------------
# Partial MM
# ---------------------------------------------------------------------------

def test_partial_mm_reports_missing(tmp_path, monkeypatch, clean_modules):
    mm_file = tmp_path / "money_management_alpha.py"
    mm_file.write_text(
        "def update_state(): return 1\n"
        "CONFIG = {}\n"
        "STATE = {}\n"
        "mt5 = None\n"
    , encoding="utf-8")
    monkeypatch.setenv("GENX_MM_PATH", str(tmp_path))
    shim = _fresh_shim()
    # Trigger load.
    _ = shim.update_state
    for name in ("update_state", "CONFIG", "STATE", "mt5"):
        assert hasattr(shim, name)
    # A name not in the partial module is in the missing list.
    assert "detect_sl_tp_exits" in shim._MISSING_EXPORTS
# --- END FILE ---
# FILE: C:\Users\PC\GenomeX\genx\operator_pc\money_management_pro_v3.py
# --- BEGIN FILE ---
"""
money_management_pro_v3.py — lazy shim for money_management_alpha.

The real MM lives at <project_root>/cycles/money_management_alpha.py, outside
our genx package. This shim:
  1. Locates that module's directory (via GENX_MM_PATH env var, or the
     default from handoff §1) — LAZILY, on first attribute access.
  2. Adds it to sys.path (idempotently).
  3. Imports money_management_alpha.
  4. Re-exports its public surface under the name money_management_pro_v3,
     so the runner can do `from genx.operator_pc import money_management_pro_v3
     as mm` and call mm.update_state(), mm.detect_sl_tp_exits(), etc.
  5. Exposes `_real_module` (also lazily) for tests and the runner.

Why lazy: importing this shim on the VPS must NOT fail. On the VPS,
`money_management_alpha` isn't importable (no MetaTrader5), and the bridge
never accesses an MM attribute. Lazy loading lets the VPS-side import of
this module succeed; only actual use pulls in MM, and that use never happens
on the VPS. This makes the §7.1 line easy to test (see step 10).

Does NOT import MetaTrader5 directly. Transitively does when the real MM
loads.
"""

from __future__ import annotations
import importlib
import sys

# Env var override for the MM directory. Useful for tests and for running
# against a checkout in a different location.
_ENV_PATH = "GENX_MM_PATH"

# Default from handoff §1.
_DEFAULT_MM_DIR = (
    r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement"
    r"\genX-feature-dashboard-enhancement\cycles"
)

# Attribute on this shim module that points at the real module.
_REAL_ATTR = "_real_module"

# Re-exported names. When the real MM is imported, we setattr each of these
# on this module object.
_EXPORT_NAMES = [
    "update_state",
    "detect_sl_tp_exits",
    "ml_entry_snapshot",
    "manage_all_positions_sl",
    "check_symbol_profit_locks",
    "check_and_reverse",
    "close_all_positions",
    "close_position",
    "open_reversed_position",
    "modify_position_sl",
    "split_positions",
    "mt5_init",
    "load_analytics",
    "resolve_config",
    "apply_config",
    "CONFIG",
    "STATE",
    "mt5",
]


# Filled in by _ensure_loaded(). Empty until first access.
_MISSING_EXPORTS: tuple[str, ...] = ()


def _resolve_mm_dir():
    alpha = importlib.import_module("genx.operator_pc.money_management_alpha")
    return alpha._resolve_mm_dir()


def _import_real_mm():
    alpha = importlib.import_module("genx.operator_pc.money_management_alpha")
    return alpha._import_real_mm()


def _ensure_loaded():
    """Load the real alpha MM. Kept for compatibility with existing callers."""
    alpha = importlib.import_module("genx.operator_pc.money_management_alpha")
    real = alpha._ensure_loaded()
    mod = sys.modules[__name__]
    setattr(mod, _REAL_ATTR, real)
    setattr(mod, "_MISSING_EXPORTS", getattr(alpha, "_MISSING_EXPORTS", ()))
    for name in _EXPORT_NAMES:
        try:
            setattr(mod, name, getattr(real, name))
        except AttributeError:
            continue
    return real


def __getattr__(name: str):
    """PEP 562: lazy attribute access for re-exported names + _real_module."""
    if name == _REAL_ATTR:
        return _ensure_loaded()
    if name in _EXPORT_NAMES:
        _ensure_loaded()
        # After _ensure_loaded, the name is set on the module object.
        try:
            return sys.modules[__name__].__dict__[name]
        except KeyError:
            raise AttributeError(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
# --- END FILE ---
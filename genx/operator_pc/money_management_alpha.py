"""
Lazy shim for the authoritative money_management_alpha script.

The real implementation lives outside this package in the cycles directory.
This shim keeps operator imports lazy and re-exports the real module's public
surface under the name money_management_alpha.
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Optional


_ENV_PATH = "GENX_MM_PATH"
_DEFAULT_MM_DIR = (
    r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement"
    r"\genX-feature-dashboard-enhancement\cycles"
)
_REAL_ATTR = "_real_module"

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

_MISSING_EXPORTS: tuple[str, ...] = ()


def _resolve_mm_dir() -> Path:
    p = Path(os.environ.get(_ENV_PATH, _DEFAULT_MM_DIR))
    if not (p / "money_management_alpha.py").is_file():
        raise ImportError(
            f"[mm_shim] money_management_alpha.py not found under {p}. "
            f"Set {_ENV_PATH} to the directory containing that file."
        )
    return p


def _import_real_mm() -> ModuleType:
    mm_dir = _resolve_mm_dir()
    if str(mm_dir) not in sys.path:
        sys.path.insert(0, str(mm_dir))
    return importlib.import_module("money_management_alpha")


def _ensure_loaded() -> ModuleType:
    mod = sys.modules.get(__name__)
    if mod is None:
        mod = importlib.import_module(__name__)
    real: Optional[ModuleType] = mod.__dict__.get(_REAL_ATTR)
    if real is not None and sys.modules.get("money_management_alpha") is real:
        return real

    real = _import_real_mm()
    setattr(mod, _REAL_ATTR, real)

    missing: list[str] = []
    for name in _EXPORT_NAMES:
        try:
            val = getattr(real, name)
        except AttributeError:
            missing.append(name)
            continue
        setattr(mod, name, val)
    setattr(mod, "_MISSING_EXPORTS", tuple(missing))
    return real


def __getattr__(name: str):
    if name == _REAL_ATTR:
        return _ensure_loaded()
    if name in _EXPORT_NAMES:
        _ensure_loaded()
        try:
            return globals()[name]
        except KeyError:
            raise AttributeError(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

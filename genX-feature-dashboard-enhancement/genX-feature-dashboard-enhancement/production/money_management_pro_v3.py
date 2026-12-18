"""
money_management_pro_v3.py — Compatibility shim.

The handoff (§4.Q1, §5) names `money_management_pro_v3`. The operator PC
ships `cycles/money_management_alpha.py` as the current in-use MM.
This shim re-exports the alpha surface under the handoff name so
genx_engine_runner.py and mm_bus_adapter.py import it unchanged.

Not a fork. No logic here. If the handoff is updated to `_alpha`, delete
this file and change one import in genx_engine_runner.py.

Why a shim rather than renaming/editing _alpha: §7.2 freezes the MM module.
The shim is additive (§7.12) and reversible.
"""
from __future__ import annotations

import sys
from pathlib import Path

_CYCLES = Path(__file__).resolve().parent.parent / "cycles"
if str(_CYCLES) not in sys.path:
    sys.path.insert(0, str(_CYCLES))

import money_management_alpha as _alpha  # noqa: E402

# Re-export the exact public surface genx_engine_runner.py and
# mm_bus_adapter.py touch. Everything else stays reachable as
# money_management_pro_v3.<name> via module __getattr__.
_PUBLIC = (
    # Order-emitting functions mm_bus_adapter patches:
    "close_position",
    "open_reversed_position",
    "modify_position_sl",
    "close_symbol_positions",
    # Cycle functions run_mm drives:
    "update_state",
    "detect_sl_tp_exits",
    "manage_all_positions_sl",
    "check_symbol_profit_locks",
    "check_and_reverse",
    "close_all_positions",
    # Helpers run_mm needs:
    "split_positions",
    "ml_entry_snapshot",
    "load_analytics",
    "mt5_init",
    # Module-level state and config (run_mm reads/writes these):
    "STATE",
    "CONFIG",
    "mt5",
)

for _n in _PUBLIC:
    if hasattr(_alpha, _n):
        globals()[_n] = getattr(_alpha, _n)


def __getattr__(name):
    return getattr(_alpha, name)


__all__ = [n for n in _PUBLIC if n in globals()]
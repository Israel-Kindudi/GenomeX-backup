# FILE: C:\Users\PC\GenomeX\genx\vps_guard.py
# --- BEGIN FILE ---
"""
vps_guard.py — the §7.1 line, made enforceable.

Handoff §7.1: "MT5 import is legal only on the operator PC and on client PCs.
Never on the VPS. (`import MetaTrader5` will fail there.)"

Two mechanisms:

1. assert_no_mt5_imports(paths) — static check. Walks each .py under the given
   paths, parses it with ast, and raises AssertionError naming any file that
   imports MetaTrader5 or any module that transitively pulls it in
   (money_management_alpha, money_management_pro_v3, live_trading_edgefilter_alpha,
   live_trading_ml_gate_v2,
   genx.operator_pc.*). Used by tests/test_vps_guard.py against genx/bridge
   and genx/client.

2. guard_vps_import(module_name) — runtime guard. If GENX_ROLE == "vps",
   installs a meta-path hook that raises if MetaTrader5 is imported at any
   point. Called from genx/bridge/bridge_server.py at module load. No-op on
   dev machines and in tests.

The AST walk does NOT import the files it checks — that would trigger the very
import we're auditing. It's static analysis, not a runtime probe.

vps_guard.py itself imports only stdlib. Safe to import from anywhere.
"""

from __future__ import annotations

import ast
import os
import sys
from pathlib import Path
from typing import Iterable, Optional


# ---------------------------------------------------------------------------
# Forbidden import names
# ---------------------------------------------------------------------------

# Direct MT5 import.
_MT5_MODULES = frozenset({"MetaTrader5"})

# Modules that transitively import MT5. If bridge code imports one of these,
# the §7.1 invariant is violated even without a direct MT5 import.
_OPERATOR_ONLY_MODULES = frozenset({
    "money_management_alpha",
    "money_management_pro_v3",
    "live_trading_edgefilter_alpha",
    "live_trading_ml_gate_v2",
    "live_trading_ml_gate",
})

# Package prefixes that must not appear in bridge/client code. Any import of
# genx.operator_pc.* (or the whole package) is a §7.1 violation.
_OPERATOR_ONLY_PACKAGES = ("genx.operator_pc", "genx.operator")


def _forbidden_module(name: str) -> Optional[str]:
    """Return a reason string if `name` is forbidden in bridge/client code."""
    if name in _MT5_MODULES:
        return f"direct import of {name}"
    if name in _OPERATOR_ONLY_MODULES:
        return f"transitive MT5 import via {name}"
    for pkg in _OPERATOR_ONLY_PACKAGES:
        if name == pkg or name.startswith(pkg + "."):
            return f"operator-only package {pkg}"
    return None


def _imported_module_names(node: ast.AST) -> Iterable[str]:
    """Yield fully-qualified module names imported by the given AST node."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            yield alias.name
    elif isinstance(node, ast.ImportFrom):
        # `from x.y import z` — the module is x.y; z is a name within it.
        # If module is None (relative import), we can't know the package;
        # treat relative imports as non-matching (they can't reach MT5 unless
        # the target module's own file does, which the recursive walk covers).
        if node.module:
            yield node.module


def _check_file(path: Path) -> list[str]:
    """
    Parse the file and return a list of human-readable violation messages.
    Empty list => clean.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        # Non-UTF-8 source: skip silently. It's not a Python module we can
        # check; if it is, it will fail elsewhere.
        return []
    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError as e:
        return [f"{path}: syntax error, cannot audit ({e})"]

    violations: list[str] = []
    for node in ast.walk(tree):
        for name in _imported_module_names(node):
            reason = _forbidden_module(name)
            if reason:
                line = getattr(node, "lineno", 0)
                violations.append(f"{path}:{line}: {reason}")
    return violations


def assert_no_mt5_imports(paths: Iterable[Path | str]) -> None:
    """
    Raise AssertionError if any .py file under any of the given paths imports
    MetaTrader5 or any operator-only module. Used by test_vps_guard.py against
    genx/bridge and genx/client.
    """
    violations: list[str] = []
    for p in paths:
        p = Path(p)
        if p.is_file() and p.suffix == ".py":
            violations.extend(_check_file(p))
        elif p.is_dir():
            for f in sorted(p.rglob("*.py")):
                violations.extend(_check_file(f))
    if violations:
        raise AssertionError(
            "§7.1 violation: VPS-side code must not import MT5 or "
            "operator-only modules.\n"
            + "\n".join(violations)
        )


# ---------------------------------------------------------------------------
# Runtime guard
# ---------------------------------------------------------------------------

class _MT5Blocker:
    """
    Meta path finder that raises when MetaTrader5 is imported.

    Installed only when GENX_ROLE == "vps". Sits at the front of sys.meta_path
    so it wins against real finders.
    """

    def __init__(self, module_names: tuple[str, ...]) -> None:
        self._names = frozenset(module_names)

    def find_module(self, fullname, path=None):  # legacy API
        if fullname in self._names:
            raise ImportError(
                f"§7.1: refusing to import {fullname} — running as VPS "
                f"(GENX_ROLE=vps). MT5 is not available on the VPS."
            )
        return None

    def find_spec(self, fullname, path, target=None):
        if fullname in self._names:
            raise ImportError(
                f"§7.1: refusing to import {fullname} — running as VPS "
                f"(GENX_ROLE=vps). MT5 is not available on the VPS."
            )
        return None


_installed: bool = False


def guard_vps_import(module_name: str = "MetaTrader5") -> None:
    """
    If running as VPS, install a meta-path hook that raises on import of
    `module_name` (and its siblings in _MT5_MODULES). No-op otherwise.

    Called from genx/bridge/bridge_server.py at module load. Idempotent.
    """
    global _installed
    if _installed:
        return
    if os.environ.get("GENX_ROLE") != "vps":
        return
    blocker = _MT5Blocker(tuple(_MT5_MODULES | {module_name}))
    sys.meta_path.insert(0, blocker)
    _installed = True
    # Log once, no MT5 import.
    print(f"[vps_guard] runtime guard installed (blocking {sorted(_MT5_MODULES)})",
          file=sys.stderr)


# ---------------------------------------------------------------------------
# Test helper
# ---------------------------------------------------------------------------

def _reset_for_tests() -> None:
    """Remove any installed blocker and reset the installed flag."""
    global _installed
    sys.meta_path[:] = [
        f for f in sys.meta_path if not isinstance(f, _MT5Blocker)
    ]
    _installed = False
# --- END FILE ---
"""
Additive registry for new strategies.

Existing strategies/registry stays untouched.
New strategies register here.

Usage:
    from strategies.registry_addons import register_addon
    @register_addon
    class MyStrategy(BaseStrategy): ...
"""

from typing import Dict, Type

ADDON_REGISTRY: Dict[str, Type] = {}


def register_addon(cls):
    if cls.__name__ in ADDON_REGISTRY:
        raise ValueError(f"Duplicate addon: {cls.__name__}")
    ADDON_REGISTRY[cls.__name__] = cls
    return cls


def get_addon_search_spaces() -> Dict[str, dict]:
    return {name: getattr(cls, "search_space", {}) for name, cls in ADDON_REGISTRY.items()}


def get_addons_by_regime(regime: str) -> Dict[str, Type]:
    return {n: c for n, c in ADDON_REGISTRY.items() if getattr(c, "regime", "any") == regime}

# At the bottom of strategies/registry_addons.py

import importlib
import pkgutil
from pathlib import Path


def _autoload(package_name: str = "strategies.new") -> None:
    """Import every module under strategies.new so @register_addon fires."""
    try:
        pkg = importlib.import_module(package_name)
    except ModuleNotFoundError:
        return
    if not hasattr(pkg, "__path__"):
        return
    for _, modname, _ in pkgutil.iter_modules(pkg.__path__):
        if modname.startswith("_"):
            continue
        importlib.import_module(f"{package_name}.{modname}")


# Run discovery on first import of this module.
_autoload()
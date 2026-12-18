

from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent                # ...\genx\tests
PKG_ROOT = TESTS_DIR.parent                                # ...\genx
REPO_PARENT = PKG_ROOT.parent                              # ...\GenomeX

# Prepend the parent so `import genx` resolves to PKG_ROOT.
if str(REPO_PARENT) not in sys.path:
    sys.path.insert(0, str(REPO_PARENT))

# Preflight: fail at collection time, not at first test, if the package dir
# is missing or __init__.py isn't there. Print sys.path so the fix is obvious.
if not (PKG_ROOT / "__init__.py").is_file():
    raise RuntimeError(
        f"[conftest] Expected package marker at {PKG_ROOT / '__init__.py'} "
        f"— not found.\n"
        f"[conftest] PKG_ROOT  = {PKG_ROOT}\n"
        f"[conftest] sys.path  = {sys.path}\n"
    )
try:
    import genx
except ModuleNotFoundError as e:
    raise RuntimeError(
        f"[conftest] `import genx` failed even though {PKG_ROOT} looks like a "
        f"package.\n"
        f"[conftest] REPO_PARENT = {REPO_PARENT}\n"
        f"[conftest] sys.path    = {sys.path}\n"
        f"[conftest] Original error: {e}"
    ) from e
if Path(genx.__file__).resolve().parent != PKG_ROOT:
    raise RuntimeError(
        f"[conftest] `import genx` resolved to {genx.__file__}, expected "
        f"something under {PKG_ROOT}. sys.path split-brain — fix before running."
    )


@pytest.fixture(autouse=True)
def _pin_genx_root() -> None:
    """Belt-and-braces: assert on every test that genx resolved correctly."""
    genx_file = Path(sys.modules["genx"].__file__).resolve()
    if PKG_ROOT not in genx_file.parents:
        raise RuntimeError(
            f"genx resolved to {genx_file}, which is not under {PKG_ROOT}. "
            f"sys.path split-brain — fix conftest before running tests."
        )
# --- END FILE ---
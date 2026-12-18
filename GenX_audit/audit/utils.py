"""
Shared helpers for the GenX audit tool.
Includes path sanitisation, file loaders, and utility functions.
"""

import os
import re
import json
from datetime import datetime
from pathlib import Path


# ===========================================================================
# PATH HANDLING
# ===========================================================================
def sanitize_path(raw_path):
    """
    Sanitize a path string from config or CLI.

    Handles:
    - Raw string prefixes: r"..." or R"..."
    - Wrapping quotes: "..." or '...'
    - Windows backslashes on any OS
    - Environment variables: $HOME, %USERPROFILE%
    - Tilde expansion: ~

    Returns an absolute path string, or None if input is None/empty.
    """
    if raw_path is None:
        return None

    if isinstance(raw_path, Path):
        return str(raw_path.resolve())

    s = str(raw_path).strip()
    if not s:
        return None

    # Strip raw-string prefix r"..." or R"..."
    if len(s) >= 3 and s[0] in ('r', 'R') and s[1] in ('"', "'") and s[-1] == s[1]:
        s = s[2:-1]
    # Strip wrapping double quotes
    elif len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    # Strip wrapping single quotes
    elif len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        s = s[1:-1]

    # Expand environment variables ($HOME, %USERPROFILE%, etc.)
    s = os.path.expandvars(s)

    # Expand ~ to user home
    s = os.path.expanduser(s)

    # Normalise separators and resolve to absolute path
    try:
        return str(Path(s).resolve())
    except Exception:
        return s


def validate_path(path, must_exist=True):
    """
    Validate a path.

    Returns (ok: bool, message: str).
    """
    if not path:
        return False, "Path is empty"

    p = Path(path)

    if must_exist:
        if not p.exists():
            return False, f"Path does not exist: {path}"
        if not p.is_dir():
            return False, f"Path is not a directory: {path}"

    return True, "OK"


# ===========================================================================
# FILE LOADERS
# ===========================================================================
def load_json(path):
    """Load a JSON file, return None on failure."""
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def load_jsonl(path):
    """Load a JSONL file, skipping malformed lines."""
    records = []
    try:
        with open(path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except Exception:
        pass
    return records


# ===========================================================================
# MISC
# ===========================================================================
def timestamp():
    """Return a YYYYMMDD_HHMMSS timestamp string."""
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def ensure_dir(path):
    """Create a directory (and parents) if it doesn't exist."""
    if not path:
        return path
    Path(path).mkdir(parents=True, exist_ok=True)
    return path
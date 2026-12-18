#!/usr/bin/env python3
"""Generate a random pending GenX engine token for coordinated installation."""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import secrets
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path


APPDATA = Path(os.environ.get("APPDATA") or Path.home())
STORE_DIR = APPDATA / "GenX" / "key-management"
PENDING_FILE = STORE_DIR / "pending_operator_key.json"


def create_operator_token() -> str:
    return f"genx_op_{secrets.token_hex(24)}"


def _windows_user_sid() -> str:
    result = subprocess.run(
        ["whoami", "/user", "/fo", "csv", "/nh"],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = list(csv.reader(io.StringIO(result.stdout)))
    if not rows or len(rows[0]) < 2 or not rows[0][1].startswith("S-"):
        raise RuntimeError("Unable to determine the current Windows user SID")
    return rows[0][1]


def _restrict_permissions(path: Path, *, directory: bool) -> None:
    if os.name == "nt":
        rights = "(OI)(CI)F" if directory else "F"
        result = subprocess.run(
            [
                "icacls",
                str(path),
                "/inheritance:r",
                "/grant:r",
                f"*{_windows_user_sid()}:{rights}",
                f"*S-1-5-18:{rights}",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode:
            raise RuntimeError(f"Unable to restrict permissions on {path}")
    else:
        path.chmod(0o700 if directory else 0o600)


def write_pending_key(path: Path = PENDING_FILE) -> None:
    if path.exists():
        raise FileExistsError(
            f"A pending key already exists at {path}; install it before generating another"
        )

    path.parent.mkdir(parents=True, exist_ok=True)
    _restrict_permissions(path.parent, directory=True)
    payload = {
        "version": 1,
        "kind": "operator",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "token": create_operator_token(),
    }

    descriptor, temporary_path = tempfile.mkstemp(
        prefix=".pending-operator-key-",
        suffix=".tmp",
        dir=path.parent,
        text=True,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(payload, output)
            output.flush()
            os.fsync(output.fileno())
        temporary = Path(temporary_path)
        _restrict_permissions(temporary, directory=False)
        os.replace(temporary, path)
        _restrict_permissions(path, directory=False)
    finally:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate a fresh random GENX_ENGINE_TOKEN without displaying it."
    )
    args = parser.parse_args(argv)
    try:
        write_pending_key()
    except (OSError, RuntimeError) as error:
        print(f"Key generation failed: {error}", file=sys.stderr)
        return 1
    print(f"Pending operator key saved with restricted permissions: {PENDING_FILE}")
    print("Run set_key.py to install it on this PC and the VPS.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

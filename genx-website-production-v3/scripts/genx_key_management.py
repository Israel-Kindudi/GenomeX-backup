#!/usr/bin/env python3
"""Shared storage and environment-file helpers for GenX bootstrap secrets."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from generate_key import STORE_DIR, _restrict_permissions


SECRETS_FILE = STORE_DIR / "secrets.json"
KEY_KINDS = ("master", "operator")
KEY_PATTERNS = {
    "master": re.compile(r"^genx_master_[0-9a-f]{64}$"),
    "operator": re.compile(r"^genx_op_[0-9a-f]{48}$"),
}


def new_secret(kind: str) -> str:
    import secrets

    if kind == "master":
        return f"genx_master_{secrets.token_hex(32)}"
    if kind == "operator":
        return f"genx_op_{secrets.token_hex(24)}"
    raise ValueError(f"unsupported bootstrap key kind: {kind}")


def validate_secret(kind: str, value: object) -> bool:
    pattern = KEY_PATTERNS.get(kind)
    return isinstance(value, str) and pattern is not None and pattern.fullmatch(value) is not None


def load_store(path: Path = SECRETS_FILE) -> dict:
    if not path.is_file():
        return {"version": 1}
    _restrict_permissions(path, directory=False)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Unable to read key store: {error}") from error
    if not isinstance(data, dict) or data.get("version") != 1:
        raise RuntimeError("Key store has an unsupported or invalid format")
    return data


def save_secret(
    kind: str,
    context: str,
    path: Path = SECRETS_FILE,
) -> None:
    if kind not in KEY_KINDS:
        raise ValueError(f"unsupported bootstrap key kind: {kind}")
    path.parent.mkdir(parents=True, exist_ok=True)
    _restrict_permissions(path.parent, directory=True)
    if path.is_symlink():
        raise RuntimeError("Refusing to write through a symbolic-link key store")

    data = load_store(path)
    entries = data.setdefault(kind, [])
    if not isinstance(entries, list):
        raise RuntimeError(f"Key store entry for {kind} is invalid")
    entries.append({
        "issued_at": datetime.now(timezone.utc).isoformat(),
        "context": context[:200],
        "value": new_secret(kind),
    })

    descriptor, temporary_path = tempfile.mkstemp(
        prefix=".genx-secrets-",
        suffix=".tmp",
        dir=path.parent,
        text=True,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(data, output, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        temporary = Path(temporary_path)
        _restrict_permissions(temporary, directory=False)
        os.replace(temporary, path)
        _restrict_permissions(path, directory=False)
    finally:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)


def latest_secret(kind: str, path: Path = SECRETS_FILE) -> str:
    if kind not in KEY_KINDS:
        raise ValueError(f"unsupported bootstrap key kind: {kind}")
    data = load_store(path)
    entries = data.get(kind)
    if not isinstance(entries, list) or not entries:
        raise RuntimeError(
            f"No {kind} key is recorded; generate it with genx-keygen.py first"
        )
    value = entries[-1].get("value") if isinstance(entries[-1], dict) else None
    if not validate_secret(kind, value):
        raise RuntimeError(f"The latest {kind} key-store entry is invalid")
    return value


def merge_env_content(
    original: bytes,
    updates: dict[str, str],
    *,
    allow_rotation: bool,
) -> bytes:
    text = original.decode("utf-8")
    newline = "\r\n" if b"\r\n" in original else "\n"
    seen = set()
    result = []
    assignment = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)(?:\r?\n)?$")

    for line in text.splitlines(keepends=True):
        match = assignment.match(line)
        name = match.group(1) if match else None
        if name not in updates:
            result.append(line)
            continue
        existing = match.group(2).strip()
        if len(existing) >= 2 and existing[0] == existing[-1] and existing[0] in {"'", '"'}:
            existing = existing[1:-1]
        if existing and existing != updates[name] and not allow_rotation:
            raise RuntimeError(
                f"{name} already has a different value; pass --rotate to replace it"
            )
        if name not in seen:
            result.append(f"{name}={updates[name]}{newline}")
            seen.add(name)

    if result and not result[-1].endswith(("\n", "\r")):
        result[-1] += newline
    for name, value in updates.items():
        if name not in seen:
            result.append(f"{name}={value}{newline}")
    return "".join(result).encode("utf-8")


def write_env_file(
    path: Path,
    updates: dict[str, str],
    *,
    allow_rotation: bool,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise RuntimeError(f"Refusing to write through symbolic link: {path}")
    original = path.read_bytes() if path.exists() else b""
    replacement = merge_env_content(
        original,
        updates,
        allow_rotation=allow_rotation,
    )
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=f".{path.stem}-",
        suffix=".tmp",
        dir=path.parent,
    )
    try:
        if os.name != "nt" and hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o600)
        else:
            os.close(descriptor)
            descriptor = -1
            _restrict_permissions(Path(temporary_path), directory=False)
            descriptor = os.open(temporary_path, os.O_WRONLY | os.O_TRUNC)
        with os.fdopen(descriptor, "wb") as output:
            descriptor = -1
            output.write(replacement)
            output.flush()
            os.fsync(output.fileno())
        temporary = Path(temporary_path)
        _restrict_permissions(temporary, directory=False)
        os.replace(temporary, path)
        _restrict_permissions(path, directory=False)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)

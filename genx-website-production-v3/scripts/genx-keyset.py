#!/usr/bin/env python3
"""Install recorded GenX bootstrap keys without displaying their values."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from genx_key_management import KEY_KINDS, latest_secret, write_env_file


SSH_HOST = os.environ.get("GENX_VPS_SSH_HOST", "genx-vps")
HOSTKEY_ALIAS = os.environ.get("GENX_VPS_HOSTKEY_ALIAS", "genx.vortech.markets")
REMOTE_SCRIPT = r"""
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ENV_FILE = Path("/home/administrator/genx_website/backend/.env")
SERVICE = "genx-backend.service"
SYSTEMCTL = "/usr/bin/systemctl"

def fail(message, code):
    print(message, file=sys.stderr)
    raise SystemExit(code)

payload = json.load(sys.stdin)
updates = payload.get("updates")
allow_rotation = bool(payload.get("allow_rotation"))
restart = bool(payload.get("restart"))
expected = {"MASTER_TOKEN", "GENX_ENGINE_TOKEN"}
if not isinstance(updates, dict) or not updates or set(updates) - expected:
    fail("Invalid key update request", 20)
for name, value in updates.items():
    if not isinstance(value, str) or not value:
        fail("Invalid key update request", 20)

envfiles = subprocess.run(
    [SYSTEMCTL, "show", SERVICE, "-p", "EnvironmentFiles", "--value"],
    capture_output=True,
    text=True,
)
if envfiles.returncode or str(ENV_FILE) not in envfiles.stdout:
    fail("Backend does not load the expected EnvironmentFile", 21)
if not ENV_FILE.is_file():
    fail("Backend EnvironmentFile was not found", 22)
if restart:
    permission = subprocess.run(
        ["sudo", "-n", "-l", SYSTEMCTL, "restart", SERVICE],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if permission.returncode:
        fail("Passwordless restart is unavailable; no VPS files changed. Use manual restart mode.", 23)

original = ENV_FILE.read_bytes()
text = original.decode("utf-8")
newline = "\r\n" if b"\r\n" in original else "\n"
assignment = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)(?:\r?\n)?$")
current = {}
for line in text.splitlines():
    match = assignment.match(line)
    if match and match.group(1) in updates:
        value = match.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        current[match.group(1)] = value
conflicts = [
    name for name, value in updates.items()
    if current.get(name) and current[name] != value
]
if conflicts and not allow_rotation:
    fail("Existing key(s) differ for " + ", ".join(sorted(conflicts)) + "; use --rotate.", 24)

seen = set()
lines = []
for line in text.splitlines(keepends=True):
    match = assignment.match(line)
    name = match.group(1) if match else None
    if name not in updates:
        lines.append(line)
    elif name not in seen:
        lines.append(f"{name}={updates[name]}{newline}")
        seen.add(name)
if lines and not lines[-1].endswith(("\n", "\r")):
    lines[-1] += newline
for name, value in updates.items():
    if name not in seen:
        lines.append(f"{name}={value}{newline}")
replacement = "".join(lines).encode("utf-8")

backup = ENV_FILE.with_name(
    ".env.before-genx-keyset-" +
    datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
)
descriptor = os.open(str(backup), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(descriptor, "wb") as output:
    output.write(original)
    output.flush()
    os.fsync(output.fileno())

def atomic_write(content):
    descriptor, temporary = tempfile.mkstemp(
        prefix=".genx-keyset-",
        suffix=".tmp",
        dir=str(ENV_FILE.parent),
    )
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, ENV_FILE)
        os.chmod(ENV_FILE, 0o600)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

atomic_write(replacement)
if not restart:
    print(json.dumps({"updated": sorted(updates), "service": "restart_required"}))
    raise SystemExit(0)

restarted = subprocess.run(
    ["sudo", "-n", SYSTEMCTL, "restart", SERVICE],
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
active = subprocess.run(
    [SYSTEMCTL, "is-active", "--quiet", SERVICE],
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
if restarted.returncode or active.returncode:
    atomic_write(original)
    subprocess.run(
        ["sudo", "-n", SYSTEMCTL, "restart", SERVICE],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    fail("Restart failed; the prior EnvironmentFile was restored. Verify the service manually.", 25)
print(json.dumps({"updated": sorted(updates), "service": "active"}))
"""

SERVER_NAMES = {"master": "MASTER_TOKEN", "operator": "GENX_ENGINE_TOKEN"}
LOCAL_NAMES = {"master": "GENX_MASTER_TOKEN", "operator": "GENX_ENGINE_TOKEN"}


def _selected_secrets(kinds: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    server = {}
    local = {}
    for kind in kinds:
        value = latest_secret(kind)
        server[SERVER_NAMES[kind]] = value
        local[LOCAL_NAMES[kind]] = value
    return server, local


def _remote_command(script: str) -> str:
    return "python3 -c " + shlex.quote(script)


def _run_remote_update(
    host: str,
    updates: dict[str, str],
    *,
    allow_rotation: bool,
    restart: bool,
) -> dict:
    payload = json.dumps({
        "updates": updates,
        "allow_rotation": allow_rotation,
        "restart": restart,
    })
    command = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", f"HostKeyAlias={HOSTKEY_ALIAS}",
        "-o", "KexAlgorithms=curve25519-sha256",
        host,
        _remote_command(REMOTE_SCRIPT),
    ]
    try:
        result = subprocess.run(
            command,
            input=payload,
            capture_output=True,
            text=True,
            timeout=90,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(
            "VPS update outcome may be unknown; check the EnvironmentFile before retrying"
        ) from error
    if result.returncode:
        detail = result.stderr.strip() or "remote update failed"
        raise RuntimeError(detail)
    try:
        status = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            "VPS response was invalid; verify the EnvironmentFile before retrying"
        ) from error
    if not isinstance(status, dict) or status.get("updated") != sorted(updates):
        raise RuntimeError("VPS did not confirm the requested key update")
    return status


def _registry_value(name: str):
    if os.name != "nt":
        raise RuntimeError("VPS installation with local environment sync requires Windows")
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            "Environment",
            0,
            winreg.KEY_QUERY_VALUE,
        ) as key:
            return winreg.QueryValueEx(key, name)[0]
    except FileNotFoundError:
        return None


def _set_registry_value(name: str, value: str | None) -> None:
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        if value is None:
            try:
                winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass
        else:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)


def _install_vps(
    host: str,
    server_values: dict[str, str],
    local_values: dict[str, str],
    *,
    allow_rotation: bool,
    restart: bool,
) -> dict:
    previous = {name: _registry_value(name) for name in local_values}
    changed = []
    try:
        for name, value in local_values.items():
            _set_registry_value(name, value)
            changed.append(name)
        return _run_remote_update(
            host,
            server_values,
            allow_rotation=allow_rotation,
            restart=restart,
        )
    except Exception as error:
        for name in reversed(changed):
            try:
                _set_registry_value(name, previous[name])
            except OSError:
                raise RuntimeError(
                    "VPS update failed and local environment rollback failed; "
                    "verify both systems before retrying"
                ) from error
        raise


def _parse_args(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=("vps", "env"))
    parser.add_argument(
        "--kind",
        choices=KEY_KINDS,
        action="append",
        help="Key kind to install; repeatable. Defaults to both.",
    )
    parser.add_argument(
        "--rotate",
        action="store_true",
        help="Allow replacing a different key already present in the target.",
    )
    parser.add_argument(
        "--restart",
        action="store_true",
        help="Restart the backend with sudo -n after updating the VPS EnvironmentFile.",
    )
    parser.add_argument("--ssh-host", default=SSH_HOST)
    parser.add_argument("--env-file", type=Path, default=Path.cwd() / ".env.local")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    kinds = list(dict.fromkeys(args.kind or KEY_KINDS))
    try:
        server_values, local_values = _selected_secrets(kinds)
        if args.target == "env":
            write_env_file(
                args.env_file,
                local_values,
                allow_rotation=args.rotate,
            )
            print(f"Local environment file updated: {args.env_file}; values withheld.")
            return 0

        status = _install_vps(
            args.ssh_host,
            server_values,
            local_values,
            allow_rotation=args.rotate,
            restart=args.restart,
        )
    except (OSError, RuntimeError, ValueError) as error:
        print(f"Key installation failed: {error}", file=sys.stderr)
        return 1

    if status.get("service") == "active":
        print("VPS EnvironmentFile updated; backend is active. Key values were not displayed.")
    else:
        print("VPS EnvironmentFile updated; restart genx-backend.service manually.")
        print("The prior EnvironmentFile is backed up alongside it.")
    print("Open a new PowerShell window before starting publisher or engine processes.")
    if args.rotate:
        print("Running processes keep their old environment; restart them before relying on rotated keys.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

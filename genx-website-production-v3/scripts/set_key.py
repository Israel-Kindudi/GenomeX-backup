#!/usr/bin/env python3
"""Install a pending operator token in the current Windows user and VPS."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from generate_key import PENDING_FILE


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

data = json.load(sys.stdin)
token = data.get("token", "")
restart_requested = bool(data.get("restart", True))
if not re.fullmatch(r"genx_op_[0-9a-f]{48}", token):
    fail("Invalid pending operator token format", 20)

if restart_requested:
    permission = subprocess.run(
        ["sudo", "-n", "-l", SYSTEMCTL, "restart", SERVICE],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if permission.returncode:
        fail("VPS account cannot restart the backend without a password; no VPS files changed", 21)

if not ENV_FILE.is_file():
    fail("VPS backend EnvironmentFile was not found", 22)

original = ENV_FILE.read_bytes()
lines = original.decode("utf-8").splitlines(keepends=True)
newline = "\r\n" if b"\r\n" in original else "\n"
updated = []
inserted = False
for line in lines:
    if re.match(r"^\s*GENX_ENGINE_TOKEN\s*=", line):
        if not inserted:
            updated.append(f"GENX_ENGINE_TOKEN={token}{newline}")
            inserted = True
    else:
        updated.append(line)
if not inserted:
    if updated and not updated[-1].endswith(("\n", "\r")):
        updated[-1] += newline
    updated.append(f"GENX_ENGINE_TOKEN={token}{newline}")
replacement = "".join(updated).encode("utf-8")

def atomic_write(content):
    descriptor, temporary = tempfile.mkstemp(
        prefix=".genx-backend-env-",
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

backup = ENV_FILE.with_name(
    ".env.before-engine-token-" +
    datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
)
backup_descriptor = os.open(
    str(backup),
    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
    0o600,
)
with os.fdopen(backup_descriptor, "wb") as output:
    output.write(original)
    output.flush()
    os.fsync(output.fileno())

atomic_write(replacement)
if not restart_requested:
    print(json.dumps({"updated": "GENX_ENGINE_TOKEN", "service": "restart_required"}))
    raise SystemExit(0)

restart = subprocess.run(
    ["sudo", "-n", SYSTEMCTL, "restart", SERVICE],
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
active = subprocess.run(
    [SYSTEMCTL, "is-active", "--quiet", SERVICE],
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
if restart.returncode or active.returncode:
    atomic_write(original)
    subprocess.run(
        ["sudo", "-n", SYSTEMCTL, "restart", SERVICE],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    fail(
        "Backend restart failed; prior EnvironmentFile restored, "
        "but service state needs manual verification",
        23,
    )

print(json.dumps({"updated": "GENX_ENGINE_TOKEN", "service": "active"}))
"""

SSH_HOST = os.environ.get("GENX_VPS_SSH_HOST", "genx-vps")
USER_ENV_NAME = "GENX_ENGINE_TOKEN"
ENGINE_URL = os.environ.get(
    "GENX_ENGINE_URL",
    "wss://genx.vortech.markets/ws/engine",
)


def _user_env_value(name: str) -> str | None:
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


def _write_user_env(name: str, value: str | None) -> None:
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        if value is None:
            try:
                winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass
        else:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)


def _remote_command(script: str) -> str:
    return "python3 -c " + shlex.quote(script)


def _check_restart_permission(host: str) -> bool:
    result = subprocess.run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            host,
            "sudo -n -l /usr/bin/systemctl restart genx-backend.service",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=20,
    )
    return result.returncode == 0


def _read_pending_token(path: Path) -> str:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Unable to read pending key file: {error}") from error
    if not isinstance(payload, dict):
        raise RuntimeError("Pending key file is invalid")
    token = payload.get("token", "")
    if payload.get("kind") != "operator" or not (
        isinstance(token, str)
        and token.startswith("genx_op_")
        and len(token) == len("genx_op_") + 48
        and all(character in "0123456789abcdef" for character in token[len("genx_op_"):])
    ):
        raise RuntimeError("Pending key file is invalid")
    return token


async def _verify_remote_token(token: str, url: str) -> None:
    import websockets

    async with websockets.connect(
        url,
        additional_headers={"Authorization": f"Bearer {token}"},
        open_timeout=10,
        close_timeout=5,
    ):
        return


def verify_pending_key(path: Path = PENDING_FILE, url: str = ENGINE_URL) -> None:
    if os.name != "nt":
        raise RuntimeError("The operator key must be verified from its Windows PC")
    if not path.is_file():
        raise FileNotFoundError(f"No pending key found at {path}")
    token = _read_pending_token(path)
    if _user_env_value(USER_ENV_NAME) != token:
        raise RuntimeError(
            "The Windows user environment does not match the pending key; "
            "the key was not removed"
        )
    try:
        asyncio.run(_verify_remote_token(token, url))
    except Exception as error:
        raise RuntimeError(
            "The VPS did not accept the pending engine token; restart the backend "
            "and retry verification"
        ) from error
    path.unlink()


def install_pending_key(
    path: Path = PENDING_FILE,
    host: str = SSH_HOST,
    *,
    manual_restart: bool = False,
) -> bool:
    if os.name != "nt":
        raise RuntimeError("The operator key must be installed from its Windows PC")
    if not path.is_file():
        raise FileNotFoundError(f"No pending key found at {path}; run generate_key.py first")
    token = _read_pending_token(path)

    if not manual_restart and not _check_restart_permission(host):
        raise PermissionError(
            "VPS restart permission check failed. No key was installed. "
            "Grant this SSH account permission to restart genx-backend.service, then retry."
        )

    old_user_value = _user_env_value(USER_ENV_NAME)
    _write_user_env(USER_ENV_NAME, token)
    try:
        result = subprocess.run(
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                host,
                _remote_command(REMOTE_SCRIPT),
            ],
            input=json.dumps({"token": token, "restart": not manual_restart}),
            capture_output=True,
            text=True,
            timeout=90,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(
            "VPS install outcome may be unknown. The local user key and pending file "
            "were retained; verify the VPS before retrying."
        ) from error

    if result.returncode:
        if result.returncode == 255:
            raise RuntimeError(
                "SSH disconnected before confirming the VPS update. The local user key "
                "and pending file were retained; verify the VPS before retrying."
            )
        _write_user_env(USER_ENV_NAME, old_user_value)
        detail = result.stderr.strip() or "remote update failed"
        raise RuntimeError(
            f"{detail}; the previous local user key was restored and the pending key retained"
        )

    try:
        status = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            "VPS response was invalid. The local key and pending file were retained; "
            "verify both systems before retrying."
        ) from error
    if not isinstance(status, dict):
        raise RuntimeError(
            "VPS response was invalid. The local key and pending file were retained; "
            "verify both systems before retrying."
        )
    if status.get("updated") != USER_ENV_NAME or status.get("service") != "active":
        if manual_restart and status.get("service") == "restart_required":
            return False
        raise RuntimeError("VPS did not confirm the requested key installation")

    path.unlink()
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install and verify a pending operator key without printing it."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--manual-restart",
        action="store_true",
        help="Stage both sides, then restart the VPS manually",
    )
    mode.add_argument(
        "--verify",
        action="store_true",
        help="Verify the pending key against /ws/engine after a manual VPS restart",
    )
    parser.add_argument(
        "--ssh-host",
        default=SSH_HOST,
        help="SSH host alias (default: GENX_VPS_SSH_HOST or genx-vps)",
    )
    parser.add_argument("--engine-url", default=ENGINE_URL)
    args = parser.parse_args(argv)
    try:
        if args.verify:
            verify_pending_key(url=args.engine_url)
            print("VPS accepted the pending engine token; local key is verified.")
        else:
            restarted = install_pending_key(
                host=args.ssh_host,
                manual_restart=args.manual_restart,
            )
            if restarted:
                print("GENX_ENGINE_TOKEN installed on this PC and VPS; backend is active.")
                print("Open a new PowerShell window before starting run_operator.")
            else:
                print("Key staged on this PC and VPS; restart genx-backend.service manually.")
                print("After restart, run set_key.py --verify before starting run_operator.")
    except (OSError, RuntimeError, PermissionError, subprocess.TimeoutExpired) as error:
        print(f"Key installation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# FILE: C:\Users\PC\GenomeX\genx\client_pc\run_client.py
# --- BEGIN FILE ---
"""
run_client.py — client-PC entry point (step 15b).

Connects to the VPS bridge over `websockets`, sends the initial AuthMsg, then
loops feeding raw frames into `BridgeClient.handle_frame`.

`websockets` and `MetaTrader5` are imported lazily — only inside
`if __name__ == "__main__":` — so this module is importable (e.g. for
inspection or a test that wants `build_client`) without those packages
installed. The real deployment uses both.

§7.1 boundary: this file is MT5-legal (in genx/client_pc/). It is not walked
by assert_no_mt5_imports.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any, Awaitable, Callable

from genx.bridge import client_protocol as cp
from genx.client_pc.bridge_client import BridgeClient


def build_auth_msg(
    *,
    username: str,
    password_hash: str,
    license_key: str,
    hw_fingerprint: str,
    mt5_account: int,
) -> str:
    """The initial frame a client sends on connect. Pure; no imports beyond cp."""
    return cp.AuthMsg(
        username=username,
        password_hash=password_hash,
        license=license_key,
        mt5_account=mt5_account,
        hw_fingerprint=hw_fingerprint,
    ).model_dump_json()


async def drive(
    *,
    wire_recv: Callable[[], Awaitable[str]],
    wire_send: Callable[[str], Awaitable[None]],
    mt5: Any,
    auth_msg: str,
    magic: int = 0,
) -> None:
    """The client's main loop: send auth, then process frames until wire closes.

    Injected: `wire_recv` returns the next inbound text frame; `wire_send`
    sends text. In production, both wrap the `websockets` connection object.
    In tests, both wrap in-memory queues.

    On an `ErrorMsg` frame, the loop returns (the server rejected us; nothing
    more to do). On `ShutdownMsg`, likewise. On wire-level exceptions, the
    caller (`main`) handles cleanup.
    """
    client = BridgeClient(mt5=mt5, wire=wire_send, magic=magic)
    await wire_send(auth_msg)
    while True:
        try:
            raw = await wire_recv()
        except Exception:
            return
        # Intercept server-close control frames here; the BridgeClient ignores
        # unknown types silently, but run_client should stop on shutdown/error.
        try:
            parsed = cp.parse_message(raw)
        except ValueError:
            continue
        if isinstance(parsed, cp.ErrorMsg):
            return
        if isinstance(parsed, cp.ShutdownMsg):
            return
        # Everything else: hand to BridgeClient (it ignores what it doesn't own).
        await client.handle_frame(raw)


async def main() -> int:
    """Production entry point. Imports MT5 and websockets lazily."""
    import MetaTrader5 as mt5  # noqa: F401 — imported only here (client PC)
    import websockets  # type: ignore[import-not-found]

    host = os.environ.get("GENX_BRIDGE_HOST", "")
    port = int(os.environ.get("GENX_BRIDGE_PORT", "0") or "0")
    username = os.environ.get("GENX_CLIENT_USERNAME", "")
    password_hash = os.environ.get("GENX_CLIENT_PASSWORD_HASH", "")
    license_key = os.environ.get("GENX_CLIENT_LICENSE", "")
    hw_fingerprint = os.environ.get("GENX_CLIENT_HW_FP", "")
    magic = int(os.environ.get("GENX_CLIENT_MAGIC", "0") or "0")

    missing = [
        n for n, v in [
            ("GENX_BRIDGE_HOST", host),
            ("GENX_BRIDGE_PORT", port),
            ("GENX_CLIENT_USERNAME", username),
            ("GENX_CLIENT_PASSWORD_HASH", password_hash),
            ("GENX_CLIENT_LICENSE", license_key),
            ("GENX_CLIENT_HW_FP", hw_fingerprint),
        ] if not v
    ]
    if missing:
        print(f"missing env: {', '.join(missing)}", file=sys.stderr)
        return 2

    if not mt5.initialize():
        print(f"mt5.initialize failed: {mt5.last_error()}", file=sys.stderr)
        return 3

    account = mt5.account_info()
    if account is None or int(account.login) <= 0:
        print(f"mt5.account_info failed: {mt5.last_error()}", file=sys.stderr)
        mt5.shutdown()
        return 3

    auth_msg = build_auth_msg(
        username=username,
        password_hash=password_hash,
        license_key=license_key,
        hw_fingerprint=hw_fingerprint,
        mt5_account=int(account.login),
    )

    url = f"ws://{host}:{port}/ws"
    try:
        async with websockets.connect(url) as ws:
            async def _recv() -> str:
                return await ws.recv()

            async def _send(text: str) -> None:
                await ws.send(text)

            await drive(wire_recv=_recv, wire_send=_send, mt5=mt5, auth_msg=auth_msg, magic=magic)
    finally:
        mt5.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))


# --- END FILE ---
"""
run_all.py — GenX launcher.

Starts the bridge server, both TUIs, and any clients you specify.
Handles Ctrl+C by tearing down children in reverse order.

Run:
    python run_all.py [options]

Options:
    --server URL          Bridge server URL for TUIs (default http://localhost:8765)
    --ws URL              WebSocket URL for clients (default ws://localhost:8765/ws)
    --no-admin            Skip the admin dashboard
    --no-terminal         Skip the futuristic terminal dashboard
    --no-server           Skip the server (attach to an already-running one)
    --mock                Start the server in --mock mode (no MM)
    --config PATH         Path to bridge_config.json
    --client SPEC         Add a client. Format: user=...,password=...,license=...,terminal=...
                          Can be repeated.
    --delay SECONDS       Delay before starting TUIs (default 3)
"""

from __future__ import annotations

import argparse
import os
import platform
import signal
import subprocess
import sys
import time
from pathlib import Path


IS_WINDOWS = platform.system().lower() == "windows"
HERE = Path(__file__).resolve().parent
PYTHON = sys.executable


# ============================================================
# COLOR PREFIXES FOR NON-WINDOWS
# ============================================================
class C:
    RESET = "\033[0m"
    RED = "\033[91m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    BLUE = "\033[94m"
    MAGENTA = "\033[95m"
    CYAN = "\033[96m"


def _color(name: str) -> str:
    if IS_WINDOWS:
        return ""
    return {
        "server": C.MAGENTA,
        "admin": C.CYAN,
        "terminal": C.YELLOW,
        "client": C.GREEN,
    }.get(name, "")


def _reset() -> str:
    return "" if IS_WINDOWS else C.RESET


# ============================================================
# PROCESS WRAPPER
# ============================================================
class Process:
    def __init__(self, name: str, cmd: list[str], cwd: Path | None = None):
        self.name = name
        self.cmd = cmd
        self.cwd = cwd or HERE
        self.proc: subprocess.Popen | None = None
        self.started_at: float = 0.0

    def start(self, new_window: bool = False):
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"

        kwargs = dict(cwd=str(self.cwd), env=env)
        if IS_WINDOWS and new_window:
            # Start in a new console window so each app gets its own terminal
            kwargs["creationflags"] = (
                subprocess.CREATE_NEW_CONSOLE
                if hasattr(subprocess, "CREATE_NEW_CONSOLE")
                else 0x00000010
            )
            kwargs.pop("stdout", None)
            kwargs.pop("stderr", None)
            self.proc = subprocess.Popen(self.cmd, **kwargs)
        else:
            self.proc = subprocess.Popen(
                self.cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                **kwargs,
            )
            # Spawn a reader thread to prefix output
            import threading
            threading.Thread(target=self._reader, daemon=True).start()

        self.started_at = time.time()
        print(f"  ▶ {self.name:10s} pid={self.proc.pid}  "
              f"{' '.join(self.cmd)}")

    def _reader(self):
        assert self.proc and self.proc.stdout
        prefix = _color(self.name)
        reset = _reset()
        try:
            for line in iter(self.proc.stdout.readline, b""):
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip()
                print(f"{prefix}[{self.name}]{reset} {text}")
        except Exception:
            pass

    def stop(self, timeout: float = 5.0):
        if self.proc is None or self.proc.poll() is not None:
            return
        print(f"  ◀ stopping {self.name} (pid={self.proc.pid})")
        try:
            if IS_WINDOWS:
                self.proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                self.proc.terminate()
        except Exception:
            pass

        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            print(f"  ⚠ {self.name} did not stop in {timeout}s — killing")
            try:
                self.proc.kill()
            except Exception:
                pass

    def is_alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None


# ============================================================
# CLIENT SPEC PARSER
# ============================================================
def parse_client_spec(spec: str) -> list[str]:
    """
    Parse a client spec:
      user=alice,password=secret,license=GENX-...,terminal=C:\\...\\terminal64.exe,tier=micro
    Returns the CLI args for bridge_client.py.
    """
    parts = {}
    # Split on commas, but respect windows backslash paths with colons
    for chunk in spec.split(","):
        if "=" not in chunk:
            continue
        k, v = chunk.split("=", 1)
        parts[k.strip()] = v.strip()

    if "user" not in parts:
        raise ValueError(f"Client spec missing 'user': {spec}")

    args = ["--user", parts["user"]]
    if "password" in parts:
        args += ["--password", parts["password"]]
    else:
        raise ValueError(f"Client spec missing 'password': {spec}")

    if "license" in parts:
        args += ["--license", parts["license"]]
    if "terminal" in parts:
        args += ["--terminal", parts["terminal"]]
    if "tier" in parts:
        args += ["--tier", parts["tier"]]
    if "server" in parts:
        args += ["--server", parts["server"]]
    if "preselect" in parts and parts["preselect"].lower() in ("1", "true", "yes"):
        args += ["--preselect"]

    return args


# ============================================================
# MAIN
# ============================================================
def parse_args():
    p = argparse.ArgumentParser(description="GenX full-stack launcher")
    p.add_argument("--server", default="http://localhost:8765",
                   help="Bridge server URL for TUIs")
    p.add_argument("--ws", default="ws://localhost:8765/ws",
                   help="WebSocket URL for clients")
    p.add_argument("--no-admin", action="store_true",
                   help="Skip the admin dashboard")
    p.add_argument("--no-terminal", action="store_true",
                   help="Skip the futuristic terminal dashboard")
    p.add_argument("--no-server", action="store_true",
                   help="Skip starting the server (attach to a running one)")
    p.add_argument("--mock", action="store_true",
                   help="Start server in --mock mode (no MM)")
    p.add_argument("--config", default="",
                   help="Path to bridge_config.json")
    p.add_argument("--client", action="append", default=[],
                   help="Add a client. Format: user=...,password=...,license=...")
    p.add_argument("--delay", type=float, default=3.0,
                   help="Delay before starting TUIs (default 3s)")
    return p.parse_args()


def main():
    args = parse_args()

    print()
    print("=" * 62)
    print("  ◆ GENX FULL-STACK LAUNCHER ◆")
    print("=" * 62)
    print(f"  Platform:      {platform.system()} {platform.release()}")
    print(f"  Python:        {PYTHON}")
    print(f"  Working dir:   {HERE}")
    print(f"  Server URL:    {args.server}")
    print(f"  WebSocket:     {args.ws}")
    print(f"  Clients:       {len(args.client)} configured")
    print("=" * 62)
    print()

    procs: list[Process] = []

    # 1. Server
    if not args.no_server:
        cmd = [PYTHON, "bridge_server.py"]
        if args.mock:
            cmd.append("--mock")
        if args.config:
            cmd += ["--config", args.config]
        procs.append(Process("server", cmd))
    else:
        print("  (skipping server — attaching to existing)")

    # 2. Admin dashboard
    if not args.no_admin:
        procs.append(Process("admin", [
            PYTHON, "admin_dashboard.py",
            "--server", args.server,
        ]))

    # 3. Terminal dashboard
    if not args.no_terminal:
        procs.append(Process("terminal", [
            PYTHON, "terminal_dashboard.py",
            "--server", args.server,
        ]))

    # 4. Clients
    for i, spec in enumerate(args.client, start=1):
        try:
            client_args = parse_client_spec(spec)
        except ValueError as e:
            print(f"  ✖ client #{i}: {e}")
            continue
        cmd = [PYTHON, "bridge_client.py"] + client_args
        cmd += ["--server", args.ws]
        # Auto-enable preselect unless explicitly disabled
        if "--preselect" not in cmd:
            cmd.append("--preselect")
        procs.append(Process(f"client{i}", cmd))

    if not procs:
        print("  Nothing to start.")
        return

    # Start server first, give it time to bind, then TUIs and clients
    print()
    print("Starting processes...")
    server_proc = next((p for p in procs if p.name == "server"), None)

    if server_proc:
        server_proc.start(new_window=IS_WINDOWS)
        print(f"  ⏳ waiting {args.delay}s for server to bind...")
        time.sleep(args.delay)

    for p in procs:
        if p is server_proc:
            continue
        p.start(new_window=IS_WINDOWS)

    print()
    print("All processes started. Press Ctrl+C to stop.")
    print()

    # Supervise: if any child dies unexpectedly, stop everything
    try:
        while True:
            time.sleep(1)
            dead = [p for p in procs if not p.is_alive()]
            if dead:
                for p in dead:
                    print(f"  ⚠ {p.name} exited (rc={p.proc.returncode if p.proc else '?'})")
                break

    except KeyboardInterrupt:
        print()
        print("Ctrl+C received — stopping all processes...")

    finally:
        # Stop in reverse order: clients → TUIs → server
        for p in reversed(procs):
            p.stop(timeout=5)
        print()
        print("Done.")
        print()


if __name__ == "__main__":
    main()
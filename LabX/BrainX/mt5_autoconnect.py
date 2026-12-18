"""
MT5 connect — attach to the running, already-logged-in terminal.
If the terminal isn't open, try to launch it, then retry.
"""
from __future__ import annotations

import logging
import os
import platform
import subprocess
import time
from pathlib import Path
from typing import Optional

try:
    import MetaTrader5 as mt5  # type: ignore
    MT5_AVAILABLE = True
except Exception:
    mt5 = None  # type: ignore
    MT5_AVAILABLE = False

log = logging.getLogger("mt5")


def _find_terminal() -> Optional[str]:
    env = os.getenv("MT5_PATH")
    if env and Path(env).exists():
        return env
    if platform.system() == "Windows":
        candidates = [
            r"C:\Program Files\MetaTrader 5\terminal64.exe",
            r"C:\Program Files (x86)\MetaTrader 5\terminal64.exe",
        ]
        user = os.environ.get("USERNAME", "")
        if user:
            candidates.append(
                rf"C:\Users\{user}\AppData\Roaming\MetaQuotes\Terminal\terminal64.exe"
            )
        for p in candidates:
            if Path(p).exists():
                return p
        for prog in (r"C:\Program Files", r"C:\Program Files (x86)"):
            base = Path(prog)
            if base.exists():
                for child in base.iterdir():
                    if child.is_dir() and "MetaTrader" in child.name:
                        exe = child / "terminal64.exe"
                        if exe.exists():
                            return str(exe)
    return None


def connect(launch_if_missing: bool = True, wait: float = 15.0) -> bool:
    """
    Attach to MT5. Terminal must already be logged in once.
    Returns True on success.
    """
    if not MT5_AVAILABLE:
        log.error("MetaTrader5 package not installed")
        return False

    # ---- 1. try to attach ----
    if mt5.initialize():
        info = mt5.terminal_info()
        acc = mt5.account_info()
        log.info(
            f"MT5 connected | terminal={getattr(info, 'name', '?')} "
            f"build={getattr(info, 'build', '?')} "
            f"login={getattr(acc, 'login', '?')} "
            f"server={getattr(acc, 'server', '?')}"
        )
        return True

    log.warning(f"mt5.initialize() failed: {mt5.last_error()}")

    # ---- 2. launch terminal and retry ----
    if launch_if_missing:
        path = _find_terminal()
        if path:
            log.info(f"launching {path}")
            try:
                subprocess.Popen(
                    [path, "/portable"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except Exception as e:
                log.error(f"launch failed: {e}")
                return False

            deadline = time.time() + wait
            while time.time() < deadline:
                time.sleep(1.0)
                if mt5.initialize():
                    info = mt5.terminal_info()
                    acc = mt5.account_info()
                    log.info(
                        f"MT5 connected after launch | "
                        f"terminal={getattr(info, 'name', '?')} "
                        f"login={getattr(acc, 'login', '?')}"
                    )
                    return True
            log.error("terminal launched but mt5.initialize() still failing")

    return False


def disconnect():
    if MT5_AVAILABLE:
        try:
            mt5.shutdown()
        except Exception:
            pass


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s")
    ok = connect()
    if ok:
        acc = mt5.account_info()
        print(f"balance={acc.balance} equity={acc.equity} "
              f"currency={acc.currency} leverage={acc.leverage}")
    disconnect()
"""
live_trading/publisher_trades.py — master TRADES publisher (operator PC).

Tails the newest engine session file (live_results/session_*/events.jsonl),
starting at EOF, and forwards ONLY trade_open / trade_close to the VPS:

  trade_open  -> POST /api/master/trade {"event":"open",  ...data}
  trade_close -> POST /api/master/trade {"event":"close", ...data}

Everything else (equity, trade_blocked, fourrier_block, ...) is skipped.
State (file path + byte offset) is persisted so a restart resumes rather than
replaying history. Env (same as the equity publisher):
  GENX_VPS=https://genx.vortech.markets
  GENX_MASTER_TOKEN=<64-hex from the VPS .env>
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LIVE = ROOT / "live_results"
STATE_FILE = LIVE / ".publisher_trades_state.json"

BASE = os.environ.get("GENX_VPS", "https://genx.vortech.markets").rstrip("/")
TOKEN = os.environ.get("GENX_MASTER_TOKEN", "")
INTERVAL = float(os.environ.get("GENX_TRADES_INTERVAL", "2"))
FROM_START = os.environ.get("GENX_TRADES_FROM_START", "") == "1"
FORWARD_TYPES = {"trade_open": "open", "trade_close": "close"}


def newest_session_file():
    if not LIVE.exists():
        return None
    dirs = [d for d in LIVE.iterdir() if d.is_dir() and d.name.startswith("session_")]
    dirs = [d for d in dirs if (d / "events.jsonl").exists()]
    if not dirs:
        return None
    # session ids are %Y%m%d_%H%M%S -> lexical name order == chronological order
    newest = max(dirs, key=lambda d: d.name)
    return newest / "events.jsonl"


def load_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(path, offset):
    try:
        LIVE.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps({"file": str(path), "offset": offset}), encoding="utf-8")
    except Exception as e:
        print("state save failed:", e)


def post_trade(event, data):
    body = {"event": event, **data}
    req = urllib.request.Request(
        BASE + "/api/master/trade",
        data=json.dumps(body).encode(),
        headers={"content-type": "application/json", "X-Master-Token": TOKEN},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()[:160]
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:160]
    except Exception as e:
        return None, repr(e)


def main():
    if not TOKEN:
        print("GENX_MASTER_TOKEN not set; aborting")
        return 2

    path = newest_session_file()
    state = load_state()
    if path is not None and FROM_START:
        offset = 0
        print("FROM_START=1: reading from 0 (test mode)")
    elif path is not None:
        if state.get("file") == str(path):
            offset = int(state.get("offset", 0))
        else:
            offset = path.stat().st_size
            save_state(path, offset)
        print(f"watching: {path}")
        print(f"start offset: {offset} (EOF of newest session; prior history not replayed)")
    else:
        offset = 0
        print(f"no session_*/events.jsonl under {LIVE}; waiting")

    fh = None
    try:
        while True:
            current = newest_session_file()
            if current is not None and (path is None or str(current) != str(path)):
                if fh is not None:
                    fh.close()
                path = current
                offset = path.stat().st_size
                save_state(path, offset)
                print(f"switched to new session: {path} (EOF {offset})")

            if path is not None:
                if fh is None or fh.closed:
                    fh = open(path, "r", encoding="utf-8")
                    fh.seek(offset)
                line = fh.readline()
                if not line:
                    time.sleep(INTERVAL)
                    try:
                        if path.stat().st_size < offset:
                            fh.close()
                            fh = None
                            offset = 0
                    except Exception:
                        fh = None
                    continue
                offset = fh.tell()
                save_state(path, offset)
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                et = ev.get("type")
                if et not in FORWARD_TYPES:
                    continue
                data = ev.get("data") or {}
                if "ticket" not in data:
                    continue
                code, body = post_trade(FORWARD_TYPES[et], data)
                print(f"{et} ticket={data.get('ticket')} -> {code} {body}")
            else:
                time.sleep(INTERVAL)
    except KeyboardInterrupt:
        print("stopped")
    finally:
        if fh is not None and not fh.closed:
            fh.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

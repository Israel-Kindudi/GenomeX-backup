"""
live_trading/reconcile_trades.py — MT5 is the last source of truth.

Every INTERVAL seconds:
  - GET /api/master/trades?limit=200  -> the VPS's current view (open tickets)
  - for each ticket the VPS thinks is open:
      - if mt5.positions_get(ticket=...) is non-empty  -> still open, leave it
      - else if mt5.history_deals_get(position=...) has a closing deal
            -> POST /api/master/trade {"event":"close", ticket, exit_price, pnl,
                                       "reason":"reconciled (MT5)", timeframe}
      - else -> unknown (position vanished without a deal) -> log, do not post
This catches closes the engine never wrote (SL/TP, manual, broker-side).
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

import MetaTrader5 as mt5

BASE = os.environ.get("GENX_VPS", "https://genx.vortech.markets").rstrip("/")
TOKEN = os.environ.get("GENX_MASTER_TOKEN", "")
INTERVAL = float(os.environ.get("GENX_RECONCILE_INTERVAL", "60"))


def http_json(method, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"X-Master-Token": TOKEN}
    if data:
        headers["content-type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, {"error": e.read().decode()[:200]}
    except Exception as e:
        return None, {"error": repr(e)}


def closing_deal(ticket):
    """Return (exit_price, pnl, time) from MT5 history for a closed position, or None."""
    deals = mt5.history_deals_get(position=ticket)
    if not deals:
        return None
    # the closing deal is the last one with entry==1 (DEAL_ENTRY_OUT)
    out = None
    for d in deals:
        if getattr(d, "entry", None) == mt5.DEAL_ENTRY_OUT:
            out = d
    if out is None and deals:
        out = deals[-1]
    if out is None:
        return None
    return float(out.price), float(out.profit), int(out.time)


def main():
    if not TOKEN:
        print("GENX_MASTER_TOKEN not set; aborting"); return 2
    if not mt5.initialize():
        print("MT5 initialize failed:", mt5.last_error()); return 1
    print(f"reconcile: {BASE} every {INTERVAL}s; mt5 ok")
    try:
        while True:
            code, body = http_json("GET", "/api/master/trades?limit=200")
            if code != 200:
                print(f"GET trades -> {code} {body}"); time.sleep(INTERVAL); continue
            rows = body.get("trades") or []
            open_rows = [r for r in rows if r.get("status") == "open"]
            posted = 0
            for r in open_rows:
                t = int(r["ticket"])
                pos = mt5.positions_get(ticket=t)
                if pos:
                    continue  # genuinely still open
                cd = closing_deal(t)
                if cd is None:
                    print(f"ticket {t}: not in positions, no closing deal — skipped")
                    continue
                exit_price, pnl, _t = cd
                payload = {
                    "event": "close",
                    "ticket": t,
                    "exit_price": exit_price,
                    "pnl": pnl,
                    "reason": "reconciled (MT5)",
                    "timeframe": r.get("timeframe"),
                }
                c2, b2 = http_json("POST", "/api/master/trade", payload)
                print(f"ticket {t}: reconciled close -> {c2} {b2}")
                posted += 1
            if posted == 0:
                print(f"reconcile: {len(open_rows)} open, none stale — ok")
            time.sleep(INTERVAL)
    except KeyboardInterrupt:
        print("stopped")
    finally:
        mt5.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
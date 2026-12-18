"""
Symbol discovery + broker spec pull.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Dict, List, Optional

try:
    import MetaTrader5 as mt5  # type: ignore
    MT5_AVAILABLE = True
except Exception:
    mt5 = None  # type: ignore
    MT5_AVAILABLE = False

log = logging.getLogger("discovery")

RUN_DIR = Path("./run")
RUN_DIR.mkdir(exist_ok=True)
SYMBOLS_FILE = RUN_DIR / "symbols.json"


def compute_atr(symbol: str, timeframe: str = "M1", period: int = 14) -> float:
    if not MT5_AVAILABLE:
        return 0.0
    tf_const = {
        "M1": mt5.TIMEFRAME_M1, "M5": mt5.TIMEFRAME_M5,
        "M15": mt5.TIMEFRAME_M15, "H1": mt5.TIMEFRAME_H1,
    }.get(timeframe, mt5.TIMEFRAME_M1)
    rates = mt5.copy_rates_from_pos(symbol, tf_const, 0, period + 1)
    if rates is None or len(rates) < period + 1:
        return 0.0
    trs = []
    for i in range(1, len(rates)):
        h, l, pc = rates[i]["high"], rates[i]["low"], rates[i - 1]["close"]
        tr = max(h - l, abs(h - pc), abs(l - pc))
        trs.append(tr)
    return float(sum(trs[-period:]) / period) if trs else 0.0


def list_market_watch() -> List[str]:
    if not MT5_AVAILABLE:
        return []
    symbols = mt5.symbols_get()
    if symbols is None:
        return []
    return [s.name for s in symbols if s.visible]


def list_all_symbols() -> List[str]:
    if not MT5_AVAILABLE:
        return []
    symbols = mt5.symbols_get()
    if symbols is None:
        return []
    return [s.name for s in symbols]


def pull_spec(symbol: str) -> Optional[dict]:
    if not MT5_AVAILABLE:
        return None
    s = mt5.symbol_info(symbol)
    if s is None:
        return None
    atr = compute_atr(symbol, "M1", 14)
    return {
        "name": s.name, "description": s.description, "path": s.path,
        "digits": s.digits, "point": s.point, "spread": s.spread,
        "trade_tick_value": s.trade_tick_value,
        "trade_tick_size": s.trade_tick_size,
        "trade_contract_size": getattr(s, "trade_contract_size", 0),
        "volume_min": s.volume_min, "volume_max": s.volume_max,
        "volume_step": s.volume_step,
        "margin_initial": getattr(s, "margin_initial", 0),
        "currency_base": s.currency_base, "currency_profit": s.currency_profit,
        "currency_margin": getattr(s, "currency_margin", ""),
        "atr_m1_14": round(atr, 6),
        "visible": s.visible, "selected": s.select,
    }


def discover(source: str = "market_watch",
             include_patterns: Optional[List[str]] = None,
             exclude_patterns: Optional[List[str]] = None,
             write_file: bool = True) -> Dict[str, dict]:
    import fnmatch
    if not MT5_AVAILABLE:
        log.warning("MT5 unavailable — empty discovery")
        return {}
    pool = list_market_watch() if source == "market_watch" else list_all_symbols()
    log.info(f"discovered {len(pool)} symbols from {source}")
    if include_patterns:
        pool = [s for s in pool
                if any(fnmatch.fnmatch(s.upper(), p.upper()) for p in include_patterns)]
    if exclude_patterns:
        pool = [s for s in pool
                if not any(fnmatch.fnmatch(s.upper(), p.upper()) for p in exclude_patterns)]
    specs: Dict[str, dict] = {}
    for sym in pool:
        spec = pull_spec(sym)
        if spec:
            specs[sym] = spec
    if write_file:
        payload = {"ts": time.time(), "source": source,
                   "count": len(specs), "symbols": specs}
        SYMBOLS_FILE.write_text(json.dumps(payload, indent=2))
        log.info(f"wrote {SYMBOLS_FILE} ({len(specs)} symbols)")
    return specs


def read_symbol_specs() -> Dict[str, dict]:
    if not SYMBOLS_FILE.exists():
        return {}
    try:
        return json.loads(SYMBOLS_FILE.read_text()).get("symbols", {})
    except Exception:
        return {}


def spec_lookup(symbol: str) -> Optional[dict]:
    return read_symbol_specs().get(symbol)

if __name__ == "__main__":
    import argparse
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["market_watch", "all"],
                    default="market_watch")
    ap.add_argument("--include", nargs="*", default=None)
    ap.add_argument("--exclude", nargs="*", default=None)
    args = ap.parse_args()

    from mt5_autoconnect import connect, disconnect
    if not connect():
        raise SystemExit("MT5 not available")

    discover(source=args.source,
             include_patterns=args.include,
             exclude_patterns=args.exclude)
    disconnect()
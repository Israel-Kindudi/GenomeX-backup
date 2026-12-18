"""
Broker contract specifications — pulled live from MT5 terminal.

Source: MetaTrader5 Python API symbol_info()
Docs: https://www.mql5.com/en/docs/python_metatrader5/mt5symbolinfo_py

This replaces manual entry. Values are always in sync with the terminal.
Cache to disk for reproducibility; re-pull on demand.
"""

import json
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Dict, Optional, Tuple

import MetaTrader5 as mt5


@dataclass(frozen=True)
class SymbolSpec:
    symbol: str
    tick_size: float
    contract_size: float
    min_lot: float
    max_lot: float
    lot_step: float
    swap_long: float
    swap_short: float
    min_stop_distance_ticks: int
    freeze_level_ticks: int
    digits: int
    point: float
    spread_current: int
    margin_initial: float
    margin_maintenance: float
    source: str = "mt5_symbol_info"
    retrieved_at: str = ""


_CACHE_PATH = Path("data/processed/broker_specs_cache.json")
_CACHE: Dict[str, SymbolSpec] = {}


def _spec_from_mt5(symbol: str) -> SymbolSpec:
    info = mt5.symbol_info(symbol)
    if info is None:
        raise KeyError(f"MT5 returned None for {symbol}. Is the symbol visible in MarketWatch?")

    return SymbolSpec(
        symbol=symbol,
        tick_size=float(info.trade_tick_size),
        contract_size=float(info.trade_contract_size),
        min_lot=float(info.volume_min),
        max_lot=float(info.volume_max),
        lot_step=float(info.volume_step),
        swap_long=float(info.swap_long),
        swap_short=float(info.swap_short),
        min_stop_distance_ticks=int(info.trade_stops_level),
        freeze_level_ticks=int(info.trade_freeze_level),
        digits=int(info.digits),
        point=float(info.point),
        spread_current=int(info.spread),
        margin_initial=float(info.margin_initial),
        margin_maintenance=float(info.margin_maintenance),
        retrieved_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
    )


def _load_cache() -> None:
    global _CACHE
    if not _CACHE_PATH.exists():
        return
    raw = json.loads(_CACHE_PATH.read_text())
    for sym, data in raw.items():
        _CACHE[sym] = SymbolSpec(**data)


def _save_cache() -> None:
    _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {s: asdict(spec) for s, spec in _CACHE.items()}
    _CACHE_PATH.write_text(json.dumps(payload, indent=2))


def pull_all_specs(symbols: Optional[list] = None, force_refresh: bool = False) -> Dict[str, SymbolSpec]:
    """
    Pull specs for all symbols (or a given list) from MT5.
    Caches to disk. Call force_refresh=True to re-pull.
    """
    if not mt5.initialize():
        raise RuntimeError(f"MT5 initialize() failed: {mt5.last_error()}")

    try:
        _load_cache()
        if symbols is None:
            symbols = [s.name for s in mt5.symbols_get()]

        for sym in symbols:
            if force_refresh or sym not in _CACHE:
                try:
                    _CACHE[sym] = _spec_from_mt5(sym)
                except KeyError:
                    continue

        _save_cache()
        return _CACHE
    finally:
        mt5.shutdown()


def get_spec(symbol: str, use_cache: bool = True) -> SymbolSpec:
    if use_cache and not _CACHE:
        _load_cache()
    if symbol in _CACHE:
        return _CACHE[symbol]

    if not mt5.initialize():
        raise RuntimeError(f"MT5 initialize() failed: {mt5.last_error()}")
    try:
        spec = _spec_from_mt5(symbol)
        _CACHE[symbol] = spec
        _save_cache()
        return spec
    finally:
        mt5.shutdown()


# --- Validation helpers (unchanged API) ---

def round_to_tick(price: float, tick_size: float) -> float:
    if tick_size <= 0:
        raise ValueError("tick_size must be > 0")
    return round(price / tick_size) * tick_size


def clip_lot(lot: float, spec: SymbolSpec) -> float:
    lot = max(spec.min_lot, min(spec.max_lot, lot))
    steps = round((lot - spec.min_lot) / spec.lot_step)
    return spec.min_lot + steps * spec.lot_step


def respects_min_stop(entry: float, stop: float, spec: SymbolSpec) -> bool:
    distance_ticks = abs(entry - stop) / spec.tick_size
    return distance_ticks >= spec.min_stop_distance_ticks


def validate_signal_prices(
    entry: float, sl: float, tp: float, spec: SymbolSpec
) -> Tuple[float, float, float]:
    entry = round_to_tick(entry, spec.tick_size)
    sl = round_to_tick(sl, spec.tick_size)
    tp = round_to_tick(tp, spec.tick_size)
    if not respects_min_stop(entry, sl, spec):
        raise ValueError(f"SL too close: {abs(entry - sl)/spec.tick_size:.1f} ticks")
    if not respects_min_stop(entry, tp, spec):
        raise ValueError(f"TP too close: {abs(entry - tp)/spec.tick_size:.1f} ticks")
    return entry, sl, tp
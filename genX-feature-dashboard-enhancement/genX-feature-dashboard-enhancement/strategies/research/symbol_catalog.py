"""
Symbol catalog for Weltrade instruments.

This module does NOT reverse-engineer pricing. It only:
  - groups symbols by product family from the public naming scheme,
  - tags each family with the modeling approach required,
  - tags which symbols are normal tradable instruments vs structured products.

Structured product payoff formulas MUST be sourced from Weltrade's published
product specifications. This module leaves payoff parameters empty until the
spec sheet is provided.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional


class Family(str, Enum):
    SPOT = "spot"                       # normal spot/margin instrument
    GAIN = "gain"                       # asymmetric gain-style structured
    PAIN = "pain"                       # asymmetric pain-style structured
    BREAK = "break"                     # barrier / knock-out style
    SWITCH = "switch"                   # switch/reverse style
    FLIP = "flip"                       # flip/reverse style
    TREND = "trend"                     # trend-linked note
    FX_VOL = "fx_vol"                   # vol-index style
    SFX_VOL = "sfx_vol"                 # vol-index style (variant)
    MAX_GAIN = "max_gain"               # capped payoff
    MAX_PAIN = "max_pain"               # capped payoff


class ModelingApproach(str, Enum):
    OHLC_SIGNAL = "ohlc_signal"         # normal OHLC-based signal strategies
    OPTION_PAYOFF = "option_payoff"     # needs published payoff formula
    BARRIER_PAYOFF = "barrier_payoff"   # needs barrier spec
    DIGITAL_PAYOFF = "digital_payoff"   # needs digital spec
    VOL_INDEX = "vol_index"             # needs index construction spec
    CAPPED_PAYOFF = "capped_payoff"     # needs cap + participation spec


@dataclass(frozen=True)
class SymbolInfo:
    symbol: str
    family: Family
    approach: ModelingApproach
    underlying: Optional[str] = None
    notes: str = ""


# Public naming → family. Structured payoff params come from Weltrade docs.
_CATALOG: Dict[str, SymbolInfo] = {}


def _add(symbol: str, family: Family, approach: ModelingApproach, underlying: Optional[str] = None, notes: str = ""):
    _CATALOG[symbol] = SymbolInfo(symbol=symbol, family=family, approach=approach, underlying=underlying, notes=notes)


# Structured products — payoff spec required before any strategy.
for _s in ("GainX 1200", "GainX 1800"):
    _add(_s, Family.GAIN, ModelingApproach.OPTION_PAYOFF)
for _s in ("PainX 400", "PainX 600", "PainX 800", "PainX 1200", "PainX 1800"):
    _add(_s, Family.PAIN, ModelingApproach.OPTION_PAYOFF)
for _s in ("BreakX 600", "BreakX 1200", "BreakX 1800"):
    _add(_s, Family.BREAK, ModelingApproach.BARRIER_PAYOFF)
for _s in ("SwitchX 600", "SwitchX 1200", "SwitchX 1800"):
    _add(_s, Family.SWITCH, ModelingApproach.DIGITAL_PAYOFF)
for _s in ("TrendX 600", "TrendX 1200", "TrendX 1800"):
    _add(_s, Family.TREND, ModelingApproach.OPTION_PAYOFF)
for _s in ("FlipX 1", "FlipX 2", "FlipX 3"):
    _add(_s, Family.FLIP, ModelingApproach.DIGITAL_PAYOFF)
for _s in ("FX Vol 20", "FX Vol 40", "FX Vol 60", "FX Vol 99"):
    _add(_s, Family.FX_VOL, ModelingApproach.VOL_INDEX)
for _s in ("SFX Vol 20", "SFX Vol 40", "SFX Vol 60", "SFX Vol 99"):
    _add(_s, Family.SFX_VOL, ModelingApproach.VOL_INDEX)
for _s in ("MAX GainX 1000",):
    _add(_s, Family.MAX_GAIN, ModelingApproach.CAPPED_PAYOFF)
for _s in ("MAX PainX 1000", "MAX PainX 2000"):
    _add(_s, Family.MAX_PAIN, ModelingApproach.CAPPED_PAYOFF)


def get_info(symbol: str) -> SymbolInfo:
    if symbol not in _CATALOG:
        raise KeyError(f"Unknown symbol in catalog: {symbol}")
    return _CATALOG[symbol]


def list_symbols() -> List[str]:
    return sorted(_CATALOG.keys())


def list_by_family(family: Family) -> List[str]:
    return sorted(s for s, i in _CATALOG.items() if i.family == family)


def list_by_approach(approach: ModelingApproach) -> List[str]:
    return sorted(s for s, i in _CATALOG.items() if i.approach == approach)


def ohlc_tradable_symbols() -> List[str]:
    """Only symbols whose payoff we can model with OHLC strategies right now."""
    return list_by_approach(ModelingApproach.OHLC_SIGNAL)


def requires_published_spec(symbol: str) -> bool:
    """True if we cannot model this symbol until Weltrade publishes its payoff."""
    return get_info(symbol).approach != ModelingApproach.OHLC_SIGNAL
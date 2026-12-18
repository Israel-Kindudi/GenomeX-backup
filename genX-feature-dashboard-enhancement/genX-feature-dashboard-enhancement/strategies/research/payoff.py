"""
Payoff-aware evaluation.

This module implements payoff formulas ONLY when the broker has published them.
No reverse-engineering, no guessing.

To add a product:
  1. Obtain the published product specification from the broker.
  2. Paste the exact payoff formula into a Payoff subclass.
  3. Cite the source URL and date in the class docstring.
  4. Add a unit test asserting the formula on a worked example from the sheet.

If you cannot cite a published source, do not add the payoff.
"""
import os
import sys

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)
    
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Dict, Optional

from strategies.research.symbol_catalog import get_info, ModelingApproach


@dataclass(frozen=True)
class PayoffResult:
    payoff: float
    description: str
    source: str


class Payoff(ABC):
    """Abstract payoff for a structured product."""

    source: str = ""

    @abstractmethod
    def evaluate(self, path: Dict[str, float]) -> PayoffResult:
        """
        path: dict of underlying values / observations required by the payoff.
        Returns payoff in quote currency per contract.
        """
        raise NotImplementedError


_PAYOFFS: Dict[str, Payoff] = {}


def register_payoff(symbol: str, payoff: Payoff):
    info = get_info(symbol)
    if info.approach == ModelingApproach.OHLC_SIGNAL:
        raise ValueError(f"{symbol} is a plain OHLC instrument, no structured payoff needed.")
    if not payoff.source:
        raise ValueError(f"{symbol}: payoff must cite a published source URL.")
    _PAYOFFS[symbol] = payoff


def get_payoff(symbol: str) -> Optional[Payoff]:
    return _PAYOFFS.get(symbol)


def has_payoff(symbol: str) -> bool:
    return symbol in _PAYOFFS


# --- Example stub (uncomment and fill once you have the published formula) ---
#
# class GainX1200Payoff(Payoff):
#     """
#     Source: <paste published URL here>
#     Retrieved: YYYY-MM-DD
#     Formula (as published):
#         payoff = participation * max(0, S_T - K)  capped at <cap>
#     """
#     source = "<URL>"
#     def evaluate(self, path):
#         S_T = path["S_T"]
#         K = path["K"]
#         participation = path["participation"]
#         cap = path["cap"]
#         raw = participation * max(0.0, S_T - K)
#         return PayoffResult(payoff=min(raw, cap), description="GainX 1200", source=self.source)
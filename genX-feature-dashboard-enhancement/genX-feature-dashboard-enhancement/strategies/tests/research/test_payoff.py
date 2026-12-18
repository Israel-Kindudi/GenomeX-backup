import pytest

from strategies.research.symbol_catalog import (
    get_info,
    list_symbols,
    requires_published_spec,
    ohlc_tradable_symbols,
    Family,
    ModelingApproach,
)
from strategies.research.payoff import register_payoff, has_payoff, Payoff, PayoffResult


def test_catalog_covers_all_requested_symbols():
    expected = {
        "GainX 1200", "GainX 1800",
        "PainX 400", "PainX 600", "PainX 800", "PainX 1200", "PainX 1800",
        "BreakX 600", "BreakX 1200", "BreakX 1800",
        "SwitchX 600", "SwitchX 1200", "SwitchX 1800",
        "TrendX 600", "TrendX 1200", "TrendX 1800",
        "FlipX 1", "FlipX 2", "FlipX 3",
        "FX Vol 20", "FX Vol 40", "FX Vol 60", "FX Vol 99",
        "SFX Vol 20", "SFX Vol 40", "SFX Vol 60", "SFX Vol 99",
        "MAX GainX 1000", "MAX PainX 1000", "MAX PainX 2000",
    }
    assert expected.issubset(set(list_symbols()))


def test_structured_products_require_published_spec():
    assert requires_published_spec("GainX 1200") is True
    assert requires_published_spec("FX Vol 40") is True
    assert requires_published_spec("MAX PainX 2000") is True


def test_ohlc_tradable_is_empty_until_spot_symbols_added():
    assert ohlc_tradable_symbols() == []


def test_register_payoff_requires_source():
    class NoSource(Payoff):
        def evaluate(self, path):
            return PayoffResult(0.0, "x", "")
    with pytest.raises(ValueError):
        register_payoff("GainX 1200", NoSource())


def test_register_payoff_rejects_ohlc_symbols():
    class P(Payoff):
        source = "https://example.com"
        def evaluate(self, path):
            return PayoffResult(0.0, "x", self.source)
    with pytest.raises(ValueError):
        register_payoff("EURUSD", P())
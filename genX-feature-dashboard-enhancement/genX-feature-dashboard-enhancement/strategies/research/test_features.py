import numpy as np
import pandas as pd
import pytest

from strategies.research import features as F


def make_df(n=300):
    idx = pd.date_range("2024-01-01", periods=n, freq="min")
    rng = np.random.default_rng(42)
    close = 1.1 + np.cumsum(rng.normal(0, 1e-4, n))
    high = close + rng.uniform(0, 2e-4, n)
    low = close - rng.uniform(0, 2e-4, n)
    open_ = close + rng.normal(0, 5e-5, n)
    volume = rng.uniform(100, 1000, n)
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
        index=idx,
    )


def test_no_lookahead_rsi():
    df = make_df(300)
    r_a = F.rsi(df["close"], 14).iloc[150]
    r_b = F.rsi(df["close"].iloc[:151], 14).iloc[-1]
    assert r_a == pytest.approx(r_b, nan_ok=True)


def test_no_lookahead_atr():
    df = make_df(300)
    a_a = F.atr(df, 14).iloc[150]
    a_b = F.atr(df.iloc[:151], 14).iloc[-1]
    assert a_a == pytest.approx(a_b, nan_ok=True)


def test_enrich_does_not_mutate_input():
    df = make_df(300)
    before = df.copy()
    _ = F.enrich(df, {"atr_period": 14})
    pd.testing.assert_frame_equal(df, before)


def test_enrich_columns():
    df = make_df(300)
    out = F.enrich(df, {"atr_period": 14, "rsi_period": 14, "vwma_period": 20, "sma_200": 200})
    for col in ["atr", "rsi", "vwma", "sma200", "macd", "stoch_k", "realized_vol", "vol_pct"]:
        assert col in out.columns
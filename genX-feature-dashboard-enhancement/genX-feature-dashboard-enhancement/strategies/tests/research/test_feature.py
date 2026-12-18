import numpy as np
import pandas as pd
import pytest

from strategies.research import features as F
from strategies.research.mt5_loader import normalize_mt5_df


def make_mt5_df(n=500):
    idx = pd.date_range("2026-05-23 04:38:00", periods=n, freq="min")
    rng = np.random.default_rng(42)
    close = 104_200 + np.cumsum(rng.normal(0, 20, n))
    high = close + rng.uniform(0, 5, n)
    low = close - rng.uniform(0, 5, n)
    open_ = close + rng.normal(0, 2, n)
    volume = rng.uniform(10, 200, n)
    df = pd.DataFrame(
        {
            "Time": idx.strftime("%Y.%m.%d %H:%M:%S"),
            "Open": open_,
            "High": high,
            "Low": low,
            "Close": close,
            "Volume": volume,
        }
    )
    return normalize_mt5_df(df)


def test_loader_parses_mt5_time():
    df = make_mt5_df(10)
    assert isinstance(df.index, pd.DatetimeIndex)
    assert df.index.name == "time"
    assert "close" in df.columns and "Close" in df.columns
    assert df["close"].iloc[0] == pytest.approx(df["Close"].iloc[0])


def test_no_lookahead_rsi():
    df = make_mt5_df(500)
    a = F.rsi(df["close"], 14).iloc[300]
    b = F.rsi(df["close"].iloc[:301], 14).iloc[-1]
    assert a == pytest.approx(b, nan_ok=True)


def test_no_lookahead_atr():
    df = make_mt5_df(500)
    a = F.atr(df, 14).iloc[300]
    b = F.atr(df.iloc[:301], 14).iloc[-1]
    assert a == pytest.approx(b, nan_ok=True)


def test_no_lookahead_vwma():
    df = make_mt5_df(500)
    a = F.vwma(df["close"], df["volume"], 20).iloc[300]
    b = F.vwma(df["close"].iloc[:301], df["volume"].iloc[:301], 20).iloc[-1]
    assert a == pytest.approx(b, nan_ok=True)


def test_vwma_of_rsi_no_lookahead():
    """Regression test for the centered-convolve bug in scalping_rsi_vwma.py."""
    df = make_mt5_df(500)
    rsi = F.rsi(df["close"], 14)
    a = F.vwma_of_series(rsi, df["volume"], 20).iloc[300]
    rsi_short = F.rsi(df["close"].iloc[:301], 14)
    b = F.vwma_of_series(rsi_short, df["volume"].iloc[:301], 20).iloc[-1]
    assert a == pytest.approx(b, nan_ok=True)


def test_enrich_does_not_mutate_input():
    df = make_mt5_df(300)
    before = df.copy()
    _ = F.enrich(df, {"atr_period": 14})
    pd.testing.assert_frame_equal(df, before)


def test_enrich_columns():
    df = make_mt5_df(500)
    out = F.enrich(df, {"atr_period": 14, "rsi_period": 14, "vwma_period": 20, "sma_200": 200})
    for col in ["atr", "rsi", "vwma", "sma200", "sma12", "macd", "stoch_k", "realized_vol", "vol_pct", "volume_z"]:
        assert col in out.columns
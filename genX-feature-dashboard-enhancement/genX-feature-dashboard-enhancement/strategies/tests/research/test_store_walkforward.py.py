import numpy as np
import pandas as pd
import pytest

from strategies.research.mt5_loader import normalize_mt5_df
from strategies.research.store import FeatureStore
from strategies.research.walkforward import WalkForward


def make_df(n=2000, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-05-23 04:38:00", periods=n, freq="min")
    close = 104_200 + np.cumsum(rng.normal(0, 20, n))
    high = close + rng.uniform(0, 5, n)
    low = close - rng.uniform(0, 5, n)
    open_ = close + rng.normal(0, 2, n)
    volume = rng.uniform(10, 200, n)
    df = pd.DataFrame({
        "Time": idx.strftime("%Y.%m.%d %H:%M:%S"),
        "Open": open_, "High": high, "Low": low, "Close": close, "Volume": volume,
    })
    return normalize_mt5_df(df)


def test_store_deterministic_hash(tmp_path):
    df = make_df(500)
    s1 = FeatureStore(root=tmp_path)
    s2 = FeatureStore(root=tmp_path)
    cfg = {"atr_period": 14, "rsi_period": 14}
    assert s1.config_hash(cfg) == s2.config_hash(cfg)
    assert s1.config_hash(cfg) != s1.config_hash({"atr_period": 15})


def test_store_roundtrip(tmp_path):
    df = make_df(500)
    store = FeatureStore(root=tmp_path)
    cfg = {"atr_period": 14, "rsi_period": 14, "vwma_period": 20, "sma_200": 200}
    feat = store.get_or_build("BTCUSD", "M1", df, cfg)
    assert "atr" in feat.columns
    loaded = store.get_or_build("BTCUSD", "M1", df, cfg)  # cache hit
    pd.testing.assert_frame_equal(feat, loaded)
    meta = store.meta("BTCUSD", "M1", cfg)
    assert meta["rows"] == len(feat)


def test_walkforward_no_overlap():
    df = make_df(2000)
    wf = WalkForward(n_splits=3, train=1000, val=250, test=250, embargo=20)
    for s in wf.split(df):
        assert s.train_end <= s.val_start
        assert s.val_end <= s.test_start
        assert s.val_start == s.train_end + 20
        assert s.test_start == s.val_end + 20


def test_walkforward_not_enough_data():
    df = make_df(100)
    wf = WalkForward(n_splits=3, train=1000, val=250, test=250, embargo=20)
    with pytest.raises(ValueError):
        list(wf.split(df))
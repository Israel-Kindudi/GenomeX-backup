"""
feature_pipeline.py — 40+ features from 7 families at signal time.
"""
import numpy as np
import pandas as pd
from typing import Dict


class FeaturePipeline:
    """Precomputes indicators, extracts features per signal."""

    STRATEGY_FAMILIES = {
        "mean_reversion": [
            "rsi_bollinger_reversion", "cci_bollinger_reversion",
            "rsi_divergence_reversion", "vwap_reversion", "keltner_reversion",
            "stochastic_extreme_reversion", "zscore_reversion", "pairs_trading",
        ],
        "trend": [
            "adx_trend", "ema_ribbon_trend", "macd_histogram_trend",
            "parabolic_sar_trend", "htf_trend", "trend_pullback_continuation",
            "vwma_crossover_trend", "pmax_nsm_trend", "aroon_rsi_trend",
            "qqe_bollinger_trend", "smma_crossover_trend", "pmax_rsi_trend",
            "kalman_trend",
        ],
        "breakout": [
            "donchian_breakout", "orb_breakout", "atr_channel_breakout",
            "volatility_contraction_breakout", "momentum_rotation",
        ],
        "scalping": [
            "vwma_rsi_scalp", "hull_stoch_scalp", "sm_crossover_scalp",
            "rsi_bb_scalp",
        ],
        "volume": [
            "volume_weighted_momentum", "obv_divergence",
            "volume_climax_reversal", "volume_profile_break",
        ],
        "statistical": [
            "hurst_regime_switch", "weltrade_logou_halflife",
            "weltrade_hurst_deviation", "weltrade_realized_implied_gap",
            "weltrade_moment_matrix", "weltrade_cross_ratio",
            "weltrade_gbm_kelly", "weltrade_serial_corr_cascade",
        ],
        "hybrid": [
            "triple_confirmation", "adaptive_parameter",
            "signal_voting_ensemble",
        ],
        "vix": [
            "markov_regime_transition", "variance_risk_premium_matrix",
            "term_structure_carry", "vol_of_vol_cascade",
            "bayesian_vol_regime", "volatility_contagion_pca",
            "jump_diffusion_vol_regime",
        ],
    }

    def __init__(self, df: pd.DataFrame):
        self.df = df.copy()
        self._precompute()

    def _precompute(self):
        from quant_strategies.indicators.trend import ema, sma, vwma
        from quant_strategies.indicators.momentum import rsi, macd, stochastic, cci
        from quant_strategies.indicators.volatility import atr, bollinger_bands

        df = self.df
        c, h, l, v = df["close"], df["high"], df["low"], df["volume"]

        df["ema_20"] = ema(c, 20)
        df["ema_50"] = ema(c, 50)
        df["ema_200"] = ema(c, 200)
        df["sma_20"] = sma(c, 20)
        df["sma_200"] = sma(c, 200)
        df["vwma_20"] = vwma(c, v, 20)

        df["rsi_14"] = rsi(c, 14)
        df["rsi_7"] = rsi(c, 7)
        m_line, m_sig, m_hist = macd(c)
        df["macd_line"] = m_line
        df["macd_signal"] = m_sig
        df["macd_hist"] = m_hist
        df["stoch_k"], df["stoch_d"] = stochastic(h, l, c)
        df["cci_20"] = cci(h, l, c, 20)

        df["atr_14"] = atr(h, l, c, 14)
        df["atr_pct"] = df["atr_14"] / c
        bb_u, bb_m, bb_l, bb_w = bollinger_bands(c, 20, 2.0)
        df["bb_upper"] = bb_u
        df["bb_middle"] = bb_m
        df["bb_lower"] = bb_l
        df["bb_width"] = bb_w
        df["bb_position"] = (c - bb_l) / (bb_u - bb_l).replace(0, np.nan)

        df["ret_1"] = c.pct_change(1)
        df["ret_5"] = c.pct_change(5)
        df["ret_20"] = c.pct_change(20)
        df["vol_20"] = df["ret_1"].rolling(20).std()
        df["vol_ratio"] = df["vol_20"] / df["vol_20"].rolling(100).mean()
        df["vol_sma_20"] = v.rolling(20).mean()
        df["volume_z"] = (v - df["vol_sma_20"]) / v.rolling(20).std().replace(0, np.nan)

        self.df = df

    def _family(self, strategy_name: str) -> str:
        clean = strategy_name.replace("quantX: ", "")
        for family, strategies in self.STRATEGY_FAMILIES.items():
            if clean in strategies:
                return family
        return "unknown"

    def extract(self, timestamp, strategy_name, direction) -> Dict:
        i = self.df.index.get_loc(timestamp)
        row = self.df.iloc[i]
        window_60 = self.df.iloc[max(0, i - 60):i + 1]
        window_200 = self.df.iloc[max(0, i - 200):i + 1]

        f = {}
        f["family_" + self._family(strategy_name)] = 1
        f["direction"] = direction

        f["rsi_14"] = row["rsi_14"]
        f["rsi_7"] = row["rsi_7"]
        f["macd_hist"] = row["macd_hist"]
        f["stoch_k"] = row["stoch_k"]
        f["stoch_d"] = row["stoch_d"]
        f["cci_20"] = row["cci_20"]

        f["px_vs_ema20"] = (row["close"] - row["ema_20"]) / row["ema_20"]
        f["px_vs_ema50"] = (row["close"] - row["ema_50"]) / row["ema_50"]
        f["px_vs_ema200"] = (row["close"] - row["ema_200"]) / row["ema_200"]
        f["ema20_vs_ema50"] = (row["ema_20"] - row["ema_50"]) / row["ema_50"]
        f["ema50_vs_ema200"] = (row["ema_50"] - row["ema_200"]) / row["ema_200"]

        f["atr_pct"] = row["atr_pct"]
        f["bb_width"] = row["bb_width"]
        f["bb_position"] = row["bb_position"]
        f["vol_20"] = row["vol_20"]
        f["vol_ratio"] = row["vol_ratio"]

        if len(window_200) > 20:
            f["vol_percentile"] = float((window_200["vol_20"] < row["vol_20"]).mean())
            f["atr_percentile"] = float((window_200["atr_pct"] < row["atr_pct"]).mean())
        else:
            f["vol_percentile"] = 0.5
            f["atr_percentile"] = 0.5

        if len(window_60) > 20:
            price_change = abs(window_60["close"].iloc[-1] - window_60["close"].iloc[0])
            path_length = window_60["close"].diff().abs().sum()
            f["efficiency_60"] = float(price_change / path_length) if path_length > 0 else 0.0
        else:
            f["efficiency_60"] = 0.5

        if len(window_60) > 20:
            rets = window_60["ret_1"].dropna()
            f["autocorr_1"] = float(rets.autocorr(1)) if len(rets) > 5 else 0.0
        else:
            f["autocorr_1"] = 0.0

        if len(window_200) > 50:
            rets = window_200["ret_1"].dropna()
            if len(rets) > 20 and rets.var() > 0:
                vr = rets.rolling(5).sum().var() / (5 * rets.var())
                f["variance_ratio"] = float(vr) if not pd.isna(vr) else 1.0
            else:
                f["variance_ratio"] = 1.0
        else:
            f["variance_ratio"] = 1.0

        ts = timestamp
        f["hour_sin"] = np.sin(2 * np.pi * ts.hour / 24)
        f["hour_cos"] = np.cos(2 * np.pi * ts.hour / 24)
        f["dow_sin"] = np.sin(2 * np.pi * ts.dayofweek / 7)
        f["dow_cos"] = np.cos(2 * np.pi * ts.dayofweek / 7)
        f["is_weekend"] = int(ts.dayofweek >= 5)

        f["ret_1"] = row["ret_1"]
        f["ret_5"] = row["ret_5"]
        f["ret_20"] = row["ret_20"]
        f["volume_z"] = row["volume_z"]

        return f
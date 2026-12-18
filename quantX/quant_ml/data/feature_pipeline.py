# quant_ml/data/feature_pipeline.py
import pandas as pd
import numpy as np
from typing import Dict, List
from quant_strategies.indicators.trend import ema, sma, vwma, hma
from quant_strategies.indicators.momentum import rsi, macd, stochastic, cci
from quant_strategies.indicators.volatility import atr, bollinger_bands


class FeaturePipeline:
    """
    Computes features at each signal timestamp.
    Features are grouped into 5 families; ML models learn which matter.
    """
    
    STRATEGY_FAMILIES = {
        'mean_reversion': [
            'rsi_bollinger_reversion', 'cci_bollinger_reversion',
            'rsi_divergence_reversion', 'bollinger_squeeze_breakout',
            'vwap_reversion', 'keltner_reversion', 'stochastic_extreme_reversion',
            'zscore_reversion', 'pairs_trading',
        ],
        'trend': [
            'adx_trend', 'ema_ribbon_trend', 'macd_histogram_trend',
            'parabolic_sar_trend', 'htf_trend', 'trend_pullback_continuation',
            'vwma_crossover_trend', 'pmax_nsm_trend', 'aroon_rsi_trend',
            'qqe_bollinger_trend', 'smma_crossover_trend', 'pmax_rsi_trend',
            'kalman_trend',
        ],
        'breakout': [
            'donchian_breakout', 'orb_breakout',
            'volatility_contraction_breakout', 'atr_channel_breakout',
            'bollinger_squeeze_breakout',
        ],
        'volume': [
            'volume_weighted_momentum', 'obv_divergence',
            'volume_climax_reversal', 'volume_profile_break',
        ],
        'volatility_index': [
            'markov_regime_transition', 'variance_risk_premium_matrix',
            'term_structure_carry', 'vol_of_vol_cascade',
            'bayesian_vol_regime', 'volatility_contagion_pca',
            'jump_diffusion_vol_regime',
        ],
        'synthetic_vol': [
            'weltrade_logou_halflife', 'weltrade_realized_implied_gap',
            'weltrade_moment_matrix', 'weltrade_hurst_deviation',
            'weltrade_cross_ratio', 'weltrade_gbm_kelly',
            'weltrade_serial_corr_cascade',
        ],
    }
    
    def __init__(self, df: pd.DataFrame):
        """Pre-compute all technical indicators once."""
        self.df = df.copy()
        self._precompute_indicators()
    
    def _precompute_indicators(self):
        df = self.df
        c, h, l, v = df['close'], df['high'], df['low'], df['volume']
        
        # Trend
        df['ema_20'] = ema(c, 20)
        df['ema_50'] = ema(c, 50)
        df['ema_200'] = ema(c, 200)
        df['sma_20'] = sma(c, 20)
        df['sma_200'] = sma(c, 200)
        df['vwma_20'] = vwma(c, v, 20)
        
        # Momentum
        df['rsi_14'] = rsi(c, 14)
        df['rsi_7'] = rsi(c, 7)
        macd_line, macd_sig, macd_hist = macd(c)
        df['macd_line'] = macd_line
        df['macd_signal'] = macd_sig
        df['macd_hist'] = macd_hist
        df['stoch_k'], df['stoch_d'] = stochastic(h, l, c)
        df['cci_20'] = cci(h, l, c, 20)
        
        # Volatility
        df['atr_14'] = atr(h, l, c, 14)
        df['atr_pct'] = df['atr_14'] / c
        bb_u, bb_m, bb_l, bb_w = bollinger_bands(c, 20, 2.0)
        df['bb_upper'] = bb_u
        df['bb_middle'] = bb_m
        df['bb_lower'] = bb_l
        df['bb_width'] = bb_w
        df['bb_position'] = (c - bb_l) / (bb_u - bb_l).replace(0, np.nan)
        
        # Returns / volatility
        df['ret_1'] = c.pct_change(1)
        df['ret_5'] = c.pct_change(5)
        df['ret_20'] = c.pct_change(20)
        df['vol_20'] = df['ret_1'].rolling(20).std()
        df['vol_ratio'] = df['vol_20'] / df['vol_20'].rolling(100).mean()
        
        # Volume
        df['vol_sma_20'] = v.rolling(20).mean()
        df['volume_z'] = (v - df['vol_sma_20']) / v.rolling(20).std().replace(0, np.nan)
    
    def extract(self, timestamp: pd.Timestamp, strategy_name: str, direction: int) -> Dict:
        """Compute the feature vector at signal time."""
        i = self.df.index.get_loc(timestamp)
        row = self.df.iloc[i]
        window_60 = self.df.iloc[max(0, i-60):i+1]
        window_200 = self.df.iloc[max(0, i-200):i+1]
        
        feats = {}
        
        # ============ FAMILY 1: SIGNAL CONTEXT ============
        family = self._strategy_family(strategy_name)
        feats['family_' + family] = 1
        feats['direction'] = direction
        
        # ============ FAMILY 2: MICROSTRUCTURE ============
        feats['rsi_14'] = row['rsi_14']
        feats['rsi_7'] = row['rsi_7']
        feats['macd_hist'] = row['macd_hist']
        feats['stoch_k'] = row['stoch_k']
        feats['stoch_d'] = row['stoch_d']
        feats['cci_20'] = row['cci_20']
        
        # ============ FAMILY 3: TREND CONTEXT ============
        feats['px_vs_ema20'] = (row['close'] - row['ema_20']) / row['ema_20']
        feats['px_vs_ema50'] = (row['close'] - row['ema_50']) / row['ema_50']
        feats['px_vs_ema200'] = (row['close'] - row['ema_200']) / row['ema_200']
        feats['ema20_vs_ema50'] = (row['ema_20'] - row['ema_50']) / row['ema_50']
        feats['ema50_vs_ema200'] = (row['ema_50'] - row['ema_200']) / row['ema_200']
        
        # ============ FAMILY 4: VOLATILITY CONTEXT ============
        feats['atr_pct'] = row['atr_pct']
        feats['bb_width'] = row['bb_width']
        feats['bb_position'] = row['bb_position']
        feats['vol_20'] = row['vol_20']
        feats['vol_ratio'] = row['vol_ratio']
        
        # Volatility percentile within recent history
        if len(window_200) > 20:
            feats['vol_percentile'] = (window_200['vol_20'] < row['vol_20']).mean()
            feats['atr_percentile'] = (window_200['atr_pct'] < row['atr_pct']).mean()
        else:
            feats['vol_percentile'] = 0.5
            feats['atr_percentile'] = 0.5
        
        # ============ FAMILY 5: REGIME (multi-timeframe) ============
        # Short-term efficiency ratio (trending vs choppy)
        if len(window_60) > 20:
            price_change = abs(window_60['close'].iloc[-1] - window_60['close'].iloc[0])
            path_length = window_60['close'].diff().abs().sum()
            feats['efficiency_60'] = price_change / path_length if path_length > 0 else 0
        else:
            feats['efficiency_60'] = 0.5
        
        # Autocorrelation of returns (mean-reversion signature)
        if len(window_60) > 20:
            rets = window_60['ret_1'].dropna()
            feats['autocorr_1'] = rets.autocorr(1) if len(rets) > 5 else 0
        else:
            feats['autocorr_1'] = 0
        
        # Hurst proxy (variance ratio)
        if len(window_200) > 50:
            rets = window_200['ret_1'].dropna()
            if len(rets) > 20:
                vr = rets.rolling(5).sum().var() / (5 * rets.var()) if rets.var() > 0 else 1
                feats['variance_ratio'] = vr
            else:
                feats['variance_ratio'] = 1
        else:
            feats['variance_ratio'] = 1
        
        # ============ FAMILY 6: TIME / SESSION ============
        feats['hour_sin'] = np.sin(2 * np.pi * timestamp.hour / 24)
        feats['hour_cos'] = np.cos(2 * np.pi * timestamp.hour / 24)
        feats['dow_sin'] = np.sin(2 * np.pi * timestamp.dayofweek / 7)
        feats['dow_cos'] = np.cos(2 * np.pi * timestamp.dayofweek / 7)
        feats['is_weekend'] = int(timestamp.dayofweek >= 5)
        
        # ============ FAMILY 7: MOMENTUM / MEAN REVERSION ============
        feats['ret_1'] = row['ret_1']
        feats['ret_5'] = row['ret_5']
        feats['ret_20'] = row['ret_20']
        feats['volume_z'] = row['volume_z']
        
        return feats
    
    def _strategy_family(self, strategy_name: str) -> str:
        for family, strategies in self.STRATEGY_FAMILIES.items():
            if strategy_name in strategies:
                return family
        return 'unknown'
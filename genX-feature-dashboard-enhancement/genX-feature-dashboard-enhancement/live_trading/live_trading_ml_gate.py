#!/usr/bin/env python
"""
Live Trading Engine — Full MT5 integration with:
- Session persistence
- Periodic position sync with history-based PnL recovery
- JSONL streaming for equity and trade events
- DNA logging (per-symbol instantiation)
- Robust closing via enhanced connector
- Multi-terminal support
- Optimized parameter loading
- Breakeven + profit lock stop management
- Live market regime detection + session classification
- Hierarchical regime × session × symbol blocklist
- Optional size multiplier (hierarchical probability matrix, single-shot)
- Optional Fourrier LabX gate (predicts regime_up_next_5)
- Multi-timeframe support (per-strategy timeframe registry)
- Directional position tracking (long/short aware exits)
- Pending flip queue (close-then-open on direction reversal)

PATCH (2026-10-11) — Part 1/4:
  - Added STRATEGY_TIMEFRAMES registry (placeholder values; will be
    overridden by optimized_strategies/timeframe_matrix.json when present).
  - Added STRATEGY_TIMEFRAMES_PATH constant.
  - Added DEFAULT_TIMEFRAME fallback ("M5").
  - Added _TIMEFRAME_WARNED set to warn-once per unknown strategy.
  - Added mt5.TIMEFRAME_* name allowlist used by _resolve_timeframe.
"""

import os
import sys
import time
import json
import glob
import pandas as pd
import numpy as np
from datetime import datetime
import MetaTrader5 as mt5
import warnings
from typing import Optional

warnings.filterwarnings("ignore")

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from strategies import (
    ScalpingStrategyRSI_VWMA,
    TrendFollowingStrategy,
    ScalpingStrategy,
    TrendFollowingADX,
    ScalpingStrategyDMI_MACD,
    ScalpingStrategyBB_MACD_TM,
    ScalpingStrategyHMA_Stoch,
    TrendStrategyVWMA_SOTT,
    TrendStrategyPMax_NSM,
    TrendStrategyAroonRSI_SMA,
)
from config import INITIAL_CAPITAL, RISK_PER_TRADE, ALL_SYMBOLS
from mt5_connection_multi_terminal_v1 import MT5Connection, GENX_TO_MT5_MAP
from dna.analyzer import DNAAnalyzer
from mining.market_regime_detector_live import LiveRegimeDetector, Regime


# ============================================================================
# FOURRIER LABX PREDICTOR (optional import)
# ============================================================================
try:
    import sys as _sys
    _LABX_PATH = r"C:\Users\PC\GenomeX\LabX\Fourrier"
    if _LABX_PATH not in _sys.path:
        _sys.path.insert(0, _LABX_PATH)
    from predictor import FourrierPredictor as _FourrierPredictor
    _FOURRIER_IMPORT_OK = True
    _FOURRIER_IMPORT_ERROR = None
except Exception as _e:
    _FOURRIER_IMPORT_OK = False
    _FourrierPredictor = None
    _FOURRIER_IMPORT_ERROR = str(_e)


# ============================================================================
# MULTI-TIMEFRAME REGISTRY  (PATCH P1)
# ----------------------------------------------------------------------------
# Maps strategy name → timeframe string. Timeframe strings must correspond
# to mt5.TIMEFRAME_<NAME> constants (M1, M5, M15, M30, H1, H4, D1, W1, MN1).
#
# Resolution order at engine startup:
#   1. STRATEGY_TIMEFRAMES_PATH (JSON) if it exists — takes precedence.
#   2. This hardcoded dict — placeholder values, will be replaced by a
#      derived matrix after the TF-optimization research task runs.
#   3. DEFAULT_TIMEFRAME for anything unmapped — logs a warning ONCE.
#
# The JSON file, when it exists, must be a flat mapping:
#   {"Strategy Name (default)": "M5", "Strategy Name (tuned)": "M15", ...}
# ============================================================================
STRATEGY_TIMEFRAMES_PATH = "optimized_strategies/timeframe_matrix.json"

DEFAULT_TIMEFRAME = "M5"

STRATEGY_TIMEFRAMES = {
    # ---- Scalping family ----
    "Scalping RSI+VWMA (default)":      "M5",
    "Scalping RSI+VWMA (tuned)":        "M15",
    "Scalping (default)":               "M5",
    "Scalping DMI+MACD (default)":      "M5",
    "Scalping DMI+MACD (tuned)":        "M30",
    "Scalping BB+MACD+TM (default)":    "M5",
    "Scalping BB+MACD+TM (tuned)":      "M5",
    "Scalping HMA+Stoch (default)":     "M1",
    "Scalping HMA+Stoch (tuned)":       "M5",
    "Scalping VWAP+StochRSI (default)": "M5",
    "Scalping VWAP+StochRSI (tuned)":   "M5",

    # ---- Trend family ----
    "Trend Following (default)":        "H1",
    "Trend Following (tuned)":          "H1",
    "Trend Following ADX (default)":    "H1",
    "Trend Following ADX (tuned)":      "H4",
    "Trend VWMA+SOTT (default)":        "H1",
    "Trend VWMA+SOTT (tuned)":          "H1",
    "Trend PMax+NSM (default)":         "H1",
    "Trend PMax+NSM (tuned)":           "H1",
    "Trend Aroon+RSI+SMA (default)":    "H1",
    "Trend Aroon+RSI+SMA (tuned)":      "H1",
}

# Valid mt5 timeframe names. Used to reject typos in config / JSON.
_VALID_TIMEFRAMES = {
    "M1", "M2", "M3", "M4", "M5", "M6", "M10", "M12", "M15", "M20", "M30",
    "H1", "H2", "H3", "H4", "H6", "H8", "H12",
    "D1", "W1", "MN1",
}

# Warn-once registry for unknown strategies (populated at engine init).
_TIMEFRAME_WARNED = set()


def _load_timeframe_override(path: str) -> dict:
    """
    Load optimized_strategies/timeframe_matrix.json if it exists.
    Returns {} on any error (engine falls back to hardcoded dict).
    """
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}
        cleaned = {}
        for k, v in data.items():
            if isinstance(v, str) and v.upper() in _VALID_TIMEFRAMES:
                cleaned[k] = v.upper()
        return cleaned
    except Exception:
        return {}


# ============================================================================
# HIERARCHICAL BLOCKLIST
# ----------------------------------------------------------------------------
# Keys can be 2-, 3-, or 4-tuples:
#   (strategy, symbol)
#   (strategy, symbol, regime)
#   (strategy, symbol, regime, session)
#   (strategy, regime, session)       ← L1 (from earlier analysis)
#
# Lookup tries most specific first:
#   (strategy, symbol, regime, session)
#   (strategy, symbol, regime)
#   (strategy, symbol)
#   (strategy, regime, session)
# ============================================================================
BLOCKLIST = {
    # --- L1: strategy × regime × session (from the significance test) ---
    ("Scalping VWAP+StochRSI (default)", "STRONG_TREND_UP",   "LONDON"):     "Sharpe -0.553 (n=80, p<0.001)",
    ("Scalping VWAP+StochRSI (default)", "STRONG_TREND_UP",   "NY_OVERLAP"): "Sharpe -0.662 (n=31, p=0.001)",
    ("Scalping VWAP+StochRSI (default)", "STRONG_TREND_DOWN", "ASIAN"):      "Sharpe -0.379 (n=68, p=0.003)",
    ("Scalping VWAP+StochRSI (tuned)",   "STRONG_TREND_UP",   "ASIAN"):      "Sharpe -0.477 (n=43, p=0.003)",
    ("Scalping RSI+VWMA (tuned)",        "WEAK_TREND",        "DEAD_ZONE"):  "Sharpe -0.350 (n=54, p=0.013)",
    ("Scalping RSI+VWMA (tuned)",        "WEAK_TREND",        "ASIAN"):      "Sharpe -0.295 (n=74, p=0.013)",
    ("Scalping RSI+VWMA (tuned)",        "STRONG_TREND_UP",   "ASIAN"):      "Sharpe -0.378 (n=50, p=0.010)",
    ("Scalping DMI+MACD (tuned)",        "RANGING",           "NY_OVERLAP"): "Sharpe -0.431 (n=30, p=0.025)",
    ("Scalping DMI+MACD (default)",      "RANGING",           "NY_OVERLAP"): "Sharpe -0.370 (n=32, p=0.045)",
    ("Scalping VWAP+StochRSI (default)", "RANGING",           "LONDON"):     "Sharpe -0.186 (n=120, p=0.044)",

    # --- L2: strategy × symbol (blocks all regimes on that symbol) ---
    ("Scalping DMI+MACD (default)",      "TrendX 1200"):                     "Sharpe -0.302 (n=62, p=0.020)",
    ("Scalping DMI+MACD (default)",      "FlipX 1"):                         "Sharpe -0.304 (n=50, p=0.036)",
}


# ============================================================================
# STRATEGY CLASS MAPPING
# ============================================================================
STRATEGY_CLASS_MAP = {
    "Scalping RSI+VWMA (default)":     ScalpingStrategyRSI_VWMA,
    "Scalping RSI+VWMA (tuned)":       ScalpingStrategyRSI_VWMA,
    "Scalping (default)":              ScalpingStrategy,
    "Scalping DMI+MACD (default)":     ScalpingStrategyDMI_MACD,
    "Scalping DMI+MACD (tuned)":       ScalpingStrategyDMI_MACD,
    "Scalping BB+MACD+TM (default)":   ScalpingStrategyBB_MACD_TM,
    "Scalping BB+MACD+TM (tuned)":     ScalpingStrategyBB_MACD_TM,
    "Scalping HMA+Stoch (default)":    ScalpingStrategyHMA_Stoch,
    "Scalping HMA+Stoch (tuned)":      ScalpingStrategyHMA_Stoch,
    # DISABLED — VWAP+StochRSI: significant losses everywhere (but see gate override below)
    # "Scalping VWAP+StochRSI (default)": ScalpingStrategy,
    # "Scalping VWAP+StochRSI (tuned)":   ScalpingStrategy,
    "Trend Following (default)":       TrendFollowingStrategy,
    "Trend Following ADX (default)":   TrendFollowingADX,
    "Trend VWMA+SOTT (default)":       TrendStrategyVWMA_SOTT,
    "Trend VWMA+SOTT (tuned)":         TrendStrategyVWMA_SOTT,
    "Trend PMax+NSM (default)":        TrendStrategyPMax_NSM,
    "Trend PMax+NSM (tuned)":          TrendStrategyPMax_NSM,
    "Trend Aroon+RSI+SMA (default)":   TrendStrategyAroonRSI_SMA,
    "Trend Aroon+RSI+SMA (tuned)":     TrendStrategyAroonRSI_SMA,
}

DISABLED_STRATEGIES = {
    "Scalping VWAP+StochRSI (default)",
    "Scalping VWAP+StochRSI (tuned)",
}


# ============================================================================
# DEFAULT PARAMETERS
# ============================================================================
DEFAULT_PARAMS = {
    "Scalping RSI+VWMA (default)": {
        "rsi_period": 9, "vwma_period": 20, "sma_200": 200, "sma_12": 12, "atr_period": 14
    },
    "Scalping RSI+VWMA (tuned)": {
        "rsi_period": 7, "vwma_period": 15, "sma_200": 180, "sma_12": 10, "atr_period": 14
    },
    "Scalping (default)": {
        "lookback_bars": 10, "entry_threshold": 0.5, "stop_multiplier": 0.8,
        "take_profit_multiplier": 1.0, "max_hold_bars": 5, "min_profit_bp": 0.5, "atr_period": 14
    },
    "Scalping DMI+MACD (default)": {
        "dmi_period": 14, "stoch_k": 14, "stoch_d": 3,
        "macd_fast": 12, "macd_slow": 26, "macd_signal": 9,
        "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.0
    },
    "Scalping DMI+MACD (tuned)": {
        "dmi_period": 10, "stoch_k": 10, "stoch_d": 2,
        "macd_fast": 8, "macd_slow": 21, "macd_signal": 7,
        "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 1.8
    },
    "Scalping BB+MACD+TM (default)": {
        "macd_fast": 12, "macd_slow": 26, "macd_signal": 9,
        "bb_period": 20, "bb_std": 2.0, "tm_period": 20,
        "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.0
    },
    "Scalping BB+MACD+TM (tuned)": {
        "macd_fast": 10, "macd_slow": 21, "macd_signal": 7,
        "bb_period": 15, "bb_std": 1.8, "tm_period": 15,
        "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 1.8
    },
    "Scalping HMA+Stoch (default)": {
        "hma_period": 30, "stoch_k": 14, "stoch_d": 3, "stoch_smooth": 6,
        "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.0
    },
    "Scalping HMA+Stoch (tuned)": {
        "hma_period": 20, "stoch_k": 10, "stoch_d": 3, "stoch_smooth": 5,
        "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 1.8
    },
    "Trend Following (default)": {
        "lookback_bars": 20, "entry_threshold": 1.5, "stop_multiplier": 1.5,
        "take_profit_multiplier": 2.0, "max_trend_bars": 10, "min_trend_bars": 3, "atr_period": 14
    },
    "Trend Following ADX (default)": {
        "adx_period": 14, "ma_fast": 10, "ma_slow": 30,
        "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.5
    },
    "Trend VWMA+SOTT (default)": {
        "vwma_fast": 8, "vwma_slow": 30,
        "sott_k": 100, "sott_k_smooth": 10,
        "sott_ott_period": 2, "sott_ott_percent": 0.5,
        "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.5
    },
    "Trend VWMA+SOTT (tuned)": {
        "vwma_fast": 6, "vwma_slow": 25,
        "sott_k": 80, "sott_k_smooth": 8,
        "sott_ott_period": 2, "sott_ott_percent": 0.3,
        "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 2.0
    },
    "Trend PMax+NSM (default)": {
        "atr_length": 8, "atr_multiplier": 3.6, "ma_length": 10,
        "macd_fast": 12, "macd_slow": 26, "macd_signal": 9,
        "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.5
    },
    "Trend PMax+NSM (tuned)": {
        "atr_length": 6, "atr_multiplier": 3.0, "ma_length": 8,
        "macd_fast": 10, "macd_slow": 21, "macd_signal": 7,
        "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 2.0
    },
    "Trend Aroon+RSI+SMA (default)": {
        "aroon_period": 14, "rsi_period": 14, "sma_period": 10,
        "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.5
    },
    "Trend Aroon+RSI+SMA (tuned)": {
        "aroon_period": 10, "rsi_period": 10, "sma_period": 8,
        "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 2.0
    },
}


# ============================================================================
# SYMBOL VARIANTS
# ============================================================================
SYMBOL_VARIANTS = {
    "FX Vol 20": ["FX Vol 20", "Fx Vol 20"],
    "FX Vol 40": ["FX Vol 40", "Fx Vol 40"],
    "FX Vol 60": ["FX Vol 60", "Fx Vol 60"],
    "FX Vol 80": ["FX Vol 80", "Fx Vol 80"],
    "FX Vol 99": ["FX Vol 99", "Fx Vol 99"],
}
# ============================================================================
# HIERARCHICAL BLOCKLIST
# ----------------------------------------------------------------------------
# Keys can be 2-, 3-, or 4-tuples:
#   (strategy, symbol)
#   (strategy, symbol, regime)
#   (strategy, symbol, regime, session)
#   (strategy, regime, session)       ← L1 (from earlier analysis)
#
# Lookup tries most specific first:
#   (strategy, symbol, regime, session)
#   (strategy, symbol, regime)
#   (strategy, symbol)
#   (strategy, regime, session)
# ============================================================================
BLOCKLIST = {
    # --- L1: strategy × regime × session (from the significance test) ---
    ("Scalping VWAP+StochRSI (default)", "STRONG_TREND_UP",   "LONDON"):     "Sharpe -0.553 (n=80, p<0.001)",
    ("Scalping VWAP+StochRSI (default)", "STRONG_TREND_UP",   "NY_OVERLAP"): "Sharpe -0.662 (n=31, p=0.001)",
    ("Scalping VWAP+StochRSI (default)", "STRONG_TREND_DOWN", "ASIAN"):      "Sharpe -0.379 (n=68, p=0.003)",
    ("Scalping VWAP+StochRSI (tuned)",   "STRONG_TREND_UP",   "ASIAN"):      "Sharpe -0.477 (n=43, p=0.003)",
    ("Scalping RSI+VWMA (tuned)",        "WEAK_TREND",        "DEAD_ZONE"):  "Sharpe -0.350 (n=54, p=0.013)",
    ("Scalping RSI+VWMA (tuned)",        "WEAK_TREND",        "ASIAN"):      "Sharpe -0.295 (n=74, p=0.013)",
    ("Scalping RSI+VWMA (tuned)",        "STRONG_TREND_UP",   "ASIAN"):      "Sharpe -0.378 (n=50, p=0.010)",
    ("Scalping DMI+MACD (tuned)",        "RANGING",           "NY_OVERLAP"): "Sharpe -0.431 (n=30, p=0.025)",
    ("Scalping DMI+MACD (default)",      "RANGING",           "NY_OVERLAP"): "Sharpe -0.370 (n=32, p=0.045)",
    ("Scalping VWAP+StochRSI (default)", "RANGING",           "LONDON"):     "Sharpe -0.186 (n=120, p=0.044)",

    # --- L2: strategy × symbol (blocks all regimes on that symbol) ---
    ("Scalping DMI+MACD (default)",      "TrendX 1200"):                     "Sharpe -0.302 (n=62, p=0.020)",
    ("Scalping DMI+MACD (default)",      "FlipX 1"):                         "Sharpe -0.304 (n=50, p=0.036)",
}


# ============================================================================
# STRATEGY CLASS MAPPING
# ============================================================================
STRATEGY_CLASS_MAP = {
    "Scalping RSI+VWMA (default)":     ScalpingStrategyRSI_VWMA,
    "Scalping RSI+VWMA (tuned)":       ScalpingStrategyRSI_VWMA,
    "Scalping (default)":              ScalpingStrategy,
    "Scalping DMI+MACD (default)":     ScalpingStrategyDMI_MACD,
    "Scalping DMI+MACD (tuned)":       ScalpingStrategyDMI_MACD,
    "Scalping BB+MACD+TM (default)":   ScalpingStrategyBB_MACD_TM,
    "Scalping BB+MACD+TM (tuned)":     ScalpingStrategyBB_MACD_TM,
    "Scalping HMA+Stoch (default)":    ScalpingStrategyHMA_Stoch,
    "Scalping HMA+Stoch (tuned)":      ScalpingStrategyHMA_Stoch,
    # DISABLED — VWAP+StochRSI: significant losses everywhere (but see gate override below)
    # "Scalping VWAP+StochRSI (default)": ScalpingStrategy,
    # "Scalping VWAP+StochRSI (tuned)":   ScalpingStrategy,
    "Trend Following (default)":       TrendFollowingStrategy,
    "Trend Following ADX (default)":   TrendFollowingADX,
    "Trend VWMA+SOTT (default)":       TrendStrategyVWMA_SOTT,
    "Trend VWMA+SOTT (tuned)":         TrendStrategyVWMA_SOTT,
    "Trend PMax+NSM (default)":        TrendStrategyPMax_NSM,
    "Trend PMax+NSM (tuned)":          TrendStrategyPMax_NSM,
    "Trend Aroon+RSI+SMA (default)":   TrendStrategyAroonRSI_SMA,
    "Trend Aroon+RSI+SMA (tuned)":     TrendStrategyAroonRSI_SMA,
}

DISABLED_STRATEGIES = {
    "Scalping VWAP+StochRSI (default)",
    "Scalping VWAP+StochRSI (tuned)",
}


# ============================================================================
# DEFAULT PARAMETERS
# ============================================================================
DEFAULT_PARAMS = {
    "Scalping RSI+VWMA (default)": {
        "rsi_period": 9, "vwma_period": 20, "sma_200": 200, "sma_12": 12, "atr_period": 14
    },
    "Scalping RSI+VWMA (tuned)": {
        "rsi_period": 7, "vwma_period": 15, "sma_200": 180, "sma_12": 10, "atr_period": 14
    },
    "Scalping (default)": {
        "lookback_bars": 10, "entry_threshold": 0.5, "stop_multiplier": 0.8,
        "take_profit_multiplier": 1.0, "max_hold_bars": 5, "min_profit_bp": 0.5, "atr_period": 14
    },
    "Scalping DMI+MACD (default)": {
        "dmi_period": 14, "stoch_k": 14, "stoch_d": 3,
        "macd_fast": 12, "macd_slow": 26, "macd_signal": 9,
        "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.0
    },
    "Scalping DMI+MACD (tuned)": {
        "dmi_period": 10, "stoch_k": 10, "stoch_d": 2,
        "macd_fast": 8, "macd_slow": 21, "macd_signal": 7,
        "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 1.8
    },
    "Scalping BB+MACD+TM (default)": {
        "macd_fast": 12, "macd_slow": 26, "macd_signal": 9,
        "bb_period": 20, "bb_std": 2.0, "tm_period": 20,
        "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.0
    },
    "Scalping BB+MACD+TM (tuned)": {
        "macd_fast": 10, "macd_slow": 21, "macd_signal": 7,
        "bb_period": 15, "bb_std": 1.8, "tm_period": 15,
        "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 1.8
    },
    "Scalping HMA+Stoch (default)": {
        "hma_period": 30, "stoch_k": 14, "stoch_d": 3, "stoch_smooth": 6,
        "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.0
    },
    "Scalping HMA+Stoch (tuned)": {
        "hma_period": 20, "stoch_k": 10, "stoch_d": 3, "stoch_smooth": 5,
        "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 1.8
    },
    "Trend Following (default)": {
        "lookback_bars": 20, "entry_threshold": 1.5, "stop_multiplier": 1.5,
        "take_profit_multiplier": 2.0, "max_trend_bars": 10, "min_trend_bars": 3, "atr_period": 14
    },
    "Trend Following ADX (default)": {
        "adx_period": 14, "ma_fast": 10, "ma_slow": 30,
        "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.5
    },
    "Trend VWMA+SOTT (default)": {
        "vwma_fast": 8, "vwma_slow": 30,
        "sott_k": 100, "sott_k_smooth": 10,
        "sott_ott_period": 2, "sott_ott_percent": 0.5,
        "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.5
    },
    "Trend VWMA+SOTT (tuned)": {
        "vwma_fast": 6, "vwma_slow": 25,
        "sott_k": 80, "sott_k_smooth": 8,
        "sott_ott_period": 2, "sott_ott_percent": 0.3,
        "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 2.0
    },
    "Trend PMax+NSM (default)": {
        "atr_length": 8, "atr_multiplier": 3.6, "ma_length": 10,
        "macd_fast": 12, "macd_slow": 26, "macd_signal": 9,
        "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.5
    },
    "Trend PMax+NSM (tuned)": {
        "atr_length": 6, "atr_multiplier": 3.0, "ma_length": 8,
        "macd_fast": 10, "macd_slow": 21, "macd_signal": 7,
        "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 2.0
    },
    "Trend Aroon+RSI+SMA (default)": {
        "aroon_period": 14, "rsi_period": 14, "sma_period": 10,
        "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.5
    },
    "Trend Aroon+RSI+SMA (tuned)": {
        "aroon_period": 10, "rsi_period": 10, "sma_period": 8,
        "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 2.0
    },
}


# ============================================================================
# SYMBOL VARIANTS
# ============================================================================
SYMBOL_VARIANTS = {
    "FX Vol 20": ["FX Vol 20", "Fx Vol 20"],
    "FX Vol 40": ["FX Vol 40", "Fx Vol 40"],
    "FX Vol 60": ["FX Vol 60", "Fx Vol 60"],
    "FX Vol 80": ["FX Vol 80", "Fx Vol 80"],
    "FX Vol 99": ["FX Vol 99", "Fx Vol 99"],
}


# ============================================================================
# HIERARCHICAL PROBABILITY MATRIX LOADER
# ============================================================================
class RegimeProbabilityMatrix:
    """
    Reads a hierarchical probability matrix and resolves size multipliers
    by walking from most specific (L4) to coarsest (L1).
    """
    def __init__(self,
                 path: str = "mining_results/regime_probability_matrix.json",
                 max_cap: float = 1.5):
        self.path = path
        self.max_cap = max_cap
        self.levels = {}
        self.lookup_order = []
        self.generated_at = None
        self._loaded = False

    def load(self) -> bool:
        if not os.path.exists(self.path):
            return False
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.levels = data.get("levels", {})
            self.lookup_order = data.get("lookup_order", [])
            self.generated_at = data.get("generated_at")
            self._loaded = True
            return True
        except Exception:
            return False

    @staticmethod
    def _key(level: str, strategy: str, symbol: str,
             regime: str, session: str) -> str:
        if level == "L4_strategy_symbol_regime_session":
            return "||".join([strategy, symbol, regime, session])
        if level == "L3_strategy_symbol_regime":
            return "||".join([strategy, symbol, regime])
        if level == "L2_strategy_symbol":
            return "||".join([strategy, symbol])
        if level == "L1_strategy_regime_session":
            return "||".join([strategy, regime, session])
        return ""

    def get_multiplier(self, strategy: str, symbol: str,
                       regime: str, session: str):
        if not self._loaded:
            return 1.0, "default"

        for level in self.lookup_order:
            level_data = self.levels.get(level, {})
            cells = level_data.get("cells", {})
            key = self._key(level, strategy, symbol, regime, session)
            cell = cells.get(key)
            if not cell:
                continue
            m = float(cell.get("multiplier", 1.0))
            if m < 1.0:
                m = 1.0
            if m > self.max_cap:
                m = self.max_cap
            return m, level

        return 1.0, "default"


# ============================================================================
# BLOCKLIST LOOKUP (hierarchical)
# ============================================================================
def is_blocked(strategy: str, symbol: str, regime: str, session: str):
    candidates = [
        (strategy, symbol, regime, session),
        (strategy, symbol, regime),
        (strategy, symbol),
        (strategy, regime, session),
    ]
    for key in candidates:
        if key in BLOCKLIST:
            return True, BLOCKLIST[key], key
    return False, None, None


# ============================================================================
# LOAD STRATEGIES FROM BACKTEST
# ============================================================================
def load_strategies_from_backtest():
    csv_files = glob.glob("backtest_full_summary.csv")
    if not csv_files:
        csv_files = glob.glob("backtest_comparison.csv")
    if not csv_files:
        print("⚠️ No backtest summary found. Using default strategies.")
        return ["Scalping DMI+MACD (default)", "Scalping DMI+MACD (tuned)", "Scalping HMA+Stoch (tuned)"]

    df = pd.read_csv(csv_files[0])
    df.columns = df.columns.str.strip()

    if "Total PnL" in df.columns and "Trades" in df.columns:
        df["Total PnL"] = pd.to_numeric(df["Total PnL"], errors="coerce")
        df["Trades"] = pd.to_numeric(df["Trades"], errors="coerce")
        grouped = df.groupby("Strategy").agg(
            {"Total PnL": "sum", "Trades": "sum"}
        ).reset_index()
        valid = grouped[(grouped["Total PnL"] > 0) & (grouped["Trades"] > 5)]
        strategies = [
            s for s in valid["Strategy"].tolist()
            if s not in DISABLED_STRATEGIES and s in STRATEGY_CLASS_MAP
        ]
        if strategies:
            print(f"✅ Loaded {len(strategies)} strategies from backtest summary")
            return strategies

    return ["Scalping DMI+MACD (default)", "Scalping DMI+MACD (tuned)", "Scalping HMA+Stoch (tuned)"]


# ============================================================================
# LIVE TRADING ENGINE
# ============================================================================
class LiveTradingEngine:
    def __init__(self, symbols=None, max_total_positions=7, max_positions_per_strategy=3,
                 strategy_list=None, use_optimized=False, demo_mode=True, verbose=True,
                 risk_per_trade=1.0, terminal_path: Optional[str] = None,
                 breakeven_trigger: float = 0.0, profit_lock_fraction: float = 0.5,
                 use_regime_detection: bool = True,
                 enable_stacking: bool = False, max_size_multiplier: float = 1.5,
                 use_fourrier_gate: bool = False,
                 fourrier_symbols=None,
                 fourrier_buy_threshold: float = 0.5,
                 fourrier_sell_threshold: float = 0.5):
        self.symbols = symbols or ALL_SYMBOLS
        self.max_total_positions = max_total_positions
        self.max_positions_per_strategy = max_positions_per_strategy
        self.use_optimized = use_optimized
        self.demo_mode = demo_mode
        self.verbose = verbose
        self.risk_per_trade = risk_per_trade / 100.0
        self.breakeven_trigger = breakeven_trigger
        self.profit_lock_fraction = profit_lock_fraction
        self.use_regime_detection = use_regime_detection
        self.enable_stacking = enable_stacking
        self.max_size_multiplier = max_size_multiplier

        # Filter strategy list against disabled / unmapped
        requested = strategy_list or load_strategies_from_backtest()
        self.strategy_list = [
            s for s in requested
            if s not in DISABLED_STRATEGIES and s in STRATEGY_CLASS_MAP
        ]
        if not self.strategy_list:
            self.strategy_list = ["Scalping DMI+MACD (default)"]

        self.position_count = 0
        self.strategy_positions = {s: 0 for s in self.strategy_list}
        self.performance = {
            s: {"trades": 0, "pnl": 0, "wins": 0, "losses": 0}
            for s in self.strategy_list
        }
        self.cycle_count = 0
        self.open_positions = {}

        self.session_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.session_dir = f"live_results/session_{self.session_id}"
        os.makedirs(self.session_dir, exist_ok=True)
        self.trade_log = []

        self.sync_interval = 10
        self.cycle_counter = 0

        self.conn = MT5Connection(terminal_path=terminal_path)
        self.symbol_dna_cache = {}

        self.regime_detector = LiveRegimeDetector()
        self.current_regime = None
        self.current_session = None
        self.regime_history = []

        self.prob_matrix = RegimeProbabilityMatrix(max_cap=max_size_multiplier)
        self._prob_matrix_loaded = False
        if self.enable_stacking:
            self._prob_matrix_loaded = self.prob_matrix.load()
            if self._prob_matrix_loaded:
                n_cells = sum(
                    len(lvl.get("cells", {}))
                    for lvl in self.prob_matrix.levels.values()
                )
                self._log(
                    f"📊 Probability matrix loaded: {n_cells} cells across "
                    f"{len(self.prob_matrix.levels)} levels"
                )
            else:
                self._log(
                    "⚠️ Stacking enabled but probability matrix not found — "
                    "multipliers default to 1.0", "WARNING"
                )

        # ---- Fourrier LabX gate ----
        self.use_fourrier_gate = use_fourrier_gate
        self.fourrier_symbols = set(fourrier_symbols or ["BreakX 1200"])
        self.fourrier_buy_threshold = fourrier_buy_threshold
        self.fourrier_sell_threshold = fourrier_sell_threshold
        self.fourrier = None
        self._fourrier_blocked_count = 0

        if self.use_fourrier_gate:
            if not _FOURRIER_IMPORT_OK:
                self._log(
                    f"⚠️ Fourrier gate requested but import failed: "
                    f"{_FOURRIER_IMPORT_ERROR}", "WARNING"
                )
                self.use_fourrier_gate = False
            else:
                try:
                    self.fourrier = _FourrierPredictor()
                    avail = set(self.fourrier.available_symbols())
                    covered = sorted(self.fourrier_symbols & avail)
                    missing = sorted(self.fourrier_symbols - avail)
                    self._log("✓ Fourrier predictor loaded.")
                    self._log(f"  Gate symbols: {covered}")
                    if missing:
                        self._log(
                            f"  ⚠️ No model for: {missing} (will be skipped)",
                            "WARNING",
                        )
                    if not covered:
                        self._log("⚠️ No gate symbols have models — gate disabled.", "WARNING")
                        self.use_fourrier_gate = False
                except Exception as e:
                    self._log(f"⚠️ Fourrier init failed: {e}", "WARNING")
                    self.use_fourrier_gate = False

    # ------------------------------------------------------------------------
    # LOGGING
    # ------------------------------------------------------------------------
    def _log(self, msg, level="INFO"):
        if self.verbose:
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [{level}] {msg}")

    def _log_event(self, event_type, data):
        event = {
            "timestamp": datetime.now().isoformat(),
            "type": event_type,
            "data": data,
        }
        events_file = os.path.join(self.session_dir, "events.jsonl")
        with open(events_file, "a") as f:
            f.write(json.dumps(event, default=str) + "\n")

    def _log_equity(self):
        if not self.is_mt5_ready():
            return
        balance = self.conn.get_account_balance()
        equity = self.conn.get_account_equity()
        self._log_event("equity", {
            "balance": balance,
            "equity": equity,
            "open_positions": self.position_count,
            "cycle": self.cycle_count,
        })

    # ------------------------------------------------------------------------
    # CONNECTION
    # ------------------------------------------------------------------------
    def connect_mt5(self):
        self._log("Connecting via MT5Connection...")
        success = self.conn.connect()
        if success:
            self._log("✅ MT5 connected successfully via connector.")
        else:
            self._log("❌ MT5 connection failed.", "ERROR")
        return success

    def disconnect_mt5(self):
        self.conn.disconnect()
        self._log("MT5 disconnected")

    def is_mt5_ready(self):
        return self.conn.is_connected()

    # ------------------------------------------------------------------------
    # HISTORY / SYNC
    # ------------------------------------------------------------------------
    def _get_closed_trade_details(self, ticket):
        try:
            deals = mt5.history_deals_get(position=ticket)
            if deals is not None and len(deals) > 0:
                deal = deals[-1]
                return {
                    "exit_price": deal.price,
                    "pnl": deal.profit,
                    "close_time": deal.time,
                }
            orders = mt5.history_orders_get(ticket=ticket)
            if orders is not None and len(orders) > 0:
                order = orders[-1]
                return {
                    "exit_price": order.price,
                    "pnl": order.profit,
                    "close_time": order.time_done,
                }
            return None
        except Exception as e:
            self._log(f"Error fetching history for ticket {ticket}: {e}", "ERROR")
            return None

    def _sync_open_positions(self):
        if not self.is_mt5_ready():
            self._log("MT5 not ready, cannot sync positions.", "WARNING")
            return

        self._log("Syncing open positions with MT5...")
        mt5_positions = self.conn.get_positions()
        mt5_tickets = set()
        mt5_pos_dict = {}
        for pos in mt5_positions:
            mt5_tickets.add(pos["ticket"])
            mt5_pos_dict[pos["ticket"]] = pos

        to_remove = []
        for key, local_pos in self.open_positions.items():
            ticket = local_pos.get("ticket")
            if ticket is not None and ticket not in mt5_tickets:
                self._log(
                    f"Position {ticket} ({local_pos['strategy']} on "
                    f"{local_pos['symbol']}) no longer in MT5."
                )
                history = self._get_closed_trade_details(ticket)
                if history is not None:
                    pnl = history.get("pnl", 0)
                    if pnl != 0:
                        self.performance[local_pos["strategy"]]["trades"] += 1
                        self.performance[local_pos["strategy"]]["pnl"] += pnl
                        if pnl > 0:
                            self.performance[local_pos["strategy"]]["wins"] += 1
                        else:
                            self.performance[local_pos["strategy"]]["losses"] += 1
                        self._log(f"📊 Recorded PnL from closed trade {ticket}: ${pnl:.2f}")
                    for trade in self.trade_log:
                        if trade.get("ticket") == ticket and trade.get("status") == "open":
                            trade["status"] = "closed"
                            trade["exit_price"] = history.get("exit_price")
                            trade["exit_time"] = datetime.fromtimestamp(
                                history.get("close_time", time.time())
                            ).isoformat()
                            trade["pnl"] = pnl
                            trade["close_reason"] = "external (SL/TP or manual)"
                            break
                else:
                    for trade in self.trade_log:
                        if trade.get("ticket") == ticket and trade.get("status") == "open":
                            trade["status"] = "stale"
                            trade["close_reason"] = "no history found"
                            break
                to_remove.append(key)

        for key in to_remove:
            self._remove_local_position(key, reason="stale")

        for ticket, pos in mt5_pos_dict.items():
            exists = any(
                local.get("ticket") == ticket
                for local in self.open_positions.values()
            )
            if exists:
                continue
            genx_sym = pos.get("symbol") or pos.get("mt5_symbol", "Unknown")
            comment = pos.get("comment", "")
            strategy_name = None
            if comment.startswith("SYNTHX_"):
                raw = comment[7:]
                for s in self.strategy_list:
                    clean_s = (s.replace(" ", "_").replace("(", "")
                                 .replace(")", "").replace("+", "").replace("-", ""))
                    if clean_s in raw or raw in clean_s:
                        strategy_name = s
                        break
            if not strategy_name:
                strategy_name = self.strategy_list[0] if self.strategy_list else "Unknown"
                self._log(
                    f"Could not determine strategy for position {ticket}, "
                    f"assigning to {strategy_name}"
                )

            key = (strategy_name, genx_sym)
            if key in self.open_positions:
                self.open_positions[key]["ticket"] = ticket
            else:
                self.open_positions[key] = {
                    "strategy": strategy_name,
                    "symbol": genx_sym,
                    "entry_price": pos["price_open"],
                    "sl": pos["sl"],
                    "tp": pos["tp"],
                    "lot": pos["volume"],
                    "entry_time": datetime.fromtimestamp(pos.get("time", time.time())),
                    "action": "BUY" if pos["type"] == mt5.ORDER_TYPE_BUY else "SELL",
                    "status": "open",
                    "ticket": ticket,
                    "regime": self.current_regime.name if self.current_regime else "UNKNOWN",
                    "session": self.current_session or "UNKNOWN",
                }
                self.position_count += 1
                self.strategy_positions[strategy_name] = (
                    self.strategy_positions.get(strategy_name, 0) + 1
                )
                self._log(
                    f"Added missing position {ticket} ({strategy_name} on "
                    f"{genx_sym}) from MT5 sync."
                )

        self._log(f"Sync complete. Local positions: {self.position_count}")

    def _remove_local_position(self, key, reason="stale"):
        if key not in self.open_positions:
            return
        pos = self.open_positions[key]
        ticket = pos.get("ticket")

        if ticket is not None:
            for trade in self.trade_log:
                if trade.get("ticket") == ticket and trade.get("status") == "open":
                    if reason == "stale":
                        trade["status"] = "stale"
                        trade["close_reason"] = "stale"
                        trade["exit_time"] = datetime.now().isoformat()
                        history = self._get_closed_trade_details(ticket)
                        if history is not None:
                            trade["pnl"] = history.get("pnl")
                            trade["exit_price"] = history.get("exit_price")
                            trade["close_reason"] = "external (SL/TP or manual)"
                            trade["status"] = "closed"
                    else:
                        trade["status"] = "closed"
                        trade["close_reason"] = reason
                        trade["exit_time"] = datetime.now().isoformat()
                    break

        self.position_count = max(0, self.position_count - 1)
        self.strategy_positions[pos["strategy"]] = max(
            0, self.strategy_positions.get(pos["strategy"], 0) - 1
        )
        self._log(
            f"🧹 Removed {reason} position {pos['strategy']} on "
            f"{pos['symbol']} from local tracking."
        )
        del self.open_positions[key]

    # ------------------------------------------------------------------------
    # SYMBOL RESOLUTION
    # ------------------------------------------------------------------------
    def _resolve_mt5_symbol(self, genx_name):
        mt5_sym = self.conn.resolve_genx_symbol(genx_name)
        if mt5_sym:
            return mt5_sym
        variants = SYMBOL_VARIANTS.get(genx_name, [genx_name])
        for v in variants:
            info = mt5.symbol_info(v)
            if info is not None:
                return v
        return None

    # ------------------------------------------------------------------------
    # OHLC / DNA
    # ------------------------------------------------------------------------
    def get_live_ohlc(self, symbol, bars=200):
        if not self.is_mt5_ready():
            return None
        mt5_sym = self._resolve_mt5_symbol(symbol)
        if not mt5_sym:
            return None
        df = self.conn.get_historical_data(mt5_sym, mt5.TIMEFRAME_M5, bars)
        if df.empty:
            return None
        df.rename(columns={
            "open": "Open", "high": "High",
            "low": "Low", "close": "Close",
        }, inplace=True)
        if "Date" in df.columns:
            df.set_index("Date", inplace=True)
        return df[["Open", "High", "Low", "Close"]]

    def _compute_dna_profile(self, symbol, df):
        if df is None or len(df) < 50:
            return None
        try:
            analyzer = DNAAnalyzer(df, symbol, mt5.TIMEFRAME_M5)
            if hasattr(analyzer, "context"):
                return analyzer.context
            if hasattr(analyzer, "profile"):
                return analyzer.profile
            if hasattr(analyzer, "get_profile"):
                return analyzer.get_profile()
            return None
        except Exception as e:
            self._log(f"Error computing DNA for {symbol}: {e}", "ERROR")
            return None

    # ------------------------------------------------------------------------
    # OPTIMIZED PARAMS
    # ------------------------------------------------------------------------
    def _load_optimized_params(self, strategy_name, symbol):
        opt_dir = "optimized_strategies"
        all_files = glob.glob(os.path.join(opt_dir, "*_final.json"))

        def sanitize(name):
            return (name.replace(" ", "_").replace("(", "").replace(")", "")
                        .replace("+", ""))

        target = sanitize(strategy_name)
        for f in all_files:
            basename = os.path.basename(f).replace("_final.json", "")
            parts = basename.rsplit("_", 1)
            if len(parts) != 2:
                continue
            file_strategy, file_symbol = parts[0], parts[1]
            if sanitize(file_strategy) == target and file_symbol == symbol:
                try:
                    with open(f, "r") as fh:
                        data = json.load(fh)
                        return data.get("best_params")
                except Exception:
                    return None
        return None

    # ------------------------------------------------------------------------
    # STRATEGY PARAMS / CLASS
    # ------------------------------------------------------------------------
    def get_strategy_params(self, strategy_name, symbol):
        params = None
        param_type = "default"

        if self.use_optimized:
            params = self._load_optimized_params(strategy_name, symbol)
            if params:
                self._log(f"🔧 Using OPTIMIZED parameters for {strategy_name} on {symbol}")
                param_type = "optimized"
            else:
                self._log(
                    f"⚠️ No optimized params for {strategy_name} on "
                    f"{symbol}, falling back."
                )

        if params is None:
            if strategy_name in DEFAULT_PARAMS:
                params = DEFAULT_PARAMS[strategy_name]
            else:
                for key, p in DEFAULT_PARAMS.items():
                    if key in strategy_name or strategy_name in key:
                        params = p
                        break
                if params is None:
                    base_name = strategy_name.split("(")[0].strip()
                    for key, p in DEFAULT_PARAMS.items():
                        if key.startswith(base_name) or base_name.startswith(key):
                            params = p
                            break

        if params is not None and self.current_regime is not None and self.use_regime_detection:
            adjusted = self.regime_detector.adjust_strategy_params(params, self.current_regime)
            if adjusted != params:
                self._log(f"🌊 Regime-adjusted params for {strategy_name} on {symbol}")
            params = adjusted

        return params, param_type

    def get_strategy_class(self, strategy_name):
        if strategy_name in STRATEGY_CLASS_MAP:
            return STRATEGY_CLASS_MAP[strategy_name]
        for key, cls in STRATEGY_CLASS_MAP.items():
            if key in strategy_name or strategy_name in key:
                return cls
        base_name = strategy_name.split("(")[0].strip()
        for key, cls in STRATEGY_CLASS_MAP.items():
            if key.startswith(base_name) or base_name.startswith(key):
                return cls
        return None

    # ------------------------------------------------------------------------
    # LOT CALCULATION (with size multiplier)
    # ------------------------------------------------------------------------
    def _calculate_lot(self, symbol, entry_price, stop_loss,
                        size_multiplier: float = 1.0):
        if entry_price is None or stop_loss is None:
            return 0.01
        if not self.is_mt5_ready():
            return 0.01
        used_symbol = self._resolve_mt5_symbol(symbol)
        if not used_symbol:
            return 0.01
        symbol_info = mt5.symbol_info(used_symbol)
        if symbol_info is None:
            return 0.01
        tick_value = symbol_info.trade_tick_value
        tick_size = symbol_info.trade_tick_size
        if tick_size == 0:
            return 0.01
        account = mt5.account_info()
        if account is None:
            return 0.01
        risk_amount = account.equity * self.risk_per_trade * size_multiplier
        sl_distance = abs(entry_price - stop_loss)
        ticks = sl_distance / tick_size
        if ticks == 0:
            return 0.01
        lot = risk_amount / (ticks * tick_value)
        lot_step = symbol_info.volume_step
        lot = round(lot / lot_step) * lot_step
        lot = max(symbol_info.volume_min, min(symbol_info.volume_max, lot))
        return round(lot, 2)

    # ------------------------------------------------------------------------
    # ORDER SEND / SL UPDATE
    # ------------------------------------------------------------------------
    def _send_mt5_order(self, symbol, action, lot, sl, tp, comment):
        if not self.is_mt5_ready():
            return False, "MT5 not ready", None
        if self.demo_mode:
            self._log(f"  [DEMO] {action} {lot} lots on {symbol} (SL: {sl}, TP: {tp})")
            return True, "Demo order accepted", None

        used_symbol = self._resolve_mt5_symbol(symbol)
        if not used_symbol:
            return False, f"Symbol {symbol} not found", None

        if action.upper() == "BUY":
            order_type = mt5.ORDER_TYPE_BUY
        elif action.upper() == "SELL":
            order_type = mt5.ORDER_TYPE_SELL
        else:
            return False, f"Invalid action: {action}", None

        result = self.conn.place_market_order(
            symbol=used_symbol,
            order_type=order_type,
            volume=lot,
            sl=sl,
            tp=tp,
            comment="GenX",
            filling_mode=mt5.ORDER_FILLING_FOK,
        )

        if result.get("success"):
            return True, f"Order placed: {result.get('order_id')}", result.get("order_id")
        return False, f"Order failed: {result.get('error', 'Unknown')}", None   
      
    def _update_stop_loss(self, ticket, new_sl):
        if self.demo_mode:
            self._log(f"[DEMO] Update SL for {ticket} to {new_sl}")
            return True
        if not self.is_mt5_ready():
            return False
        try:
            pos = mt5.positions_get(ticket=ticket)
            if not pos or len(pos) == 0:
                return False
            pos = pos[0]
            current_tp = pos.tp if pos.tp else 0
        except Exception:
            return False

        request = {
            "action": mt5.TRADE_ACTION_SLTP,
            "position": ticket,
            "sl": new_sl,
            "tp": current_tp,
            "magic": 123456,
        }
        try:
            result = mt5.order_send(request)
            if result is None:
                return False
            if result.retcode == mt5.TRADE_RETCODE_DONE:
                self._log(f"✅ Stop loss updated to {new_sl} for ticket {ticket}")
                return True
            self._log(
                f"Failed to update SL for {ticket}: {result.comment} "
                f"(code {result.retcode})", "ERROR"
            )
            return False
        except Exception as e:
            self._log(f"Exception updating SL: {e}", "ERROR")
            return False

    # ------------------------------------------------------------------------
    # OPEN POSITION
    # ------------------------------------------------------------------------
    def open_position(self, strategy_name, symbol, signal, dna_profile=None):
        key = (strategy_name, symbol)
        if key in self.open_positions:
            return None
        if self.position_count >= self.max_total_positions:
            self._log(
                f"Total position limit reached "
                f"({self.position_count}/{self.max_total_positions})"
            )
            return None
        if self.strategy_positions.get(strategy_name, 0) >= self.max_positions_per_strategy:
            self._log(f"{strategy_name} limit reached")
            return None

        entry = signal["entry"]
        sl = signal["stop_loss"]
        tp = signal["take_profit"]

        # ---- Size multiplier from hierarchical probability matrix ----
        regime_name = self.current_regime.name if self.current_regime else "UNKNOWN"
        session_name = self.current_session or "UNKNOWN"
        size_multiplier = 1.0
        matrix_source = "disabled"
        if self.enable_stacking and self._prob_matrix_loaded:
            size_multiplier, matrix_source = self.prob_matrix.get_multiplier(
                strategy_name, symbol, regime_name, session_name
            )

        lot = self._calculate_lot(symbol, entry, sl, size_multiplier=size_multiplier)
        if lot <= 0:
            self._log(f"Invalid lot size: {lot}", "ERROR")
            return None

        success, msg, order_id = self._send_mt5_order(
            symbol, signal["action"], lot, sl, tp, "GenX"
        )
        if not success:
            self._log(f"Order failed: {msg}", "ERROR")
            return None

        pos = {
            "strategy": strategy_name,
            "symbol": symbol,
            "entry_price": entry,
            "sl": sl,
            "initial_sl": sl,
            "tp": tp,
            "lot": lot,
            "entry_time": datetime.now(),
            "action": signal["action"],
            "status": "open",
            "ticket": order_id,
            "regime": regime_name,
            "session": session_name,
            "size_multiplier": size_multiplier,
            "matrix_source": matrix_source,
        }
        self.open_positions[key] = pos
        self.position_count += 1
        self.strategy_positions[strategy_name] = (
            self.strategy_positions.get(strategy_name, 0) + 1
        )
        self._log(
            f"🟢 OPEN {strategy_name} on {symbol} @ {entry:.2f} "
            f"(Ticket: {order_id}, Lot: {lot}, Mult: {size_multiplier:.2f} via {matrix_source})"
        )

        trade_entry = {
            "ticket": order_id,
            "strategy": strategy_name,
            "symbol": symbol,
            "action": signal["action"],
            "entry_price": entry,
            "lot": lot,
            "sl": sl,
            "tp": tp,
            "entry_time": datetime.now().isoformat(),
            "exit_price": None,
            "exit_time": None,
            "pnl": None,
            "status": "open",
            "regime": regime_name,
            "session": session_name,
            "size_multiplier": size_multiplier,
            "matrix_source": matrix_source,
        }
        if dna_profile is not None:
            trade_entry["dna"] = dna_profile
        self.trade_log.append(trade_entry)

        self._log_event("trade_open", {
            "ticket": order_id,
            "strategy": strategy_name,
            "symbol": symbol,
            "action": signal["action"],
            "entry_price": entry,
            "lot": lot,
            "sl": sl,
            "tp": tp,
            "regime": regime_name,
            "session": session_name,
            "size_multiplier": size_multiplier,
            "matrix_source": matrix_source,
        })
        self._log_equity()
        return pos

    # ------------------------------------------------------------------------
    # CLOSE POSITION
    # ------------------------------------------------------------------------
    def close_position(self, key, exit_price=None):
        if key not in self.open_positions:
            return
        pos = self.open_positions[key]
        if pos["status"] != "open":
            return

        if not self.demo_mode and pos.get("ticket"):
            try:
                mt5_check = mt5.positions_get(ticket=pos["ticket"])
            except Exception as e:
                self._log(f"Error checking position {pos['ticket']}: {e}", "ERROR")
                return
            if mt5_check is None or len(mt5_check) == 0:
                self._log(
                    f"Position {pos['ticket']} no longer exists in MT5. "
                    f"Removing locally."
                )
                self._remove_local_position(key, reason="stale")
                return

        if not self.demo_mode and pos.get("ticket"):
            try:
                close_result = self.conn.close_position(
                    pos["ticket"], comment="GenX_Close"
                )
            except Exception as e:
                self._log(f"Exception in close_position: {e}", "ERROR")
                return
            if not close_result.get("success"):
                error_msg = close_result.get("error", "").lower()
                if "not found" in error_msg or "already closed" in error_msg:
                    self._log(
                        f"Position {pos['ticket']} already closed; "
                        f"removing locally."
                    )
                    self._remove_local_position(key, reason="stale")
                    return
                self._log(
                    f"⚠️ Failed to close MT5 position {pos['ticket']}: "
                    f"{close_result.get('error')}", "ERROR"
                )
                return
            self._log(f"✅ MT5 position {pos['ticket']} closed.")

        if exit_price is None:
            df = self.get_live_ohlc(pos["symbol"], 1)
            exit_price = df["Close"].iloc[-1] if df is not None else pos["entry_price"]

        if pos["action"] == "BUY":
            pnl = (exit_price - pos["entry_price"]) * pos["lot"]
        else:
            pnl = (pos["entry_price"] - exit_price) * pos["lot"]

        pos["exit_price"] = exit_price
        pos["exit_time"] = datetime.now()
        pos["pnl"] = pnl
        pos["status"] = "closed"

        self.position_count = max(0, self.position_count - 1)
        self.strategy_positions[pos["strategy"]] = max(
            0, self.strategy_positions.get(pos["strategy"], 0) - 1
        )
        self.performance[pos["strategy"]]["trades"] += 1
        self.performance[pos["strategy"]]["pnl"] += pnl
        if pnl > 0:
            self.performance[pos["strategy"]]["wins"] += 1
        else:
            self.performance[pos["strategy"]]["losses"] += 1

        self._log(f"🔴 CLOSE {pos['strategy']} on {pos['symbol']} PnL: ${pnl:.2f}")

        for trade in self.trade_log:
            if trade.get("ticket") == pos.get("ticket") and trade.get("status") == "open":
                trade["exit_price"] = exit_price
                trade["exit_time"] = datetime.now().isoformat()
                trade["pnl"] = pnl
                trade["status"] = "closed"
                trade["close_reason"] = "signal"
                break

        self._log_event("trade_close", {
            "ticket": pos["ticket"],
            "strategy": pos["strategy"],
            "symbol": pos["symbol"],
            "exit_price": exit_price,
            "pnl": pnl,
            "reason": "signal",
        })
        self._log_equity()
        del self.open_positions[key]

    # ------------------------------------------------------------------------
    # SESSION SAVE
    # ------------------------------------------------------------------------
    def _save_session(self):
        trade_file = os.path.join(self.session_dir, "trades.json")
        with open(trade_file, "w") as f:
            json.dump(self.trade_log, f, indent=2, default=str)
        self._log(f"Trade log saved to {trade_file}")

        perf_file = os.path.join(self.session_dir, "performance.json")
        with open(perf_file, "w") as f:
            json.dump(self.performance, f, indent=2)
        self._log(f"Performance saved to {perf_file}")

        if self.open_positions:
            pos_snapshot = {}
            for key, pos in self.open_positions.items():
                pos_snapshot[f"{key[0]}_{key[1]}"] = pos
            pos_file = os.path.join(self.session_dir, "open_positions.json")
            with open(pos_file, "w") as f:
                json.dump(pos_snapshot, f, indent=2, default=str)

    # ------------------------------------------------------------------------
    # MAIN CYCLE
    # ------------------------------------------------------------------------
    def run_cycle(self, bars=200):
        self.cycle_count += 1
        self.cycle_counter += 1

        if self.cycle_counter % self.sync_interval == 0:
            self._sync_open_positions()
            self._log_equity()

        self._log(f"🔄 Cycle {self.cycle_count}")

        if not self.is_mt5_ready():
            self._log("MT5 not ready, attempting reconnect...")
            if not self.connect_mt5():
                self._log("Failed to reconnect", "ERROR")
                return

        self.symbol_dna_cache = {}

        for symbol in self.symbols:
            df = self.get_live_ohlc(symbol, bars)
            if df is None:
                continue

            # ---- Regime + session detection ----
            if self.use_regime_detection and len(df) > 50:
                regime, metrics = self.regime_detector.detect(df)
                self.current_regime = regime
                self.current_session = metrics.get("session")
                self._log(
                    f"🌊 {symbol}: Regime={regime.name} "
                    f"Session={self.current_session} "
                    f"(ADX={metrics.get('adx', 0):.2f} "
                    f"ATR%={metrics.get('atr_ratio_pct', 0):.4f} "
                    f"ER={metrics.get('efficiency_ratio', 0):.3f})"
                )

            dna_profile = self._compute_dna_profile(symbol, df)
            self.symbol_dna_cache[symbol] = dna_profile

            for strategy_name in self.strategy_list:
                key = (strategy_name, symbol)
                existing = self.open_positions.get(key)

                params, _ = self.get_strategy_params(strategy_name, symbol)
                if params is None:
                    continue

                strategy_class = self.get_strategy_class(strategy_name)
                if strategy_class is None:
                    continue

                try:
                    strategy = strategy_class(**params)
                    signal = strategy.generate_signal(df)

                    if existing and signal.get("action") in ["CLOSE_LONG", "CLOSE_SHORT"]:
                        self.close_position(key)
                        continue

                    if signal.get("action") in ["BUY", "SELL"] and existing is None:
                        if self.position_count >= self.max_total_positions:
                            continue
                        if self.strategy_positions.get(strategy_name, 0) >= self.max_positions_per_strategy:
                            continue

                        # ---- Blocklist gate ----
                        if self.use_regime_detection and self.current_regime is not None:
                            regime_name = self.current_regime.name
                            session_name = self.current_session or "UNKNOWN"
                            block_key = (strategy_name, regime_name, session_name)
                            if block_key in BLOCKLIST:
                                self._log(
                                    f"🚫 BLOCKED: {strategy_name} in "
                                    f"{regime_name} × {session_name}  "
                                    f"[{BLOCKLIST[block_key]}]"
                                )
                                self._log_event("trade_blocked", {
                                    "strategy": strategy_name,
                                    "symbol": symbol,
                                    "regime": regime_name,
                                    "session": session_name,
                                    "reason": BLOCKLIST[block_key],
                                })
                                continue

                        # ---- Fourrier LabX gate ----
                        if (self.use_fourrier_gate
                                and self.fourrier is not None
                                and symbol in self.fourrier_symbols):
                            try:
                                preds = self.fourrier.predict(symbol, datetime.now())
                                p_up = preds.get("regime_up_next_5")
                                if p_up is not None:
                                    blocked_by_gate = False
                                    reason = ""
                                    if signal["action"] == "BUY" and p_up < self.fourrier_buy_threshold:
                                        blocked_by_gate = True
                                        reason = (
                                            f"BUY p(up)={p_up:.3f} < "
                                            f"{self.fourrier_buy_threshold}"
                                        )
                                    elif signal["action"] == "SELL" and p_up > self.fourrier_sell_threshold:
                                        blocked_by_gate = True
                                        reason = (
                                            f"SELL p(up)={p_up:.3f} > "
                                            f"{self.fourrier_sell_threshold}"
                                        )
                                    if blocked_by_gate:
                                        self._fourrier_blocked_count += 1
                                        self._log(
                                            f"🚫 FOURRIER GATE: {strategy_name} "
                                            f"{signal['action']} on {symbol} — {reason}"
                                        )
                                        self._log_event("fourrier_block", {
                                            "strategy": strategy_name,
                                            "symbol": symbol,
                                            "action": signal["action"],
                                            "p_regime_up": p_up,
                                            "reason": reason,
                                        })
                                        continue
                            except Exception as e:
                                self._log(f"Fourrier gate error: {e}", "WARNING")

                        self.open_position(
                            strategy_name, symbol, signal,
                            dna_profile=self.symbol_dna_cache.get(symbol),
                        )
                except Exception as e:
                    self._log(f"Error in strategy {strategy_name}: {e}", "ERROR")
                    continue

        # ---- Breakeven + profit lock ----
        if self.breakeven_trigger > 0 and self.profit_lock_fraction > 0:
            for key, pos in list(self.open_positions.items()):
                if pos.get("status") != "open":
                    continue
                ticket = pos.get("ticket")
                if not ticket:
                    continue
                mt5_sym = self._resolve_mt5_symbol(pos["symbol"])
                if not mt5_sym:
                    continue
                tick = mt5.symbol_info_tick(mt5_sym)
                if not tick:
                    continue
                current_price = tick.bid if pos["action"] == "SELL" else tick.ask
                entry = pos["entry_price"]
                tp = pos["tp"]
                tp_distance = abs(tp - entry)
                if tp_distance == 0:
                    continue

                if pos["action"] == "BUY":
                    profit = current_price - entry
                    if profit >= tp_distance * self.breakeven_trigger:
                        locked = profit * self.profit_lock_fraction
                        new_sl = entry + locked
                        tick_size = mt5.symbol_info(mt5_sym).trade_tick_size
                        new_sl = min(new_sl, current_price - tick_size)
                        if new_sl > pos["sl"]:
                            if self._update_stop_loss(ticket, new_sl):
                                pos["sl"] = new_sl
                else:
                    profit = entry - current_price
                    if profit >= tp_distance * self.breakeven_trigger:
                        locked = profit * self.profit_lock_fraction
                        new_sl = entry - locked
                        tick_size = mt5.symbol_info(mt5_sym).trade_tick_size
                        new_sl = max(new_sl, current_price + tick_size)
                        if new_sl < pos["sl"]:
                            if self._update_stop_loss(ticket, new_sl):
                                pos["sl"] = new_sl

        self._log_equity()

    # ------------------------------------------------------------------------
    # STATUS / SUMMARY
    # ------------------------------------------------------------------------
    def print_status(self):
        print("\n" + "=" * 70)
        print(
            f"📊 STATUS: Cycle {self.cycle_count} | "
            f"Positions: {self.position_count}/{self.max_total_positions}"
        )
        if self.current_regime:
            print(
                f"   Regime: {self.current_regime.name} | "
                f"Session: {self.current_session}"
            )
        print("   Strategy Positions:")
        for strat, count in self.strategy_positions.items():
            if count > 0:
                print(f"      {strat}: {count}")
        print("   Open Positions:")
        for key, pos in self.open_positions.items():
            if pos["status"] == "open":
                print(
                    f"      {pos['strategy']} on {pos['symbol']} @ "
                    f"{pos['entry_price']:.2f} "
                    f"(Ticket: {pos.get('ticket', 'N/A')}, "
                    f"Mult: {pos.get('size_multiplier', 1.0):.2f})"
                )
        print("=" * 70)

    def print_final_summary(self):
        print("\n" + "=" * 70)
        print("📊 FINAL PERFORMANCE SUMMARY")
        print("=" * 70)
        if getattr(self, "_fourrier_blocked_count", 0) > 0:
            print(f"   🚫 Fourrier gate blocked: {self._fourrier_blocked_count} trades")
        total_trades = total_pnl = total_wins = total_losses = 0
        for strat, perf in self.performance.items():
            if perf["trades"] > 0:
                wr = (perf["wins"] / perf["trades"]) * 100
                print(
                    f"   {strat}: {perf['trades']} trades, "
                    f"PnL: ${perf['pnl']:.2f}, Win Rate: {wr:.1f}%"
                )
                total_trades += perf["trades"]
                total_pnl += perf["pnl"]
                total_wins += perf["wins"]
                total_losses += perf["losses"]
        if total_trades > 0:
            wr = (total_wins / total_trades) * 100
            print(
                f"   TOTAL: {total_trades} trades, "
                f"PnL: ${total_pnl:.2f}, Win Rate: {wr:.1f}%"
            )
        print("=" * 70)

    def _sync_session_to_research(self):
        try:
            from research.database import ResearchDatabase
            db = ResearchDatabase(include_live=False)
            existing = db._load_live_trades()
            existing_tickets = {t.get("ticket") for t in existing if "ticket" in t}

            trades_file = os.path.join(self.session_dir, "trades.json")
            if not os.path.exists(trades_file):
                return 0

            with open(trades_file, "r") as f:
                trades = json.load(f)

            new_trades = []
            for t in trades:
                ticket = t.get("ticket")
                if ticket is None or ticket not in existing_tickets:
                    t["source"] = "live"
                    new_trades.append(t)

            if new_trades:
                db.append_trades(new_trades)
                self._log(f"📤 Synced {len(new_trades)} trades to research DB.")
            return len(new_trades)
        except Exception as e:
            self._log(f"Error syncing to research DB: {e}", "ERROR")
        return 0

    # ------------------------------------------------------------------------
    # RUN
    # ------------------------------------------------------------------------
    def run(self, cycles=10, bars=200, interval=10):
        if not self.connect_mt5():
            return

        self._sync_open_positions()

        self._log(f"🚀 Starting live engine (Session: {self.session_id})")
        self._log(f"   Strategies: {len(self.strategy_list)}")
        self._log(f"   Symbols: {self.symbols}")
        self._log(
            f"   Max total: {self.max_total_positions}, "
            f"Max per strategy: {self.max_positions_per_strategy}"
        )
        self._log(f"   Optimized params: {self.use_optimized}")
        self._log(f"   Risk per trade: {self.risk_per_trade*100:.1f}%")
        self._log(f"   Demo mode: {self.demo_mode}")
        self._log(f"   Breakeven trigger: {self.breakeven_trigger*100:.1f}%")
        self._log(f"   Profit lock: {self.profit_lock_fraction*100:.1f}%")
        self._log(f"   Regime detection: {self.use_regime_detection}")
        self._log(
            f"   Stacking enabled: {self.enable_stacking} "
            f"(cap {self.max_size_multiplier})"
        )
        self._log(f"   Blocklist entries: {len(BLOCKLIST)}")
        if self.use_fourrier_gate and self.fourrier is not None:
            self._log(
                f"   Fourrier gate: ENABLED for "
                f"{sorted(self.fourrier_symbols)}"
            )
            self._log(
                f"     buy_threshold={self.fourrier_buy_threshold}  "
                f"sell_threshold={self.fourrier_sell_threshold}"
            )
        else:
            self._log("   Fourrier gate: disabled")

        if not self.demo_mode:
            self._log("⚠️  REAL ORDERS ENABLED!", "WARNING")
            confirm = input("Type 'CONFIRM' to continue: ")
            if confirm != "CONFIRM":
                self._log("Aborted by user.")
                return

        try:
            for cycle in range(cycles):
                self.run_cycle(bars)
                self.print_status()
                time.sleep(interval)
        except KeyboardInterrupt:
            self._log("Interrupted by user")
        finally:
            self._log("Closing all remaining positions...")
            for key in list(self.open_positions.keys()):
                self.close_position(key)
            self.disconnect_mt5()
            self.print_final_summary()
            self._save_session()
            try:
                self._sync_session_to_research()
            except Exception as e:
                self._log(f"Could not sync to research DB: {e}", "ERROR")


__all__ = ["LiveTradingEngine", "ALL_SYMBOLS", "load_strategies_from_backtest", "BLOCKLIST"]


if __name__ == "__main__":
    engine = LiveTradingEngine(
        symbols=None,
        max_total_positions=7,
        max_positions_per_strategy=3,
        strategy_list=None,
        use_optimized=False,
        demo_mode=False,
        verbose=True,
        risk_per_trade=1.0,
        enable_stacking=True,
        max_size_multiplier=2.5,
        use_fourrier_gate=True,
        fourrier_symbols=["BreakX 1200"],
        fourrier_buy_threshold=0.5,
        fourrier_sell_threshold=0.5,
        use_regime_detection= True,

    )
    engine.run(cycles=100, bars=200, interval=60)
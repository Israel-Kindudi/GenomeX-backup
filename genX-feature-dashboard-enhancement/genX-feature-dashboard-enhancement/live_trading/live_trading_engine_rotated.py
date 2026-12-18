#!/usr/bin/env python
"""
Live Trading Engine — Full MT5 integration with rotation-native architecture.

Multi-matrix rotation:
- Each (engine, regime) can have ONE OR MORE active matrices
- Matrices carry a "role": primary (required), secondary (additive), exclusive (replaces)
- A trade is allowed if it matches ANY active matrix (union of allow-lists)
- Size multiplier = max across active matrices (conservative)
- Next-rotation preview is logged for operator visibility

Backward-compatible: works with or without rotation schedule.

Assembled 2026-11-03.
"""

import os
import sys
import time
import json
import glob
import pandas as pd
import numpy as np
from datetime import datetime, timedelta
import MetaTrader5 as mt5
import warnings
from typing import Optional, Dict, List, Tuple, Any

warnings.filterwarnings("ignore")

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

# ============================================================================
# STRATEGY IMPORTS — legacy (built-in) + quantX (via strategy_loader)
# ============================================================================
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
# QUANTX BRIDGE (uses the project's strategy_loader if available)
# ============================================================================
QUANTX_AVAILABLE = False
_QUANTX_CLASSES = {}
_QUANTX_IMPORT_ERROR = None
_QUANTX_LIST = []

try:
    # The project already has `strategy_loader.list_quantx_strategies()`.
    # We use it to discover strategies, then construct instances via a
    # generic wrapper since we don't know individual class names.
    from strategy_loader import list_quantx_strategies, load_quantx_strategy_class  # type: ignore
    _QUANTX_LIST = list_quantx_strategies()
    QUANTX_AVAILABLE = True
    print(f"✅ quantX bridge: {len(_QUANTX_LIST)} strategies discovered")
except Exception as e:
    # Fallback: try direct import of strategies.quantx (older layout)
    try:
        from strategies import quantx as _qx_module
        _QUANTX_LIST = [s for s in dir(_qx_module) if s.startswith("quantX")]
        QUANTX_AVAILABLE = len(_QUANTX_LIST) > 0
        if QUANTX_AVAILABLE:
            print(f"✅ quantX direct import: {len(_QUANTX_LIST)} strategies")
    except Exception as e2:
        _QUANTX_IMPORT_ERROR = str(e2)
        print(f"⚠️ quantX unavailable: {e2}")


def get_quantx_class(strategy_name: str):
    """Return the class for a quantX strategy, if possible."""
    if not QUANTX_AVAILABLE:
        return None
    try:
        # Prefer loader function
        if "load_quantx_strategy_class" in dir():
            return load_quantx_strategy_class(strategy_name)
    except Exception:
        pass
    # Fallback: try `strategies.quantx` module attribute
    try:
        from strategies import quantx as _qx_module
        clean = strategy_name.replace("quantX: ", "").replace(" ", "_")
        for name in dir(_qx_module):
            if name.lower() == clean.lower():
                return getattr(_qx_module, name)
    except Exception:
        pass
    return None


# ============================================================================
# FOURRIER LABX PREDICTOR (optional)
# ============================================================================
try:
    _LABX_PATH = r"C:\Users\PC\GenomeX\LabX\Fourrier"
    if _LABX_PATH not in sys.path:
        sys.path.insert(0, _LABX_PATH)
    from predictor import FourrierPredictor as _FourrierPredictor
    _FOURRIER_IMPORT_OK = True
    _FOURRIER_IMPORT_ERROR = None
except Exception as _e:
    _FOURRIER_IMPORT_OK = False
    _FourrierPredictor = None
    _FOURRIER_IMPORT_ERROR = str(_e)


# ============================================================================
# MULTI-TIMEFRAME REGISTRY
# ============================================================================
STRATEGY_TIMEFRAMES_PATH = "optimized_strategies/timeframe_matrix.json"
DEFAULT_TIMEFRAME = "M5"

STRATEGY_TIMEFRAMES = {
    # Scalping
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
    # Trend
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

_VALID_TIMEFRAMES = {
    "M1", "M2", "M3", "M4", "M5", "M6", "M10", "M12", "M15", "M20", "M30",
    "H1", "H2", "H3", "H4", "H6", "H8", "H12",
    "D1", "W1", "MN1",
}

_TIMEFRAME_WARNED = set()


def _load_timeframe_override(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {k: v.upper() for k, v in data.items()
                if isinstance(v, str) and v.upper() in _VALID_TIMEFRAMES}
    except Exception:
        return {}


# ============================================================================
# STRATEGY CLASS REGISTRIES (per engine)
# ============================================================================
LEGACY_STRATEGY_CLASS_MAP = {
    "Scalping RSI+VWMA (default)":     ScalpingStrategyRSI_VWMA,
    "Scalping RSI+VWMA (tuned)":       ScalpingStrategyRSI_VWMA,
    "Scalping (default)":              ScalpingStrategy,
    "Scalping DMI+MACD (default)":     ScalpingStrategyDMI_MACD,
    "Scalping DMI+MACD (tuned)":       ScalpingStrategyDMI_MACD,
    "Scalping BB+MACD+TM (default)":   ScalpingStrategyBB_MACD_TM,
    "Scalping BB+MACD+TM (tuned)":     ScalpingStrategyBB_MACD_TM,
    "Scalping HMA+Stoch (default)":    ScalpingStrategyHMA_Stoch,
    "Scalping HMA+Stoch (tuned)":      ScalpingStrategyHMA_Stoch,
    "Trend Following (default)":       TrendFollowingStrategy,
    "Trend Following ADX (default)":   TrendFollowingADX,
    "Trend VWMA+SOTT (default)":       TrendStrategyVWMA_SOTT,
    "Trend VWMA+SOTT (tuned)":         TrendStrategyVWMA_SOTT,
    "Trend PMax+NSM (default)":        TrendStrategyPMax_NSM,
    "Trend PMax+NSM (tuned)":          TrendStrategyPMax_NSM,
    "Trend Aroon+RSI+SMA (default)":   TrendStrategyAroonRSI_SMA,
    "Trend Aroon+RSI+SMA (tuned)":     TrendStrategyAroonRSI_SMA,
}

# Legacy engine dispatch: strategy name → class
ENGINE_REGISTRY = {
    "legacy": LEGACY_STRATEGY_CLASS_MAP,
    # quantX handled separately via bridge
}


def get_engine_for_strategy(strategy_name: str) -> str:
    if isinstance(strategy_name, str) and strategy_name.startswith("quantX:"):
        return "quantX"
    return "legacy"


# ============================================================================
# DISABLED STRATEGIES
# ============================================================================
DISABLED_STRATEGIES = {
    "Scalping VWAP+StochRSI (default)",
    "Scalping VWAP+StochRSI (tuned)",
}


# ============================================================================
# DEFAULT PARAMETERS (legacy + quantX fallback)
# ============================================================================
DEFAULT_PARAMS = {
    "Scalping RSI+VWMA (default)": {"rsi_period": 9, "vwma_period": 20, "sma_200": 200, "sma_12": 12, "atr_period": 14},
    "Scalping RSI+VWMA (tuned)":   {"rsi_period": 7, "vwma_period": 15, "sma_200": 180, "sma_12": 10, "atr_period": 14},
    "Scalping (default)":          {"lookback_bars": 10, "entry_threshold": 0.5, "stop_multiplier": 0.8, "take_profit_multiplier": 1.0, "max_hold_bars": 5, "min_profit_bp": 0.5, "atr_period": 14},
    "Scalping DMI+MACD (default)": {"dmi_period": 14, "stoch_k": 14, "stoch_d": 3, "macd_fast": 12, "macd_slow": 26, "macd_signal": 9, "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.0},
    "Scalping DMI+MACD (tuned)":   {"dmi_period": 10, "stoch_k": 10, "stoch_d": 2, "macd_fast": 8, "macd_slow": 21, "macd_signal": 7, "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 1.8},
    "Scalping BB+MACD+TM (default)": {"macd_fast": 12, "macd_slow": 26, "macd_signal": 9, "bb_period": 20, "bb_std": 2.0, "tm_period": 20, "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.0},
    "Scalping BB+MACD+TM (tuned)":   {"macd_fast": 10, "macd_slow": 21, "macd_signal": 7, "bb_period": 15, "bb_std": 1.8, "tm_period": 15, "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 1.8},
    "Scalping HMA+Stoch (default)":  {"hma_period": 30, "stoch_k": 14, "stoch_d": 3, "stoch_smooth": 6, "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.0},
    "Scalping HMA+Stoch (tuned)":    {"hma_period": 20, "stoch_k": 10, "stoch_d": 3, "stoch_smooth": 5, "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 1.8},
    "Trend Following (default)":     {"lookback_bars": 20, "entry_threshold": 1.5, "stop_multiplier": 1.5, "take_profit_multiplier": 2.0, "max_trend_bars": 10, "min_trend_bars": 3, "atr_period": 14},
    "Trend Following ADX (default)": {"adx_period": 14, "ma_fast": 10, "ma_slow": 30, "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.5},
    "Trend VWMA+SOTT (default)":     {"vwma_fast": 8, "vwma_slow": 30, "sott_k": 100, "sott_k_smooth": 10, "sott_ott_period": 2, "sott_ott_percent": 0.5, "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.5},
    "Trend VWMA+SOTT (tuned)":       {"vwma_fast": 6, "vwma_slow": 25, "sott_k": 80, "sott_k_smooth": 8, "sott_ott_period": 2, "sott_ott_percent": 0.3, "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 2.0},
    "Trend PMax+NSM (default)":      {"atr_length": 8, "atr_multiplier": 3.6, "ma_length": 10, "macd_fast": 12, "macd_slow": 26, "macd_signal": 9, "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.5},
    "Trend PMax+NSM (tuned)":        {"atr_length": 6, "atr_multiplier": 3.0, "ma_length": 8, "macd_fast": 10, "macd_slow": 21, "macd_signal": 7, "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 2.0},
    "Trend Aroon+RSI+SMA (default)": {"aroon_period": 14, "rsi_period": 14, "sma_period": 10, "atr_period": 14, "stop_multiplier": 1.5, "take_profit_multiplier": 2.5},
    "Trend Aroon+RSI+SMA (tuned)":   {"aroon_period": 10, "rsi_period": 10, "sma_period": 8, "atr_period": 14, "stop_multiplier": 1.2, "take_profit_multiplier": 2.0},
    # quantX generic defaults (the loader may provide per-strategy params)
    "quantX: donchian_breakout":            {"channel_period": 20, "atr_period": 14},
    "quantX: term_structure_carry":         {"lookback": 50, "carry_period": 20},
    "quantX: hurst_regime_switch":          {"hurst_window": 100, "atr_period": 14},
    "quantX: volatility_contagion_pca":     {"pca_components": 3, "window": 50},
    "quantX: ema_ribbon_trend":             {"ema_periods": [8, 13, 21, 34, 55]},
    "quantX: vwma_rsi_scalp":               {"vwma_period": 20, "rsi_period": 14},
    "quantX: macd_histogram_trend":         {"macd_fast": 12, "macd_slow": 26, "macd_signal": 9},
    "quantX: obv_divergence":               {"obv_period": 20, "atr_period": 14},
    "quantX: weltrade_realized_implied_gap": {"window": 30},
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
# ROTATION SCHEDULE (multi-matrix)
# ============================================================================
class RotationSchedule:
    """
    Loads rotation_schedule.json with multi-matrix support.

    Each (engine, regime) may have one or more active matrices.
    Matrices are identified by `family` (e.g. legacy__strong__WEAK_TREND).
    Each family carries a `role` in the schedule:
      - "primary":   the trade must match one of the primary matrices
      - "secondary": optional additive matrix (runs in parallel with primary)
      - "exclusive": replaces all other matrices (conservative mode)

    Allow-check rule:
      A trade is allowed if it appears in ANY active matrix (union).
      Size multiplier = max across active matrices (most conservative).

    Backward compatibility:
      Old schedules without "roles" treat every matrix as "primary".
    """

    def __init__(self, schedule_path: Optional[str] = None):
        self.schedule_path = schedule_path
        self.base_dir = None
        self.schedule = {}
        self._allow_cache: Dict[str, dict] = {}
        self._prob_cache: Dict[str, dict] = {}
        self.enabled = False

        if schedule_path and os.path.exists(schedule_path):
            try:
                with open(schedule_path, "r", encoding="utf-8") as f:
                    self.schedule = json.load(f)
                self.base_dir = os.path.dirname(os.path.abspath(schedule_path))
                self.enabled = True
            except Exception as e:
                print(f"⚠️ Failed to load rotation schedule: {e}")

    # ------------------------------------------------------------------------
    # Day-of-week tier gating
    # ------------------------------------------------------------------------
    def _day_allowed_tiers(self, day_name: str) -> List[str]:
        """Return the list of tiers allowed today (e.g., ['strong','weak'])."""
        if not self.enabled:
            return []
        return self.schedule.get("day_rotation", {}).get(day_name, [])

    def _tier_of_family(self, family: str) -> str:
        """Extract tier from family name (e.g. legacy__strong__WEAK_TREND → 'strong')."""
        parts = family.split("__")
        return parts[1] if len(parts) >= 2 else "unknown"

    def _tier_allowed(self, family: str, day_name: str) -> bool:
        allowed = self._day_allowed_tiers(day_name)
        return self._tier_of_family(family) in allowed

    # ------------------------------------------------------------------------
    # Resolve family names for (engine, regime, day)
    # ------------------------------------------------------------------------
    def _regime_to_families(self, engine: str, regime_name: str) -> List[str]:
        """
        Return list of family names for (engine, regime).
        Uses `routing` which maps regime → list of families (or single string).
        """
        if not self.enabled:
            return []
        routing = self.schedule.get("routing", {}).get(engine, {})
        if not routing:
            return []

        # Exact regime match, then "ANY" fallback
        candidates = []
        if regime_name in routing:
            val = routing[regime_name]
            if isinstance(val, list):
                candidates = list(val)
            elif isinstance(val, str):
                candidates = [val]
        elif "ANY" in routing:
            val = routing["ANY"]
            if isinstance(val, list):
                candidates = list(val)
            elif isinstance(val, str):
                candidates = [val]
        return candidates

    # ------------------------------------------------------------------------
    # Load allow / prob JSON
    # ------------------------------------------------------------------------
    def _load_allow(self, family: str) -> Optional[dict]:
        if family in self._allow_cache:
            return self._allow_cache[family]
        info = self.schedule.get("matrices", {}).get(family)
        if not info:
            return None
        path = os.path.join(self.base_dir, info.get("allow_file", ""))
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            data["_allow_set"] = set(
                (c["strategy"], c["symbol"], c["regime"], c["session"])
                for c in data.get("cells", [])
            )
            data["_size_map"] = {
                (c["strategy"], c["symbol"], c["regime"], c["session"]): c.get("size_pct", 50)
                for c in data.get("cells", [])
            }
            self._allow_cache[family] = data
            return data
        except Exception as e:
            print(f"⚠️ Failed to load allow matrix {family}: {e}")
            return None

    def _load_prob(self, family: str) -> Optional[dict]:
        if family in self._prob_cache:
            return self._prob_cache[family]
        info = self.schedule.get("matrices", {}).get(family)
        if not info:
            return None
        path = os.path.join(self.base_dir, info.get("prob_file", ""))
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self._prob_cache[family] = data
            return data
        except Exception:
            return None

    # ------------------------------------------------------------------------
    # Resolve the ACTIVE matrix set for (engine, regime, day)
    # ------------------------------------------------------------------------
    def get_active_set(self, engine: str, regime_name: str) -> Optional[dict]:
        """
        Returns:
          {
            "families": [
              {"family": str, "role": str, "allow": dict, "prob": dict},
              ...
            ],
            "primary_families": [str, ...],
            "secondary_families": [str, ...],
            "exclusive_family": str | None,
          }
        or None if no active matrix.
        """
        if not self.enabled:
            return None
        day = datetime.now().strftime("%A")
        candidates = self._regime_to_families(engine, regime_name)
        if not candidates:
            return None

        active = []
        for family in candidates:
            if not self._tier_allowed(family, day):
                continue
            allow = self._load_allow(family)
            if allow is None:
                continue
            prob = self._load_prob(family)
            role = self.schedule.get("matrices", {}).get(family, {}).get("role", "primary")
            active.append({
                "family": family,
                "role": role,
                "allow": allow,
                "prob": prob,
            })

        if not active:
            # Try "strong" fallback for the same regime
            fallback_candidates = [c for c in candidates if "__strong__" in c]
            for family in fallback_candidates:
                if not self._tier_allowed(family, day):
                    # fallback ignores day gating
                    pass
                allow = self._load_allow(family)
                if allow is None:
                    continue
                prob = self._load_prob(family)
                role = self.schedule.get("matrices", {}).get(family, {}).get("role", "primary")
                active.append({
                    "family": family,
                    "role": role,
                    "allow": allow,
                    "prob": prob,
                })

        if not active:
            return None

        # Apply role hierarchy: exclusive replaces all
        exclusive = [a for a in active if a["role"] == "exclusive"]
        if exclusive:
            active = exclusive[:1]  # only one exclusive runs

        primary = [a for a in active if a["role"] == "primary"]
        secondary = [a for a in active if a["role"] == "secondary"]
        exclusive_list = [a for a in active if a["role"] == "exclusive"]

        return {
            "families": active,
            "primary_families": [a["family"] for a in primary],
            "secondary_families": [a["family"] for a in secondary],
            "exclusive_family": exclusive_list[0]["family"] if exclusive_list else None,
        }

    # ------------------------------------------------------------------------
    # Preview of upcoming rotations (next 7 days)
    # ------------------------------------------------------------------------
    def preview_next_7_days(self, engine: str, regime_name: str) -> List[dict]:
        """
        Return a list of {date, day, primary_families, secondary_families} for
        the next 7 days. Used by the console display.
        """
        if not self.enabled:
            return []
        preview = []
        today = datetime.now()
        for offset in range(1, 8):
            future = today + timedelta(days=offset)
            day_name = future.strftime("%A")
            allowed_tiers = self._day_allowed_tiers(day_name)
            candidates = self._regime_to_families(engine, regime_name)
            active_families = [
                f for f in candidates
                if self._tier_of_family(f) in allowed_tiers
            ]
            if not active_families:
                preview.append({
                    "date": future.strftime("%Y-%m-%d"),
                    "day": day_name,
                    "primary_families": [],
                    "secondary_families": [],
                    "note": "(off)",
                })
                continue
            primary = []
            secondary = []
            for family in active_families:
                role = self.schedule.get("matrices", {}).get(family, {}).get("role", "primary")
                if role == "primary":
                    primary.append(family)
                elif role == "secondary":
                    secondary.append(family)
                elif role == "exclusive":
                    primary = [family]  # exclusive wins
                    secondary = []
                    break
            preview.append({
                "date": future.strftime("%Y-%m-%d"),
                "day": day_name,
                "primary_families": primary,
                "secondary_families": secondary,
                "note": "",
            })
        return preview


# ============================================================================
# HIERARCHICAL BLOCKLIST (legacy fallback when rotation disabled)
# ============================================================================
BLOCKLIST = {
    ("Scalping VWAP+StochRSI (default)", "STRONG_TREND_UP",   "LONDON"):     "Sharpe -0.553",
    ("Scalping VWAP+StochRSI (default)", "STRONG_TREND_UP",   "NY_OVERLAP"): "Sharpe -0.662",
    ("Scalping VWAP+StochRSI (default)", "STRONG_TREND_DOWN", "ASIAN"):      "Sharpe -0.379",
    ("Scalping VWAP+StochRSI (tuned)",   "STRONG_TREND_UP",   "ASIAN"):      "Sharpe -0.477",
    ("Scalping RSI+VWMA (tuned)",        "WEAK_TREND",        "DEAD_ZONE"):  "Sharpe -0.350",
    ("Scalping RSI+VWMA (tuned)",        "WEAK_TREND",        "ASIAN"):      "Sharpe -0.295",
    ("Scalping RSI+VWMA (tuned)",        "STRONG_TREND_UP",   "ASIAN"):      "Sharpe -0.378",
    ("Scalping DMI+MACD (tuned)",        "RANGING",           "NY_OVERLAP"): "Sharpe -0.431",
    ("Scalping DMI+MACD (default)",      "RANGING",           "NY_OVERLAP"): "Sharpe -0.370",
    ("Scalping VWAP+StochRSI (default)", "RANGING",           "LONDON"):     "Sharpe -0.186",
    ("Scalping DMI+MACD (default)",      "TrendX 1200"):                     "Sharpe -0.302",
    ("Scalping DMI+MACD (default)",      "FlipX 1"):                         "Sharpe -0.304",
}


def is_blocked(strategy: str, symbol: str, regime: str, session: str):
    for key in [
        (strategy, symbol, regime, session),
        (strategy, symbol, regime),
        (strategy, symbol),
        (strategy, regime, session),
    ]:
        if key in BLOCKLIST:
            return True, BLOCKLIST[key], key
    return False, None, None


# ============================================================================
# REGIME PROBABILITY MATRIX (legacy, used only when rotation disabled)
# ============================================================================
class RegimeProbabilityMatrix:
    def __init__(self, path="mining_results/regime_probability_matrix.json", max_cap=1.5):
        self.path = path
        self.max_cap = max_cap
        self.levels = {}
        self.lookup_order = []
        self._loaded = False

    def load(self) -> bool:
        if not os.path.exists(self.path):
            return False
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.levels = data.get("levels", {})
            self.lookup_order = data.get("lookup_order", [])
            self._loaded = True
            return True
        except Exception:
            return False

    def get_multiplier(self, strategy, symbol, regime, session):
        if not self._loaded:
            return 1.0, "default"
        for level in self.lookup_order:
            cells = self.levels.get(level, {}).get("cells", {})
            key = "||".join([strategy, symbol, regime, session])
            cell = cells.get(key)
            if cell:
                m = float(cell.get("multiplier", 1.0))
                return max(1.0, min(m, self.max_cap)), level
        return 1.0, "default"


# ============================================================================
# LIVE TRADING ENGINE
# ============================================================================
class LiveTradingEngine:
    def __init__(self,
                 engine_name: str = "auto",
                 symbols=None,
                 max_total_positions=7,
                 max_positions_per_strategy=3,
                 strategy_list=None,
                 use_optimized=False,
                 demo_mode=True,
                 verbose=True,
                 risk_per_trade=1.0,
                 terminal_path: Optional[str] = None,
                 breakeven_trigger: float = 0.0,
                 profit_lock_fraction: float = 0.5,
                 use_regime_detection: bool = True,
                 enable_stacking: bool = False,
                 max_size_multiplier: float = 1.5,
                 use_fourrier_gate: bool = False,
                 fourrier_symbols=None,
                 fourrier_buy_threshold: float = 0.5,
                 fourrier_sell_threshold: float = 0.5,
                 rotation_schedule_path: Optional[str] = None,
                 session_id: Optional[str] = None,
                 show_rotation_preview: bool = True):

        if engine_name not in ("legacy", "quantX", "auto"):
            raise ValueError(f"Unknown engine_name '{engine_name}'")
        self.engine_name = engine_name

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
        self.show_rotation_preview = show_rotation_preview

        # Strategy list
        self.strategy_list = [
            s for s in (strategy_list or [])
            if s not in DISABLED_STRATEGIES
        ] if strategy_list else list(LEGACY_STRATEGY_CLASS_MAP.keys())

        # Rotation
        self.rotation = RotationSchedule(rotation_schedule_path)
        self.rotation_active = self.rotation.enabled
        self._current_rotation_by_engine = {}  # engine → active_set dict

        self.position_count = 0
        self.strategy_positions = {s: 0 for s in self.strategy_list}
        self.performance = {s: {"trades": 0, "pnl": 0, "wins": 0, "losses": 0}
                            for s in self.strategy_list}
        self.cycle_count = 0
        self.open_positions = {}

        self.session_id = session_id or datetime.now().strftime("%Y%m%d_%H%M%S")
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

        self._timeframe_override = _load_timeframe_override(STRATEGY_TIMEFRAMES_PATH)
        self.timeframe_map = dict(STRATEGY_TIMEFRAMES)
        if self._timeframe_override:
            self.timeframe_map.update(self._timeframe_override)
            self._timeframe_override_loaded = True
        else:
            self._timeframe_override_loaded = False

        self._ohlc_cache = {}
        self._pending_shorts = {}
        self._pending_longs = {}

        self.prob_matrix = RegimeProbabilityMatrix(max_cap=max_size_multiplier)
        self._prob_matrix_loaded = False
        if self.enable_stacking and not self.rotation_active:
            self._prob_matrix_loaded = self.prob_matrix.load()

        self.use_fourrier_gate = use_fourrier_gate
        self.fourrier_symbols = set(fourrier_symbols or ["BreakX 1200"])
        self.fourrier_buy_threshold = fourrier_buy_threshold
        self.fourrier_sell_threshold = fourrier_sell_threshold
        self.fourrier = None
        self._fourrier_blocked_count = 0

        if self.use_fourrier_gate:
            if not _FOURRIER_IMPORT_OK:
                self._log(f"⚠️ Fourrier import failed: {_FOURRIER_IMPORT_ERROR}", "WARNING")
                self.use_fourrier_gate = False
            else:
                try:
                    self.fourrier = _FourrierPredictor()
                    self._log("✓ Fourrier predictor loaded")
                except Exception as e:
                    self._log(f"⚠️ Fourrier init failed: {e}", "WARNING")
                    self.use_fourrier_gate = False

        if self.rotation_active:
            self._log(f"🔁 Rotation enabled: {rotation_schedule_path}")
        else:
            self._log("ℹ️ Rotation disabled")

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
        self._log_event("equity", {
            "balance": self.conn.get_account_balance(),
            "equity": self.conn.get_account_equity(),
            "open_positions": self.position_count,
            "cycle": self.cycle_count,
        })

    # ------------------------------------------------------------------------
    # ROTATION RESOLUTION
    # ------------------------------------------------------------------------
    def _resolve_rotation(self):
        """Called once per cycle. Updates active matrix set per engine."""
        if not self.rotation_active or self.current_regime is None:
            return
        regime_name = self.current_regime.name

        new_by_engine = {}
        for eng in ("legacy", "quantX"):
            active_set = self.rotation.get_active_set(eng, regime_name)
            if active_set:
                new_by_engine[eng] = active_set

        if new_by_engine != self._current_rotation_by_engine:
            self._current_rotation_by_engine = new_by_engine
            self._log(f"🔁 Rotation update for regime={regime_name}:")
            for eng, s in new_by_engine.items():
                primaries = ", ".join(s["primary_families"]) or "(none)"
                secondaries = ", ".join(s["secondary_families"]) or "(none)"
                excl = s.get("exclusive_family")
                self._log(f"   [{eng}]")
                self._log(f"     primary  : {primaries}")
                self._log(f"     secondary: {secondaries}")
                if excl:
                    self._log(f"     EXCLUSIVE: {excl}")
            if self.show_rotation_preview:
                self._log_rotation_preview(regime_name)

            self._log_event("rotation_change", {
                "regime": regime_name,
                "session": self.current_session,
                "active_by_engine": {
                    eng: {
                        "primary": s["primary_families"],
                        "secondary": s["secondary_families"],
                        "exclusive": s.get("exclusive_family"),
                    }
                    for eng, s in new_by_engine.items()
                },
            })

    def _log_rotation_preview(self, regime_name):
        """Show next 7 days' rotations for visibility."""
        previews = {}
        for eng in ("legacy", "quantX"):
            p = self.rotation.preview_next_7_days(eng, regime_name)
            if p:
                previews[eng] = p
        if not previews:
            return
        self._log("   📅 Next rotations:")
        # Combine by date across engines
        all_dates = set()
        for p in previews.values():
            for d in p:
                all_dates.add(d["date"])
        for date in sorted(all_dates):
            for eng, p in previews.items():
                entry = next((x for x in p if x["date"] == date), None)
                if not entry:
                    continue
                day = entry["day"][:3]
                primary = ", ".join(entry["primary_families"]) or "-"
                secondary = ", ".join(entry["secondary_families"]) or "-"
                note = f" {entry['note']}" if entry.get("note") else ""
                self._log(f"     {date} ({day}) [{eng}]: P={primary}  S={secondary}{note}")

    def _rotation_allows(self, strategy, symbol, regime, session):
        """Check if rotation allows this trade. Returns (bool, size_pct, reason)."""
        if not self.rotation_active:
            return True, 100, "rotation_disabled"
        engine = get_engine_for_strategy(strategy)
        active_set = self._current_rotation_by_engine.get(engine)
        if active_set is None:
            return False, 0, f"no_active_matrix_for_{engine}"

        # Union of all primary + secondary matrix allow-lists
        # EXCLUSIVE replaces everything else
        if active_set.get("exclusive_family"):
            relevant = [f for f in active_set["families"] if f["role"] == "exclusive"]
        else:
            relevant = active_set["families"]

        best_size = None
        for fam in relevant:
            allow = fam["allow"]
            size_map = fam["_size_map"] if "_size_map" in fam else fam["allow"]["_size_map"]
            allow_set = allow["_allow_set"]
            for regime_key, session_key in [
                (regime, session),
                ("ANY", session),
                (regime, "ANY"),
                ("ANY", "ANY"),
            ]:
                key = (strategy, symbol, regime_key, session_key)
                if key in allow_set:
                    size_pct = allow["_size_map"][key]
                    # Conservative: use max size across matrices that allow
                    if best_size is None or size_pct > best_size:
                        best_size = size_pct
                    break

        if best_size is not None:
            return True, best_size, "in_active_matrix_union"
        return False, 0, f"not_in_{engine}_matrix"

    # ------------------------------------------------------------------------
    # CONNECTION
    # ------------------------------------------------------------------------
    def connect_mt5(self):
        if self.conn.connect():
            self._log("✅ MT5 connected")
            return True
        self._log("❌ MT5 connection failed", "ERROR")
        return False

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
            if deals and len(deals) > 0:
                d = deals[-1]
                return {"exit_price": d.price, "pnl": d.profit, "close_time": d.time}
            return None
        except Exception:
            return None

    def _sync_open_positions(self):
        if not self.is_mt5_ready():
            return
        self._log("Syncing positions...")
        mt5_positions = self.conn.get_positions()
        mt5_tickets = {p["ticket"] for p in mt5_positions}
        mt5_pos_dict = {p["ticket"]: p for p in mt5_positions}

        to_remove = []
        for key, local in self.open_positions.items():
            ticket = local.get("ticket")
            if ticket is not None and ticket not in mt5_tickets:
                history = self._get_closed_trade_details(ticket)
                if history:
                    pnl = history.get("pnl", 0)
                    self.performance[local["strategy"]]["trades"] += 1
                    self.performance[local["strategy"]]["pnl"] += pnl
                    if pnl > 0:
                        self.performance[local["strategy"]]["wins"] += 1
                    else:
                        self.performance[local["strategy"]]["losses"] += 1
                to_remove.append(key)

        for key in to_remove:
            self._remove_local_position(key, reason="stale")

        self._log(f"Sync: {self.position_count} positions")

    def _remove_local_position(self, key, reason="stale"):
        if key not in self.open_positions:
            return
        pos = self.open_positions[key]
        self.position_count = max(0, self.position_count - 1)
        self.strategy_positions[pos["strategy"]] = max(0, self.strategy_positions.get(pos["strategy"], 0) - 1)
        del self.open_positions[key]

    # ------------------------------------------------------------------------
    # SYMBOL RESOLUTION
    # ------------------------------------------------------------------------
    def _resolve_mt5_symbol(self, genx_name):
        mt5_sym = self.conn.resolve_genx_symbol(genx_name)
        if mt5_sym:
            return mt5_sym
        for v in SYMBOL_VARIANTS.get(genx_name, [genx_name]):
            if mt5.symbol_info(v):
                return v
        return None

    # ------------------------------------------------------------------------
    # OHLC / DNA
    # ------------------------------------------------------------------------
    def _resolve_timeframe(self, tf_str):
        if not isinstance(tf_str, str):
            return None
        tf = tf_str.upper()
        if tf not in _VALID_TIMEFRAMES:
            return None
        return getattr(mt5, f"TIMEFRAME_{tf}", None)

    def get_strategy_timeframe(self, strategy_name):
        return self.timeframe_map.get(strategy_name, DEFAULT_TIMEFRAME)

    def get_live_ohlc(self, symbol, timeframe=None, bars=200):
        if not self.is_mt5_ready():
            return None
        mt5_sym = self._resolve_mt5_symbol(symbol)
        if not mt5_sym:
            return None
        tf_str = (timeframe or DEFAULT_TIMEFRAME).upper()
        cache_key = (mt5_sym, tf_str, bars)
        if cache_key in self._ohlc_cache:
            return self._ohlc_cache[cache_key]
        mt5_tf = self._resolve_timeframe(tf_str)
        if mt5_tf is None:
            mt5_tf = self._resolve_timeframe(DEFAULT_TIMEFRAME)
            tf_str = DEFAULT_TIMEFRAME
        df = self.conn.get_historical_data(mt5_sym, mt5_tf, bars)
        if df is None or df.empty:
            return None
        df = df.rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close"})
        if "Date" in df.columns:
            df = df.set_index("Date")
        out = df[["Open", "High", "Low", "Close"]]
        self._ohlc_cache[cache_key] = out
        return out

    def _compute_dna_profile(self, symbol, df):
        if df is None or len(df) < 50:
            return None
        try:
            return DNAAnalyzer(df, symbol, mt5.TIMEFRAME_M5).context
        except Exception:
            return None

    # ------------------------------------------------------------------------
    # PARAMS / CLASS
    # ------------------------------------------------------------------------
    def get_strategy_params(self, strategy_name, symbol):
        if strategy_name in DEFAULT_PARAMS:
            params = dict(DEFAULT_PARAMS[strategy_name])
        else:
            params = {}
            for key, p in DEFAULT_PARAMS.items():
                if key in strategy_name or strategy_name in key:
                    params = dict(p)
                    break
        if self.current_regime is not None and self.use_regime_detection:
            try:
                params = self.regime_detector.adjust_strategy_params(params, self.current_regime)
            except Exception:
                pass
        return params

    def get_strategy_class(self, strategy_name):
        # legacy?
        if strategy_name in LEGACY_STRATEGY_CLASS_MAP:
            return LEGACY_STRATEGY_CLASS_MAP[strategy_name]
        # quantX?
        if strategy_name.startswith("quantX:"):
            return get_quantx_class(strategy_name)
        # fuzzy legacy
        for key, cls in LEGACY_STRATEGY_CLASS_MAP.items():
            if key in strategy_name or strategy_name in key:
                return cls
        return None

    # ------------------------------------------------------------------------
    # LOT / ORDERS
    # ------------------------------------------------------------------------
    def _calculate_lot(self, symbol, entry_price, stop_loss, size_multiplier=1.0):
        if entry_price is None or stop_loss is None or not self.is_mt5_ready():
            return 0.01
        used = self._resolve_mt5_symbol(symbol)
        if not used:
            return 0.01
        info = mt5.symbol_info(used)
        if not info or info.trade_tick_size == 0:
            return 0.01
        account = mt5.account_info()
        if not account:
            return 0.01
        risk_amount = account.equity * self.risk_per_trade * size_multiplier
        ticks = abs(entry_price - stop_loss) / info.trade_tick_size
        if ticks == 0:
            return 0.01
        lot = risk_amount / (ticks * info.trade_tick_value)
        lot = round(lot / info.volume_step) * info.volume_step
        lot = max(info.volume_min, min(info.volume_max, lot))
        return round(lot, 2)

    def _send_mt5_order(self, symbol, action, lot, sl, tp, comment):
        if not self.is_mt5_ready():
            return False, "MT5 not ready", None
        if self.demo_mode:
            self._log(f"  [DEMO] {action} {lot} {symbol} SL={sl} TP={tp}")
            return True, "Demo", None
        used = self._resolve_mt5_symbol(symbol)
        if not used:
            return False, "Bad symbol", None
        order_type = mt5.ORDER_TYPE_BUY if action.upper() == "BUY" else mt5.ORDER_TYPE_SELL
        result = self.conn.place_market_order(
            symbol=used, order_type=order_type, volume=lot,
            sl=sl, tp=tp, comment="GenX", filling_mode=mt5.ORDER_FILLING_FOK,
        )
        if result.get("success"):
            return True, "ok", result.get("order_id")
        return False, result.get("error", "fail"), None

    def _update_stop_loss(self, ticket, new_sl):
        if self.demo_mode:
            return True
        try:
            pos = mt5.positions_get(ticket=ticket)
            if not pos:
                return False
            req = {"action": mt5.TRADE_ACTION_SLTP, "position": ticket,
                   "sl": new_sl, "tp": pos[0].tp or 0, "magic": 123456}
            r = mt5.order_send(req)
            return r and r.retcode == mt5.TRADE_RETCODE_DONE
        except Exception:
            return False

    # ------------------------------------------------------------------------
    # OPEN / CLOSE
    # ------------------------------------------------------------------------
    def open_position(self, strategy_name, symbol, signal, dna_profile=None, timeframe=None):
        key = (strategy_name, symbol)
        if key in self.open_positions:
            return None
        if self.position_count >= self.max_total_positions:
            return None
        if self.strategy_positions.get(strategy_name, 0) >= self.max_positions_per_strategy:
            return None

        entry = signal["entry"]
        sl = signal["stop_loss"]
        tp = signal["take_profit"]
        if timeframe is None:
            timeframe = self.get_strategy_timeframe(strategy_name)

        regime_name = self.current_regime.name if self.current_regime else "UNKNOWN"
        session_name = self.current_session or "UNKNOWN"

        # size multiplier source
        size_multiplier = 1.0
        matrix_source = "default"
        if self.rotation_active:
            allowed, size_pct, reason = self._rotation_allows(
                strategy_name, symbol, regime_name, session_name
            )
            if not allowed:
                self._log(f"🚫 ROTATION BLOCK: {strategy_name} {symbol} "
                          f"[{regime_name} × {session_name}] — {reason}")
                self._log_event("trade_blocked", {
                    "strategy": strategy_name, "symbol": symbol,
                    "regime": regime_name, "session": session_name,
                    "reason": reason, "block_key": "rotation_allowlist",
                })
                return None
            size_multiplier = size_pct / 100.0
            matrix_source = "rotation"
        elif self.enable_stacking and self._prob_matrix_loaded:
            size_multiplier, matrix_source = self.prob_matrix.get_multiplier(
                strategy_name, symbol, regime_name, session_name
            )

        lot = self._calculate_lot(symbol, entry, sl, size_multiplier=size_multiplier)
        if lot <= 0:
            return None

        ok, msg, ticket = self._send_mt5_order(symbol, signal["action"], lot, sl, tp, "GenX")
        if not ok:
            self._log(f"Order failed: {msg}", "ERROR")
            return None

        pos = {
            "strategy": strategy_name, "symbol": symbol,
            "entry_price": entry, "sl": sl, "tp": tp, "lot": lot,
            "entry_time": datetime.now(), "action": signal["action"],
            "status": "open", "ticket": ticket,
            "regime": regime_name, "session": session_name,
            "size_multiplier": size_multiplier, "matrix_source": matrix_source,
            "timeframe": timeframe,
        }
        self.open_positions[key] = pos
        self.position_count += 1
        self.strategy_positions[strategy_name] = self.strategy_positions.get(strategy_name, 0) + 1

        self._log(f"🟢 OPEN {strategy_name} {symbol} @ {entry:.2f} "
                  f"lot={lot} mult={size_multiplier:.2f} via={matrix_source}")

        self._log_event("trade_open", {
            "ticket": ticket, "strategy": strategy_name, "symbol": symbol,
            "action": signal["action"], "entry_price": entry, "lot": lot,
            "sl": sl, "tp": tp, "regime": regime_name, "session": session_name,
            "size_multiplier": size_multiplier, "matrix_source": matrix_source,
            "timeframe": timeframe,
        })
        return pos

    def close_position(self, key, exit_price=None):
        if key not in self.open_positions:
            return
        pos = self.open_positions[key]
        if not self.demo_mode and pos.get("ticket"):
            try:
                if self.conn.close_position(pos["ticket"]).get("success"):
                    pass
            except Exception:
                pass
        if exit_price is None:
            df = self.get_live_ohlc(pos["symbol"], timeframe=pos.get("timeframe", DEFAULT_TIMEFRAME), bars=1)
            exit_price = df["Close"].iloc[-1] if df is not None else pos["entry_price"]
        pnl = ((exit_price - pos["entry_price"]) if pos["action"] == "BUY"
               else (pos["entry_price"] - exit_price)) * pos["lot"]
        self.position_count = max(0, self.position_count - 1)
        self.strategy_positions[pos["strategy"]] = max(0, self.strategy_positions.get(pos["strategy"], 0) - 1)
        self.performance[pos["strategy"]]["trades"] += 1
        self.performance[pos["strategy"]]["pnl"] += pnl
        if pnl > 0:
            self.performance[pos["strategy"]]["wins"] += 1
        else:
            self.performance[pos["strategy"]]["losses"] += 1
        self._log(f"🔴 CLOSE {pos['strategy']} {pos['symbol']} pnl=${pnl:.2f}")
        self._log_event("trade_close", {
            "ticket": pos.get("ticket"), "strategy": pos["strategy"], "symbol": pos["symbol"],
            "exit_price": exit_price, "pnl": pnl, "reason": "signal",
        })
        del self.open_positions[key]

    def _resolve_exit_intent(self, existing_action, signal_action):
        return (
            (existing_action == "BUY" and signal_action == "CLOSE_LONG") or
            (existing_action == "SELL" and signal_action == "CLOSE_SHORT")
        )

    def _try_open_pending(self, key, strategy_name):
        if key in self.open_positions:
            return
        sig = self._pending_shorts.pop(key, None) or self._pending_longs.pop(key, None)
        if sig is None:
            return
        if self.position_count >= self.max_total_positions:
            return
        if self.strategy_positions.get(strategy_name, 0) >= self.max_positions_per_strategy:
            return
        self.open_position(strategy_name, key[1], sig,
                          dna_profile=self.symbol_dna_cache.get(key[1]),
                          timeframe=self.get_strategy_timeframe(strategy_name))

    # ------------------------------------------------------------------------
    # MAIN CYCLE
    # ------------------------------------------------------------------------
    def run_cycle(self, bars=200):
        self.cycle_count += 1
        self.cycle_counter += 1
        self._ohlc_cache = {}

        if self.cycle_counter % self.sync_interval == 0:
            self._sync_open_positions()
            self._log_equity()

        self._log(f"🔄 Cycle {self.cycle_count}")

        if not self.is_mt5_ready():
            if not self.connect_mt5():
                return

        self.symbol_dna_cache = {}

        for symbol in self.symbols:
            regime_df = self.get_live_ohlc(symbol, timeframe=DEFAULT_TIMEFRAME, bars=max(bars, 200))
            if regime_df is None:
                continue

            if self.use_regime_detection and len(regime_df) > 50:
                regime, metrics = self.regime_detector.detect(regime_df)
                self.current_regime = regime
                self.current_session = metrics.get("session")
                self._log(f"🌊 {symbol}: regime={regime.name} session={self.current_session}")

            dna_profile = self._compute_dna_profile(symbol, regime_df)
            self.symbol_dna_cache[symbol] = dna_profile

            # Resolve rotation once per cycle after regime is known
            if self.rotation_active:
                self._resolve_rotation()

            for strategy_name in self.strategy_list:
                key = (strategy_name, symbol)
                self._try_open_pending(key, strategy_name)

                existing = self.open_positions.get(key)
                tf = self.get_strategy_timeframe(strategy_name)
                params = self.get_strategy_params(strategy_name, symbol)
                cls = self.get_strategy_class(strategy_name)
                if cls is None:
                    continue

                df = self.get_live_ohlc(symbol, timeframe=tf, bars=bars)
                if df is None or len(df) < 50:
                    continue

                try:
                    strategy = cls(**params)
                    signal = strategy.generate_signal(df)
                    act = signal.get("action")

                    if existing and self._resolve_exit_intent(existing.get("action"), act):
                        self.close_position(key)
                        continue

                    if act in ("BUY", "SELL"):
                        if existing is None:
                            if self.position_count >= self.max_total_positions:
                                continue
                            if self.strategy_positions.get(strategy_name, 0) >= self.max_positions_per_strategy:
                                continue
                            # Rotation / blocklist gate is enforced inside open_position
                            self.open_position(strategy_name, symbol, signal,
                                              dna_profile=dna_profile, timeframe=tf)
                        elif existing.get("action") == "BUY" and act == "SELL":
                            self._pending_shorts[key] = dict(signal)
                        elif existing.get("action") == "SELL" and act == "BUY":
                            self._pending_longs[key] = dict(signal)
                except Exception as e:
                    self._log(f"Error {strategy_name}: {e}", "ERROR")
                    continue

        # Breakeven + profit lock
        if self.breakeven_trigger > 0 and self.profit_lock_fraction > 0:
            self._run_breakeven()

        self._log_equity()

    def _run_breakeven(self):
        for key, pos in list(self.open_positions.items()):
            if pos.get("status") != "open":
                continue
            ticket = pos.get("ticket")
            mt5_sym = self._resolve_mt5_symbol(pos["symbol"])
            if not mt5_sym:
                continue
            tick = mt5.symbol_info_tick(mt5_sym)
            if not tick:
                continue
            price = tick.bid if pos["action"] == "SELL" else tick.ask
            entry, tp = pos["entry_price"], pos["tp"]
            tp_dist = abs(tp - entry)
            if tp_dist == 0:
                continue
            profit = (price - entry) if pos["action"] == "BUY" else (entry - price)
            if profit >= tp_dist * self.breakeven_trigger:
                locked = profit * self.profit_lock_fraction
                new_sl = entry + locked if pos["action"] == "BUY" else entry - locked
                if (pos["action"] == "BUY" and new_sl > pos["sl"]) or \
                   (pos["action"] == "SELL" and new_sl < pos["sl"]):
                    if self._update_stop_loss(ticket, new_sl):
                        pos["sl"] = new_sl

    # ------------------------------------------------------------------------
    # STATUS / SUMMARY
    # ------------------------------------------------------------------------
    def print_status(self):
        print("\n" + "=" * 70)
        print(f"📊 STATUS: Cycle {self.cycle_count} | "
              f"Positions: {self.position_count}/{self.max_total_positions}")
        if self.current_regime:
            print(f"   Regime: {self.current_regime.name} | Session: {self.current_session}")
        if self.rotation_active and self._current_rotation_by_engine:
            print(f"   Rotation:")
            for eng, s in self._current_rotation_by_engine.items():
                p = ", ".join(s["primary_families"]) or "-"
                sec = ", ".join(s["secondary_families"]) or "-"
                print(f"     {eng:>7}: primary=[{p}]  secondary=[{sec}]")
        print("=" * 70)

    def print_final_summary(self):
        print("\n" + "=" * 70)
        print("📊 FINAL PERFORMANCE")
        print("=" * 70)
        total_t = total_p = total_w = total_l = 0
        for strat, perf in self.performance.items():
            if perf["trades"] > 0:
                wr = perf["wins"] / perf["trades"] * 100
                print(f"   {strat}: {perf['trades']} trades, ${perf['pnl']:.2f}, WR {wr:.1f}%")
                total_t += perf["trades"]; total_p += perf["pnl"]
                total_w += perf["wins"]; total_l += perf["losses"]
        if total_t:
            print(f"   TOTAL: {total_t} trades, ${total_p:.2f}, WR {total_w/total_t*100:.1f}%")
        print("=" * 70)

    def _save_session(self):
        with open(os.path.join(self.session_dir, "trades.json"), "w") as f:
            json.dump(self.trade_log, f, indent=2, default=str)
        with open(os.path.join(self.session_dir, "performance.json"), "w") as f:
            json.dump(self.performance, f, indent=2)
        if self.open_positions:
            snap = {f"{k[0]}_{k[1]}": v for k, v in self.open_positions.items()}
            with open(os.path.join(self.session_dir, "open_positions.json"), "w") as f:
                json.dump(snap, f, indent=2, default=str)

    def run(self, cycles=10, bars=200, interval=10):
        if not self.connect_mt5():
            return
        self._sync_open_positions()
        self._log(f"🚀 Starting engine (Session: {self.session_id})")
        self._log(f"   Strategies: {len(self.strategy_list)}")
        self._log(f"   Rotation: {'ENABLED' if self.rotation_active else 'disabled'}")

        if not self.demo_mode:
            print("⚠️ LIVE MODE — Type 'CONFIRM' to continue")
            if input().strip() != "CONFIRM":
                return

        try:
            for _ in range(cycles):
                self.run_cycle(bars)
                self.print_status()
                time.sleep(interval)
        except KeyboardInterrupt:
            self._log("Interrupted")
        finally:
            for key in list(self.open_positions.keys()):
                self.close_position(key)
            self.disconnect_mt5()
            self.print_final_summary()
            self._save_session()


__all__ = [
    "LiveTradingEngine",
    "RotationSchedule",
    "get_engine_for_strategy",
    "is_blocked",
    "BLOCKLIST",
    "QUANTX_AVAILABLE",
]


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--engine", choices=["legacy", "quantX", "auto"], default="auto")
    p.add_argument("--rotation-schedule", type=str, default=None)
    p.add_argument("--demo", action="store_true", default=False)
    p.add_argument("--cycles", type=int, default=100)
    p.add_argument("--interval", type=int, default=60)
    args = p.parse_args()

    engine = LiveTradingEngine(
        engine_name=args.engine,
        demo_mode=args.demo,
        rotation_schedule_path=args.rotation_schedule,
        verbose=True,
    )
    engine.run(cycles=args.cycles, interval=args.interval)
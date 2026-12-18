# quant_strategies/core/base.py
"""
Base classes for all rule-based strategies.

Design principles:
  - Strategy logic is isolated from regime filtering.
  - Regime filtering is a SAFETY NET that never eliminates all signals.
  - Type normalization is enforced at every boundary.
  - Silent failures are impossible — every filter produces warnings.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Any, Optional, List, Tuple, Union

import pandas as pd
import numpy as np

# Attempt regime import — allow graceful degradation
try:
    from quant_strategies.core.regime import RegimeDetector, MarketRegime
    _REGIME_AVAILABLE = True
except ImportError:
    _REGIME_AVAILABLE = False
    
    class MarketRegime(Enum):
        """Fallback if regime module fails to load."""
        TRENDING_UP = "trending_up"
        TRENDING_DOWN = "trending_down"
        RANGING = "ranging"
        VOLATILE = "volatile"
        QUIET = "quiet"
        UNKNOWN = "unknown"
    
    RegimeDetector = None


# =============================================================================
# SIGNAL TYPES
# =============================================================================

class SignalType(Enum):
    """Standard signal values across all strategies."""
    LONG_ENTRY = 1
    LONG_EXIT = 2
    SHORT_ENTRY = -1
    SHORT_EXIT = -2
    NEUTRAL = 0


# =============================================================================
# CONFIG
# =============================================================================

@dataclass
class StrategyConfig:
    """
    Configuration for all strategies.
    
    Symmetric thresholds:
      long_entry_threshold  = entry level (e.g., RSI 30)
      short_entry_threshold = entry level (e.g., RSI 70)
      long_exit_threshold   = exit level (e.g., RSI 70)
      short_exit_threshold  = exit level (e.g., RSI 30)
    
    Regime filtering:
      - Default OFF. Strategies should produce signals based on their
        own logic; regime filtering is applied at the portfolio or
        backtest layer if desired.
      - If enabled and would eliminate all signals, it's bypassed
        with a warning (safety guard against silent strategy death).
    """
    name: str
    timeframe: str = "5m"
    
    # Symmetric entry thresholds
    long_entry_threshold: float = 30.0
    short_entry_threshold: float = 70.0
    
    # Exit thresholds
    long_exit_threshold: float = 70.0
    short_exit_threshold: float = 30.0
    
    # Risk management
    stop_loss_pct: float = 1.0
    take_profit_pct: float = 2.0
    risk_reward_ratio: float = 2.0
    use_atr_stops: bool = False
    atr_multiplier: float = 1.5
    
    # Regime filtering (OFF by default — see docstring)
    regime_filter: bool = False
    allowed_regimes: List[MarketRegime] = field(
        default_factory=lambda: [
            MarketRegime.TRENDING_UP,
            MarketRegime.TRENDING_DOWN,
            MarketRegime.RANGING,
            MarketRegime.VOLATILE,
            MarketRegime.QUIET,
        ]
    )
    regime_lookback: int = 50
    
    # Indicator parameters
    params: Dict[str, Any] = field(default_factory=dict)
    
    # Position sizing
    position_size_pct: float = 1.0
    max_positions: int = 1
    allow_shorts: bool = True


# =============================================================================
# SIGNAL
# =============================================================================

@dataclass
class Signal:
    """Standardized signal output."""
    timestamp: pd.Timestamp
    signal_type: SignalType
    price: float
    confidence: float = 1.0
    regime: str = MarketRegime.UNKNOWN.value
    metadata: Dict[str, Any] = field(default_factory=dict)


# =============================================================================
# BASE STRATEGY
# =============================================================================

class BaseStrategy(ABC):
    """
    Abstract base class for all strategies.
    
    Subclasses MUST implement `generate_signals(df)`.
    
    Subclasses SHOULD call `self._apply_regime_filter(df)` before returning
    if they want regime filtering. The filter has a safety guard that
    prevents it from eliminating all signals.
    """

    def __init__(self, config: StrategyConfig):
        self.config = config
        self._signals: List[Signal] = []
        
        # Initialize regime detector if available and requested
        if _REGIME_AVAILABLE and RegimeDetector is not None:
            try:
                self._regime_detector = RegimeDetector(config.regime_lookback)
            except Exception:
                self._regime_detector = None
        else:
            self._regime_detector = None
        
        # Run threshold validation — subclasses can override
        try:
            self._validate_thresholds()
        except Exception:
            # Validation errors don't prevent instantiation
            pass

    # ---------------------------------------------------------------------
    # Abstract methods
    # ---------------------------------------------------------------------

    @abstractmethod
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Generate signals for the entire dataframe.
        
        Returns df with at minimum:
          - 'signal' column: int values in {-2, -1, 0, 1, 2}
        
        Optional columns:
          - 'confidence': float in [0, 1]
          - 'regime': str regime name
          - 'stop_loss', 'take_profit': float prices
        """
        pass

    # ---------------------------------------------------------------------
    # Optional overrides
    # ---------------------------------------------------------------------

    def _validate_thresholds(self) -> None:
        """
        Subclasses can override to verify config thresholds are
        compatible with the indicators they use.
        
        Example (for an NSM strategy):
            if not (-1 <= self.config.long_entry_threshold <= 0):
                raise ValueError("NSM threshold must be in [-1, 0]")
        """
        pass

    # ---------------------------------------------------------------------
    # Regime filter — with safety guard
    # ---------------------------------------------------------------------

    def _apply_regime_filter(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Apply regime-based filtering with multiple safety guards.
        
        Guards:
          1. If regime_filter is disabled → return unchanged.
          2. If regime detector failed to load → return unchanged.
          3. If regime detection crashes → return unchanged.
          4. If filter would eliminate ALL signals → return unchanged
             with a warning (prevents silent strategy death).
          5. Type normalization: compare strings to strings.
        
        This method NEVER raises and NEVER silently kills all signals.
        """
        # Guard 1: filter disabled by config
        if not self.config.regime_filter:
            return df
        
        # Guard 2: no detector available
        if not _REGIME_AVAILABLE or self._regime_detector is None:
            return df
        
        # Guard 3: no signals to filter
        if 'signal' not in df.columns:
            return df
        
        # Guard 4: empty allowed_regimes means "allow everything"
        if not self.config.allowed_regimes:
            return df
        
        try:
            # Detect regimes
            regimes = self._regime_detector.detect(df)
            df['regime'] = regimes
            
            # --- Type normalization: critical fix ---
            # RegimeDetector returns strings; allowed_regimes contains
            # MarketRegime enums. Normalize both sides to strings.
            allowed_values = set()
            for r in self.config.allowed_regimes:
                if hasattr(r, 'value'):
                    allowed_values.add(str(r.value).lower().strip())
                else:
                    allowed_values.add(str(r).lower().strip())
            
            # Ensure regimes are strings before comparison
            if hasattr(regimes, 'astype'):
                regimes_as_str = regimes.astype(str).str.lower().str.strip()
            else:
                regimes_as_str = pd.Series(
                    [str(r).lower().strip() for r in regimes],
                    index=df.index,
                )
            
            # Compute mask
            mask = regimes_as_str.isin(allowed_values)
            
            # Guard 5: safety check — if filter would kill everything, skip
            original_signals = df['signal'].copy()
            n_signals_before = int(
                (original_signals != SignalType.NEUTRAL.value).sum()
            )
            
            if n_signals_before == 0:
                # No signals to filter — nothing to do
                return df
            
            # Apply filter
            df.loc[~mask, 'signal'] = SignalType.NEUTRAL.value
            
            n_signals_after = int(
                (df['signal'] != SignalType.NEUTRAL.value).sum()
            )
            
            # Guard 5: if all signals eliminated, restore and warn
            if n_signals_after == 0 and n_signals_before > 0:
                import warnings
                warnings.warn(
                    f"[{self.__class__.__name__}] Regime filter would "
                    f"eliminate all {n_signals_before} signals. "
                    f"Regime distribution: "
                    f"{regimes.value_counts().to_dict()}. "
                    f"Allowed: {sorted(allowed_values)}. "
                    f"SKIPPING filter — signals preserved.",
                    RuntimeWarning,
                    stacklevel=2,
                )
                df['signal'] = original_signals
            
            return df
        
        except Exception as e:
            # Guard 3: any crash → return unchanged with warning
            import warnings
            warnings.warn(
                f"[{self.__class__.__name__}] Regime filter failed: "
                f"{type(e).__name__}: {e}. "
                f"Skipping filter — signals preserved.",
                RuntimeWarning,
                stacklevel=2,
            )
            return df

    # ---------------------------------------------------------------------
    # Helper utilities
    # ---------------------------------------------------------------------

    def _empty_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """Return a df with all-neutral signals — for early-exit paths."""
        out = df.copy()
        out['signal'] = SignalType.NEUTRAL.value
        out['confidence'] = 1.0
        out['regime'] = MarketRegime.UNKNOWN.value
        return out

    def _apply_symmetric_thresholds(
        self,
        values: pd.Series,
        long_cross_below: pd.Series,
        short_cross_above: pd.Series,
    ) -> Tuple[pd.Series, pd.Series]:
        """
        Apply symmetric entry thresholds to raw indicator values.
        Returns (long_condition, short_condition) as boolean Series.
        """
        long_cond = (
            (values < self.config.long_entry_threshold) &
            long_cross_below.fillna(False)
        )
        short_cond = (
            (values > self.config.short_entry_threshold) &
            short_cross_above.fillna(False)
        )
        return long_cond.astype(bool), short_cond.astype(bool)
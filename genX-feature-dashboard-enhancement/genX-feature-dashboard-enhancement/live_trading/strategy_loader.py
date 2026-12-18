"""
strategy_loader.py — Runtime strategy discovery for GenX live engine.

Discovers all strategies from quant_strategies.STRATEGY_REGISTRY and wraps
them into the generate_signal(df) → dict interface expected by
live_trading_ml_gate_v2.py.

No hardcoded lists — new strategies added to quantX are automatically
available in the live engine on next restart.
"""
import sys
import traceback
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


# =============================================================================
# PATH BOOTSTRAP
# =============================================================================

def _ensure_quantx_path():
    """Add quantX root to sys.path if not already there."""
    candidates = [
        Path(r"C:\Users\PC\GenomeX\quantX"),
        Path(__file__).parent,
        Path(__file__).parent.parent,
        Path(__file__).parent.parent / "quantX",
    ]
    for p in candidates:
        if p.exists() and str(p) not in sys.path:
            sys.path.insert(0, str(p))


_ensure_quantx_path()


# =============================================================================
# UNIVERSAL ADAPTER
# =============================================================================

class QuantXStrategyAdapter:
    """Universal adapter wrapping any quantX BaseStrategy to GenX interface."""

    strategy_name = "unknown"

    def __init__(self, strategy_name: str = None, **params):
        from quant_strategies.strategies import get_strategy
        from quant_strategies.core.base import StrategyConfig

        name = strategy_name or getattr(type(self), "strategy_name", None)
        if not name or name == "unknown":
            raise ValueError(
                f"strategy_name is required for {type(self).__name__}"
            )

        self.strategy_name = name
        self.stop_loss_pct = float(params.pop('stop_loss_pct', 1.0))
        self.take_profit_pct = float(params.pop('take_profit_pct', 2.0))
        self.min_bars = int(params.pop('min_bars', 100))

        cfg = StrategyConfig(
            name=name,
            regime_filter=False,
            params=params,
        )
        self.strategy = get_strategy(name, cfg)

    def generate_signal(self, df: pd.DataFrame) -> dict:
        """Called by GenX engine per bar."""
        if df is None or len(df) < self.min_bars:
            return {}

        df_lower = df.copy()
        df_lower.columns = [str(c).lower() for c in df_lower.columns]

        if 'volume' not in df_lower.columns:
            if 'tick_volume' in df_lower.columns:
                df_lower['volume'] = df_lower['tick_volume'].astype(float)
            else:
                df_lower['volume'] = 1.0

        try:
            sig_df = self.strategy.generate_signals(df_lower)
        except Exception:
            return {}

        if sig_df is None or 'signal' not in sig_df.columns or len(sig_df) == 0:
            return {}

        signal_val = int(sig_df['signal'].iloc[-1])
        current_price = float(df_lower['close'].iloc[-1])

        if signal_val == 1:
            return {
                'action': 'BUY',
                'entry': current_price,
                'stop_loss': current_price * (1 - self.stop_loss_pct / 100),
                'take_profit': current_price * (1 + self.take_profit_pct / 100),
            }
        elif signal_val == -1:
            return {
                'action': 'SELL',
                'entry': current_price,
                'stop_loss': current_price * (1 + self.stop_loss_pct / 100),
                'take_profit': current_price * (1 - self.take_profit_pct / 100),
            }
        elif signal_val == 2:
            return {'action': 'CLOSE_LONG'}
        elif signal_val == -2:
            return {'action': 'CLOSE_SHORT'}

        return {}


# =============================================================================
# CLASS FACTORY — CRITICAL: uses `strat_name` to avoid shadowing
# =============================================================================

def _make_adapter_class(strat_name: str, defaults: Optional[dict] = None):
    """Return a class whose __init__ pre-binds the strategy name."""
    defaults = defaults or {}

    class BoundAdapter(QuantXStrategyAdapter):
        strategy_name = strat_name

        def __init__(self, **params):
            merged = {**defaults, **params}
            super().__init__(strategy_name=strat_name, **merged)

    BoundAdapter.__name__ = f"Adapter_{strat_name}"
    BoundAdapter.__qualname__ = BoundAdapter.__name__
    return BoundAdapter


# =============================================================================
# REGISTRY BUILDER
# =============================================================================

def build_quantx_registry(
    prefix: str = "quantX",
    disabled: Optional[List[str]] = None,
    verbose: bool = True,
) -> Tuple[Dict[str, type], Dict[str, dict]]:
    """Discover all strategies from quantX."""
    disabled = set(disabled or [])

    try:
        from quant_strategies.strategies import STRATEGY_REGISTRY
    except Exception as e:
        if verbose:
            print(f"⚠ Could not import quant_strategies: {e}")
        return {}, {}

    class_map = {}
    default_params = {}

    for strat_name in sorted(STRATEGY_REGISTRY.keys()):
        if strat_name in disabled:
            continue

        display_name = f"{prefix}: {strat_name}"
        defaults = {
            'stop_loss_pct': 1.0,
            'take_profit_pct': 2.0,
            'min_bars': 100,
        }

        try:
            class_map[display_name] = _make_adapter_class(strat_name, defaults)
            default_params[display_name] = dict(defaults)
        except Exception as e:
            if verbose:
                print(f"⚠ Could not create adapter for {strat_name}: {e}")
            continue

    if verbose:
        print(f"✓ Discovered {len(class_map)} quantX strategies")

    return class_map, default_params


# =============================================================================
# REGISTRATION
# =============================================================================

def auto_register(
    existing_class_map: dict,
    existing_default_params: dict = None,
    prefix: str = "quantX",
    disabled: Optional[List[str]] = None,
    verbose: bool = True,
) -> int:
    """Register all quantX strategies into an existing class map."""
    if existing_default_params is None:
        existing_default_params = {}

    new_classes, new_params = build_quantx_registry(
        prefix=prefix, disabled=disabled, verbose=verbose,
    )

    n_added = 0
    for name, cls in new_classes.items():
        if name not in existing_class_map:
            existing_class_map[name] = cls
            n_added += 1

    for name, params in new_params.items():
        if name not in existing_default_params:
            existing_default_params[name] = params

    if verbose:
        print(f"✓ Registered {n_added} new quantX strategies "
              f"(total: {len(existing_class_map)})")

    return n_added


# =============================================================================
# HELPERS
# =============================================================================

def list_quantx_strategies(prefix: str = "quantX") -> List[str]:
    class_map, _ = build_quantx_registry(prefix=prefix, verbose=False)
    return sorted(class_map.keys())


def list_quantx_raw_names(prefix: str = "quantX") -> List[str]:
    class_map, _ = build_quantx_registry(prefix=prefix, verbose=False)
    return [n[len(prefix) + 2:] for n in sorted(class_map.keys())]


def verify_imports(verbose: bool = True) -> bool:
    """Sanity check that the loader works end-to-end."""
    checks = []

    try:
        from quant_strategies.strategies import STRATEGY_REGISTRY
        checks.append(("Registry import", True, f"{len(STRATEGY_REGISTRY)} strategies"))
    except Exception as e:
        checks.append(("Registry import", False, str(e)))
        if verbose:
            for name, ok, detail in checks:
                icon = "✓" if ok else "✗"
                print(f"  {icon} {name}: {detail}")
        return False

    class_map = {}
    try:
        class_map, _ = build_quantx_registry(verbose=False)
        checks.append(("Adapter build", True, f"{len(class_map)} adapters"))
    except Exception as e:
        checks.append(("Adapter build", False, str(e)))

    adapter = None
    try:
        test_name = next(iter(class_map.keys()))
        AdapterClass = class_map[test_name]
        adapter = AdapterClass()
        checks.append(("Adapter instantiation", True, test_name))
    except Exception as e:
        checks.append(("Adapter instantiation", False, str(e)))

    try:
        if adapter is None:
            raise RuntimeError("no adapter to test")
        n = 500
        rng = np.random.default_rng(42)
        returns = rng.normal(0, 0.01, n)
        close = 100 * np.exp(np.cumsum(returns))
        df = pd.DataFrame({
            'open': close * (1 + rng.normal(0, 0.0005, n)),
            'high': close * (1 + np.abs(rng.normal(0, 0.002, n))),
            'low':  close * (1 - np.abs(rng.normal(0, 0.002, n))),
            'close': close,
            'volume': np.full(n, 1000.0),
        }, index=pd.date_range('2025-01-01', periods=n, freq='5min'))

        signal = adapter.generate_signal(df)
        valid_keys = {'BUY', 'SELL', 'CLOSE_LONG', 'CLOSE_SHORT'}
        if signal == {} or signal.get('action') in valid_keys:
            checks.append(("Signal generation", True,
                           signal.get('action', 'no_action')))
        else:
            checks.append(("Signal generation", False,
                           f"invalid: {signal.get('action')}"))
    except Exception as e:
        checks.append(("Signal generation", False, str(e)))

    if verbose:
        print("\n=== strategy_loader verification ===")
        for name, ok, detail in checks:
            icon = "✓" if ok else "✗"
            print(f"  {icon} {name}: {detail}")
        print()

    return all(ok for _, ok, _ in checks)


# =============================================================================
# CLI
# =============================================================================

if __name__ == '__main__':
    import sys as _sys

    print("=" * 70)
    print("  strategy_loader.py — diagnostics")
    print("=" * 70)
    print()

    ok = verify_imports(verbose=True)

    if not ok:
        print("✗ Verification FAILED")
        _sys.exit(1)

    strategies = list_quantx_strategies()
    print(f"Available strategies ({len(strategies)}):")
    for s in strategies:
        print(f"  {s}")

    print()
    print("=" * 70)
    print("  ✓ strategy_loader.py is working")
    print("=" * 70)
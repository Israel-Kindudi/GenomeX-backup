ENGINE_WRAPPER_CODE = '''
"""
rotation_engine.py — production wrapper for the GenX engine.

Loads a rotation schedule, resolves the active matrix for the current
(engine, regime, day-of-week), and enforces allow/block + size multipliers
on top of the base LiveTradingEngine.

Usage:
    from live_trading.rotation_engine import RotatedLiveTradingEngine

    engine = RotatedLiveTradingEngine(
        schedule_path="rotation_matrices_v2/rotation_schedule.json",
        base_engine_args={
            "symbols": None,
            "strategy_list": None,
            "demo_mode": False,
            "enable_stacking": True,
            "max_size_multiplier": 1.5,
        }
    )
    engine.run(cycles=1000, bars=500, interval=60)
"""

import json
import os
from datetime import datetime
from pathlib import Path

from live_trading.live_trading_ml_gate_v2 import LiveTradingEngine
from mining.market_regime_detector_live import Regime


class RotatedLiveTradingEngine(LiveTradingEngine):
    """Extends LiveTradingEngine with rotation scheduling."""

    def __init__(self, schedule_path, base_engine_args=None, **kwargs):
        self.schedule_path = schedule_path
        self.schedule_dir = Path(schedule_path).parent

        # Load schedule
        with open(schedule_path, "r") as f:
            self.schedule = json.load(f)

        self._matrix_cache = {}  # (family_name) → parsed allow-config dict
        self._active_engine = base_engine_args.get("engine", "legacy") if base_engine_args else "legacy"
        self._current_family = None
        self._current_allow = None
        self._rotation_log = []

        # Merge kwargs
        merged_args = dict(base_engine_args or {})
        merged_args.update(kwargs)

        # Ensure stacking is on (we use size multipliers)
        merged_args["enable_stacking"] = True

        # Initialize parent
        super().__init__(**merged_args)

        self._log(
            f"🔁 Rotation schedule loaded: {len(self.schedule['matrices'])} matrices"
        )
        self._log(
            f"   Routing engines: {list(self.schedule['routing'].keys())}"
        )

    def _load_family_matrix(self, family_name):
        """Load and cache an allow-config for a matrix family."""
        if family_name in self._matrix_cache:
            return self._matrix_cache[family_name]

        info = self.schedule["matrices"].get(family_name)
        if not info:
            return None

        allow_path = self.schedule_dir / info["allow_file"]
        if not allow_path.exists():
            self._log(f"⚠️ Matrix file missing: {allow_path}", "WARNING")
            return None

        with open(allow_path, "r") as f:
            allow_config = json.load(f)

        # Build fast-lookup structures
        allow_config["_allow_set"] = set(
            (c["strategy"], c["symbol"], c["regime"], c["session"])
            for c in allow_config["cells"]
        )
        allow_config["_size_map"] = {
            (c["strategy"], c["symbol"], c["regime"], c["session"]): c["size_pct"]
            for c in allow_config["cells"]
        }

        self._matrix_cache[family_name] = allow_config
        return allow_config

    def _resolve_active_family(self):
        """Determine which matrix family should be active right now."""
        if self.current_regime is None:
            return None

        regime_name = self.current_regime.name
        engine = self._active_engine

        # Look up routing for our engine
        engine_routing = self.schedule["routing"].get(engine, {})

        # Try exact regime match first
        family = engine_routing.get(regime_name)
        if family:
            return family

        # Fallback: engine's "ANY" family (regime-agnostic)
        family = engine_routing.get("ANY")
        if family:
            return family

        # No match — no matrix for this regime under this engine
        return None

    def _day_of_week(self):
        return datetime.now().strftime("%A")

    def _is_allowed(self, strategy, symbol, regime, session):
        """Check if (strategy, symbol, regime, session) is allowed in current matrix."""
        if self._current_allow is None:
            return False, 0, "no_matrix_active"

        allow_set = self._current_allow["_allow_set"]
        size_map = self._current_allow["_size_map"]

        # Try exact match (all 4 dims)
        key = (strategy, symbol, regime, session)
        if key in allow_set:
            return True, size_map[key], "exact_match"

        # Try with regime=ANY
        key = (strategy, symbol, "ANY", session)
        if key in allow_set:
            return True, size_map[key], "regime_any"

        # Try with session=ANY
        key = (strategy, symbol, regime, "ANY")
        if key in allow_set:
            return True, size_map[key], "session_any"

        # Try fully generic
        key = (strategy, symbol, "ANY", "ANY")
        if key in allow_set:
            return True, size_map[key], "fully_generic"

        return False, 0, "not_in_matrix"

    def run_cycle(self, bars=200):
        """Override run_cycle to inject rotation logic before each cycle."""
        # Resolve active family
        active_family = self._resolve_active_family()
        day = self._day_of_week()

        # Check day-level gating
        allowed_tiers = self.schedule["day_rotation"].get(day, [])
        if not allowed_tiers:
            self._log(f"🔁 {day}: engine OFF per day_rotation")
            return  # skip this cycle

        if active_family:
            # Check if this family's confidence tier is allowed today
            # (e.g., "legacy__strong__WEAK_TREND" has tier "strong")
            parts = active_family.split("__")
            if len(parts) >= 2 and parts[1] not in allowed_tiers:
                self._log(
                    f"🔁 {day}: family {active_family} (tier '{parts[1]}') "
                    f"not allowed today — trying fallback"
                )
                # Try the 'strong' version as fallback
                fallback = active_family.replace(parts[1], "strong")
                if fallback in self.schedule["matrices"]:
                    active_family = fallback
                    self._log(f"   → falling back to {fallback}")

        if active_family != self._current_family:
            self._log(f"🔁 Rotation active: {active_family} (day: {day})")
            self._current_family = active_family
            self._current_allow = self._load_family_matrix(active_family)
            self._rotation_log.append({
                "timestamp": datetime.now().isoformat(),
                "family": active_family,
                "day": day,
                "regime": self.current_regime.name if self.current_regime else "UNKNOWN",
            })

        # Call parent cycle
        return super().run_cycle(bars)

    def open_position(self, strategy_name, symbol, signal, dna_profile=None, timeframe=None):
        """Override to enforce rotation allow-list."""
        # Determine regime/session
        regime = self.current_regime.name if self.current_regime else "UNKNOWN"
        session = self.current_session or "UNKNOWN"

        # Check allow-list
        allowed, size_pct, reason = self._is_allowed(strategy_name, symbol, regime, session)

        if not allowed:
            self._log(
                f"🚫 ROTATION BLOCK: {strategy_name} on {symbol} "
                f"[{regime} × {session}] — {reason}"
            )
            self._log_event("trade_blocked", {
                "strategy": strategy_name,
                "symbol": symbol,
                "regime": regime,
                "session": session,
                "reason": reason,
                "block_key": "rotation_allowlist",
                "active_family": self._current_family,
            })
            return None

        # Override size multiplier with our value (overrides prob_matrix)
        signal = dict(signal)  # don't mutate caller's signal
        signal["_rotation_size_pct"] = size_pct

        return super().open_position(
            strategy_name, symbol, signal,
            dna_profile=dna_profile, timeframe=timeframe
        )

    def _calculate_lot(self, symbol, entry_price, stop_loss, size_multiplier=1.0):
        """Override to apply rotation size override if present."""
        # Check if size_multiplier was set by rotation
        rotation_multiplier = getattr(self, "_pending_rotation_multiplier", None)
        if rotation_multiplier is not None:
            size_multiplier = rotation_multiplier
            self._pending_rotation_multiplier = None

        return super()._calculate_lot(symbol, entry_price, stop_loss, size_multiplier)
'''

wrapper_path = CLEANED / "rotation_engine.py"
with open(wrapper_path, "w") as f:
    f.write(ENGINE_WRAPPER_CODE)

print(f"✅ Engine wrapper: {wrapper_path}")
print(f"   Copy this into live_trading/rotation_engine.py in the project")
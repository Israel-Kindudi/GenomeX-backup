"""
edge_matrix_router.py — Schedule-driven matrix routing for the GenX live engine.

Loads matrix_rotation.json and answers the question:
  "Is this (strategy, symbol, regime, session, day) combination allowed to trade?"

And if so:
  "Which matrix authorized it, and what size multiplier should it use?"

Design:
  - One file, zero external dependencies beyond stdlib + JSON
  - Loads once at startup, caches all matrix files
  - O(1) lookups per trade decision
  - All fallbacks are permissive (allow) unless explicitly denied
  - Date-aware: day_rotation schedule governs which phases are active
  - Role ↔ phase mapping bridges schedule vocabulary ("primary"/"secondary")
    and day vocabulary ("strong"/"weak")

Full replacement — do not patch. Save as-is.
"""
import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple


# ============================================================================
# ROLE ↔ PHASE MAPPING
# ============================================================================

# Schedule uses "primary"/"secondary"/"any" for matrix role
# Day rotation uses "strong"/"weak" for active phases
# These are equivalent vocabularies
ROLE_TO_PHASE = {
    "primary":   "strong",
    "secondary": "weak",
    "strong":    "strong",
    "weak":      "weak",
    "any":       "any",
}


# ============================================================================
# RESULT TYPE
# ============================================================================

@dataclass
class EdgeDecision:
    """Result of a trade permission query."""
    allowed: bool                    # True = trade is permitted
    multiplier: float                # brokered size factor from the probability cell
    matrix_name: str                 # which matrix authorized (empty if blocked)
    reason: str                      # explanation if blocked
    day_phase: str                   # "strong" | "weak" | "" (blocked)
    engine: str                      # "legacy" | "quantX"
    win_rate: Optional[float] = None
    sample_count: int = 0
    expected_pnl: Optional[float] = None


# ============================================================================
# ROUTER
# ============================================================================

class EdgeMatrixRouter:
    """
    Central router enforcing the edge-map schedule.

    Responsibilities:
      - Load matrix_rotation.json at startup
      - Cache all prob and allow matrix files
      - Answer per-trade permission queries with matrix source + multiplier
      - Respect day-of-week phase rotation (Mon-Fri strong/weak, weekends off)
      - Translate "primary"/"secondary" roles to "strong"/"weak" phases
    """

    def __init__(
        self,
        rotation_path: str = "optimized_strategies/matrix_rotation.json",
        matrix_dir: str = "optimized_strategies",
        verbose: bool = True,
        weekend_trading_enabled: Optional[bool] = None,
    ):
        self.rotation_path = rotation_path
        self.matrix_dir = matrix_dir
        self.verbose = verbose
        self.weekend_trading_enabled = weekend_trading_enabled

        # Loaded state
        self._rotation: dict = {}
        self._matrices: Dict[str, dict] = {}
        self._prob_cache: Dict[str, dict] = {}
        self._allow_cache: Dict[str, dict] = {}
        self._loaded = False

        # Diagnostics
        self._stats = {
            "matrices_loaded": 0,
            "prob_loaded": 0,
            "allow_loaded": 0,
            "prob_missing": [],
            "allow_missing": [],
        }

    # ------------------------------------------------------------------------
    # LOAD
    # ------------------------------------------------------------------------

    def load(self) -> bool:
        """Load rotation file + all referenced matrix files."""
        path = self._find_rotation_file()
        if path is None:
            if self.verbose:
                print(
                    f"[EdgeMatrixRouter] ⚠ Rotation file not found. "
                    f"Checked: {self.rotation_path}, "
                    f"{Path(self.matrix_dir) / 'matrix_rotation.json'}, "
                    f"{Path(self.matrix_dir) / 'rotation_schedule.json'}"
                )
            return False

        try:
            with open(path, "r", encoding="utf-8") as f:
                self._rotation = json.load(f)
        except Exception as e:
            if self.verbose:
                print(f"[EdgeMatrixRouter] ⚠ Failed to parse {path}: {e}")
            return False

        self._matrices = self._rotation.get("matrices", {})
        self._stats["matrices_loaded"] = len(self._matrices)

        # Load each matrix's prob + allow files
        for name, spec in self._matrices.items():
            prob_file = spec.get("prob_file")
            if prob_file:
                if self._load_prob_matrix(name, prob_file):
                    self._stats["prob_loaded"] += 1
                else:
                    self._stats["prob_missing"].append((name, prob_file))

            allow_file = spec.get("allow_file")
            if allow_file:
                if self._load_allow_matrix(name, allow_file):
                    self._stats["allow_loaded"] += 1
                else:
                    self._stats["allow_missing"].append((name, allow_file))

        self._loaded = True

        if self.verbose:
            version = self._rotation.get("version", "?")
            n_mat = self._stats["matrices_loaded"]
            n_prob = self._stats["prob_loaded"]
            n_allow = self._stats["allow_loaded"]
            weekend_enabled, source = self._weekend_trading_status()
            print(
                f"[EdgeMatrixRouter] ✓ Loaded schedule {version} — "
                f"{n_mat} matrices (prob: {n_prob}, allow: {n_allow})"
            )
            print(
                f"[EdgeMatrixRouter] Weekend trading: "
                f"{'ENABLED' if weekend_enabled else 'DISABLED'} "
                f"(source: {source})"
            )
            if not weekend_enabled:
                print(
                    "[EdgeMatrixRouter] To enable weekends, set "
                    "GENX_WEEKEND_TRADING=1 or set "
                    "\"weekend_trading.enabled\": true and provide "
                    "Saturday/Sunday phases plus corresponding prob/allow "
                    "matrix entries."
                )
            elif not self._weekend_schedule_configured():
                print(
                    "[EdgeMatrixRouter] ⚠ Weekend trading is enabled, but "
                    "Saturday/Sunday have no phases or matrix coverage."
                )
            if self._stats["prob_missing"]:
                print(
                    f"[EdgeMatrixRouter]   ⚠ Missing prob files: "
                    f"{len(self._stats['prob_missing'])}"
                )
            if self._stats["allow_missing"]:
                print(
                    f"[EdgeMatrixRouter]   ⚠ Missing allow files: "
                    f"{len(self._stats['allow_missing'])}"
                )

        return True

    def _find_rotation_file(self) -> Optional[Path]:
        """Search multiple candidate paths for the rotation schedule."""
        candidates = [
            Path(self.rotation_path),
            Path(self.matrix_dir) / "matrix_rotation.json",
            Path(self.matrix_dir) / "rotation_schedule.json",
            Path("optimized_strategies") / "matrix_rotation.json",
            Path("rotation_matrices_v2") / "rotation_schedule.json",
            Path("rotation_matrices_v2") / "matrix_rotation.json",
            Path(".") / "matrix_rotation.json",
            Path(".") / "rotation_schedule.json",
        ]
        for p in candidates:
            if p.exists():
                return p
        return None

    def _load_prob_matrix(self, matrix_name: str, filename: str) -> bool:
        if matrix_name in self._prob_cache:
            return True
        path = self._resolve_matrix_path(filename)
        if path is None or not path.exists():
            return False
        try:
            with open(path, "r", encoding="utf-8") as f:
                self._prob_cache[matrix_name] = json.load(f)
            return True
        except Exception:
            return False

    def _load_allow_matrix(self, matrix_name: str, filename: str) -> bool:
        if matrix_name in self._allow_cache:
            return True
        path = self._resolve_matrix_path(filename)
        if path is None or not path.exists():
            return False
        try:
            with open(path, "r", encoding="utf-8") as f:
                self._allow_cache[matrix_name] = json.load(f)
            return True
        except Exception:
            return False

    def _resolve_matrix_path(self, filename: str) -> Optional[Path]:
        """Try multiple base dirs for a matrix file."""
        if not filename:
            return None
        # Absolute
        p = Path(filename)
        if p.is_absolute():
            return p
        # Relative bases
        for base in (
            self.matrix_dir,
            "optimized_strategies",
            "rotation_matrices_v2",
            ".",
            "",
        ):
            if not base and filename.startswith("./"):
                continue
            candidate = Path(base) / filename if base else Path(filename)
            if candidate.exists():
                return candidate
        return None

    # ------------------------------------------------------------------------
    # DAY / PHASE RESOLUTION
    # ------------------------------------------------------------------------

    def _resolve_day_and_phases(
        self,
        timestamp: datetime,
    ) -> Tuple[str, List[str]]:
        """
        Return (day_name, phases).

        Phases come from day_rotation in the schedule.
        Empty list = no trading today.
        """
        day_names = [
            "Monday", "Tuesday", "Wednesday", "Thursday",
            "Friday", "Saturday", "Sunday",
        ]
        day = day_names[timestamp.weekday()]
        if day in ("Saturday", "Sunday"):
            weekend_enabled, _ = self._weekend_trading_status()
            if not weekend_enabled:
                return day, []
        rotation = self._rotation.get("day_rotation", {})
        phases = rotation.get(day, [])
        return day, list(phases)

    def _weekend_trading_status(self) -> Tuple[bool, str]:
        """Return (enabled, source) for weekend routing."""
        if self.weekend_trading_enabled is not None:
            return bool(self.weekend_trading_enabled), "constructor"

        env_value = os.getenv("GENX_WEEKEND_TRADING")
        if env_value is not None:
            normalized = env_value.strip().lower()
            if normalized in ("1", "true", "yes", "on", "enable", "enabled"):
                return True, "GENX_WEEKEND_TRADING"
            if normalized in ("0", "false", "no", "off", "disable", "disabled"):
                return False, "GENX_WEEKEND_TRADING"

        config = self._rotation.get("weekend_trading", {})
        if isinstance(config, dict) and "enabled" in config:
            return bool(config["enabled"]), "schedule.weekend_trading.enabled"
        return False, "default (disabled)"

    def _weekend_schedule_configured(self) -> bool:
        """Require non-empty Saturday/Sunday phases and routed matrix coverage."""
        rotation = self._rotation.get("day_rotation", {})
        if not rotation.get("Saturday") or not rotation.get("Sunday"):
            return False
        routing = self._rotation.get("routing", {})
        for engine_routing in routing.values():
            if not isinstance(engine_routing, dict):
                continue
            for matrix_list in engine_routing.values():
                if not isinstance(matrix_list, list) or not matrix_list:
                    continue
                for name in matrix_list:
                    spec = self._matrices.get(name, {})
                    if spec.get("prob_file") and spec.get("allow_file"):
                        return True
        return False

    # ------------------------------------------------------------------------
    # ENGINE CLASSIFICATION
    # ------------------------------------------------------------------------

    @staticmethod
    def _classify_engine(strategy_name: str) -> str:
        """
        Map strategy name to engine: "legacy" or "quantX".
        quantX strategies have the "quantX:" prefix.
        """
        if not strategy_name:
            return "legacy"
        name_lower = strategy_name.lower()
        if name_lower.startswith("quantx:") or name_lower.startswith("quantx "):
            return "quantX"
        return "legacy"

    # ------------------------------------------------------------------------
    # MATRIX RESOLUTION
    # ------------------------------------------------------------------------

    def _candidate_matrices(
        self,
        engine: str,
        regime: str,
        phases: List[str],
    ) -> List[str]:
        """
        Return ordered candidate matrix names for (engine, regime, phases).

        Priority:
          1. Regime-specific matrices in routing[engine][regime]
          2. Fallback to routing[engine]["ANY"]
          3. Filter to matrices whose ROLE maps to today's PHASES

        CRITICAL: The schedule uses two vocabularies:
          - matrices[name].role:  "primary" | "secondary"
          - day_rotation[day]:    "strong"  | "weak"

        ROLE_TO_PHASE maps primary→strong, secondary→weak, and any→all phases.
        """
        routing = self._rotation.get("routing", {})
        engine_routing = routing.get(engine, {})

        matrix_names = engine_routing.get(regime, [])
        if not matrix_names:
            matrix_names = engine_routing.get("ANY", [])
        if not matrix_names:
            matrix_prefix = f"{engine}__"
            matrix_names = [
                name for name in self._matrices
                if name.startswith(matrix_prefix) and name.endswith("__ANY")
            ]

        if not matrix_names:
            return []

        phase_set = set(phases)
        filtered = []

        for name in matrix_names:
            spec = self._matrices.get(name, {})
            role = spec.get("role", "primary")
            matrix_phase = ROLE_TO_PHASE.get(role, role)

            # Match if the matrix's phase is in today's active phases
            if matrix_phase == "any" or matrix_phase in phase_set:
                filtered.append(name)
            # Empty phases (unconfigured day) → permissive fallback
            elif not phases:
                filtered.append(name)

        return filtered

    # ------------------------------------------------------------------------
    # DECISION — main API
    # ------------------------------------------------------------------------

    def decide(
        self,
        strategy: str,
        symbol: str,
        regime: str,
        session: str,
        timestamp: Optional[datetime] = None,
        min_win_rate: Optional[float] = None,
        min_samples: int = 0,
        require_positive_expected_pnl: bool = False,
    ) -> EdgeDecision:
        """
        Full permission + size resolution for a prospective trade.

        Args:
            strategy:  strategy display name (e.g. "quantX: adx_trend")
            symbol:    symbol name (e.g. "BreakX 1200")
            regime:    regime string (e.g. "STRONG_TREND_UP")
            session:   session string (e.g. "LONDON")
            timestamp: defaults to now

        Returns:
            EdgeDecision — see dataclass definition.
        """
        if not self._loaded:
            return EdgeDecision(
                allowed=False,
                multiplier=1.0,
                matrix_name="",
                reason="schedule_not_loaded",
                day_phase="",
                engine="",
            )

        timestamp = timestamp or datetime.now()
        engine = self._classify_engine(strategy)
        day, phases = self._resolve_day_and_phases(timestamp)

        # No active phases today → block everything
        if not phases:
            return EdgeDecision(
                allowed=False,
                multiplier=1.0,
                matrix_name="",
                reason=f"no_active_phase_today ({day})",
                day_phase="",
                engine=engine,
            )

        # Regime normalization
        regime_key = regime or "ANY"

        candidates = self._candidate_matrices(engine, regime_key, phases)
        if not candidates:
            return EdgeDecision(
                allowed=False,
                multiplier=1.0,
                matrix_name="",
                reason=(
                    f"no_matrix_for (engine={engine}, regime={regime_key}, "
                    f"day={day}, phases={phases})"
                ),
                day_phase="",
                engine=engine,
            )

        confidence_rejection = None
        # Try candidates in schedule order; confidence thresholds may reject
        # one matrix and allow a stronger scheduled fallback to qualify.
        for matrix_name in candidates:
            matrix_spec = self._matrices.get(matrix_name, {})
            matrix_regime = matrix_spec.get(
                "regime",
                "ANY" if matrix_name.endswith("__ANY") else regime_key,
            )
            if (matrix_spec.get("allow_file")
                    and matrix_name not in self._allow_cache):
                continue
            allow = self._allow_cache.get(matrix_name, {})
            if not self._is_allowed_by_matrix(
                allow, strategy, symbol, matrix_regime, session,
            ):
                continue

            cell_stats = self._get_cell_stats(
                matrix_name, strategy, symbol, matrix_regime, session,
                exact_only=True,
            )
            if min_win_rate is not None:
                win_rate = cell_stats.get("win_rate")
                sample_count = int(
                    cell_stats.get("n_historical", cell_stats.get("n", 0)) or 0
                )
                expected_pnl = cell_stats.get("expected_pnl")
                if win_rate is None:
                    confidence_rejection = f"{matrix_name}: exact probability cell missing"
                    continue
                if win_rate < min_win_rate:
                    confidence_rejection = (
                        f"{matrix_name}: win_rate={win_rate:.1%} < {min_win_rate:.1%}"
                    )
                    continue
                if sample_count < min_samples:
                    confidence_rejection = (
                        f"{matrix_name}: samples={sample_count} < {min_samples}"
                    )
                    continue
                if (require_positive_expected_pnl
                        and (expected_pnl is None or expected_pnl <= 0)):
                    confidence_rejection = f"{matrix_name}: expected_pnl is not positive"
                    continue
            multiplier = cell_stats.get("multiplier", 1.0)

            role = matrix_spec.get("role", "primary")
            phase = ROLE_TO_PHASE.get(role, role)

            return EdgeDecision(
                allowed=True,
                multiplier=multiplier,
                matrix_name=matrix_name,
                reason="",
                day_phase=phase,
                engine=engine,
                win_rate=cell_stats.get("win_rate"),
                sample_count=int(cell_stats.get("n_historical", cell_stats.get("n", 0)) or 0),
                expected_pnl=cell_stats.get("expected_pnl"),
            )

        # All candidates rejected
        return EdgeDecision(
            allowed=False,
            multiplier=1.0,
            matrix_name="",
            reason=(confidence_rejection or f"allow_matrix_rejected (candidates={candidates})"),
            day_phase="",
            engine=engine,
        )

    # ------------------------------------------------------------------------
    # ALLOW MATRIX LOOKUP
    # ------------------------------------------------------------------------

    def _is_allowed_by_matrix(
        self,
        allow: dict,
        strategy: str,
        symbol: str,
        regime: str,
        session: str,
    ) -> bool:
        """
        Look up whether (strategy, symbol, regime, session) is allowed.

                Allow matrix formats supported:
          A) {"cells": {"strat||sym||reg||sess": true/false, ...}}
          B) {"cells": {"strat||sym||reg": {"allowed": true/false}}}
          C) {"whitelist": [...], "blacklist": [...]}
                    D) {"default_action": "block", "allow": [{strategy,symbol,regime,session}]}
                    E) {} → permissive default (allow)

        Lookup order: most specific → least specific.
        """
        if not allow:
            return True  # empty → allow

        exact_identity = {
            "strategy": strategy,
            "symbol": symbol,
            "regime": regime,
            "session": session,
        }

        for list_name in ("allow", "cells"):
            entries = allow.get(list_name)
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                if all(entry.get(key) == value for key, value in exact_identity.items()):
                    return True
            if list_name == "allow" and str(allow.get("default_action", "allow")).lower() == "block":
                return False

        if str(allow.get("default_action", "")).lower() == "block":
            return False

        # Format C — whitelist/blacklist
        if "whitelist" in allow or "blacklist" in allow:
            wl = allow.get("whitelist", [])
            bl = allow.get("blacklist", [])
            keys_to_check = [
                f"{strategy}||{symbol}||{regime}||{session}",
                f"{strategy}||{symbol}",
                strategy,
            ]
            for key in keys_to_check:
                if key in bl:
                    return False
                if key in wl:
                    return True
            # Nothing explicit → default allow
            return True

        # Format A / B — cells
        cells = allow.get("cells", {})
        if not cells:
            return True

        candidates = [
            f"{strategy}||{symbol}||{regime}||{session}",
            f"{strategy}||{symbol}||{regime}",
            f"{strategy}||{symbol}",
            f"{strategy}||{regime}||{session}",
            f"{strategy}||{regime}",
            f"{strategy}",
        ]

        for key in candidates:
            if key not in cells:
                continue
            value = cells[key]

            # Boolean
            if isinstance(value, bool):
                return value

            # Dict with explicit flag
            if isinstance(value, dict):
                for flag in ("allowed", "allow", "permitted", "enabled"):
                    if flag in value:
                        return bool(value[flag])
                # Dict without flag → assume allow
                return True

            # Anything else → allow
            return True

        # Respect an explicit matrix default; otherwise preserve legacy permissive behavior.
        return str(allow.get("default_action", "allow")).lower() != "block"

    # ------------------------------------------------------------------------
    # MULTIPLIER LOOKUP
    # ------------------------------------------------------------------------

    def _get_multiplier(
        self,
        matrix_name: str,
        strategy: str,
        symbol: str,
        regime: str,
        session: str,
    ) -> float:
        """
        Look up size multiplier from probability matrix.
        Returns 1.0 if not found. Capped at [0.1, 2.0].
        """
        return float(self._get_cell_stats(
            matrix_name, strategy, symbol, regime, session,
        ).get("multiplier", 1.0))

    def _get_cell_stats(
        self,
        matrix_name: str,
        strategy: str,
        symbol: str,
        regime: str,
        session: str,
        exact_only: bool = False,
    ) -> dict:
        """Return the most-specific probability metrics for an edge cell."""
        prob = self._prob_cache.get(matrix_name, {})
        if not prob:
            return {}

        cells = prob.get("cells", {})
        if not cells:
            levels = prob.get("levels", {})
            for level_name in prob.get("lookup_order", []):
                level = levels.get(level_name, {})
                if isinstance(level, dict) and isinstance(level.get("cells"), dict):
                    cells = level["cells"]
                    if cells:
                        break

        exact_key = f"{strategy}||{symbol}||{regime}||{session}"
        candidates = [exact_key] if exact_only else [
            exact_key,
            f"{strategy}||{symbol}||{regime}",
            f"{strategy}||{symbol}",
            f"{strategy}||{regime}||{session}",
            f"{strategy}||{regime}",
            f"{strategy}",
        ]

        for key in candidates:
            if key not in cells:
                continue
            value = cells[key]
            if isinstance(value, dict):
                stats = dict(value)
                for key_name in ("win_rate", "multiplier", "expected_pnl"):
                    if stats.get(key_name) is not None:
                        try:
                            stats[key_name] = float(stats[key_name])
                        except (TypeError, ValueError):
                            stats.pop(key_name, None)
                if stats.get("win_rate") is not None and stats["win_rate"] > 1:
                    stats["win_rate"] /= 100.0
                try:
                    stats["n_historical"] = int(stats.get("n_historical", stats.get("n", 0)) or 0)
                except (TypeError, ValueError):
                    stats["n_historical"] = 0
                try:
                    stats["multiplier"] = max(0.1, min(2.0, float(stats.get("multiplier", 1.0))))
                except (TypeError, ValueError):
                    stats["multiplier"] = 1.0
                return stats
            if isinstance(value, (int, float)):
                return {"multiplier": max(0.1, min(2.0, float(value)))}

        # Legacy allow payloads also embed cell metrics beside their allow list.
        allow = self._allow_cache.get(matrix_name, {})
        for entry in allow.get("cells", []) if isinstance(allow.get("cells"), list) else []:
            if (isinstance(entry, dict)
                    and entry.get("strategy") == strategy
                    and entry.get("symbol") == symbol
                    and entry.get("regime") == regime
                    and entry.get("session") == session):
                stats = dict(entry)
                try:
                    stats["multiplier"] = max(0.1, min(2.0, float(stats.get("size_pct", 100)) / 100.0))
                    stats["win_rate"] = float(stats["win_rate"])
                    if stats["win_rate"] > 1:
                        stats["win_rate"] /= 100.0
                    stats["n_historical"] = int(stats.get("n", 0))
                except (KeyError, TypeError, ValueError):
                    return {}
                return stats
        return {}

    # ------------------------------------------------------------------------
    # INTROSPECTION
    # ------------------------------------------------------------------------

    def summary(self, timestamp: Optional[datetime] = None) -> str:
        """Human-readable summary of today's active routing."""
        if not self._loaded:
            return "[EdgeMatrixRouter] not loaded"

        timestamp = timestamp or datetime.now()
        day, phases = self._resolve_day_and_phases(timestamp)
        weekend_enabled, weekend_source = self._weekend_trading_status()

        lines = [
            f"[EdgeMatrixRouter] {day} — phases: "
            f"{phases if phases else 'NONE (no trading)'}",
            (
                f"[EdgeMatrixRouter] Weekend trading: "
                f"{'ENABLED' if weekend_enabled else 'DISABLED'} "
                f"(source: {weekend_source})"
            ),
        ]

        for engine in ("legacy", "quantX"):
            routing = self._rotation.get("routing", {}).get(engine, {})
            for regime, matrix_list in routing.items():
                if not matrix_list:
                    continue
                active_in_phase = []
                for m in matrix_list:
                    spec = self._matrices.get(m, {})
                    role = spec.get("role", "primary")
                    matrix_phase = ROLE_TO_PHASE.get(role, role)
                    if matrix_phase in phases:
                        active_in_phase.append(m)
                if active_in_phase:
                    lines.append(
                        f"  {engine}.{regime}: {active_in_phase}"
                    )
                elif matrix_list:
                    lines.append(
                        f"  {engine}.{regime}: [] (scheduled but inactive "
                        f"today — role not in {phases})"
                    )
        return "\n".join(lines)

    def is_trading_day(self, timestamp: Optional[datetime] = None) -> bool:
        """Quick check — any active phase today?"""
        if not self._loaded:
            return False
        _, phases = self._resolve_day_and_phases(timestamp or datetime.now())
        return len(phases) > 0

    def stats(self) -> dict:
        """Return load statistics."""
        return dict(self._stats)


# ============================================================================
# CLI — for testing
# ============================================================================

if __name__ == "__main__":
    import argparse
    from datetime import datetime as dt

    parser = argparse.ArgumentParser(description="Edge matrix router test")
    parser.add_argument(
        "--rotation", default="optimized_strategies/matrix_rotation.json",
    )
    parser.add_argument(
        "--matrix-dir", default="optimized_strategies",
    )
    parser.add_argument(
        "--date", default=None, help="YYYY-MM-DD (default: today)",
    )
    parser.add_argument("--test-strategy", default=None)
    parser.add_argument("--test-symbol", default=None)
    parser.add_argument("--test-regime", default=None)
    parser.add_argument("--test-session", default=None)
    args = parser.parse_args()

    router = EdgeMatrixRouter(
        rotation_path=args.rotation,
        matrix_dir=args.matrix_dir,
    )
    if not router.load():
        print("✗ Failed to load rotation")
        exit(1)

    ts = dt.strptime(args.date, "%Y-%m-%d") if args.date else dt.now()
    print()
    print(router.summary(ts))
    print()
    print(f"Stats: {router.stats()}")
    print()

    if args.test_strategy:
        decision = router.decide(
            strategy=args.test_strategy,
            symbol=args.test_symbol or "BreakX 1200",
            regime=args.test_regime or "STRONG_TREND_UP",
            session=args.test_session or "LONDON",
            timestamp=ts,
        )
        print(f"Decision for {args.test_strategy}:")
        print(f"  allowed:     {decision.allowed}")
        print(f"  multiplier:  {decision.multiplier}")
        print(f"  matrix:      {decision.matrix_name}")
        print(f"  phase:       {decision.day_phase}")
        print(f"  engine:      {decision.engine}")
        print(f"  reason:      {decision.reason}")